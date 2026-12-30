"""Command line interface: ``python -m btc_updown`` atau ``btc-updown-paper``."""

import argparse
import time

from .bot import Bot, StrategyRuntime, money
from .config import load_config
from .engine import PaperEngine
from .feeds.price import Candle
from .models import Market
from .notify.telegram import Telegram
from .strategy import StrategySpec


class ConsoleTelegram:
    """Pengganti Telegram untuk mode mock (tanpa network)."""

    enabled = True
    chat_id = "console"

    def send(self, text: str) -> bool:
        print("[TELEGRAM]", text.replace("\n", "\n           "))
        return True

    def poll(self):
        return []


class MockFeed:
    def __init__(self):
        closes = [100.0 + (0.2 if i % 2 else -0.2) for i in range(24)] + [105.0]
        now = int(time.time())
        self.candles = [
            Candle(now - 60 * (len(closes) - i), c, c, c, c) for i, c in enumerate(closes)
        ]

    def get_candles(self, limit: int = 120):
        return self.candles

    def closed_candles(self, limit: int = 120):
        return self.candles

    websocket_active = False

    def stop(self) -> None:
        pass


class MockOdds:
    websocket_active = False

    def __init__(self, asks: dict[str, float]):
        self.asks = asks

    def update_market(self, market: Market) -> None:
        pass

    def entry_ask(self, market: Market, side: str):
        return self.asks[side], "mock"

    def stop(self) -> None:
        pass


MOCK_SPECS = (
    StrategySpec("BB20x2 60c", 20, 2.0, "breakout", 0.60),
    StrategySpec("BB20x2 no-limit", 20, 2.0, "breakout", 1.01),
)


def run_mock(cfg) -> None:
    print("== MOCK: simulasi 2 akun paper (tanpa network) ==")
    cfg.quotes_enabled = False  # data mock tidak boleh masuk ke quotes.db
    now = int(time.time())
    market = Market(
        slug="btc-updown-5m-mock",
        question="Bitcoin Up or Down - mock",
        outcomes=["Up", "Down"],
        token_ids=["1", "2"],
        outcome_prices=[0.5, 0.5],
        start_ts=now - 120,
        end_ts=now + 180,
        active=True,
    )
    runtimes = [
        StrategyRuntime(spec, PaperEngine(":memory:", cfg.start_balance, account=spec.name))
        for spec in MOCK_SPECS
    ]
    bot = Bot(
        cfg,
        feed=MockFeed(),
        tg=ConsoleTelegram(),
        runtimes=runtimes,
        market_fn=lambda slug: market,
        odds=MockOdds({"Up": 0.55, "Down": 0.45}),
        verbose=True,
    )

    print("\n-- tick 1: sinyal UP, odds 0.55 -> kedua strategi entry --")
    bot.tick()

    print("\n-- tick 2: market selesai, resolved UP -> kedua akun settle --")
    market.end_ts = int(time.time()) - 1
    market.active = False
    market.closed = True
    market.resolved_outcome = "Up"
    bot.tick()

    print("\n-- tick 3: market baru, odds 0.72 -> <=60 skip, no-limit entry --")
    market2 = Market(
        slug="btc-updown-5m-mock2",
        outcomes=["Up", "Down"],
        token_ids=["3", "4"],
        start_ts=int(time.time()) - 30,
        end_ts=int(time.time()) + 270,
        active=True,
    )
    bot.market_fn = lambda slug: market2
    bot.odds = MockOdds({"Up": 0.72, "Down": 0.28})
    bot.tick()

    print("\n== HASIL MOCK ==")
    for runtime in bot.runtimes:
        s = runtime.engine.stats()
        print(
            f"{runtime.spec.name:20s} saldo {money(s['balance'])} · equity {money(s['equity'])} · "
            f"PnL {s['pnl']:+.2f} · W/L {s['wins']}/{s['losses']}"
        )


def select_specs(cfg, live: bool = False):
    """Strategi yang dijalankan. Akun live melewati strategi paper_only."""
    return [
        spec
        for spec in cfg.strategy_specs
        if spec.enabled and not (live and spec.paper_only)
    ]


def run_live(cfg, tg, args) -> int:
    """Preflight / eksekusi live dengan guardrail."""
    if not cfg.live_enabled:
        print("⛔ live.enabled masih false di config.yaml - aktifkan dulu.")
        return 2
    from .live import LiveBroker, LiveEngine, LiveError, LiveLimits

    limits = LiveLimits(cfg.live_max_stake, cfg.live_max_daily_loss, cfg.live_max_open_positions)
    try:
        broker = LiveBroker(limits)
    except LiveError as exc:
        print(f"⛔ live error: {exc}")
        return 1

    if args.live_setup:
        # Approval (USDT allowance + ERC1155) dikirim on-chain dari wallet;
        # butuh sedikit BNB untuk gas.
        try:
            steps = broker.builder.get_all_approval_steps()
            report = broker.builder.run_approvals(steps)
        except Exception as exc:  # noqa: BLE001 - laporkan error SDK apa adanya
            print(f"⛔ setup approval gagal: {exc}")
            return 1
        print(f"✅ Approval Predict selesai: {report}. Jalankan --live untuk mulai.")
        return 0

    try:
        info = broker.preflight()
    except LiveError as exc:
        print(f"⛔ live error: {exc}")
        return 1

    approvals = info.get("approvals_ok")
    print(
        f"live preflight: akun={info['address']} signer={info['signer']} "
        f"saldo={info['collateral_usdc']:.2f} USDT approvals="
        f"{'-' if approvals is None else ('ok' if approvals else 'belum')} "
        f"max_stake={info['max_stake']:.2f} ready={info['ready']}"
    )
    if args.live_check:
        if tg.enabled:
            tg.send(
                f"✅ <b>Live check</b> (Predict)\nAkun <code>{info['address']}</code>\n"
                f"Signer <code>{info['signer']}</code>\n"
                f"Saldo {info['collateral_usdc']:.2f} USDT · max stake {info['max_stake']:.2f}\n"
                f"Approval: {'-' if approvals is None else ('ok' if approvals else 'belum')}"
            )
        return 0

    if not info["ready"]:
        print(
            "⛔ akun belum siap: butuh saldo USDT dan approval minimal "
            f"{limits.max_stake:g}. Deposit USDT ke wallet Predict dulu, "
            "lalu jalankan --live-setup untuk approval."
        )
        return 1

    specs = [spec for spec in cfg.strategy_specs if spec.enabled and not spec.paper_only]
    if not specs:
        print("⛔ tidak ada strategi enabled (non paper_only) di config.yaml.")
        return 1
    if len(specs) > 1:
        print(
            f"⚠️ {len(specs)} strategi enabled - akun live hanya cocok untuk satu strategi. "
            f"Dipakai: {specs[0].name}"
        )
        specs = specs[:1]

    start_balance = broker.collateral_balance()
    runtimes = [
        StrategyRuntime(
            spec,
            LiveEngine(
                broker, cfg.db_path, start_balance, f"LIVE {spec.name}", limits,
                auto_redeem=cfg.live_auto_redeem,
            ),
        )
        for spec in specs
    ]
    stake = min(cfg.stake, limits.max_stake)
    bot = Bot(cfg, tg=tg, runtimes=runtimes, verbose=args.verbose, settings_path=args.config)
    bot.log(
        f"mulai LIVE · {len(runtimes)} akun · stake {money(stake)} "
        f"(max {limits.max_stake:g}) · max loss harian {limits.max_daily_loss:g}"
    )
    tg.send(
        "🚨 <b>LIVE TRADING AKTIF</b>\n"
        f"Stake {money(stake)} · max {limits.max_stake:g} USDT\n"
        f"Max rugi harian {limits.max_daily_loss:g} USDT\n"
        "Gunakan /pause untuk berhenti buka posisi baru."
    )
    try:
        bot.run()
    except KeyboardInterrupt:
        bot.log("dihentikan")
        bot.shutdown()
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="btc-updown-paper",
        description="Paper trading bot BTC Up/Down 5m (Predict.fun, Bollinger, Telegram)",
    )
    parser.add_argument("--once", action="store_true", help="jalankan satu siklus live lalu keluar")
    parser.add_argument("--mock", action="store_true", help="simulasi lokal tanpa network")
    parser.add_argument("--verbose", action="store_true", help="log detail sinyal")
    parser.add_argument("--no-telegram", action="store_true", help="matikan notifikasi Telegram")
    parser.add_argument("--test-telegram", action="store_true", help="kirim pesan test Telegram lalu keluar")
    parser.add_argument("--live-check", action="store_true", help="cek credential & saldo akun live")
    parser.add_argument("--live-setup", action="store_true", help="siapkan approval trading Predict lalu keluar")
    parser.add_argument("--live", action="store_true", help="eksekusi order nyata (butuh live.enabled)")
    parser.add_argument("--config", default="config.yaml", help="path config.yaml")
    parser.add_argument(
        "--no-commands", action="store_true",
        help="jangan poll command Telegram (pakai kalau service lain sudah polling token yang sama)",
    )
    args = parser.parse_args(argv)

    cfg = load_config(args.config)

    if args.mock:
        run_mock(cfg)
        return 0

    tg = Telegram("" if args.no_telegram else cfg.telegram_bot_token, cfg.telegram_chat_id)

    if args.live_check or args.live_setup or args.live:
        return run_live(cfg, tg, args)

    if args.test_telegram:
        strategies = " · ".join(s.name for s in cfg.strategy_specs)
        ok = tg.send(
            "🤖 <b>Test</b> dari BTC Up/Down paper bot.\n"
            f"💰 Saldo awal {money(cfg.start_balance)} · stake {money(cfg.stake)}\n"
            f"🧠 Strategi: {strategies}"
        )
        print("Pesan test terkirim." if ok else "Telegram tidak dikonfigurasi atau gagal.")
        return 0 if ok else 1

    bot = Bot(
        cfg, tg=tg, verbose=args.verbose, settings_path=args.config,
        listen_commands=not args.no_commands,
    )
    active = sum(1 for r in bot.runtimes if r.spec.enabled)
    bot.log(
        f"mulai · paper only · {active}/{len(bot.runtimes)} akun aktif · stake {money(cfg.stake)} · "
        f"strategi: {', '.join(f'{r.spec.name} ({r.spec.max_price:.2f})' + ('' if r.spec.enabled else ' [off]') for r in bot.runtimes)} · "
        f"filter: {cfg.entry_filters.label()} · "
        f"websocket={cfg.prefer_websocket} · telegram={'on' if tg.enabled else 'off'} · "
        f"quote={'on' if bot.recorder else 'off'}"
    )
    try:
        bot.run(max_ticks=1 if args.once else None)
    except KeyboardInterrupt:
        bot.log("dihentikan")
        bot.shutdown()
    return 0
