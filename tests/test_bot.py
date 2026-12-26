"""Test integrasi Bot (tanpa network) dengan dependency tiruan."""

import time
import unittest
from unittest.mock import patch

from btc_updown.bot import Bot, StrategyRuntime
from btc_updown.cli import MockFeed, MockOdds
from btc_updown.config import Config
from btc_updown.engine import PaperEngine
from btc_updown.models import Candle, Market
from btc_updown.strategy import Decision, StrategySpec


class QuietTelegram:
    enabled = True
    chat_id = "test"

    def __init__(self):
        self.messages = []

    def send(self, text):
        self.messages.append(text)
        return True

    def poll(self):
        return []


def make_market(slug="btc-updown-5m-test", **overrides):
    now = int(time.time())
    data = dict(
        slug=slug,
        outcomes=["Up", "Down"],
        token_ids=["1", "2"],
        outcome_prices=[0.5, 0.5],
        start_ts=now - 60,
        end_ts=now + 240,
        active=True,
    )
    data.update(overrides)
    return Market(**data)


def make_runtime(name="test", max_price=0.60) -> StrategyRuntime:
    return StrategyRuntime(
        StrategySpec(name, 20, 2.0, "breakout", max_price),
        PaperEngine(":memory:", 1000.0, account=name),
    )


class FakeLiveEngine(PaperEngine):
    """Engine live tiruan (tanpa broker)."""

    live = True

    def __init__(self, name="live"):
        super().__init__(":memory:", 1000.0, account=name)
        self.redeemed: list[str] = []

    def redeem(self, market, dry_run=False):
        self.redeemed.append(market.slug)
        return {"status": "nothing-to-redeem"}


class FailingRedeemEngine(FakeLiveEngine):
    def redeem(self, market, dry_run=False):
        raise RuntimeError("rpc down")


class TestBotFlow(unittest.TestCase):
    def make_bot(self, market, ask_map, runtime=None):
        self.tg = QuietTelegram()
        self.runtime = runtime or make_runtime()
        return Bot(
            Config(),
            feed=MockFeed(),
            tg=self.tg,
            runtimes=[self.runtime],
            market_fn=lambda slug: market,
            odds=MockOdds(ask_map),
            verbose=False,
        )

    @property
    def engine(self):
        return self.runtime.engine

    def test_settle_skips_market_before_end(self):
        start = (int(time.time()) // 300 + 2) * 300  # market yang belum berakhir
        market = make_market(
            slug=f"btc-updown-5m-{start}", start_ts=start, end_ts=start + 300
        )
        bot = self.make_bot(market, {"Up": 0.55, "Down": 0.45})
        bot.tick()  # entry di market tsb
        self.assertIsNotNone(self.engine.position_for(market.slug))

        calls = []
        bot.market_fn = lambda slug: calls.append(slug) or market
        bot.settle_due()
        self.assertEqual(calls, [])

    def test_entry_waits_for_latency(self):
        market = make_market()
        bot = self.make_bot(market, {"Up": 0.55, "Down": 0.45})
        bot.cfg.latency_seconds = 0.5
        with patch("btc_updown.bot.time.sleep") as sleep:
            bot.tick()
        sleep.assert_called_once_with(0.5)
        self.assertIsNotNone(self.engine.position_for(market.slug))

    def test_entry_uses_real_ask_after_latency(self):
        market = make_market()

        class MovingOdds(MockOdds):
            def __init__(self):
                super().__init__({"Up": 0.55, "Down": 0.45})
                self.calls = 0

            def entry_ask(self, market, side):
                self.calls += 1
                # panggilan pertama untuk sinyal, kedua setelah latensi
                return (0.55 if self.calls == 1 else 0.90), "mock"

        bot = self.make_bot(market, {"Up": 0.55, "Down": 0.45})
        bot.odds = MovingOdds()
        bot.cfg.latency_seconds = 0.5
        with patch("btc_updown.bot.time.sleep"):
            bot.tick()
        self.assertIsNone(self.engine.position_for(market.slug))
        # Tanda pembanding harus entity HTML, kalau tidak Telegram menolak (HTTP 400).
        self.assertTrue(any("&gt; batas" in m and "setelah latensi" in m for m in self.tg.messages))

    def test_entry_min_price_checked_after_latency(self):
        market = make_market()

        class DroppingOdds(MockOdds):
            def __init__(self):
                super().__init__({"Up": 0.55, "Down": 0.45})
                self.calls = 0

            def entry_ask(self, market, side):
                self.calls += 1
                # sinyal 0.55 (lolos min 0.45), setelah latensi turun ke 0.40
                return (0.55 if self.calls == 1 else 0.40), "mock"

        bot = self.make_bot(market, {"Up": 0.55, "Down": 0.45})
        bot.odds = DroppingOdds()
        self.runtime.spec = StrategySpec(
            "test", 20, 2.0, "always-up", 0.60, min_price=0.45
        )
        bot.cfg.latency_seconds = 0.5
        with patch("btc_updown.bot.time.sleep"):
            bot.tick()
        self.assertIsNone(self.engine.position_for(market.slug))
        self.assertTrue(any("&lt; minimum" in m and "setelah latensi" in m for m in self.tg.messages))

    def test_entry_depth_below_min_price_is_skipped(self):
        market = make_market()
        bot = self.make_bot(market, {"Up": 0.55, "Down": 0.45})
        self.runtime.spec = StrategySpec(
            "test", 20, 2.0, "always-up", 0.60, min_price=0.45
        )
        bot.cfg.use_depth = True
        bot.odds.fill_plan = lambda market, side, stake: (0.40, 10.0, 25.0)
        bot.tick()
        self.assertIsNone(self.engine.position_for(market.slug))
        self.assertTrue(any("harga rata-rata" in m and "&lt; minimum" in m for m in self.tg.messages))

    def test_entry_depth_caps_stake(self):
        market = make_market()
        bot = self.make_bot(market, {"Up": 0.55, "Down": 0.45})
        bot.cfg.use_depth = True
        bot.odds.fill_plan = lambda market, side, stake: (0.55, 5.0, 9.09)
        bot.tick()
        pos = self.engine.position_for(market.slug)
        self.assertAlmostEqual(pos["stake"], 5.0)
        self.assertAlmostEqual(pos["odds"], 0.55)

    def test_entry_depth_above_cap_is_skipped(self):
        market = make_market()
        bot = self.make_bot(market, {"Up": 0.55, "Down": 0.45})
        bot.cfg.use_depth = True
        bot.odds.fill_plan = lambda market, side, stake: (0.65, 10.0, 15.38)
        bot.tick()
        self.assertIsNone(self.engine.position_for(market.slug))

    def test_entry_then_settle(self):
        market = make_market()
        bot = self.make_bot(market, {"Up": 0.55, "Down": 0.45})

        bot.tick()
        pos = self.engine.position_for(market.slug)
        self.assertIsNotNone(pos)
        self.assertEqual(pos["side"], "Up")
        self.assertEqual(pos["status"], "OPEN")
        # stake 10 @ 0.55 + fee taker Predict.fun 0.02: shares x 0.02 x min(p, 1-p)
        fee = round((10.0 / 0.55) * 0.02 * min(0.55, 0.45), 5)
        self.assertAlmostEqual(pos["fee"], fee, places=5)
        self.assertAlmostEqual(self.engine.balance(), 990.0 - fee)

        market.end_ts = int(time.time()) - 1
        market.active = False
        market.closed = True
        market.resolved_outcome = "Up"
        bot.tick()

        pos = self.engine.position_for(market.slug)
        self.assertEqual(pos["status"], "WON")
        # saldo = 1000 - stake - fee + payout shares
        self.assertAlmostEqual(self.engine.balance(), 1000.0 - 10.0 - fee + 10.0 / 0.55)
        self.assertTrue(any("ENTRY" in m for m in self.tg.messages))
        self.assertTrue(any("SETTLE" in m for m in self.tg.messages))

    def test_odds_above_limit_skips(self):
        market = make_market()
        bot = self.make_bot(market, {"Up": 0.75, "Down": 0.25})
        bot.tick()
        self.assertIsNone(self.engine.position_for(market.slug))
        self.assertEqual(self.engine.balance(), 1000.0)
        self.assertTrue(any("SKIP" in m for m in self.tg.messages))

    def test_no_entry_in_last_seconds(self):
        market = make_market(end_ts=int(time.time()) + 10)
        bot = self.make_bot(market, {"Up": 0.55, "Down": 0.45})
        bot.tick()
        self.assertIsNone(self.engine.position_for(market.slug))

    def test_settle_fallback_when_unresolved(self):
        market = make_market()
        bot = self.make_bot(market, {"Up": 0.55, "Down": 0.45})
        bot.tick()

        # Market berakhir tapi belum resolved dan sudah lewat masa tunggu.
        market.end_ts = int(time.time()) - 700
        market.active = False
        market.closed = True
        bot.cfg = Config(settle_fallback_seconds=600)
        bot.tick()

        pos = self.engine.position_for(market.slug)
        self.assertIn(pos["status"], ("WON", "LOST"))
        self.assertEqual(pos["settle_src"], "fallback-spot")

    def test_two_strategies_diverge_on_odds(self):
        market = make_market()
        tg = QuietTelegram()
        cheap = make_runtime("s60", 0.60)
        unlimited = make_runtime("sall", 1.01)
        bot = Bot(
            Config(),
            feed=MockFeed(),
            tg=tg,
            runtimes=[cheap, unlimited],
            market_fn=lambda slug: market,
            odds=MockOdds({"Up": 0.72, "Down": 0.28}),
        )
        bot.tick()
        self.assertIsNone(cheap.engine.position_for(market.slug))
        self.assertIsNotNone(unlimited.engine.position_for(market.slug))

    def test_enter_handles_missing_band_values(self):
        # Regresi: entry RSI tanpa nilai band tidak boleh crash saat format pesan.
        market = make_market()
        runtime = make_runtime("rsi", 0.60)
        bot = Bot(
            Config(),
            feed=MockFeed(),
            tg=QuietTelegram(),
            runtimes=[runtime],
            market_fn=lambda slug: market,
            odds=MockOdds({"Up": 0.5, "Down": 0.5}),
        )
        decision = Decision("enter", side="Up", ask=0.5, close=100.0, reason="test")
        candle = Candle(int(time.time()) - 60, 100, 100, 100, 100)
        bot.enter(runtime, market, candle, decision)
        self.assertIsNotNone(runtime.engine.position_for(market.slug))

    def test_skip_digest_groups_strategies(self):
        market = make_market()
        tg = QuietTelegram()
        r1, r2 = make_runtime("a", 0.60), make_runtime("b", 0.60)
        bot = Bot(
            Config(), feed=MockFeed(), tg=tg, runtimes=[r1, r2],
            market_fn=lambda slug: market, odds=MockOdds({"Up": 0.75, "Down": 0.25}),
        )
        bot.tick()
        skips = [m for m in tg.messages if "SKIP" in m]
        self.assertEqual(len(skips), 1)
        self.assertIn("a, b", skips[0])

    def test_leaderboard_and_daily_summary(self):
        bot = self.make_bot(make_market(), {"Up": 0.55, "Down": 0.45})
        bot.tick()
        self.assertIn("Leaderboard", bot.leaderboard_text())
        summary = bot.daily_summary_text()
        self.assertIn("Ringkasan harian", summary)
        self.assertIn("test", summary)

    def test_notify_level_gating(self):
        bot = self.make_bot(make_market(), {"Up": 0.55, "Down": 0.45})
        bot.cfg.notify_level = "off"
        bot.notify("hidden", "entry")
        self.assertEqual(self.tg.messages, [])
        bot.cfg.notify_level = "errors"
        bot.notify("hidden2", "entry")
        bot.notify("shown", "error")
        self.assertEqual(self.tg.messages, ["shown"])
        self.tg.messages.clear()
        bot.cfg.notify_level = "settle"
        bot.notify("s", "settle")
        bot.notify("e", "entry")
        bot.notify("x", "error")
        bot.notify("r", "summary")
        self.assertEqual(self.tg.messages, ["s", "x", "r"])

    def test_apply_setting_updates_yaml(self):
        import tempfile
        from pathlib import Path

        bot = self.make_bot(make_market(), {"Up": 0.55, "Down": 0.45})
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "config.yaml"
            path.write_text("notifications:\n  level: all  # komentar\n")
            bot.settings_path = str(path)
            bot.apply_setting("notify", "trades")
            self.assertEqual(bot.cfg.notify_level, "trades")
            text = path.read_text()
            self.assertIn("level: 'trades'", text)
            self.assertIn("# komentar", text)

    def test_apply_setting_rejects_invalid(self):
        bot = self.make_bot(make_market(), {"Up": 0.55, "Down": 0.45})
        bot.apply_setting("poll", "bukan-angka")
        bot.apply_setting("notify", "level-ngawur")
        bot.apply_setting("tidak-ada", "1")
        self.assertEqual(bot.cfg.poll_seconds, Config().poll_seconds)
        self.assertEqual(len(self.tg.messages), 3)  # tiga balasan error

    def test_daily_text(self):
        bot = self.make_bot(make_market(), {"Up": 0.55, "Down": 0.45})
        bot.tick()
        self.assertIn("Daily PnL", bot.daily_text(7))

    def test_strategy_text_shows_inactive(self):
        bot = self.make_bot(make_market(), {"Up": 0.55, "Down": 0.45})
        self.runtime.spec = StrategySpec("test", 20, 2.0, "breakout", 0.60, enabled=False)
        text = bot.strategy_text()
        self.assertIn("Nonaktif", text)
        self.assertIn("⏸️", text)
        self.assertIn("Aktif 0", text)

    def test_report_markdown_contains_summary(self):
        bot = self.make_bot(make_market(), {"Up": 0.55, "Down": 0.45})
        bot.tick()
        md = bot.report_markdown()
        self.assertIn("# Laporan Trading", md)
        self.assertIn("## Ringkasan", md)
        self.assertIn("Profit factor", md)
        self.assertIn("PnL harian", md)
        self.assertIn("Daftar trade", md)

    def test_entry_window_blocks_outside_seconds(self):
        market = make_market(start_ts=int(time.time()))  # candle sinyal ~ sekarang
        bot = self.make_bot(market, {"Up": 0.55, "Down": 0.45})
        self.runtime.spec = StrategySpec(
            "win", 20, 2.0, "breakout", 0.60, entry_min_seconds=60, entry_max_seconds=150
        )
        bot.tick()
        self.assertIsNone(self.engine.position_for(market.slug))

    def test_disabled_strategy_does_not_enter(self):
        market = make_market()
        bot = self.make_bot(market, {"Up": 0.55, "Down": 0.45})
        self.runtime.spec = StrategySpec("test", 20, 2.0, "breakout", 0.60, enabled=False)
        bot.tick()
        self.assertIsNone(self.engine.position_for(market.slug))

    def test_toggle_strategy_persists(self):
        import tempfile
        from pathlib import Path

        bot = self.make_bot(make_market(), {"Up": 0.55, "Down": 0.45})
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "config.yaml"
            path.write_text("strategies:\n  - name: test\n    mode: breakout\n")
            bot.settings_path = str(path)
            bot.toggle_strategy("test", False)
            self.assertFalse(bot.runtimes[0].spec.enabled)
            self.assertIn("enabled: false", path.read_text())
            bot.toggle_strategy("test", True)
            self.assertTrue(bot.runtimes[0].spec.enabled)

    def test_live_waits_for_official_resolution(self):
        market = make_market()
        engine = FakeLiveEngine()
        runtime = StrategyRuntime(StrategySpec("live", 20, 2.0, "breakout", 0.60), engine)
        bot = Bot(
            Config(), feed=MockFeed(), tg=QuietTelegram(), runtimes=[runtime],
            market_fn=lambda slug: market, odds=MockOdds({"Up": 0.55, "Down": 0.45}),
        )
        bot.tick()
        market.end_ts = int(time.time()) - 700
        market.active = False
        market.closed = True
        bot.cfg = Config(settle_fallback_seconds=600)
        bot.tick()

        pos = engine.position_for(market.slug)
        self.assertEqual(pos["status"], "OPEN")  # tidak settle pakai fallback spot
        self.assertEqual(engine.redeemed, [])

    def test_redeem_after_official_resolution(self):
        market = make_market()
        engine = FakeLiveEngine()
        runtime = StrategyRuntime(StrategySpec("live", 20, 2.0, "breakout", 0.60), engine)
        bot = Bot(
            Config(), feed=MockFeed(), tg=QuietTelegram(), runtimes=[runtime],
            market_fn=lambda slug: market, odds=MockOdds({"Up": 0.55, "Down": 0.45}),
        )
        bot.tick()
        market.end_ts = int(time.time()) - 1
        market.active = False
        market.closed = True
        market.resolved_outcome = "Up"
        bot.tick()

        self.assertEqual(engine.position_for(market.slug)["status"], "WON")
        self.assertEqual(engine.redeemed, [market.slug])

    def test_failed_redeem_is_queued_for_retry(self):
        market = make_market()
        engine = FailingRedeemEngine()
        runtime = StrategyRuntime(StrategySpec("live", 20, 2.0, "breakout", 0.60), engine)
        bot = Bot(
            Config(), feed=MockFeed(), tg=QuietTelegram(), runtimes=[runtime],
            market_fn=lambda slug: market, odds=MockOdds({"Up": 0.55, "Down": 0.45}),
        )
        bot.tick()
        market.end_ts = int(time.time()) - 1
        market.active = False
        market.closed = True
        market.resolved_outcome = "Up"
        bot.tick()

        self.assertIn(market.slug, bot._redeem_queue)

    def test_idle_wakes_on_event(self):
        bot = self.make_bot(make_market(), {"Up": 0.5, "Down": 0.5})
        bot._event_driven = True
        bot._wake.set()
        started = time.monotonic()
        bot._idle(5)
        self.assertLess(time.monotonic() - started, 1.0)

    def test_idle_survives_command_error(self):
        class BoomTelegram(QuietTelegram):
            def poll(self):
                raise RuntimeError("telegram down")

        bot = Bot(
            Config(),
            feed=MockFeed(),
            tg=BoomTelegram(),
            runtimes=[make_runtime()],
            market_fn=lambda slug: make_market(slug),
            odds=MockOdds({"Up": 0.5, "Down": 0.5}),
        )
        bot._idle(0.05)  # tidak boleh melempar
        self.assertTrue(bot.running)

    def test_paper_fallback_can_be_disabled(self):
        market = make_market()
        bot = self.make_bot(market, {"Up": 0.55, "Down": 0.45})
        bot.tick()
        market.end_ts = int(time.time()) - 700
        market.active = False
        market.closed = True
        bot.cfg = Config(settle_fallback_seconds=600, paper_fallback=False)
        bot.tick()
        self.assertEqual(self.engine.position_for(market.slug)["status"], "OPEN")

    def test_spec_labels(self):
        from btc_updown.bot import spec_label

        self.assertIn("breakout", spec_label(StrategySpec("y", 20, 2.0, "breakout", 0.60)))
        self.assertIn(
            "RSI5 momentum", spec_label(StrategySpec("x", 5, 2.0, "rsi-momentum", 0.60, 30, 70, 5))
        )
        self.assertIn("BB+RSI confirm", spec_label(StrategySpec("z", 20, 2.0, "bb-rsi-confirm", 1.01, 30, 70, 5)))
        self.assertIn(
            "entry candle 60-150s",
            spec_label(StrategySpec("w", 20, 2.0, "breakout", 0.60, entry_min_seconds=60, entry_max_seconds=150)),
        )
        self.assertIn(
            "pola hammer",
            spec_label(StrategySpec("p", 20, 2.0, "candle-pattern", 0.60, pattern="hammer")),
        )

    def test_commands_help_lists_everything(self):
        market = make_market()
        bot = self.make_bot(market, {"Up": 0.55, "Down": 0.45})
        for cmd in ("/status", "/market", "/balance", "/pnl", "/positions", "/pause", "/resume", "/help"):
            self.assertIn(cmd, bot.help_text())

    def test_multi_account_views(self):
        market = make_market()
        bot = self.make_bot(market, {"Up": 0.55, "Down": 0.45})
        bot.tick()
        for text in (bot.status_text(), bot.balance_text(), bot.pnl_text(), bot.positions_text()):
            self.assertIn("test", text)


if __name__ == "__main__":
    unittest.main()
