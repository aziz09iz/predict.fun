"""Test fitur yang diimpor dari repo referensi polymarket-up-down."""

import tempfile
import time
import unittest
from pathlib import Path

from btc_updown.alert import message as alert_message
from btc_updown.backtest import (
    Variant,
    candle_variants,
    creative_variants,
    extreme_variants,
    frontier_variants,
    indicator_variants,
    iter_candidates,
    macd_filter_variants,
    timing_variants,
)
from btc_updown.bot import Bot, StrategyRuntime
from btc_updown.cli import MockFeed, MockOdds, select_specs
from btc_updown.config import Config, load_config, update_env_value
from btc_updown.engine import PaperEngine
from btc_updown.indicators import (
    cci,
    cmf,
    fisher,
    macd,
    mfi,
    stochastic,
    williams_r,
)
from btc_updown.models import DOWN, UP, Candle, Market
from btc_updown.patterns import (
    PATTERN_ALIASES,
    PATTERN_DIRECTIONS,
    detect_pattern,
    resolve_pattern,
)
from btc_updown.strategy import (
    EntryFilters,
    StrategySpec,
    evaluate,
)


def odds(mapping):
    return lambda side: mapping.get(side)


def both(side):
    return {"Up": 0.4, "Down": 0.6}.get(side)


class RichTelegram:
    enabled = True
    chat_id = "test"

    def __init__(self):
        self.messages = []
        self.markups = []
        self.edits = []
        self.answers = []
        self.documents = []
        self.incoming = []
        self.callback_queue = []

    def send(self, text, reply_markup=None):
        self.messages.append(text)
        self.markups.append(reply_markup)
        return True

    def poll(self):
        out, self.incoming = self.incoming, []
        return out

    def poll_callbacks(self):
        out, self.callback_queue = self.callback_queue, []
        return out

    def edit(self, text, message_id, reply_markup=None):
        self.edits.append((message_id, text, reply_markup))
        return True

    def answer_callback(self, callback_id, text=""):
        self.answers.append((callback_id, text))
        return True

    def send_document(self, filename, content, caption=""):
        self.documents.append((filename, content, caption))
        return True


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


class TestNewIndicators(unittest.TestCase):
    def test_stochastic_bounds(self):
        highs = [10, 11, 12, 13, 14]
        lows = [8, 9, 10, 11, 12]
        closes = [9, 10, 11, 12, 13]
        k, d = stochastic(highs, lows, closes, 3, 1)
        self.assertTrue(0 <= k <= 100)
        self.assertTrue(0 <= d <= 100)
        self.assertIsNone(stochastic([1], [1], [1], 14))

    def test_williams_r_extremes(self):
        self.assertAlmostEqual(williams_r([10] * 5, [5] * 5, [10] * 5, 5), 0.0)
        self.assertAlmostEqual(williams_r([10] * 5, [5] * 5, [5] * 5, 5), -100.0)

    def test_cci_extreme_low_is_very_negative(self):
        highs = [100.0] * 20 + [50.0]
        lows = [100.0] * 20 + [50.0]
        closes = [100.0] * 20 + [50.0]
        self.assertLess(cci(highs, lows, closes, 20), -100)

    def test_mfi_bounds_and_extremes(self):
        self.assertTrue(0 <= mfi([10] * 20, [9] * 20, [9.5] * 20, [1] * 20, 14) <= 100)
        rising = list(range(20))
        self.assertEqual(mfi(rising, rising, rising, [1] * 20, 14), 100.0)

    def test_cmf_sign(self):
        self.assertGreater(cmf([10] * 20, [9] * 20, [10] * 20, [1] * 20, 20), 0)
        self.assertLess(cmf([10] * 20, [9] * 20, [9] * 20, [1] * 20, 20), 0)

    def test_fisher_returns_pair(self):
        value = fisher([10] * 20, [9] * 20, [9.5] * 20, 10)
        self.assertEqual(len(value), 2)
        self.assertIsNone(fisher([10], [9], [9.5], 10))

    def test_macd_rising_is_positive(self):
        line, _signal, hist = macd([float(i * i) for i in range(80)], 12, 26, 9)
        self.assertGreater(line, 0)
        self.assertGreater(hist, 0)
        self.assertIsNone(macd([1, 2, 3]))


class TestNewPatternsAndAliases(unittest.TestCase):
    def test_registry_has_30_patterns_and_aliases(self):
        self.assertEqual(len(PATTERN_DIRECTIONS), 30)
        self.assertIn("morning-doji-star", PATTERN_DIRECTIONS)
        self.assertIn("bearish-abandoned-baby", PATTERN_DIRECTIONS)
        self.assertEqual(resolve_pattern("shooting_star"), "shooting-star")
        self.assertEqual(resolve_pattern("bullish_harami"), "harami-bull")
        self.assertGreaterEqual(len(PATTERN_ALIASES), 30)

    def test_morning_doji_star_and_alias(self):
        first = Candle(0, 100, 100.5, 94.5, 95, 1.0)
        middle = Candle(60, 94, 94.2, 93.8, 94.02, 1.0)
        last = Candle(120, 94, 98.5, 93.9, 98, 1.0)
        self.assertTrue(detect_pattern([first, middle, last], "morning-doji-star"))
        self.assertTrue(detect_pattern([first, middle, last], "morning_doji_star"))

    def test_three_outside_up(self):
        c1 = Candle(0, 100, 100.5, 95.5, 96, 1.0)
        c2 = Candle(60, 95.5, 101.5, 95, 101, 1.0)
        c3 = Candle(120, 100.5, 102.5, 100, 102, 1.0)
        self.assertTrue(detect_pattern([c1, c2, c3], "three-outside-up"))

    def test_bearish_kicker(self):
        c1 = Candle(0, 96, 100.5, 95.5, 100, 1.0)
        c2 = Candle(60, 95.5, 96, 94, 94.5, 1.0)
        self.assertTrue(detect_pattern([c1, c2], "bearish-kicker"))

    def test_shooting_star_alias_direction(self):
        bull = Candle(0, 96, 100.5, 95.5, 100, 1.0)
        star = Candle(60, 100, 105, 99.8, 100.2, 1.0)
        self.assertEqual(PATTERN_DIRECTIONS[resolve_pattern("shooting_star")], DOWN)
        self.assertTrue(detect_pattern([bull, star], "shooting_star"))


class TestNewStrategyModesAndFilters(unittest.TestCase):
    def test_stoch_modes(self):
        closes = [9.0] * 20
        highs = [10.0] * 20
        lows = [9.0] * 20
        rev = evaluate(closes, odds({"Up": 0.4, "Down": 0.6}), 0.60, 14, 2.0,
                       "stoch-reversal", 20, 80, 14, highs=highs, lows=lows)
        self.assertEqual((rev.action, rev.side), ("enter", UP))
        mom = evaluate(closes, odds({"Up": 0.4, "Down": 0.6}), 0.60, 14, 2.0,
                        "stoch-momentum", 20, 80, 14, highs=highs, lows=lows)
        self.assertEqual((mom.action, mom.side), ("enter", DOWN))

    def test_macd_cross(self):
        d = evaluate([float(i * i) for i in range(80)], both, 0.60, 20, 2.0, "macd-cross")
        self.assertEqual((d.action, d.side), ("enter", UP))

    def test_williams_reversal(self):
        d = evaluate([5.0] * 20, odds({"Up": 0.4, "Down": 0.6}), 0.60, 14, 2.0,
                     "williams-rev", 20, 80, 14, highs=[10.0] * 20, lows=[5.0] * 20)
        self.assertEqual((d.action, d.side), ("enter", UP))

    def test_cci_reversal(self):
        highs = [100.0] * 20 + [50.0]
        d = evaluate(highs, odds({"Up": 0.4, "Down": 0.6}), 0.60, 20, 2.0,
                     "cci-rev", 30, 70, 14, highs=highs, lows=highs)
        self.assertEqual((d.action, d.side), ("enter", UP))

    def test_candle_reverse_and_alias(self):
        candles = [
            Candle(0, 96, 100.5, 95.5, 100, 1.0),
            Candle(60, 100, 105, 99.8, 100.2, 1.0),
        ]
        normal = evaluate(candles, both, 0.60, mode="candle-pattern", pattern="shooting-star")
        self.assertEqual((normal.action, normal.side), ("enter", DOWN))
        reverse = evaluate(candles, both, 0.60, mode="candle-pattern",
                            pattern="shooting_star", reverse=True)
        self.assertEqual((reverse.action, reverse.side), ("enter", UP))
        self.assertIn("lawan", reverse.reason)

    def test_entry_filters(self):
        f = EntryFilters(min_price=0.35, skip_price_min=0.55, skip_price_max=0.65,
                          blocked_hours_utc=(16, 17, 18, 19),
                          pattern_bb_pos_min=-0.25, pattern_bb_pos_max=0.0)
        self.assertIn("batas bawah", f.check(ask=0.34, hour_utc=10, mode="breakout"))
        self.assertIn("zona rugi", f.check(ask=0.55, hour_utc=10, mode="breakout"))
        self.assertIn("16:00 UTC", f.check(ask=0.50, hour_utc=16, mode="breakout"))
        self.assertEqual(f.check(ask=0.50, hour_utc=10, mode="breakout"), "")
        self.assertIn(
            "bb_pos",
            f.check(mode="candle-pattern", ask=0.50, hour_utc=10,
                    close=99.5, mid=100.0, upper=102.0, lower=98.0),
        )
        self.assertEqual(
            f.check(mode="candle-pattern", ask=0.50, hour_utc=10,
                    close=100.5, mid=100.0, upper=102.0, lower=98.0),
            "",
        )

    def test_entry_filters_default_label(self):
        self.assertEqual(EntryFilters().label(), "tanpa filter tambahan")


class TestConfigAndCli(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)

    def tearDown(self):
        self.tmp.cleanup()

    def test_explicit_empty_strategies_stays_empty(self):
        path = self.dir / "empty.yaml"
        path.write_text("strategies: []\n")
        cfg = load_config(path, self.dir / "missing.env")
        self.assertEqual(cfg.strategy_specs, ())

    def test_entry_filters_and_new_fields_from_yaml(self):
        path = self.dir / "config.yaml"
        path.write_text(
            "strategies:\n"
            "  - name: A\n"
            "    mode: candle-pattern\n"
            "    pattern: three_outside_down\n"
            "    reverse: true\n"
            "    paper_only: true\n"
            "    entry_min_frac: 0.2\n"
            "    entry_max_frac: 0.8\n"
            "trading:\n"
            "  min_entry_price: 0.35\n"
            "  skip_price_min: 0.55\n"
            "  skip_price_max: 0.65\n"
            "  blocked_hours_utc: [16, 17, 18, 19]\n"
            "  pattern_bb_pos_min: -0.25\n"
            "  pattern_bb_pos_max: 0.0\n"
            "  paper_latency_seconds: 0.5\n"
        )
        cfg = load_config(path, self.dir / "missing.env")
        spec = cfg.strategy_specs[0]
        self.assertEqual((spec.mode, spec.pattern, spec.reverse), ("candle-pattern", "three_outside_down", True))
        self.assertTrue(spec.paper_only)
        self.assertEqual((spec.entry_min_frac, spec.entry_max_frac), (0.2, 0.8))
        f = cfg.entry_filters
        self.assertEqual(f.min_price, 0.35)
        self.assertEqual((f.skip_price_min, f.skip_price_max), (0.55, 0.65))
        self.assertEqual(f.blocked_hours_utc, (16, 17, 18, 19))
        self.assertEqual((f.pattern_bb_pos_min, f.pattern_bb_pos_max), (-0.25, 0.0))
        self.assertEqual(cfg.paper_latency_seconds, 0.5)

    def test_paper_only_strategy_never_live(self):
        path = self.dir / "paperonly.yaml"
        path.write_text(
            "strategies:\n"
            "  - name: A\n    enabled: true\n"
            "  - name: B\n    paper_only: true\n    enabled: true\n"
        )
        cfg = load_config(path, self.dir / "missing.env")
        self.assertEqual([s.name for s in select_specs(cfg, live=True)], ["A"])
        self.assertEqual([s.name for s in select_specs(cfg, live=False)], ["A", "B"])

    def test_update_env_value(self):
        env = self.dir / ".env"
        env.write_text("# komentar\nA=1\nB=2\n")
        update_env_value(env, "B", "9")
        update_env_value(env, "C", "3")
        self.assertEqual(env.read_text(), "# komentar\nA=1\nB=9\nC=3\n")


class TestAlert(unittest.TestCase):
    def test_message_contains_unit(self):
        text = alert_message("btc-updown-paper.service")
        self.assertIn("btc-updown-paper.service", text)
        self.assertIn("systemctl status", text)


class TestBacktestNewModes(unittest.TestCase):
    def test_presets_have_variants(self):
        self.assertGreater(len(indicator_variants()), 0)
        self.assertGreater(len(frontier_variants()), 0)
        self.assertGreater(len(creative_variants()), 0)
        self.assertGreater(len(timing_variants()), 0)
        self.assertGreater(len(macd_filter_variants()), 0)
        self.assertGreater(len(extreme_variants()), 0)
        self.assertEqual(len(candle_variants()), 4 * len(PATTERN_DIRECTIONS))

    def test_stoch_and_macd_modes_produce_candidates(self):
        flat = [Candle(i * 60, 9, 10, 9, 9, 1.0) for i in range(40)]
        stoch = Variant("s", 14, 2.0, "stoch-momentum", 1.01, 20, 80)
        found = list(iter_candidates(flat, stoch))
        self.assertTrue(found)
        self.assertTrue(all(side == DOWN for _slug, _c, side, _b in found))

        rising = [Candle(i * 60, float(i * i), float(i * i) + 0.1, float(i * i) - 0.1, float(i * i), 1.0)
                  for i in range(80)]
        cross = Variant("m", 20, 2.0, "macd-cross", 1.01)
        found = list(iter_candidates(rising, cross))
        self.assertTrue(found)
        self.assertTrue(any(side == UP for _slug, _c, side, _b in found))

    def test_timing_filter_limits_window(self):
        flat = [Candle(i * 60, 100, 100, 100, 100, 1.0) for i in range(40)]
        early = Variant("e", 10, 2.0, "always-up", 1.01, entry_min_frac=0.0, entry_max_frac=0.4)
        late = Variant("l", 10, 2.0, "always-up", 1.01, entry_min_frac=0.6, entry_max_frac=1.0)
        early_ts = [c.ts for _s, c, _side, _b in iter_candidates(flat, early)]
        late_ts = [c.ts for _s, c, _side, _b in iter_candidates(flat, late)]
        self.assertTrue(early_ts)
        self.assertTrue(late_ts)
        self.assertTrue(all(ts % 300 <= 60 for ts in early_ts))
        self.assertTrue(all(ts % 300 >= 120 for ts in late_ts))


class TestBotPortedFeatures(unittest.TestCase):
    def make_bot(self, ask_map=None, runtimes=None):
        self.tg = RichTelegram()
        market = make_market()
        self.market = market
        self.runtime = (
            runtimes[0]
            if runtimes
            else StrategyRuntime(
                StrategySpec("test", 20, 2.0, "breakout", 0.60),
                PaperEngine(":memory:", 1000.0, account="test"),
            )
        )
        bot = Bot(
            Config(),
            feed=MockFeed(),
            tg=self.tg,
            runtimes=runtimes or [self.runtime],
            market_fn=lambda slug: market,
            odds=MockOdds(ask_map or {"Up": 0.55, "Down": 0.45}),
        )
        return bot

    def test_status_dashboard_has_filter_tick_and_open_positions(self):
        bot = self.make_bot()
        bot.tick()
        text = bot.status_text()
        self.assertIn("Filter:", text)
        self.assertIn("Tick terakhir", text)
        self.assertIn("Posisi terbuka: <b>1</b>", text)

    def test_daily_text_has_sd_and_positive_days(self):
        bot = self.make_bot()
        bot.tick()
        self.market.end_ts = int(time.time()) - 1
        self.market.active = False
        self.market.closed = True
        self.market.resolved_outcome = "Up"
        bot.tick()
        bot.tg.messages.clear()
        bot.tg.incoming.append(("test", "/daily"))
        bot.handle_commands()
        text = bot.tg.messages[-1]
        self.assertIn("Daily PnL", text)
        self.assertIn("SD", text)
        self.assertIn("hari positif", text)

    def test_status_command_sends_inline_menu(self):
        bot = self.make_bot()
        bot.tick()
        bot.tg.incoming.append(("test", "/status"))
        bot.handle_commands()
        self.assertIn("Status", bot.tg.messages[-1])
        markup = bot.tg.markups[-1]
        flat = [b for row in markup["inline_keyboard"] for b in row]
        self.assertTrue(any(b["callback_data"] == "v:balance" for b in flat))

    def test_callback_navigation_edits_message(self):
        bot = self.make_bot()
        bot.tg.callback_queue.append(("test", "v:balance", 77, "cb1"))
        bot.handle_commands()
        message_id, text, markup = bot.tg.edits[-1]
        self.assertEqual(message_id, 77)
        self.assertIn("Accounts", text)
        self.assertIn("inline_keyboard", markup)
        self.assertEqual(bot.tg.answers[-1][0], "cb1")

    def test_pause_button_requires_confirmation(self):
        bot = self.make_bot()
        bot.tg.callback_queue.append(("test", "c:pause", 11, "cb1"))
        bot.handle_commands()
        self.assertFalse(bot.paused)
        self.assertIn("Pause bot?", bot.tg.edits[-1][1])
        yes = [
            b for row in bot.tg.edits[-1][2]["inline_keyboard"] for b in row
            if b["callback_data"] == "a:do_pause"
        ]
        self.assertTrue(yes)
        bot.tg.callback_queue.append(("test", "a:do_pause", 11, "cb2"))
        bot.handle_commands()
        self.assertTrue(bot.paused)

    def test_set_command_requires_confirmation(self):
        bot = self.make_bot()
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "config.yaml"
            path.write_text("paper:\n  stake: 10\n")
            bot.settings_path = str(path)
            bot.tg.incoming.append(("test", "/set stake 12"))
            bot.handle_commands()
            self.assertEqual(bot.cfg.stake, 10.0)
            self.assertIn("Konfirmasi setting", bot.tg.messages[-1])
            yes = [
                b for row in bot.tg.markups[-1]["inline_keyboard"] for b in row
                if b["callback_data"].startswith("a:set:")
            ]
            self.assertTrue(yes)
            bot.tg.callback_queue.append(("test", yes[0]["callback_data"], 13, "cb1"))
            bot.handle_commands()
            self.assertEqual(bot.cfg.stake, 12.0)
            self.assertIn("stake: 12.0", path.read_text())

    def test_entry_alert_shows_filter_passed(self):
        bot = self.make_bot()
        bot.tick()
        self.assertTrue(any("Filter: lolos" in m for m in bot.tg.messages))

    def test_positions_only_open_and_history_shows_times(self):
        bot = self.make_bot()
        bot.tick()
        self.assertIn("Posisi terbuka", bot.positions_text())
        self.assertIn("entry=", bot.positions_text())
        self.market.end_ts = int(time.time()) - 1
        self.market.active = False
        self.market.closed = True
        self.market.resolved_outcome = "Up"
        bot.tick()
        self.assertIn("Tidak ada posisi terbuka.", bot.positions_text())
        self.assertIn("entry=", bot.history_text())
        self.assertIn("solved=", bot.history_text())
        self.assertIn("WON", bot.history_text())

    def test_report_command_scopes(self):
        paper = StrategyRuntime(
            StrategySpec("PaperA", 20, 2.0, "breakout", 0.60),
            PaperEngine(":memory:", 1000.0, account="PaperA"),
        )
        live = StrategyRuntime(
            StrategySpec("LiveA", 20, 2.0, "breakout", 0.60),
            PaperEngine(":memory:", 1000.0, account="LIVE LiveA"),
        )
        bot = self.make_bot(runtimes=[paper, live])
        bot.tick()
        paper.engine.settle(self.market.slug, "Up")

        bot.tg.incoming.append(("test", "/report paper"))
        bot.handle_commands()
        filename, content, _ = bot.tg.documents[-1]
        self.assertTrue(filename.startswith("report-paper-"))
        self.assertIn("PaperA", content)
        self.assertNotIn("LIVE LiveA", content)

        bot.tg.incoming.append(("test", "/report live"))
        bot.handle_commands()
        filename, content, _ = bot.tg.documents[-1]
        self.assertTrue(filename.startswith("report-live-"))
        self.assertIn("LIVE LiveA", content)
        self.assertNotIn("PaperA", content)
        self.assertIn("Posisi Terbuka", content)

        bot.tg.incoming.append(("test", "/report live+paper"))
        bot.handle_commands()
        filename, content, _ = bot.tg.documents[-1]
        self.assertTrue(filename.startswith("report-live+paper-"))
        self.assertIn("PaperA", content)
        self.assertIn("LIVE LiveA", content)

    def test_report_invalid_scope_shows_usage(self):
        bot = self.make_bot()
        bot.tg.incoming.append(("test", "/report ngawur"))
        bot.handle_commands()
        self.assertEqual(bot.tg.documents, [])
        self.assertIn("/report [paper|live|live+paper]", bot.tg.messages[-1])

    def test_report_button_callback_sends_document(self):
        bot = self.make_bot()
        bot.tg.callback_queue.append(("test", "c:report", 21, "cb1"))
        bot.handle_commands()
        self.assertEqual(len(bot.tg.documents), 1)
        self.assertEqual(bot.tg.answers[-1], ("cb1", "Laporan dikirim"))


if __name__ == "__main__":
    unittest.main()
