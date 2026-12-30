"""Orkestrasi bot: multi-strategi/akun paper, rotasi market, sinyal, Telegram."""

import inspect
import statistics
import threading
import time
import traceback
from collections import Counter
from dataclasses import dataclass, replace
from datetime import UTC, datetime
from typing import Any

from .config import (
    NOTIFY_LEVELS,
    SKIP_ALERT_MODES,
    Config,
    update_strategy_enabled,
    update_yaml_scalar,
)
from .engine import PaperEngine
from .feeds.predictfun import (
    MARKET_INTERVAL_SECONDS,
    PredictFunClient,
    PredictOdds,
    market_slug,
)
from .feeds.price import PriceFeed
from .indicators import bollinger
from .models import DOWN, UP, Candle, Market
from .notify.telegram import Telegram, esc
from .quotes import QuoteRecorder
from .report import SCOPE_LABELS, build_report, normalize_scope
from .strategy import (
    ALWAYS_MODES,
    CANDLE_MODE,
    COMBINED_MODES,
    RSI_MODES,
    STOCH_MODES,
    StrategySpec,
    evaluate,
)


def money(value: float) -> str:
    return f"${value:,.2f}"


def fmt_odds(value: float | None) -> str:
    """Tampilkan odds tanpa membulatkan 0.001 menjadi 0.00."""
    if value is None:
        return "-"
    return f"{value:.2f}" if value >= 0.1 else f"{value:.3f}"


def side_label(side: str) -> str:
    return "UP ⬆️" if side == UP else "DOWN ⬇️"


def spec_label(spec: StrategySpec) -> str:
    limit = "tanpa batas" if spec.max_price >= 1 else f"≤ {spec.max_price * 100:.0f}¢"
    if spec.entry_min_seconds or spec.entry_max_seconds:
        limit += f" · entry candle {spec.entry_min_seconds}-{spec.entry_max_seconds or '∞'}s"
    if spec.mode in ALWAYS_MODES:
        base = {
            "always-up": "selalu UP",
            "always-down": "selalu DOWN",
            "follow": "ikut candle",
            "fade": "lawan candle",
        }[spec.mode]
        return f"{base} {limit}"
    if spec.mode in RSI_MODES:
        tag = "momentum" if spec.mode == "rsi-momentum" else "reversal"
        return f"RSI{spec.rsi_period} {tag} {limit}"
    if spec.mode == "rsi-dip":
        return f"RSI{spec.period} dip {spec.low:g}-{spec.high:g} {limit}"
    if spec.mode == "rsi14-down":
        return f"RSI{spec.rsi_period} down {spec.low:g}-{spec.high:g} {limit}"
    if spec.mode == "favorite":
        return f"favorit ≥{spec.min_odds:.2f} {limit}"
    if spec.mode == "macd-rsi":
        return f"MACD+RSI{spec.rsi_period} {limit}"
    if spec.mode == "macd-stoch":
        return f"MACD+Stoch{spec.rsi_period} {limit}"
    if spec.mode == "macd-zero":
        return f"MACD{spec.period} zero {limit}"
    if spec.mode == "squeeze-break":
        return f"Squeeze{spec.period} break {limit}"
    if spec.mode == "vwap-trend":
        return f"VWAP{spec.period} trend {limit}"
    if spec.mode == "longshot-buy":
        return f"Longshot ≤{spec.low:.2f} {limit}"
    if spec.mode == "favorite-buy":
        return f"Favorit ≥{spec.high:.2f} {limit}"
    if spec.mode in ("mfi-momentum", "mfi-reversal"):
        tag = "momentum" if spec.mode == "mfi-momentum" else "reversal"
        return f"MFI{spec.period} {tag} {limit}"
    if spec.mode == "cmf-trend":
        return f"CMF{spec.period} trend {limit}"
    if spec.mode == "fisher-cross":
        return f"Fisher{spec.period} cross {limit}"
    if spec.mode == "donchian-break":
        return f"Donchian{spec.period} break {limit}"
    if spec.mode == "keltner-break":
        return f"Keltner{spec.period}x{spec.mult:g} break {limit}"
    if spec.mode == "adx-trend":
        return f"ADX{spec.period} trend {limit}"
    if spec.mode == "obv-trend":
        return f"OBV{spec.period} trend {limit}"
    if spec.mode == "ensemble":
        return f"Ensemble {limit}"
    if spec.mode.startswith("streak-"):
        tag = "follow" if spec.mode == "streak-follow" else "fade"
        return f"Streak{spec.period} {tag} {limit}"
    if spec.mode in STOCH_MODES:
        tag = "momentum" if spec.mode == "stoch-momentum" else "reversal"
        return f"Stoch{spec.period} {tag} {limit}"
    if spec.mode == "macd-cross":
        return f"MACD cross {limit}"
    if spec.mode == "williams-rev":
        return f"Williams %R rev {limit}"
    if spec.mode == "cci-rev":
        return f"CCI rev {limit}"
    if spec.mode == CANDLE_MODE:
        label = (spec.pattern or "?").replace("_", " ")
        if spec.reverse:
            label += " lawan"
        return f"pola {label} {limit}"
    if spec.mode in COMBINED_MODES:
        tag = {
            "bb-rsi-confirm": "BB+RSI confirm",
            "bb-rsi-fade": "BB+RSI fade",
            "bb-rsi-early": "BB+RSI early",
            "rsi-band-rev": "RSI band reversal",
        }[spec.mode]
        return f"{tag} {limit}"
    mode = "breakout" if spec.mode == "breakout" else "reversal"
    return f"BB{spec.period}x{spec.mult:g} {mode} {limit}"


def fmt_pf(value: float) -> str:
    return "∞" if value == float("inf") else f"{value:.2f}"


def fmt_streak(streak: int) -> str:
    if streak == 0:
        return "-"
    return f"{abs(streak)}{'W' if streak > 0 else 'L'}"


def fmt_pf_stats(stats: dict) -> str:
    """PF hanya bermakna kalau sudah ada trade yang selesai."""
    return fmt_pf(stats["pf"]) if (stats["wins"] + stats["losses"]) else "-"


def skip_category(reason: str) -> str:
    """Kelompokkan alasan skip untuk ringkasan harian."""
    r = (reason or "").lower()
    if "batas bawah" in r:
        return "odds < batas bawah"
    if "zona rugi" in r:
        return "odds di zona rugi"
    if "utc diblokir" in r:
        return "jam UTC diblokir"
    if "bb_pos" in r:
        return "pola bb_pos"
    if "odds tidak tersedia" in r:
        return "odds tidak tersedia"
    if "odds" in r and "batas" in r:
        return "odds > batas strategi"
    return "lainnya"


NOTIFY_KINDS = {
    "all": {"entry", "settle", "skip", "error", "summary"},
    "trades": {"entry", "settle", "error", "summary"},
    "settle": {"settle", "error", "summary"},
    "errors": {"error"},
    "off": set(),
}

# Setting yang bisa diubah dari Telegram: key -> (atribut Config, path YAML, caster, validasi)
SETTABLE: dict[str, tuple[str, str, type, object]] = {
    "stake": ("stake", "paper.stake", float, lambda v: v > 0),
    "poll": ("poll_seconds", "runtime.poll_seconds", float, lambda v: v >= 1),
    "cutoff": ("entry_cutoff_seconds", "trading.entry_cutoff_seconds", int, lambda v: v >= 0),
    "skip_alerts": ("skip_alerts", "notifications.skip_alerts", str, lambda v: v in SKIP_ALERT_MODES),
    "notify": ("notify_level", "notifications.level", str, lambda v: v in NOTIFY_LEVELS),
    "daily_summary": ("daily_summary", "notifications.daily_summary", bool, None),
    "daily_summary_hour": ("daily_summary_hour", "notifications.daily_summary_hour", int, lambda v: 0 <= v <= 23),
}


COMMANDS: list[tuple[str, str]] = [
    ("help", "📋 daftar semua command"),
    ("status", "📊 status bot, market & akun"),
    ("market", "🏦 detail market & odds"),
    ("balance", "💰 saldo & statistik akun"),
    ("pnl", "📈 profit/loss per strategi"),
    ("daily", "🗓 PnL harian N hari terakhir"),
    ("leaderboard", "🏆 ranking akun by PnL"),
    ("report", "📄 laporan lengkap .md (paper/live/live+paper)"),
    ("history", "🧾 trade terakhir yang selesai"),
    ("positions", "🗂 posisi terbuka (belum resolved)"),
    ("reconcile", "🔍 cocokkan shares on-chain vs ledger (live)"),
    ("strategy", "🧠 daftar strategi & parameter"),
    ("settings", "⚙️ konfigurasi aktif"),
    ("set", "🛠️ ubah setting: /set <key> <value>"),
    ("notify", "🔔 level notifikasi"),
    ("pause", "⏸️ berhenti buka posisi baru"),
    ("resume", "▶️ lanjutkan"),
]


@dataclass
class StrategyRuntime:
    spec: StrategySpec
    engine: PaperEngine


class Bot:
    def __init__(
        self,
        cfg: Config,
        feed=None,
        tg=None,
        runtimes: list[StrategyRuntime] | None = None,
        market_fn=None,
        odds=None,
        clock=time.time,
        verbose: bool = False,
        settings_path: str = "config.yaml",
        recorder: QuoteRecorder | None = None,
        listen_commands: bool = True,
    ):
        self.cfg = cfg
        self.settings_path = settings_path
        self.feed = feed or PriceFeed(
            cfg.price_provider, prefer_ws=cfg.prefer_websocket, ws_stale_seconds=cfg.ws_stale_seconds
        )
        self.tg = tg if tg is not None else Telegram(cfg.telegram_bot_token, cfg.telegram_chat_id)
        self.runtimes = runtimes or [
            StrategyRuntime(spec, PaperEngine(cfg.db_path, cfg.start_balance, account=spec.name))
            for spec in cfg.strategy_specs
        ]

        client = PredictFunClient()
        self.market_fn = market_fn or client.fetch_market
        self.odds = odds or PredictOdds(client, prefer_ws=cfg.prefer_websocket)
        self.clock = clock
        self.verbose = verbose
        # Dua service dengan token Telegram sama tidak boleh polling bersamaan.
        self.listen_commands = listen_commands
        # Perekam bid/ask asli (data riset untuk backtest); off secara default.
        self.recorder = recorder
        if self.recorder is None and cfg.quotes_enabled:
            self.recorder = QuoteRecorder(
                cfg.quotes_db_path, self.odds, self.market_fn, self.feed.closed_candles,
                candle_limit=cfg.candle_limit, sample_seconds=cfg.quotes_sample_seconds,
                levels=cfg.quotes_levels, clock=clock, log=self.log,
                price_fn=getattr(self.feed, "last_price", None),
            )

        self.running = True
        self.paused = False
        # Event-driven: bangunkan loop saat candle 1m tutup atau command masuk.
        self._wake = threading.Event()
        self._event_driven = False
        setter = getattr(self.feed, "set_wake_event", None)
        if setter is not None and setter(self._wake):
            self._event_driven = True
        self.market: Market | None = None
        self._market_refreshed = 0.0
        self._alerted: set[tuple[str, str, str]] = set()
        self._entry_failures: dict[str, dict] = {}  # digest harian entry gagal
        self._redeem_queue: dict[str, dict] = {}
        self._last_error_at = 0.0
        self._last_summary_day = ""
        self._last_reconcile = 0.0
        self._last_tick = 0.0
        self._skip_events: list[tuple[int, str]] = []
        self._skip_seen: set[tuple[str, str, str]] = set()
        self._pending: dict[str, tuple[str, str]] = {}
        self._pending_seq = 0
        self._tg_markup = self._supports_markup()
        self.started_at = time.time()

    # -- Telegram UI helpers ----------------------------------------------
    def _supports_markup(self) -> bool:
        try:
            return "reply_markup" in inspect.signature(self.tg.send).parameters
        except (TypeError, ValueError):
            return False

    def send_ui(self, text: str, markup: dict | None = None) -> bool:
        """Kirim pesan UI; tombol inline hanya kalau transport mendukung."""
        if markup is not None and self._tg_markup:
            try:
                return self.tg.send(text, reply_markup=markup)
            except TypeError:
                pass
        return self.tg.send(text)

    def edit_ui(self, text: str, message_id: int | None, markup: dict | None = None) -> bool:
        """Edit pesan untuk navigasi tombol; fallback kirim baru pesan."""
        edit = getattr(self.tg, "edit", None)
        if edit is not None and message_id is not None:
            try:
                if edit(text, message_id, reply_markup=markup if self._tg_markup else None):
                    return True
            except TypeError:
                try:
                    if edit(text, message_id):
                        return True
                except Exception as exc:  # noqa: BLE001
                    self.log("telegram edit error:", exc)
            except Exception as exc:  # noqa: BLE001
                self.log("telegram edit error:", exc)
        return self.send_ui(text, markup)

    # -- logging -----------------------------------------------------------
    def log(self, *args) -> None:
        print(time.strftime("%H:%M:%S"), *args, flush=True)

    def _send_alert(self, text: str) -> None:
        self.log("[telegram]", text.replace("\n", " ")[:220])
        try:
            self.tg.send(text)
        except RuntimeError as exc:  # jangan crash karena Telegram
            self.log("telegram error:", exc)

    def notify(self, text: str, kind: str = "info") -> None:
        """Kirim alert sesuai level notifikasi (/notify)."""
        if kind not in NOTIFY_KINDS.get(self.cfg.notify_level, set()):
            self.log("[notify-off]", kind)
            return
        self._send_alert(text)

    # -- market ------------------------------------------------------------
    def current_market(self) -> Market | None:
        slug = market_slug(self.clock())
        now = self.clock()
        if self.market is None or self.market.slug != slug or now - self._market_refreshed > 30:
            self.market = self.market_fn(slug)
            self._market_refreshed = now
            if self.market is not None:
                self.odds.update_market(self.market)
                if self.verbose:
                    left = int(self.market.end_ts - now)
                    self.log(f"market {slug} aktif={self.market.active} sisa={left}s")
        return self.market

    # -- reconcile berkala ------------------------------------------------
    def maybe_reconcile(self) -> None:
        """Cek berkala shares on-chain vs ledger; alert kalau tidak cocok."""
        interval = self.cfg.live_reconcile_seconds
        if interval <= 0:
            return
        now = self.clock()
        if now - self._last_reconcile < interval:
            return
        self._last_reconcile = now

        runtime = next(
            (rt for rt in self._unique_runtimes() if hasattr(rt.engine, "reconcile")), None
        )
        reconcile = getattr(runtime.engine, "reconcile", None) if runtime else None
        if reconcile is None:
            return
        try:
            info = reconcile()
        except Exception as exc:  # noqa: BLE001 - info best effort
            self.notify(f"⚠️ Rekonsiliasi gagal: {esc(str(exc)[:200])}", "error")
            return

        onchain, ledger = info["usdc_onchain"], info["cash_ledger"]
        tolerance = max(1.0, self.cfg.live_max_stake * 2)
        if not info["mismatches"] and abs(onchain - ledger) <= tolerance:
            return

        lines = [
            "⚠️ <b>Rekonsiliasi live tidak cocok</b>",
            f"💵 pUSD on-chain {money(onchain)} · kas ledger {money(ledger)}",
        ]
        for mm in info["mismatches"][:5]:
            if "error" in mm:
                lines.append(f"❗ {esc(mm['market'])}: {esc(mm['error'])}")
            else:
                lines.append(
                    f"❗ {esc(mm['market'])} {mm['side']}: "
                    f"ledger {mm['ledger']:.2f} vs on-chain {mm['onchain']:.2f}"
                )
        self.notify("\n".join(lines), "error")

    # -- resting limit orders ---------------------------------------------
    def sync_resting_orders(self) -> None:
        """Lacak limit GTC (backup FAK): fill, cancel, atau kedaluwarsa."""
        for runtime in self.runtimes:
            fn = getattr(runtime.engine, "sync_resting", None)
            if fn is None:
                continue
            try:
                events = fn(
                    cutoff_seconds=self.cfg.entry_cutoff_seconds,
                    fee_rate=self.cfg.fee_rate if self.cfg.fee_model in ("taker", "predict") else None,
                    fee_model=self.cfg.fee_model,
                )
            except Exception as exc:  # noqa: BLE001 - jangan matikan bot
                self.log("sync resting error:", exc)
                continue
            for ev in events:
                if ev["type"] == "filled":
                    self.notify(
                        f"✅ <b>LIMIT TERISI</b>\n"
                        f"🧠 {esc(runtime.spec.name)}\n"
                        f"🏦 <code>{esc(ev['market'])}</code>\n"
                        f"💵 {ev['shares']:.2f} shares · biaya {money(ev['spent'])}",
                        "entry",
                    )
                elif ev["type"] == "cancelled":
                    self.notify(
                        f"↩️ <b>Limit dibatalkan</b> · {esc(runtime.spec.name)}\n"
                        f"🏦 <code>{esc(ev['market'])}</code>",
                        "skip",
                    )

    # -- settlement --------------------------------------------------------
    def fallback_outcome(self, market: Market, runtime: StrategyRuntime) -> str | None:
        """Perkiraan hasil kalau market belum resolved: harga akhir vs harga pembuka."""
        try:
            candles = self.feed.get_candles(self.cfg.candle_limit)
        except RuntimeError:
            return None
        if not candles:
            return None
        reference = None
        for candle in candles:
            if candle.ts == market.start_ts:
                reference = candle.open
                break
        if reference is None:
            pos = runtime.engine.position_for(market.slug)
            reference = pos["btc_price"] if pos else None
        if reference is None:
            return None
        return UP if candles[-1].close > reference else DOWN

    def settle_due(self) -> None:
        cache: dict[str, Market | None] = {}
        for runtime in self.runtimes:
            for pos in runtime.engine.open_positions():
                slug = pos["market_slug"]
                now = self.clock()
                # Market 5m: tidak perlu refresh market sebelum waktunya berakhir.
                suffix = slug.rsplit("-", 1)[-1]
                if suffix.isdigit() and now < int(suffix) + MARKET_INTERVAL_SECONDS:
                    continue
                if slug not in cache:
                    cache[slug] = self.market_fn(slug)
                market = cache[slug]
                if market is None:
                    continue
                if now < market.end_ts:
                    continue

                outcome = market.resolved_outcome
                source = "market-resolved"
                if outcome is None:
                    if now < market.end_ts + self.cfg.settle_fallback_seconds:
                        continue
                    if getattr(runtime.engine, "live", False):
                        # Akun live menunggu resolusi resmi - fallback spot hanya
                        # perkiraan dan bisa berbeda dari hasil sebenarnya.
                        continue
                    if not self.cfg.paper_fallback:
                        continue
                    outcome = self.fallback_outcome(market, runtime)
                    source = "fallback-spot"
                if outcome is None:
                    continue

                result = runtime.engine.settle(
                    slug, outcome, source, settle_fee_bps=self.cfg.settle_fee_bps
                )
                if not result:
                    continue
                icon = "✅" if result["status"] == "WON" else "❌"
                verb = "MENANG" if result["status"] == "WON" else "KALAH"
                stats = runtime.engine.stats()
                self.notify(
                    f"{icon} <b>SETTLE {verb}</b>\n"
                    f"🧠 {esc(runtime.spec.name)}\n"
                    f"🏦 <code>{esc(slug)}</code>\n"
                    f"\n"
                    f"🎯 Posisi {side_label(result['side'])} @ {result['odds']:.2f}\n"
                    f"🏁 Hasil market {side_label(result['outcome'])} · {esc(source)}\n"
                    f"💵 Stake {money(result['stake'])} → payout {money(result['payout'])}\n"
                    f"📈 PnL <b>{result['pnl']:+.2f}</b>\n"
                    f"\n"
                    f"📊 Saldo {money(stats['balance'])} · Equity {money(stats['equity'])}",
                    "settle",
                )
                self._maybe_redeem(runtime, market)

    def _maybe_redeem(self, runtime: StrategyRuntime, market: Market) -> None:
        """Redeem on-chain untuk akun live (kalau diaktifkan)."""
        if not hasattr(runtime.engine, "redeem"):
            return
        try:
            info = runtime.engine.redeem(market)
        except Exception as exc:  # noqa: BLE001 - jangan matikan bot karena redeem
            self.notify(f"⚠️ Redeem ditunda: {esc(str(exc)[:200])}", "error")
            self._redeem_queue.setdefault(
                market.slug, {"attempts": 0, "next": self.clock() + 300}
            )
            return
        if not info:
            return
        status = info.get("status")
        if status == "sent":
            self.notify(
                f"💸 <b>Redeem terkirim</b> · {esc(market.slug)}\n"
                f"🔗 <code>{esc(info.get('tx', ''))}</code>",
                "settle",
            )
        elif status == "nothing-to-redeem":
            self.log("redeem: tidak ada share on-chain untuk", market.slug)
        elif status == "dry-run":
            self.log("redeem dry-run:", market.slug, info.get("gas"))

    def _retry_redeems(self) -> None:
        """Coba ulang redeem yang tertunda dengan backoff (mis. RPC down)."""
        if not self._redeem_queue:
            return
        live_runtime = next(
            (rt for rt in self.runtimes if getattr(rt.engine, "live", False)), None
        )
        if live_runtime is None:
            self._redeem_queue.clear()
            return

        now = self.clock()
        for slug, state in list(self._redeem_queue.items()):
            if now < state["next"]:
                continue

            def _backoff() -> None:
                state["attempts"] += 1
                wait = min(300 * (2 ** min(state["attempts"], 4)), 3600)
                state["next"] = now + wait
                if state["attempts"] > 24:
                    del self._redeem_queue[slug]
                    self.notify(f"⚠️ Redeem menyerah: {esc(slug)}", "error")

            market = self.market_fn(slug)
            if market is None or market.resolved_outcome is None:
                _backoff()
                continue
            try:
                info = live_runtime.engine.redeem(market)
            except Exception as exc:  # noqa: BLE001
                self.log("redeem retry gagal:", slug, exc)
                _backoff()
                continue
            status = (info or {}).get("status")
            if status in ("sent", "nothing-to-redeem"):
                del self._redeem_queue[slug]
                if status == "sent":
                    self.notify(
                        f"💸 <b>Redeem terkirim</b> · {esc(slug)}\n"
                        f"🔗 <code>{esc(info.get('tx', ''))}</code>",
                        "settle",
                    )
            else:
                _backoff()

    # -- entry -------------------------------------------------------------
    def entry_filter_reason(self, runtime, decision, ask, hour_utc: int | None = None) -> str:
        """Alasan entry diblokir filter global (kosong = boleh lanjut)."""
        if ask is None:
            return "odds tidak tersedia"
        if hour_utc is None:
            hour_utc = datetime.fromtimestamp(self.clock(), UTC).hour
        return self.cfg.entry_filters.check(
            ask=ask,
            hour_utc=hour_utc,
            mode=runtime.spec.mode,
            close=decision.close,
            mid=decision.mid,
            upper=decision.upper,
            lower=decision.lower,
        )

    def enter(self, runtime: StrategyRuntime, market: Market, candle: Candle, decision) -> None:
        spec = runtime.spec
        # Jendela entry berbasis waktu open candle sinyal (detik sejak market
        # dibuka): candle 60-150s berarti entry aktual ~120-210s setelah market
        # dibuka. Data paper menunjukkan rentang ini jauh lebih baik.
        if market.start_ts and (spec.entry_min_seconds or spec.entry_max_seconds):
            sec_into = candle.ts - market.start_ts
            if sec_into < spec.entry_min_seconds or (
                spec.entry_max_seconds and sec_into > spec.entry_max_seconds
            ):
                if self.verbose:
                    self.log(f"[{spec.name}] skip: detik {sec_into} di luar jendela entry")
                return
        stake = runtime.engine.entry_stake(self.cfg.stake)
        token = market.token_for(decision.side)
        live = getattr(runtime.engine, "live", False)
        # Market lengkap (feeRateBps, isNegRisk, ...) hanya dibutuhkan akun live.
        live_kwargs = {"market": market} if live else {}
        ask = decision.ask
        blocked = self.entry_filter_reason(runtime, decision, ask)
        if blocked:
            self._record_skip(market.slug, spec.name, blocked)
            self.log(f"[{spec.name}] entry batal: {blocked}")
            return
        if not live:
            # Realisme paper: latensi reaksi, lalu pakai ask terbaru & kedalaman book.
            latency = (
                self.cfg.paper_latency_seconds
                if self.cfg.paper_latency_seconds > 0
                else self.cfg.latency_seconds
            )
            if latency > 0:
                time.sleep(latency)
            fresh, _source = self.odds.entry_ask(market, decision.side)
            if fresh is None:
                self.notify(f"⏭️ Entry dilewati ({esc(runtime.spec.name)}): odds tidak tersedia", "skip")
                return
            ask = fresh
            if spec.max_price < 1 and ask > spec.max_price:
                self.notify(
                    f"⏭️ Entry dilewati ({esc(runtime.spec.name)}): odds {ask:.2f} &gt; batas "
                    f"{spec.max_price:.2f} setelah latensi {latency:g}s",
                    "skip",
                )
                return
            if spec.min_price > 0 and ask < spec.min_price:
                self.notify(
                    f"⏭️ Entry dilewati ({esc(runtime.spec.name)}): odds {ask:.2f} &lt; minimum "
                    f"{spec.min_price:.2f} setelah latensi {latency:g}s",
                    "skip",
                )
                return
            blocked = self.entry_filter_reason(runtime, decision, ask)
            if blocked:
                self._record_skip(market.slug, spec.name, blocked)
                self.notify(
                    f"⏭️ Entry dilewati ({esc(runtime.spec.name)}): {esc(blocked)} "
                    f"setelah latensi {latency:g}s",
                    "skip",
                )
                return
            if self.cfg.use_depth:
                planner = getattr(self.odds, "fill_plan", None)
                plan = planner(market, decision.side, stake) if planner else None
                if plan is not None:
                    avg, value, _shares = plan
                    if avg > spec.max_price:
                        self.notify(
                            f"⏭️ Entry dilewati ({esc(runtime.spec.name)}): harga rata-rata "
                            f"{avg:.2f} &gt; batas {spec.max_price:.2f}",
                            "skip",
                        )
                        return
                    if spec.min_price > 0 and avg < spec.min_price:
                        self.notify(
                            f"⏭️ Entry dilewati ({esc(runtime.spec.name)}): harga rata-rata "
                            f"{avg:.2f} &lt; minimum {spec.min_price:.2f}",
                            "skip",
                        )
                        return
                    blocked = self.entry_filter_reason(runtime, decision, avg)
                    if blocked:
                        self._record_skip(market.slug, spec.name, blocked)
                        self.notify(
                            f"⏭️ Entry dilewati ({esc(runtime.spec.name)}): {esc(blocked)}",
                            "skip",
                        )
                        return
                    if value < 1:
                        self.notify(
                            f"⏭️ Entry dilewati ({esc(runtime.spec.name)}): kedalaman book "
                            f"hanya {money(value)}",
                            "skip",
                        )
                        return
                    ask, stake = avg, value
        try:
            pid = runtime.engine.open_position(
                market.slug,
                decision.side,
                ask,
                stake,
                candle_ts=candle.ts,
                btc_price=candle.close,
                bb=(decision.close, decision.mid, decision.upper, decision.lower),
                fee_rate=self.cfg.fee_rate if self.cfg.fee_model in ("taker", "predict") else None,
                fee_model=self.cfg.fee_model,
                fee_bps=self.cfg.fee_bps,
                max_price=spec.max_price,
                token=token,
                **live_kwargs,
            )
        except ValueError as exc:
            if getattr(exc, "kind", None) == "no_fill":
                # Likuiditas bergeser/habis: bukan error, coba lagi tick berikutnya.
                self.notify(f"⏭️ Entry tidak terisi ({esc(runtime.spec.name)}): {esc(exc)}", "skip")
            else:
                self.notify(f"⚠️ Gagal entry ({esc(runtime.spec.name)}): {esc(exc)}", "error")
            return
        if pid is None:
            return
        pos = runtime.engine.position_for(market.slug)
        if pos is not None and pos["status"] == "RESTING":
            self.notify(
                f"⏳ <b>LIMIT DIPASANG (GTC)</b>\n"
                f"🧠 {esc(runtime.spec.name)}\n"
                f"🏦 <code>{esc(market.slug)}</code>\n"
                f"🎯 {side_label(decision.side)} · {money(stake)} @ {pos['odds']:.3f}\n"
                f"🆔 <code>{esc(pos['order_id'] or '-')}</code>",
                "entry",
            )
            return
        stats = runtime.engine.stats()
        close_line = f"₿ BTC close {decision.close:,.2f}" if decision.close is not None else "₿ BTC close -"
        if None in (decision.lower, decision.mid, decision.upper):
            bb_line = "📉 BB: -"
        else:
            bb_line = (
                f"📉 BB lower {decision.lower:,.2f} · mid {decision.mid:,.2f} "
                f"· upper {decision.upper:,.2f}"
            )
        hour_utc = datetime.fromtimestamp(self.clock(), UTC).hour
        self.notify(
            f"🎯 <b>ENTRY {side_label(decision.side)}</b>\n"
            f"🧠 {esc(runtime.spec.name)}\n"
            f"🏦 <code>{esc(market.slug)}</code>\n"
            f"\n"
            f"{close_line}\n"
            f"{bb_line}\n"
            f"📝 {esc(decision.reason)}\n"
            f"🧭 Filter: lolos · jam {hour_utc:02d} UTC\n"
            f"💰 Odds {fmt_odds(ask)} · stake {money(stake)} · "
            f"shares {stake / ask:.2f}\n"
            f"\n"
            f"📊 Saldo {money(stats['balance'])} · Equity {money(stats['equity'])}",
            "entry",
        )

    # -- one cycle ---------------------------------------------------------
    def tick(self) -> None:
        self._last_tick = self.clock()
        self.handle_commands()
        self.sync_resting_orders()
        self.settle_due()
        self.maybe_reconcile()
        self._retry_redeems()
        self.maybe_daily_summary()

        market = self.current_market()
        self._quote_tick(market)
        if market is None:
            self.log("market tidak ditemukan")
            return
        now = self.clock()
        if not market.active or market.closed or now >= market.end_ts:
            return
        if self.paused:
            return
        if market.end_ts - now < self.cfg.entry_cutoff_seconds:
            return

        candles = self.feed.closed_candles(self.cfg.candle_limit)
        closes = [c.close for c in candles]
        opens = [c.open for c in candles]
        highs = [c.high for c in candles]
        lows = [c.low for c in candles]
        volumes = [c.volume for c in candles]
        timestamps = [c.ts for c in candles]
        ask_cache: dict[str, float | None] = {}

        def ask_for(side: str):
            if side not in ask_cache:
                ask, _src = self.odds.entry_ask(market, side)
                if ask is not None and self.cfg.slippage_bps:
                    ask = min(ask * (1 + self.cfg.slippage_bps / 10_000), 0.99)
                ask_cache[side] = ask
            return ask_cache[side]

        skips: dict[tuple[str, str], list[tuple[str, str, float | None]]] = {}
        elapsed_frac = self.market_elapsed_frac(market, candles[-1].ts + 60) if candles else None
        hour_utc = datetime.fromtimestamp(now, UTC).hour
        for runtime in self.runtimes:
            if not runtime.spec.enabled:
                continue
            if (
                (runtime.spec.entry_min_frac > 0 or runtime.spec.entry_max_frac < 1.0)
                and elapsed_frac is not None
                and not (
                    runtime.spec.entry_min_frac <= elapsed_frac <= runtime.spec.entry_max_frac
                )
            ):
                continue
            existing = runtime.engine.position_for(market.slug)
            # FAILED/WAITING boleh dicoba lagi selama sinyal masih valid; status
            # lain (OPEN/PENDING/UNVERIFIED) mengunci market ini.
            if existing is not None and existing["status"] not in ("FAILED", "WAITING"):
                continue
            if not candles:
                continue
            decision = evaluate(
                candles, ask_for, runtime.spec.max_price,
                runtime.spec.period, runtime.spec.mult, runtime.spec.mode,
                runtime.spec.low, runtime.spec.high, runtime.spec.rsi_period,
                runtime.spec.min_odds, runtime.spec.min_price,
                runtime.spec.pattern,
                highs=highs, lows=lows, volumes=volumes,
                opens=opens, timestamps=timestamps,
                reverse=runtime.spec.reverse,
            )
            if self.verbose:
                self.log(
                    f"[{runtime.spec.name}] close={decision.close} "
                    f"bb=({decision.lower}, {decision.mid}, {decision.upper}) "
                    f"-> {decision.action} {decision.side or ''} {decision.reason}"
                )
            if decision.action == "enter":
                blocked = self.entry_filter_reason(runtime, decision, decision.ask, hour_utc)
                if blocked:
                    self._record_skip(market.slug, runtime.spec.name, blocked)
                    self.log(f"[{runtime.spec.name}] skip filter: {blocked}")
                    skips.setdefault((market.slug, decision.side or ""), []).append(
                        (runtime.spec.name, blocked, decision.ask)
                    )
                else:
                    self.enter(runtime, market, candles[-1], decision)
            elif decision.action == "skip":
                self._record_skip(market.slug, runtime.spec.name, decision.reason)
                skips.setdefault((market.slug, decision.side or ""), []).append(
                    (runtime.spec.name, decision.reason, decision.ask)
                )
        self._flush_skips(skips)

    @staticmethod
    def market_elapsed_frac(market: Market, close_ts: int) -> float | None:
        """Fraksi window market yang sudah berjalan saat candle close."""
        start = market.start_ts
        if not start:
            suffix = market.slug.rsplit("-", 1)[-1]
            start = int(suffix) if suffix.isdigit() else 0
        if not start:
            return None
        return (close_ts - start) / 300.0

    def _quote_tick(self, market: Market | None) -> None:
        """Perekam quote (best effort): tidak boleh mengganggu tick strategi."""
        recorder = self.recorder
        if recorder is None:
            return
        try:
            recorder.finalize()
            if (
                market is not None
                and market.active
                and not market.closed
                and self.clock() < market.end_ts
            ):
                recorder.sample(market)
        except Exception as exc:  # noqa: BLE001 - perekam tidak boleh menghentikan bot
            recorder.warn("tick", exc)

    def _flush_skips(self, skips: dict[tuple[str, str], list[tuple[str, str, float | None]]]) -> None:
        """Kirim alert skip: satu pesan per market+sisi (mode digest) atau per akun."""
        mode = self.cfg.skip_alerts
        if mode == "off":
            return
        for (slug, side), items in skips.items():
            key = (slug, side, "skip")
            if key in self._alerted:
                continue
            self._alerted.add(key)
            if mode == "each":
                for name, reason, ask in items:
                    detail = f" · odds {fmt_odds(ask)}" if ask is not None else ""
                    self.notify(
                        f"⏭️ <b>SKIP {side_label(side)}</b>\n"
                        f"🧠 {esc(name)}\n"
                        f"🏦 <code>{esc(slug)}</code>\n"
                        f"\n"
                        f"📝 {esc(reason)}{detail}",
                        "skip",
                    )
                continue
            odds = next((a for _n, _r, a in items if a is not None), None)
            groups: dict[str, list[str]] = {}
            for name, reason, _ask in items:
                groups.setdefault(reason, []).append(name)
            lines = [
                f"⏭️ <b>SKIP {side_label(side)}</b> · {len(items)} strategi",
                f"🏦 <code>{esc(slug)}</code>",
                "",
            ]
            for reason, names in groups.items():
                lines.append(f"📝 {esc(reason)}")
                lines.append(f"👥 {esc(', '.join(names))}")
            if odds is not None:
                lines.append(f"💰 Odds {fmt_odds(odds)}")
            self.notify("\n".join(lines), "skip")

    # -- skip tracker & inline menus --------------------------------------
    def _record_skip(self, slug: str, strategy: str, reason: str) -> None:
        key = (slug, strategy, reason)
        if key in self._skip_seen:
            return
        self._skip_seen.add(key)
        now = int(self.clock())
        self._skip_events.append((now, skip_category(reason)))
        cutoff = now - 86400
        if self._skip_events and self._skip_events[0][0] < cutoff:
            self._skip_events = [event for event in self._skip_events if event[0] >= cutoff]

    def skip_summary_lines(self, since: int | None = None) -> list[str]:
        now = int(self.clock())
        cutoff = since if since is not None else now - 86400
        events = [(ts, cat) for ts, cat in self._skip_events if ts >= cutoff]
        if not events:
            return []
        counts = Counter(cat for _ts, cat in events)
        lines = ["", "🧭 <b>Skip sinyal (filter/odds)</b>"]
        for cat, n in counts.most_common():
            lines.append(f"· {esc(cat)}: <b>{n}</b>")
        lines.append(f"Total skip: <b>{len(events)}</b>")
        return lines

    @staticmethod
    def _btn(text: str, data: str) -> dict:
        return {"text": text, "callback_data": data}

    def main_menu(self) -> dict:
        rows = [
            [
                self._btn("📊 Status", "v:status"),
                self._btn("💰 Balance", "v:balance"),
                self._btn("📈 PnL", "v:pnl"),
            ],
            [
                self._btn("🗓 Daily", "v:daily:7"),
                self._btn("🏆 Ranking", "v:leaderboard"),
                self._btn("🏦 Market", "v:market"),
            ],
            [
                self._btn("🧠 Strategy", "v:strategy"),
                self._btn("⚙️ Settings", "v:settings"),
                self._btn("🧾 History", "v:history:5"),
            ],
            [
                self._btn("🗂 Positions", "v:positions:10"),
                self._btn("📄 Report", "c:report"),
                self._btn("❓ Help", "v:help"),
                self._btn("🔄 Refresh", "v:status"),
            ],
            [
                self._btn(
                    "▶️ Resume" if self.paused else "⏸ Pause",
                    "c:resume" if self.paused else "c:pause",
                )
            ],
        ]
        return {"inline_keyboard": rows}

    def daily_menu(self, days: int) -> dict:
        rows = [
            [
                self._btn(("• " if d == days else "") + f"{d} hari", f"v:daily:{d}")
                for d in (3, 7, 14, 30)
            ],
            [
                self._btn("🔄 Refresh", f"v:daily:{days}"),
                self._btn("⬅️ Status", "v:status"),
            ],
        ]
        return {"inline_keyboard": rows}

    def strategy_menu(self) -> dict:
        rows = []
        for i, runtime in enumerate(self.runtimes):
            if runtime.spec.enabled:
                rows.append([self._btn(f"⏸ Off · {runtime.spec.name}", f"c:toggle:{i}")])
            else:
                rows.append([self._btn(f"▶️ On · {runtime.spec.name}", f"c:toggle:{i}")])
        rows.append(
            [
                self._btn("📊 Status", "v:status"),
                self._btn("⚙️ Settings", "v:settings"),
            ]
        )
        return {"inline_keyboard": rows}

    def history_menu(self, limit: int) -> dict:
        rows = [
            [
                self._btn(("• " if n == limit else "") + f"{n}", f"v:history:{n}")
                for n in (5, 10, 25, 50)
            ],
            [
                self._btn("🔄 Refresh", f"v:history:{limit}"),
                self._btn("⬅️ Status", "v:status"),
            ],
        ]
        return {"inline_keyboard": rows}

    def positions_menu(self, limit: int) -> dict:
        rows = [
            [
                self._btn(("• " if n == limit else "") + f"{n}", f"v:positions:{n}")
                for n in (10, 25, 50)
            ],
            [
                self._btn("🔄 Refresh", f"v:positions:{limit}"),
                self._btn("⬅️ Status", "v:status"),
            ],
        ]
        return {"inline_keyboard": rows}

    def _confirm_menu(self, yes_data: str, no_data: str) -> dict:
        return {
            "inline_keyboard": [
                [self._btn("✅ Ya", yes_data), self._btn("❌ Batal", no_data)]
            ]
        }

    def render_view(self, view: str, arg: str = "") -> tuple[str, dict]:
        if view == "balance":
            return self.balance_text(), self.main_menu()
        if view == "pnl":
            return self.pnl_text(), self.main_menu()
        if view == "leaderboard":
            return self.leaderboard_text(), self.main_menu()
        if view == "market":
            return self.market_text(), self.main_menu()
        if view == "strategy":
            return self.strategy_text(), self.strategy_menu()
        if view == "settings":
            return self.settings_text(), self.main_menu()
        if view == "history":
            try:
                limit = int(arg) if arg else 5
            except (TypeError, ValueError):
                limit = 5
            return self.history_text(limit), self.history_menu(limit)
        if view == "positions":
            try:
                limit = int(arg) if arg else 10
            except (TypeError, ValueError):
                limit = 10
            return self.positions_text(limit), self.positions_menu(limit)
        if view == "help":
            return self.help_text(), self.main_menu()
        if view == "daily":
            try:
                days = int(arg) if arg else 7
            except (TypeError, ValueError):
                days = 7
            return self.daily_text(days), self.daily_menu(days)
        return self.status_text(), self.main_menu()

    def handle_callbacks(self) -> None:
        poll = getattr(self.tg, "poll_callbacks", None)
        if poll is None:
            return
        for chat_id, data, message_id, cb_id in poll():
            if self.tg.chat_id and chat_id != self.tg.chat_id:
                continue  # hanya pemilik bot
            if not self.tg.chat_id:
                self.tg.chat_id = chat_id
            toast = ""
            try:
                toast = self._handle_callback(data, message_id) or ""
            except Exception as exc:  # noqa: BLE001 - callback error jangan matikan bot
                self.log("callback error:", exc)
                toast = f"Gagal: {exc}"
            answer = getattr(self.tg, "answer_callback", None)
            if answer is not None:
                try:
                    answer(cb_id, toast)
                except Exception as exc:  # noqa: BLE001
                    self.log("telegram answerCallbackQuery error:", exc)

    def _handle_callback(self, data: str, message_id: int | None) -> str:
        parts = (data or "").split(":")
        kind = parts[0] if parts else ""

        if kind == "v":
            view = parts[1] if len(parts) > 1 else "status"
            arg = ":".join(parts[2:])
            text, markup = self.render_view(view, arg)
            self.edit_ui(text, message_id, markup)
            return ""

        action = parts[1] if len(parts) > 1 else ""
        arg = ":".join(parts[2:])

        if action == "pause":
            self.edit_ui(
                "⏸️ <b>Pause bot?</b>\n"
                "Posisi yang sudah ada tetap disettle, tapi tidak ada entry baru.",
                message_id,
                self._confirm_menu("a:do_pause", "v:status"),
            )
            return ""
        if action == "resume":
            self.edit_ui(
                "▶️ <b>Resume bot?</b>\nBot akan kembali membuka posisi sesuai sinyal dan filter.",
                message_id,
                self._confirm_menu("a:do_resume", "v:status"),
            )
            return ""
        if action == "do_pause":
            self.paused = True
            text, markup = self.render_view("status")
            self.edit_ui("⏸️ <b>Bot di-pause.</b>\n\n" + text, message_id, markup)
            return "Bot di-pause"

        # aksi dikonfirmasi memakai prefix "do_"
        if action == "toggle":
            try:
                idx = int(arg)
                runtime = self.runtimes[idx]
            except (ValueError, IndexError):
                text, markup = self.render_view("strategy")
                self.edit_ui(text, message_id, markup)
                return "Strategi tidak ditemukan"
            verb = "Nonaktifkan" if runtime.spec.enabled else "Aktifkan"
            self.edit_ui(
                f"🧠 <b>{verb} strategi?</b>\n"
                f"<b>{esc(runtime.spec.name)}</b>\n"
                f"Status sekarang: {'✅ aktif' if runtime.spec.enabled else '⏸️ off'}",
                message_id,
                self._confirm_menu(f"a:do_toggle:{idx}", "v:strategy"),
            )
            return ""
        if action == "do_toggle":
            try:
                idx = int(arg)
                runtime = self.runtimes[idx]
            except (ValueError, IndexError):
                text, markup = self.render_view("strategy")
                self.edit_ui(text, message_id, markup)
                return "Strategi tidak ditemukan"
            new_state = not runtime.spec.enabled
            self.toggle_strategy(runtime.spec.name, new_state, reply=False)
            text, markup = self.render_view("strategy")
            self.edit_ui(text, message_id, markup)
            return f"Strategi {runtime.spec.name} {'diaktifkan' if new_state else 'dinonaktifkan'}"
        if action == "set":
            pending = self._pending.get(arg)
            if pending is None:
                text, markup = self.render_view("settings")
                self.edit_ui("⚠️ Sesi konfirmasi sudah tidak berlaku.\n\n" + text, message_id, markup)
                return "Sesi konfirmasi kadaluarsa"
            key, raw = self._pending.pop(arg)
            ok = self.apply_setting(key, raw, reply=False)
            text, markup = self.render_view("settings")
            self.edit_ui(
                ("✅ " if ok else "⚠️ ") + f"<b>{esc(key)}</b> = <code>{esc(raw)}</code>\n\n" + text,
                message_id,
                markup,
            )
            return "Setting disimpan" if ok else "Setting gagal"

        if action == "do_resume":
            self.paused = False
            text, markup = self.render_view("status")
            self.edit_ui("▶️ <b>Bot aktif lagi.</b>\n\n" + text, message_id, markup)
            return "Bot aktif lagi"

        if action == "report":
            ok = self.send_report("all")
            return "Laporan dikirim" if ok else "Laporan gagal dikirim"

        return ""

    # -- telegram UI -------------------------------------------------------
    def uptime_text(self) -> str:
        secs = int(time.time() - self.started_at)
        h, rest = divmod(secs, 3600)
        m, s = divmod(rest, 60)
        if h:
            return f"{h}j {m}m"
        if m:
            return f"{m}m {s}s"
        return f"{s}s"

    def help_text(self) -> str:
        return (
            "🤖 <b>BTC Up/Down 5m · paper bot</b>\n"
            "\n"
            "📌 <b>Info</b>\n"
            "/help · daftar command\n"
            "/status · status bot, market, uptime\n"
            "/market · detail market &amp; odds\n"
            "/strategy · strategi &amp; parameter\n"
            "/settings · konfigurasi aktif\n"
            "\n"
            "💼 <b>Akun</b>\n"
            "/balance · saldo, ROI, PF, win-rate\n"
            "/pnl · profit/loss &amp; drawdown\n"
            "/leaderboard · ranking akun\n"
            "/daily · PnL harian N hari terakhir\n"
            "/report · laporan .md lengkap semua akun\n"
            "/report paper · laporan akun paper saja\n"
            "/report live · laporan akun live saja\n"
            "/report live+paper · laporan live + paper\n"
            "/history · trade terakhir selesai\n"
            "/positions · posisi terbuka (belum resolved)\n"
            "/reconcile · cocokkan shares on-chain vs ledger (live)\n"
            "\n"
            "🛠️ <b>Setting</b>\n"
            "/set · ubah setting\n"
            "/notify · level notifikasi\n"
            "\n"
            "🎮 <b>Kontrol</b>\n"
            "/pause · berhenti buka posisi\n"
            "/resume · lanjutkan"
        )

    def _account_block(self, runtime: StrategyRuntime, brief: bool = False) -> list[str]:
        s = runtime.engine.stats()
        pos_market = self.market.slug if self.market else None
        pos = runtime.engine.position_for(pos_market) if pos_market else None
        pnl_icon = "🟢" if s["pnl"] >= 0 else "🔴"
        lines = [
            f"<b>{esc(runtime.spec.name)}</b> · <i>{esc(spec_label(runtime.spec))}</i>"
            + ("" if runtime.spec.enabled else " · ⏸️ off"),
            f"💵 Saldo <b>{money(s['balance'])}</b> · 📈 Equity {money(s['equity'])}",
            f"🎯 Open {s['open']} · ✅ {s['wins']} / ❌ {s['losses']} "
            f"({s['win_rate'] * 100:.0f}%) · {pnl_icon} PnL {s['pnl']:+.2f}",
        ]
        if pos is not None:
            lines.append(
                f"📌 Market ini: {side_label(pos['side'])} @ {pos['odds']:.2f} "
                f"· stake {money(pos['stake'])}"
            )
        if not brief:
            lines.append(f"💼 Exposure {money(s['exposure'])}")
        return lines

    def _totals(self) -> str:
        runtimes = self._unique_runtimes()
        total_bal = sum(rt.engine.stats()["balance"] for rt in runtimes)
        total_eq = sum(rt.engine.stats()["equity"] for rt in runtimes)
        total_pnl = sum(rt.engine.stats()["pnl"] for rt in runtimes)
        return f"∑ Total · 💵 {money(total_bal)} · 📈 equity {money(total_eq)} · PnL {total_pnl:+.2f}"

    def status_text(self) -> str:
        """Ringkas satu pesan: mode, market, akun, filter, posisi."""
        market = self.current_market()
        ws_odds = "🟢" if getattr(self.odds, "websocket_active", False) else "⚪"
        ws_price = "🟢" if getattr(self.feed, "websocket_active", False) else "⚪"
        runtimes = self._unique_runtimes()
        balances = [rt.engine.stats() for rt in runtimes]
        ledger = sum(st["balance"] for st in balances)
        equity = sum(st["equity"] for st in balances)
        total_pnl = sum(st["pnl"] for st in balances)
        start = sum(st["start_balance"] for st in balances)
        roi = (total_pnl / start * 100) if start else 0.0
        now_ts = int(self.clock())
        day_start = int(
            datetime.fromtimestamp(now_ts, UTC)
            .replace(hour=0, minute=0, second=0, microsecond=0)
            .timestamp()
        )
        today_pnl = sum(rt.engine.window_stats(day_start)["pnl"] for rt in runtimes)

        wallet = None
        for runtime in runtimes:
            broker = getattr(runtime.engine, "broker", None)
            if broker is None:
                continue
            try:
                wallet = broker.collateral_balance()
            except Exception:  # noqa: BLE001 - info best effort
                wallet = None
            break

        lines = [
            "📊 <b>Status</b>",
            f"⏯ <b>{'PAUSED' if self.paused else 'AKTIF'}</b> · "
            f"{'LIVE' if self.is_live() else 'paper'} · ⏱ {self.uptime_text()}",
        ]
        if market:
            left = max(0, int(market.end_ts - self.clock()))
            lines.append(f"🏦 <code>{esc(market.slug)}</code> · ⏳ {left}s")
        try:
            candles = self.feed.closed_candles(self.cfg.candle_limit)
            if candles:
                lines.append(f"₿ BTC close 1m: <b>{candles[-1].close:,.2f}</b>")
        except Exception:  # noqa: BLE001 - harga gagal tidak boleh mematikan /status
            pass
        lines.append(
            f"💰 Equity {money(equity)} · Saldo {money(ledger)} · "
            f"PnL {total_pnl:+.2f} ({roi:+.1f}%)"
        )
        lines.append(f"📈 Hari ini {today_pnl:+.2f} · 💼 Modal {money(start)}")
        lines.append(f"🧭 Filter: {esc(self.cfg.entry_filters.label())}")
        lines.append(
            f"🕸 Harga {ws_price} · odds {ws_odds} · poll {self.cfg.poll_seconds:g}s"
        )
        if self._last_tick:
            age = max(0, int(self.clock() - self._last_tick))
            lines.append(f"🤖 Tick terakhir {age}s lalu")
        else:
            lines.append("🤖 Tick terakhir: belum ada")
        if self.recorder is not None:
            st = self.recorder.status()
            age = f"{int(st['last_age'])}s" if st["last_age"] is not None else "-"
            lines.append(
                f"🗃 Quote: {st['rows']} baris · terakhir {age} lalu · "
                f"{st['resolved']}/{st['markets']} market selesai"
            )
        if wallet is not None:
            lines.append(
                f"💵 Wallet {money(wallet)} · ledger {money(ledger)} · "
                f"selisih {wallet - ledger:+.2f}"
            )

        opens = [
            (runtime.engine.account, pos)
            for runtime in runtimes
            for pos in runtime.engine.open_positions()
        ]
        lines.append(f"🎯 Posisi terbuka: <b>{len(opens)}</b>")
        for account, pos in opens[:5]:
            lines.append(
                f"· {side_label(pos['side'])} @{pos['odds']:.2f} {money(pos['stake'])} "
                f"· {esc(account)} · <code>{esc(pos['market_slug'])}</code>"
            )
        return "\n".join(lines)

    def market_text(self) -> str:
        market = self.current_market()
        if market is None:
            return "🏦 Market sekarang tidak ditemukan."
        left = max(0, int(market.end_ts - self.clock()))
        lines = [
            "🏦 <b>Market sekarang</b>",
            "",
            f"<code>{esc(market.slug)}</code>",
            f"❓ {esc(market.question)}",
            f"⏳ Sisa <b>{left}s</b> · {market.start_ts} → {market.end_ts}",
            "",
            "₿ <b>Harga BTC</b>",
        ]
        try:
            candles = self.feed.closed_candles(self.cfg.candle_limit)
            closes = [c.close for c in candles]
            spec = self.runtimes[0].spec if self.runtimes else None
            bands = bollinger(closes, spec.period if spec else 20, spec.mult if spec else 2.0)
            lines.append(f"Close 1m: <b>{closes[-1]:,.2f}</b>" if closes else "Close 1m: -")
            if bands:
                lines.append(
                    f"BB: lower {bands[2]:,.2f} · mid {bands[0]:,.2f} · upper {bands[1]:,.2f}"
                )
        except Exception as exc:  # noqa: BLE001 - info best effort
            lines.append(f"Harga/BB: error ({esc(str(exc)[:120])})")
        lines.append("")
        lines.append("💰 <b>Odds</b>")
        for side in (UP, DOWN):
            ask, src = self.odds.entry_ask(market, side)
            value = "-" if ask is None else f"{ask:.2f}"
            lines.append(f"{side}: <b>{value}</b> · {esc(src)}")
        return "\n".join(lines)

    def is_live(self) -> bool:
        return any(getattr(rt.engine, "live", False) for rt in self.runtimes)

    def _unique_runtimes(self) -> list[StrategyRuntime]:
        """Satu runtime per akun (beberapa strategi bisa berbagi akun live)."""
        seen, out = set(), []
        for runtime in self.runtimes:
            if runtime.engine.account in seen:
                continue
            seen.add(runtime.engine.account)
            out.append(runtime)
        return out

    def balance_text(self) -> str:
        lines = ["💰 <b>Accounts</b>", "━━━━━━━━━━━━━━━━"]
        for runtime in self._unique_runtimes():
            s = runtime.engine.stats()
            lines.append("")
            lines.append(f"<b>{esc(runtime.spec.name)}</b> · <i>{esc(spec_label(runtime.spec))}</i>")
            lines.append(f"💵 Saldo {money(s['balance'])} · Equity {money(s['equity'])}")
            lines.append(f"💼 Exposure {money(s['exposure'])} · Awal {money(s['start_balance'])}")
            lines.append(f"📊 PnL {s['pnl']:+.2f} · ROI {s['roi'] * 100:+.1f}% · ⚖️ PF {fmt_pf_stats(s)}")
            lines.append(
                f"✅ {s['wins']} / ❌ {s['losses']} ({s['win_rate'] * 100:.0f}%) · "
                f"🎚 avg odds {s['avg_odds']:.2f} · 🔥 {fmt_streak(s['streak'])}"
            )
        lines.append("")
        lines.append("━━━━━━━━━━━━━━━━")
        lines.append(self._totals())
        return "\n".join(lines)

    def pnl_text(self) -> str:
        lines = ["📈 <b>Profit / Loss</b>", "━━━━━━━━━━━━━━━━"]
        for runtime in self._unique_runtimes():
            s = runtime.engine.stats()
            roi = (s["pnl"] / s["start_balance"] * 100) if s["start_balance"] else 0.0
            icon = "🟢" if s["pnl"] >= 0 else "🔴"
            lines.append("")
            lines.append(f"{icon} <b>{esc(runtime.spec.name)}</b> · {s['pnl']:+.2f} ({roi:+.1f}%)")
            lines.append(f"✅ {s['wins']} menang · ❌ {s['losses']} kalah · 🎯 {s['open']} open")
            lines.append(
                f"📉 MaxDD {s['max_dd']:.2f} · 🥇 best {s['best']:+.2f} · "
                f"🥉 worst {s['worst']:+.2f}"
            )
            lines.append(f"🔥 Streak {fmt_streak(s['streak'])}")
        lines.append("")
        lines.append("━━━━━━━━━━━━━━━━")
        lines.append(self._totals())
        return "\n".join(lines)

    def leaderboard_text(self) -> str:
        rows = [(rt.engine.account, rt.engine.stats()) for rt in self._unique_runtimes()]
        rows.sort(key=lambda x: x[1]["pnl"], reverse=True)
        medals = ["🥇", "🥈", "🥉"]
        lines = ["🏆 <b>Leaderboard</b> · ranking by PnL", "━━━━━━━━━━━━━━━━"]
        for i, (name, s) in enumerate(rows):
            icon = medals[i] if i < len(medals) else f"{i + 1}."
            lines.append("")
            lines.append(f"{icon} <b>{esc(name)}</b> · {s['pnl']:+.2f}")
            lines.append(
                f"ROI {s['roi'] * 100:+.1f}% · ✅{s['wins']} / ❌{s['losses']} · "
                f"PF {fmt_pf_stats(s)} · DD {s['max_dd']:.2f}"
            )
        return "\n".join(lines)

    def daily_summary_text(self) -> str:
        since = int(time.time()) - 86400
        lines = ["📅 <b>Ringkasan harian</b> · 24 jam terakhir", "━━━━━━━━━━━━━━━━"]
        total = 0.0
        for runtime in self._unique_runtimes():
            w = runtime.engine.window_stats(since)
            s = runtime.engine.stats()
            total += w["pnl"]
            icon = "🟢" if w["pnl"] >= 0 else "🔴"
            lines.append("")
            lines.append(f"{icon} <b>{esc(runtime.spec.name)}</b> · {w['pnl']:+.2f}")
            lines.append(f"{w['n']} trade · ✅{w['wins']} / ❌{w['losses']}")
            lines.append(f"💵 Saldo {money(s['balance'])} · Equity {money(s['equity'])}")
        lines.append("")
        lines.append("━━━━━━━━━━━━━━━━")
        lines.append(f"∑ PnL 24 jam: <b>{total:+.2f}</b>")
        lines.append("")
        lines.append(self.leaderboard_text())
        open_pos = sum(rt.engine.stats()["open"] for rt in self._unique_runtimes())
        lines.append("")
        lines.append(f"🎯 Posisi open: {open_pos}")
        lines.extend(self.skip_summary_lines())
        if self._entry_failures:
            lines.append("")
            lines.append("⚠️ <b>Entry gagal (digest)</b>")
            for name, rec in self._entry_failures.items():
                lines.append(
                    f"· {esc(name)}: no-fill {rec['no_fill']} · menunggu {rec['waiting']}"
                )
        return "\n".join(lines)

    def maybe_daily_summary(self) -> None:
        if not self.cfg.daily_summary:
            return
        now = time.gmtime()
        day = f"{now.tm_year}-{now.tm_yday}"
        if now.tm_hour != self.cfg.daily_summary_hour or self._last_summary_day == day:
            return
        self._last_summary_day = day
        self.notify(self.daily_summary_text(), "summary")
        self._entry_failures.clear()

    def daily_text(self, days: int = 7) -> str:
        days = max(1, min(int(days), 60))
        per_account = {
            rt.engine.account: {row["day"]: row for row in rt.engine.daily_stats(days)}
            for rt in self._unique_runtimes()
        }
        all_days = sorted({day for rows in per_account.values() for day in rows}, reverse=True)[:days]
        if not all_days:
            return f"🗓 <b>Daily PnL</b> · {days} hari terakhir\n\nBelum ada trade yang selesai."

        lines = [f"🗓 <b>Daily PnL</b> · {days} hari terakhir (UTC; WIB = UTC+7)", "━━━━━━━━━━━━━━━━"]
        total = total_n = total_w = 0
        day_pnls: list[float] = []
        for day in all_days:
            pnl = sum(rows[day]["pnl"] for rows in per_account.values() if day in rows)
            n = sum(rows[day]["n"] for rows in per_account.values() if day in rows)
            w = sum(rows[day]["wins"] for rows in per_account.values() if day in rows)
            icon = "🟢" if pnl >= 0 else "🔴"
            wr = (w / n * 100) if n else 0.0
            lines.append("")
            lines.append(f"{icon} <b>{day}</b> · {pnl:+.2f} · {n} trade · WR {wr:.0f}%")
            details = [
                f"• {esc(name)}: {rows[day]['pnl']:+.2f} "
                f"({rows[day]['n']} trade, {rows[day]['wins']}W/{rows[day]['losses']}L)"
                for name, rows in per_account.items()
                if day in rows
            ]
            lines.append("<blockquote expandable>" + "\n".join(details) + "</blockquote>")
            total += pnl
            total_n += n
            total_w += w
            day_pnls.append(pnl)

        avg = total / len(day_pnls)
        sd = statistics.stdev(day_pnls) if len(day_pnls) > 1 else 0.0
        positive_days = sum(1 for p in day_pnls if p > 0)
        lines.append("")
        lines.append("━━━━━━━━━━━━━━━━")
        lines.append(f"∑ <b>{total:+.2f}</b> · avg/hari {avg:+.2f} · SD {sd:.2f}")
        lines.append(
            f"✅ hari positif {positive_days}/{len(day_pnls)} · "
            f"🥇 best {max(day_pnls):+.2f} · 🥉 worst {min(day_pnls):+.2f}"
        )
        if total_n:
            lines.append(f"📊 {total_n} trade · win rate {total_w / total_n * 100:.1f}%")
        return "\n".join(lines)

    def positions_text(self, limit: int = 10) -> str:
        parts = [f"🗂 <b>Posisi terbuka</b> (belum resolved) · {limit} per akun (WIB)"]
        for runtime in self._unique_runtimes():
            parts.append("")
            parts.append(f"<b>{esc(runtime.engine.account)}</b>")
            parts.append("<pre>" + esc(runtime.engine.positions_text(limit)) + "</pre>")
        return "\n".join(parts)

    def history_text(self, limit: int = 5) -> str:
        parts = [f"🧾 <b>Trade terakhir (selesai)</b> · {limit} per akun (WIB)"]
        for runtime in self._unique_runtimes():
            parts.append("")
            parts.append(f"<b>{esc(runtime.engine.account)}</b>")
            parts.append("<pre>" + esc(runtime.engine.history_text(limit)) + "</pre>")
        return "\n".join(parts)

    # -- laporan .md -------------------------------------------------------
    @staticmethod
    def _utc(ts) -> str:
        return time.strftime("%Y-%m-%d %H:%M", time.gmtime(ts)) if ts else "-"

    @staticmethod
    def _pf(value: float) -> str:
        return "∞" if value == float("inf") else f"{value:.2f}"

    def report_markdown(self) -> str:
        """Laporan statistik lengkap (mirip summary akun MT5) dalam Markdown."""
        now = time.strftime("%Y-%m-%d %H:%M UTC", time.gmtime())
        stats = [(rt, rt.engine.stats()) for rt in self.runtimes]
        start = sum(st["start_balance"] for _, st in stats)
        balance = sum(st["balance"] for _, st in stats)
        equity = sum(st["equity"] for _, st in stats)
        pnl = balance - start
        wins = sum(st["wins"] for _, st in stats)
        losses = sum(st["losses"] for _, st in stats)
        settled = wins + losses
        open_n = sum(st["open"] for _, st in stats)
        best = max(stats, key=lambda item: item[1]["pnl"], default=None)
        lines = [
            "# Laporan Trading - BTC Up/Down 5m",
            "",
            f"- Dibuat: {now}",
            f"- Mode: {'LIVE' if self.is_live() else 'paper'} · Venue: Predict.fun (BNB Chain)",
            f"- Akun: {len(self.runtimes)} · Stake: {money(self.cfg.stake)}",
            "",
            "## Ringkasan",
            "",
            "| Metrik | Nilai |",
            "|---|---|",
            f"| Modal awal | {money(start)} |",
            f"| Saldo total | {money(balance)} |",
            f"| Equity total | {money(equity)} |",
            f"| PnL total | {pnl:+.2f} |",
            f"| ROI | {(pnl / start * 100) if start else 0:+.2f}% |",
            f"| Trade selesai | {settled} |",
            f"| Menang / Kalah | {wins} / {losses} |",
            f"| Win rate | {(wins / settled * 100) if settled else 0:.1f}% |",
            f"| Posisi open | {open_n} |",
        ]
        if best is not None:
            lines.append(f"| Akun terbaik | {best[1]['account']} ({best[1]['pnl']:+.2f}) |")
        for runtime, st in stats:
            spec = runtime.spec
            daily = runtime.engine.daily_stats(30)
            rows = runtime.engine.all_positions()
            shown = rows[-300:]
            lines += [
                "",
                f"## {st['account']}",
                "",
                f"- Strategi: `{spec.name}` · mode `{spec.mode}` · {spec_label(spec)}",
                f"- Status: {'aktif' if spec.enabled else 'nonaktif'}",
                "",
                "| Metrik | Nilai |",
                "|---|---|",
                f"| Saldo | {money(st['balance'])} |",
                f"| Equity | {money(st['equity'])} |",
                f"| Exposure | {money(st['exposure'])} |",
                f"| PnL | {st['pnl']:+.2f} ({st['roi'] * 100:+.2f}%) |",
                f"| Trade selesai | {st['wins'] + st['losses']} (W {st['wins']} / L {st['losses']}) |",
                f"| Win rate | {st['win_rate'] * 100:.1f}% |",
                f"| Profit factor | {self._pf(st['pf'])} |",
                f"| Max drawdown | {money(st['max_dd'])} |",
                f"| Rata-rata odds | {st['avg_odds']:.3f} |",
                f"| Terbaik / terburuk | {st['best']:+.2f} / {st['worst']:+.2f} |",
                f"| Streak | {st['streak']:+d} |",
                f"| Posisi open | {st['open']} |",
                "",
                "### PnL harian (UTC, 30 hari terakhir)",
                "",
                "| Hari | Trade | Menang | Kalah | PnL |",
                "|---|---|---|---|---|",
            ]
            if daily:
                for day in reversed(daily):
                    lines.append(
                        f"| {day['day']} | {day['n']} | {day['wins']} | "
                        f"{day['losses']} | {day['pnl']:+.2f} |"
                    )
            else:
                lines.append("| - | 0 | 0 | 0 | +0.00 |")
            lines += [
                "",
                f"### Daftar trade ({len(shown)} dari {len(rows)})",
                "",
                "| # | Entry (UTC) | Exit (UTC) | Market | Sisi | Odds | Stake | Shares | Fee | PnL | Status |",
                "|---|---|---|---|---|---|---|---|---|---|---|",
            ]
            for p in shown:
                pnl_txt = "-" if p["pnl"] is None else f"{p['pnl']:+.2f}"
                lines.append(
                    f"| {p['id']} | {self._utc(p['entry_ts'])} | {self._utc(p['exit_ts'])} | "
                    f"{p['market_slug']} | {p['side']} | {p['odds']:.2f} | {p['stake']:.2f} | "
                    f"{p['shares']:.2f} | {p['fee']:.2f} | {pnl_txt} | {p['status']} |"
                )
        lines += ["", "---", "", "_Dibuat otomatis oleh btc-updown-paper._", ""]
        return "\n".join(lines)

    def report_usage_text(self) -> str:
        return (
            "📄 <b>Laporan .md</b>\n"
            "Format: <code>/report [paper|live|live+paper]</code>\n"
            "• <code>/report</code> · semua akun (paper + live)\n"
            "• <code>/report paper</code> · akun paper\n"
            "• <code>/report live</code> · akun live\n"
            "• <code>/report live+paper</code> · live + paper"
        )

    def send_report(self, scope: str = "all") -> bool:
        """Bangun laporan .md dan kirim sebagai dokumen Telegram."""
        if normalize_scope(scope) is None:
            self.send_ui(self.report_usage_text(), self.main_menu())
            return False
        result = build_report(
            self.cfg,
            self._unique_runtimes(),
            scope=scope,
            now=self.clock(),
            spec_label=spec_label,
        )
        if result is None:
            kind = normalize_scope(scope) or "all"
            label = SCOPE_LABELS.get(kind, kind)
            self.send_ui(f"📄 Belum ada akun {esc(label)} untuk dibuatkan laporan.", self.main_menu())
            return False
        filename, content, caption = result
        send_document = getattr(self.tg, "send_document", None)
        if send_document is None:
            self.log("telegram send_document tidak didukung")
            return False
        try:
            return bool(send_document(filename, content, caption=caption))
        except TypeError:
            return bool(send_document(filename, content))
        except Exception as exc:  # noqa: BLE001 - error Telegram jangan matikan bot
            self.log("telegram send_document error:", exc)
            return False

    def reconcile_text(self) -> str:
        parts = ["🔍 <b>Rekonsiliasi on-chain vs ledger</b>", "━━━━━━━━━━━━━━━━"]
        runtime = next(
            (rt for rt in self._unique_runtimes() if hasattr(rt.engine, "reconcile")), None
        )
        if runtime is None:
            parts.append("Tidak ada akun live.")

        else:
            parts.append("")
            reconcile = getattr(runtime.engine, "reconcile", None)
            try:
                info = reconcile() if reconcile else None
            except Exception as exc:  # noqa: BLE001 - info best effort
                parts.append(f"⚠️ {esc(str(exc)[:150])}")
                info = None
            if info is not None:
                parts.append(f"<b>{esc(runtime.engine.account)}</b> · {info['checked']} posisi dicek")
                parts.append(
                    f"💵 pUSD on-chain {money(info['usdc_onchain'])} · "
                    f"kas ledger {money(info['cash_ledger'])}"
                )
                if info["mismatches"]:
                    for mm in info["mismatches"][:5]:
                        if "error" in mm:
                            parts.append(f"❗ {esc(mm['market'])}: {esc(mm['error'])}")
                        else:
                            parts.append(
                                f"❗ {esc(mm['market'])} {mm['side']}: "
                                f"ledger {mm['ledger']:.2f} vs on-chain {mm['onchain']:.2f}"
                            )
                else:
                    parts.append("✅ Shares cocok")
        parts.append("")
        parts.append(
            "<i>USDC on-chain bisa beda dari kas ledger karena deposit/penarikan; "
            "fokus pada kecocokan shares.</i>"
        )
        return "\n".join(parts)

    def strategy_text(self) -> str:
        active = [rt for rt in self.runtimes if rt.spec.enabled]
        inactive = [rt for rt in self.runtimes if not rt.spec.enabled]
        lines = [
            "🧠 <b>Strategi</b>",
            "━━━━━━━━━━━━━━━━",
            f"🟢 Aktif {len(active)} · ⏸️ Off {len(inactive)}",
        ]
        for title, group, icon in (("Aktif", active, "✅"), ("Nonaktif", inactive, "⏸️")):
            if not group:
                continue
            lines.append("")
            lines.append(f"<b>{title}</b>")
            for i, runtime in enumerate(group, 1):
                spec = runtime.spec
                st = runtime.engine.stats()
                n = st["wins"] + st["losses"]
                limit = "tanpa batas" if spec.max_price >= 1 else f"{spec.max_price:.2f}"
                lines.append(f"{i}. {icon} <b>{esc(spec.name)}</b>")
                lines.append(f"📐 {esc(spec_label(spec))}")
                lines.append(
                    f"🎚 Max odds {limit} · ⚙️ Mode {esc(spec.mode)} · "
                    f"Akun <i>{esc(runtime.engine.account)}</i>"
                )
                lines.append(
                    f"📈 N {n} · WR {st['win_rate'] * 100:.1f}% · "
                    f"PnL {st['pnl']:+.2f} · ROI {st['roi'] * 100:+.1f}%"
                )
        lines.append("")
        lines.append("Toggle: <code>/strategy on|off &lt;nama&gt;</code>")
        return "\n".join(lines)

    def toggle_strategy(self, name: str, enabled: bool, reply: bool = True) -> bool:
        target = next((rt for rt in self.runtimes if rt.spec.name.lower() == name.lower()), None)
        if target is None:
            matches = [rt for rt in self.runtimes if rt.spec.name.lower().startswith(name.lower())]
            if len(matches) == 1:
                target = matches[0]
        if target is None:
            if reply:
                self.tg.send(f"❓ Strategi tidak ditemukan: {esc(name)}\n{self.strategy_text()}")
            return False
        target.spec = replace(target.spec, enabled=enabled)
        try:
            update_strategy_enabled(self.settings_path, target.spec.name, enabled)
        except (OSError, ValueError) as exc:
            if reply:
                self.tg.send(f"⚠️ Aktif di memori, gagal simpan config: {esc(exc)}")
            return False
        if reply:
            icon = "▶️" if enabled else "⏸️"
            state = "diaktifkan" if enabled else "dinonaktifkan"
            self.tg.send(f"{icon} <b>{esc(target.spec.name)}</b> {state}.")
        return True

    def settings_text(self) -> str:
        cfg = self.cfg
        fee = (
            f"taker {cfg.fee_rate:g} · Predict.fun"
            if cfg.fee_model == "predict"
            else f"taker {cfg.fee_rate:g}"
            if cfg.fee_model == "taker"
            else f"flat {cfg.fee_bps:g} bps"
        )
        return (
            "⚙️ <b>Settings</b>\n"
            "━━━━━━━━━━━━━━━━\n"
            "\n"
            "💼 <b>Paper</b>\n"
            f"Modal awal {money(cfg.start_balance)} · stake {money(cfg.stake)}\n"
            f"Fee {fee}\n"
            f"Settle fee {cfg.settle_fee_bps:g} bps · slippage {cfg.slippage_bps:g} bps\n"
            f"Latensi paper {cfg.paper_latency_seconds or cfg.latency_seconds:g}s\n"
            "\n"
            "⏱ <b>Runtime</b>\n"
            f"Poll {cfg.poll_seconds:g}s · cutoff entry {cfg.entry_cutoff_seconds}s\n"
            f"Filter entry: {esc(cfg.entry_filters.label())}\n"
            f"WebSocket {'on' if cfg.prefer_websocket else 'off'} · stale {cfg.ws_stale_seconds:g}s\n"
            f"Price provider {esc(cfg.price_provider)}\n"
            "\n"
            "🔔 <b>Notifikasi</b>\n"
            f"Level <b>{esc(cfg.notify_level)}</b> · skip {esc(cfg.skip_alerts)}\n"
            f"Ringkasan harian {'on' if cfg.daily_summary else 'off'} @ {cfg.daily_summary_hour}:00 UTC\n"
            "\n"
            "🗄 <b>Sistem</b>\n"
            f"DB <code>{esc(cfg.db_path)}</code>\n"
            f"Config <code>{esc(self.settings_path)}</code>\n"
            f"Telegram {'on' if self.tg.enabled else 'off'} · chat <code>{esc(self.tg.chat_id or 'auto')}</code>\n"
            "\n"
            "Ubah via /set atau /notify."
        )

    def notify_text(self) -> str:
        return (
            f"🔔 <b>Level notifikasi</b>: <b>{esc(self.cfg.notify_level)}</b>\n"
            "\n"
            "Pilihan:\n"
            "/notify all · entry, settle, skip, error, ringkasan\n"
            "/notify trades · entry, settle, error, ringkasan\n"
            "/notify settle · settle, error, ringkasan\n"
            "/notify errors · error saja\n"
            "/notify off · tidak ada alert (balasan command tetap)"
        )

    def set_text(self) -> str:
        lines = [
            "🛠️ <b>Ubah setting</b>",
            "",
            "<code>/set &lt;key&gt; &lt;value&gt;</code>",
            "",
            "Key yang tersedia:",
        ]
        for key in SETTABLE:
            lines.append(f"• <code>{key}</code>")
        lines.append("")
        lines.append("Contoh: <code>/set stake 5</code> · <code>/set skip_alerts off</code>")
        return "\n".join(lines)

    def _parse_setting(self, key: str, raw: str) -> tuple[tuple[str, str, Any] | None, str]:
        entry = SETTABLE.get(key)
        if entry is None:
            return None, f"❓ Setting tidak dikenal: {esc(key)}\n{self.set_text()}"
        attr, yaml_key, caster, check = entry
        try:
            if caster is bool:
                value = str(raw).strip().lower() in ("1", "true", "on", "yes")
            else:
                value = caster(raw)
        except (TypeError, ValueError):
            return None, f"⚠️ Nilai tidak valid untuk <code>{esc(key)}</code>: {esc(raw)}"
        if check is not None and not check(value):
            return None, f"⚠️ Nilai di luar batas untuk <code>{esc(key)}</code>: {esc(raw)}"
        return (attr, yaml_key, value), ""

    def apply_setting(self, key: str, raw: str, reply: bool = True) -> bool:
        parsed, error = self._parse_setting(key, raw)
        if error:
            if reply:
                self.tg.send(error)
            return False
        assert parsed is not None
        attr, yaml_key, value = parsed
        setattr(self.cfg, attr, value)
        try:
            update_yaml_scalar(self.settings_path, yaml_key, value)
        except OSError as exc:
            if reply:
                self.tg.send(f"⚠️ Tersimpan di memori, gagal menulis config.yaml: {esc(exc)}")
            return False
        if reply:
            self.tg.send(f"✅ <b>{esc(key)}</b> = <code>{esc(value)}</code>")
        return True

    def request_setting(self, key: str, raw: str) -> None:
        parsed, error = self._parse_setting(key, raw)
        if error:
            self.send_ui(error, self.main_menu())
            return
        assert parsed is not None
        attr, yaml_key, value = parsed
        old = getattr(self.cfg, attr)
        self._pending_seq += 1
        token = str(self._pending_seq)
        if len(self._pending) > 50:
            self._pending.clear()
        self._pending[token] = (key, raw)
        self.send_ui(
            "🛠️ <b>Konfirmasi setting</b>\n"
            f"<code>{esc(key)}</code>: <b>{esc(old)}</b> → <b>{esc(value)}</b>\n"
            f"YAML: <code>{esc(yaml_key)}</code>\n\n"
            "Simpan perubahan ini?",
            self._confirm_menu(f"a:set:{token}", "v:settings"),
        )

    def handle_commands(self) -> None:
        self.handle_callbacks()
        for chat_id, text in self.tg.poll():
            if self.tg.chat_id and chat_id != self.tg.chat_id:
                continue  # hanya pemilik bot
            if not self.tg.chat_id:
                self.tg.chat_id = chat_id
            cmd = text.split()[0].lower().split("@")[0]

            if cmd in ("/start", "/help"):
                self.send_ui(self.help_text(), self.main_menu())
            elif cmd == "/status":
                self.send_ui(self.status_text(), self.main_menu())
            elif cmd == "/market":
                self.send_ui(self.market_text(), self.main_menu())
            elif cmd == "/balance":
                self.send_ui(self.balance_text(), self.main_menu())
            elif cmd == "/pnl":
                self.send_ui(self.pnl_text(), self.main_menu())
            elif cmd == "/daily":
                parts = text.split(maxsplit=1)
                days = 7
                if len(parts) > 1:
                    try:
                        days = int(parts[1].strip())
                    except ValueError:
                        days = 7
                self.send_ui(self.daily_text(days), self.daily_menu(days))
            elif cmd in ("/leaderboard", "/lb"):
                self.send_ui(self.leaderboard_text(), self.main_menu())
            elif cmd == "/notify":
                parts = text.split(maxsplit=1)
                if len(parts) == 1:
                    self.send_ui(self.notify_text(), self.main_menu())
                else:
                    self.apply_setting("notify", parts[1].strip())
            elif cmd == "/set":
                parts = text.split(maxsplit=2)
                if len(parts) < 3:
                    self.send_ui(self.set_text(), self.main_menu())
                else:
                    self.request_setting(parts[1].strip(), parts[2].strip())
            elif cmd == "/positions":
                self.send_ui(self.positions_text(), self.positions_menu(10))
            elif cmd == "/report":
                parts = text.split(maxsplit=1)
                scope = parts[1].strip() if len(parts) > 1 else "all"
                self.send_report(scope)
            elif cmd == "/reconcile":
                self.send_ui(self.reconcile_text(), self.main_menu())
            elif cmd == "/history":
                self.send_ui(self.history_text(), self.history_menu(5))
            elif cmd == "/strategy":
                parts = text.split(maxsplit=2)
                if len(parts) == 1:
                    self.send_ui(self.strategy_text(), self.strategy_menu())
                elif len(parts) >= 3 and parts[1].lower() in ("on", "off"):
                    self.toggle_strategy(parts[2].strip(), parts[1].lower() == "on")
                else:
                    self.send_ui(
                        "Format: <code>/strategy on|off &lt;nama&gt;</code>\n"
                        + self.strategy_text(),
                        self.strategy_menu(),
                    )
            elif cmd == "/settings":
                self.send_ui(self.settings_text(), self.main_menu())
            elif cmd == "/pause":
                self.paused = True
                self.send_ui(
                    "⏸️ Bot di-pause. Posisi yang sudah ada tetap disettle.",
                    self.main_menu(),
                )
            elif cmd == "/resume":
                self.paused = False
                self.send_ui("▶️ Bot aktif lagi.", self.main_menu())
            else:
                self.send_ui(
                    f"❓ Perintah tidak dikenal: {esc(cmd)}\nKirim /help untuk daftar command.",
                    self.main_menu(),
                )

    # -- loop --------------------------------------------------------------
    def run(self, max_ticks: int | None = None) -> None:
        if hasattr(self.tg, "drain"):
            try:
                self.tg.drain()  # buang command lama dari sebelum restart
            except Exception as exc:  # noqa: BLE001
                self.log("telegram drain error:", exc)
        if hasattr(self.tg, "set_commands"):
            try:
                self.tg.set_commands(COMMANDS)
            except Exception as exc:  # noqa: BLE001
                self.log("telegram set_commands error:", exc)
        if self.listen_commands and hasattr(self.tg, "start_listener"):
            try:
                if self.tg.start_listener():
                    if hasattr(self.tg, "wake_event"):
                        self.tg.wake_event = self._wake
                        self._event_driven = True
            except Exception as exc:  # noqa: BLE001
                self.log("telegram listener error:", exc)
        ticks = 0
        try:
            while self.running and (max_ticks is None or ticks < max_ticks):
                ticks += 1
                try:
                    self.tick()
                except Exception as exc:  # noqa: BLE001 - bot harus tetap hidup
                    self.log("error:", exc)
                    if self.verbose:
                        traceback.print_exc()
                    if self.clock() - self._last_error_at > 60:
                        self._last_error_at = self.clock()
                        self.notify(f"⚠️ Error bot: {esc(str(exc)[:300])}", "error")
                if max_ticks is not None and ticks >= max_ticks:
                    break
                self._idle(self.cfg.poll_seconds)
        finally:
            self.shutdown()

    def _idle(self, seconds: float) -> None:
        """Tunggu, tapi bangun lebih awal kalau ada event (candle/command)."""
        end = time.time() + seconds
        while self.running:
            remaining = end - time.time()
            if remaining <= 0:
                break
            try:
                self.handle_commands()
            except Exception as exc:  # noqa: BLE001 - command error tidak boleh mematikan bot
                self.log("command error:", exc)
            if self._event_driven:
                self._wake.wait(timeout=remaining)
                self._wake.clear()
                break
            time.sleep(min(0.5, remaining))

    def shutdown(self) -> None:
        try:
            if hasattr(self.tg, "stop_listener"):
                self.tg.stop_listener()
        except Exception:  # noqa: BLE001
            pass
        try:
            self.odds.stop()
        except Exception:  # noqa: BLE001
            pass
        try:
            if hasattr(self.feed, "stop"):
                self.feed.stop()
        except Exception:  # noqa: BLE001
            pass
        if self.recorder is not None:
            self.recorder.close()
