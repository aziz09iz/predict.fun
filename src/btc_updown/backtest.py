"""Backtest strategi Bollinger pada market BTC Up/Down 5m.

Data:
- Harga BTC 1m dari Binance REST (publik).
- Odds historis token Up/Down dari Predict timeseries (``chance``).
- Hasil resolusi market dari status market Predict.

Catatan: harga historis Predict adalah chance per menit (sparse), bukan ask penuh.
Untuk paper backtest ini dipakai sebagai proksi odds entry.

Jalankan::

    python -m btc_updown.backtest --hours 12
"""

import argparse
import csv
import json
import time
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path

from .feeds.http import HttpError, get_json
from .feeds.predictfun import PredictFunClient, aligned_start
from .indicators import bollinger, ema, roc, rsi
from .models import DOWN, UP, Candle
from .patterns import PATTERN_DIRECTIONS, detect_pattern

BINANCE_KLINES = "https://api.binance.com/api/v3/klines"


# --------------------------------------------------------------------------
# Data
# --------------------------------------------------------------------------
def fetch_btc_candles(start_ts: int, end_ts: int) -> list[Candle]:
    """Ambil candle BTCUSDT 1m [start_ts, end_ts) dengan pagination Binance."""
    candles: list[Candle] = []
    cursor = start_ts * 1000
    end_ms = end_ts * 1000
    while cursor < end_ms:
        rows = get_json(
            BINANCE_KLINES,
            {"symbol": "BTCUSDT", "interval": "1m", "startTime": cursor, "endTime": end_ms, "limit": 1000},
        )
        if not rows:
            break
        for r in rows:
            candles.append(
                Candle(int(r[0]) // 1000, float(r[1]), float(r[2]), float(r[3]), float(r[4]), float(r[5]))
            )
        cursor = int(rows[-1][0]) + 60_000
        if len(rows) < 1000:
            break
    return candles


@dataclass
class MarketData:
    slug: str
    start_ts: int
    end_ts: int
    resolved: str | None
    history: dict[str, list[tuple[int, float]]] = field(default_factory=dict)


def fetch_market_data(client: PredictFunClient, slug: str) -> MarketData | None:
    market = client.fetch_market(slug)
    if market is None or not market.venue_id:
        return None
    # Chance (harga Yes) per menit; sisi Down dicerminkan (1 - p).
    history: dict[str, list[tuple[int, float]]] = {}
    try:
        points = client.timeseries(market.venue_id, market.start_ts, market.end_ts, "1m")
    except HttpError:
        points = []
    up_hist = []
    for point in points:
        if "x" not in point or "y" not in point:
            continue
        value = float(point["y"])
        # Predict mengirim chance dalam persen (0-100); normalisasi ke 0-1.
        up_hist.append((int(point["x"]), value / 100.0 if value > 1 else value))
    history[UP] = up_hist
    history[DOWN] = [(t, round(1.0 - p, 6)) for t, p in up_hist]
    return MarketData(slug, market.start_ts, market.end_ts, market.resolved_outcome, history)


def price_at(history: list[tuple[int, float]], ts: int, tolerance: int = 120) -> float | None:
    """Harga terakhir pada/di sebelum ``ts`` (maks ``tolerance`` detik ke belakang)."""
    best = None
    for point_ts, price in history:
        if point_ts <= ts and (best is None or point_ts > best[0]):
            best = (point_ts, price)
    if best is None or ts - best[0] > tolerance:
        return None
    return best[1]


# --------------------------------------------------------------------------
# Strategi
# --------------------------------------------------------------------------
@dataclass(frozen=True)
class Variant:
    name: str
    period: int = 20
    mult: float = 2.0
    mode: str = "breakout"
    max_price: float = 0.60
    low: float = 30.0  # RSI oversold
    high: float = 70.0  # RSI overbought
    rsi_period: int = 14
    vol_period: int = 20  # SMA volume untuk filter bb-vol
    vol_mult: float = 1.5  # volume candle harus > vol_mult x rata-rata
    width_min: float = 0.0  # lebar BB minimum (% harga) untuk bb-width
    width_max: float = 999.0  # lebar BB maksimum (% harga)
    min_odds: float = 0.0  # khusus mode "favorite": odds minimum sisi favorit
    pattern: str = ""  # khusus mode "candle-pattern": nama pola (patterns.py)
    min_price: float = 0.0  # odds minimum saat entry (filter harga bawah)
    entry_min: int = 0  # jendela entry min (detik sejak market dibuka, waktu open candle)
    entry_max: int = 0  # jendela entry max (0 = tanpa batas)


DEFAULT_VARIANTS = [
    Variant("BB20x2 breakout <=60 (current)", 20, 2.0, "breakout", 0.60),
    Variant("BB20x2 breakout no-limit", 20, 2.0, "breakout", 1.01),
    Variant("BB20x2.5 breakout <=60", 20, 2.5, "breakout", 0.60),
    Variant("Always UP no-limit", 20, 2.0, "always-up", 1.01),
    Variant("Always DOWN no-limit", 20, 2.0, "always-down", 1.01),
    Variant("Follow candle no-limit", 20, 2.0, "follow", 1.01),
    Variant("Fade candle no-limit", 20, 2.0, "fade", 1.01),
    Variant("Follow candle <=60", 20, 2.0, "follow", 0.60),
]

# Pembanding netral: selalu beli Up. Semua strategi harus jelas di atas ini.
BASELINE_VARIANT = Variant("Baseline always UP", 20, 2.0, "always-up", 1.01)


ALWAYS_MODES = {"always-up", "always-down", "follow", "fade"}
RSI_MODES = {"rsi-reversal", "rsi-momentum"}
COMBINED_MODES = {"bb-rsi-confirm", "bb-rsi-fade", "bb-rsi-early", "rsi-band-rev"}
TREND_MODES = {"ema-cross", "roc-mom"}


def rsi_variants() -> list[Variant]:
    """Parameter scan RSI momentum (logika reversal sudah terbukti rugi)."""
    out = []
    for period in (5, 7, 14, 21):
        for low, high in ((30, 70), (25, 75), (20, 80)):
            out.append(Variant(f"RSI{period} {low}/{high} mom <=60", period, 2.0, "rsi-momentum", 0.60, low, high))
    return out


def rsi_bb_variants() -> list[Variant]:
    """Scan kombinasi RSI + Bollinger (hanya mode yang terbukti profit)."""
    out = []
    for mode in ("bb-rsi-confirm", "bb-rsi-early"):
        for rsi_period in (5, 14):
            for max_price in (0.60, 1.01):
                out.append(
                    Variant(
                        f"{mode} RSI{rsi_period} {'60c' if max_price < 1 else 'nolim'}",
                        20, 2.0, mode, max_price, 30, 70, rsi_period,
                    )
                )
    return out


def extra_variants() -> list[Variant]:
    """Scan indikator non-RSI/BB: EMA cross dan ROC momentum."""
    out = []
    for period in (10, 20, 50):
        for mp in (0.60, 1.01):
            out.append(Variant(f"EMA{max(2, period // 2)}/{period} cross {'60c' if mp < 1 else 'nolim'}", period, 2.0, "ema-cross", mp))
    for period in (5, 10, 20):
        for mp in (0.60, 1.01):
            out.append(Variant(f"ROC{period} {'60c' if mp < 1 else 'nolim'}", period, 2.0, "roc-mom", mp))
    return out


def research_variants() -> list[Variant]:
    """Scan riset lanjutan: filter volume dan volatility regime."""
    out = []

    # 1) Filter volume untuk breakout.
    for vm in (1.0, 1.5, 2.5):
        for mp in (0.60, 1.01):
            out.append(
                Variant(
                    f"BB+vol>{vm:g}x {'60c' if mp < 1 else 'nolim'}",
                    20, 2.0, "bb-vol", mp, vol_mult=vm,
                )
            )

    # 3) Volatility regime dari lebar Bollinger (% harga).
    for wmin, wmax, tag in (
        (0.0, 0.20, "sempit<=0.20"),
        (0.20, 0.35, "sedang"),
        (0.35, 999.0, "lebar>=0.35"),
    ):
        for mp in (0.60, 1.01):
            out.append(
                Variant(
                    f"BB width {tag} {'60c' if mp < 1 else 'nolim'}",
                    20, 2.0, "bb-width", mp, width_min=wmin, width_max=wmax,
                )
            )

    # 4) RSI dip: oversold moderat = lanjut turun, ekstrem = pantulan.
    for low, high in ((20, 30), (25, 35), (20, 35)):
        for mp in (0.60, 1.01):
            out.append(
                Variant(
                    f"RSI5 dip {low}/{high} {'60c' if mp < 1 else 'nolim'}",
                    5, 2.0, "rsi-dip", mp, low, high, 5,
                )
            )

    # 5) Beli sisi favorit (harga tinggi) - dari temuan paper: odds >= 0.90.
    for min_odds in (0.85, 0.90, 0.95):
        out.append(Variant(f"Favorite >= {min_odds:.2f}", 20, 2.0, "favorite", 1.01, min_odds=min_odds))
    return out


def candle_variants() -> list[Variant]:
    """Scan semua pola candle (``patterns.PATTERN_DIRECTIONS``).

    Tiap pola diuji dalam 4 konfigurasi:
    - ``<=60``: semua waktu, odds 0-0.60
    - ``<=60 45c``: odds 0.45-0.60
    - ``<=60 win``: jendela entry candle 60-150s
    - ``<=60 win 45c``: jendela entry + odds 0.45-0.60 (setara config paper)
    """
    out = []
    for name in PATTERN_DIRECTIONS:
        out.append(Variant(f"Pola {name} <=60", 20, 2.0, "candle-pattern", 0.60, pattern=name))
        out.append(
            Variant(f"Pola {name} <=60 45c", 20, 2.0, "candle-pattern", 0.60, pattern=name, min_price=0.45)
        )
        out.append(
            Variant(
                f"Pola {name} <=60 win", 20, 2.0, "candle-pattern", 0.60,
                pattern=name, entry_min=60, entry_max=150,
            )
        )
        out.append(
            Variant(
                f"Pola {name} <=60 win 45c", 20, 2.0, "candle-pattern", 0.60,
                pattern=name, min_price=0.45, entry_min=60, entry_max=150,
            )
        )
    return out


def iter_candidates(
    candles: list[Candle],
    variant: Variant,
    cutoff: int = 30,
    start: int | None = None,
    end: int | None = None,
):
    """Yield (slug, candle, side, bands) tiap candle close yang menjadi kandidat
    entry di dalam window market 5m-nya.

    - breakout/reversal: setiap candle yang menembus band.
    - rsi-*: setiap candle dengan RSI di zona oversold/overbought.
    - bb-rsi-*: kombinasi kondisi band + RSI.
    - always-*: candle pertama tiap market (entry tiap cycle).

    ``start``/``end`` (epoch detik) membatasi candle berdasarkan waktu close,
    berguna untuk walk-forward.
    """
    closes = [c.close for c in candles]
    first_ts = candles[0].ts if candles else 0
    seen: set[str] = set()
    for i, candle in enumerate(candles):
        start_market = aligned_start(candle.ts)
        end_market = start_market + 300
        close_ts = candle.ts + 60
        if start_market < first_ts or close_ts > end_market - cutoff:
            continue  # market sudah mulai sebelum data / terlalu dekat akhir
        if start is not None and close_ts < start:
            continue
        if end is not None and close_ts >= end:
            continue
        slug = f"btc-updown-5m-{start_market}"
        if variant.entry_min or variant.entry_max:
            sec_into = candle.ts - start_market
            if sec_into < variant.entry_min or (variant.entry_max and sec_into > variant.entry_max):
                continue

        if variant.mode == "candle-pattern":
            # Semua pola hanya melihat maksimal 3 candle terakhir.
            if not detect_pattern(candles[max(0, i - 2): i + 1], variant.pattern):
                continue
            yield slug, candle, PATTERN_DIRECTIONS[variant.pattern], None
            continue

        if variant.mode in ALWAYS_MODES:
            if slug in seen:
                continue
            seen.add(slug)
            if variant.mode == "always-up":
                side = UP
            elif variant.mode == "always-down":
                side = DOWN
            else:
                prev = closes[i - 1] if i > 0 else candle.open
                up = candle.close >= prev
                side = (UP if up else DOWN) if variant.mode == "follow" else (DOWN if up else UP)
            yield slug, candle, side, None
            continue

        if variant.mode == "rsi-dip":
            value = rsi(closes[: i + 1], variant.period)
            if value is None:
                continue
            if variant.low <= value < variant.high:
                side = DOWN
            elif 100 - variant.high < value <= 100 - variant.low:
                side = UP
            else:
                continue
            yield slug, candle, side, None
            continue

        if variant.mode == "favorite":
            # Sisi dipilih di simulate() dari odds; di sini hanya kandidat.
            yield slug, candle, None, None
            continue

        if variant.mode in RSI_MODES:
            value = rsi(closes[: i + 1], variant.period)
            if value is None:
                continue
            if value <= variant.low:
                raw = UP
            elif value >= variant.high:
                raw = DOWN
            else:
                continue
            side = raw if variant.mode == "rsi-reversal" else (DOWN if raw == UP else UP)
            yield slug, candle, side, None
            continue

        if variant.mode in COMBINED_MODES:
            bands = bollinger(closes[: i + 1], variant.period, variant.mult)
            value = rsi(closes[: i + 1], variant.rsi_period)
            if bands is None or value is None:
                continue
            _mid, upper, lower = bands
            close = candle.close
            if variant.mode == "bb-rsi-confirm":
                side = UP if (close > upper and value >= variant.high) else DOWN if (close < lower and value <= variant.low) else None
            elif variant.mode == "bb-rsi-fade":
                side = DOWN if (close > upper and value >= variant.high) else UP if (close < lower and value <= variant.low) else None
            elif variant.mode == "bb-rsi-early":
                side = UP if (close > upper and value < variant.high) else DOWN if (close < lower and value > variant.low) else None
            else:  # rsi-band-rev
                side = UP if (value <= variant.low and close <= lower) else DOWN if (value >= variant.high and close >= upper) else None
            if side is None:
                continue
            yield slug, candle, side, bands
            continue

        if variant.mode in TREND_MODES:
            if variant.mode == "ema-cross":
                fast = max(2, variant.period // 2)
                fast_value, slow_value = ema(closes[: i + 1], fast), ema(closes[: i + 1], variant.period)
                if fast_value is None or slow_value is None:
                    continue
                side = UP if fast_value > slow_value else DOWN
            else:  # roc-mom
                value = roc(closes[: i + 1], variant.period)
                if value is None or value == 0:
                    continue
                side = UP if value > 0 else DOWN
            yield slug, candle, side, None
            continue

        if i + 1 < variant.period:
            continue
        bands = bollinger(closes[: i + 1], variant.period, variant.mult)
        if bands is None:
            continue
        mid, upper, lower = bands
        if candle.close > upper:
            raw = UP
        elif candle.close < lower:
            raw = DOWN
        else:
            continue

        if variant.mode == "bb-vol":
            volumes = [c.volume for c in candles[: i + 1]][-variant.vol_period:]
            if len(volumes) < variant.vol_period:
                continue
            avg_volume = sum(volumes) / len(volumes)
            if avg_volume <= 0 or candle.volume < avg_volume * variant.vol_mult:
                continue
        elif variant.mode == "bb-width":
            width = ((upper - lower) / mid * 100.0) if mid else 0.0
            if not (variant.width_min <= width <= variant.width_max):
                continue

        side = raw if variant.mode != "reversal" else (DOWN if raw == UP else UP)
        yield slug, candle, side, bands


def candidate_markets(candles: list[Candle], variants: list[Variant], cutoff: int = 30) -> set[str]:
    out: set[str] = set()
    for variant in variants:
        for slug, _candle, _side, _bands in iter_candidates(candles, variant, cutoff):
            out.add(slug)
    return out


# --------------------------------------------------------------------------
# Simulasi & metrik
# --------------------------------------------------------------------------
@dataclass
class Trade:
    slug: str
    side: str
    odds: float
    outcome: str
    won: bool
    pnl: float
    stake: float
    entry_ts: int


@dataclass
class VariantResult:
    variant: Variant
    trades: list[Trade] = field(default_factory=list)
    skips: int = 0
    missing: int = 0

    def metrics(self) -> dict:
        n = len(self.trades)
        wins = sum(1 for t in self.trades if t.won)
        losses = n - wins
        staked = sum(t.stake for t in self.trades)
        pnl = sum(t.pnl for t in self.trades)
        gross_win = sum(t.pnl for t in self.trades if t.won)
        gross_loss = -sum(t.pnl for t in self.trades if not t.won)
        peak = cum = drawdown = 0.0
        for t in self.trades:
            cum += t.pnl
            peak = max(peak, cum)
            drawdown = max(drawdown, peak - cum)
        return {
            "n": n,
            "wins": wins,
            "losses": losses,
            "win_rate": wins / n if n else 0.0,
            "avg_odds": (sum(t.odds for t in self.trades) / n) if n else 0.0,
            "edge": (wins / n - sum(t.odds for t in self.trades) / n) if n else 0.0,
            "staked": staked,
            "pnl": pnl,
            "roi": pnl / staked if staked else 0.0,
            "max_dd": drawdown,
            "pf": (gross_win / gross_loss) if gross_loss else float("inf"),
            "skips": self.skips,
            "missing": self.missing,
        }


def simulate(
    candles: list[Candle],
    data: dict[str, MarketData],
    variant: Variant,
    stake: float,
    cutoff: int = 30,
    start: int | None = None,
    end: int | None = None,
) -> VariantResult:
    result = VariantResult(variant)
    done: set[str] = set()
    for slug, candle, side, _bands in iter_candidates(candles, variant, cutoff, start, end):
        if slug in done:
            continue
        market = data.get(slug)
        if market is None or market.resolved is None:
            result.missing += 1
            continue
        if variant.mode == "favorite":
            picks = []
            for candidate in (UP, DOWN):
                price = price_at(market.history.get(candidate, []), candle.ts + 60)
                if price is not None and 0 < price < 1 and price >= variant.min_odds:
                    picks.append((candidate, price))
            if not picks:
                result.skips += 1
                continue
            side, odds = max(picks, key=lambda item: item[1])
        else:
            odds = price_at(market.history.get(side, []), candle.ts + 60)
        if odds is None or not (0 < odds < 1):
            result.missing += 1
            continue
        if odds > variant.max_price:
            result.skips += 1
            continue
        if variant.min_price and odds < variant.min_price:
            result.skips += 1
            continue
        won = side == market.resolved
        shares = stake / odds
        result.trades.append(
            Trade(slug, side, odds, market.resolved, won, shares - stake if won else -stake, stake, candle.ts + 60)
        )
        done.add(slug)
    return result


# --------------------------------------------------------------------------
# Walk-forward (out-of-sample)
# --------------------------------------------------------------------------
def run_walk_forward(
    candles: list[Candle],
    data: dict[str, MarketData],
    variants: list[Variant],
    stake: float,
    train_hours: float = 24,
    test_hours: float = 24,
    cutoff: int = 30,
    baseline: Variant | None = BASELINE_VARIANT,
    min_trades: int = 3,
    progress=print,
) -> list[dict]:
    """Pilih varian terbaik di train, ukur di test yang belum dilihat.

    Tiap fold: train -> pilih varian dengan PnL terbaik, lalu test pada window
    berikutnya. Baseline always-UP diukur pada test yang sama sebagai pembanding.
    """
    first = candles[0].ts + 3600  # buffer untuk Bollinger/RSI
    last = candles[-1].ts
    train = int(train_hours * 3600)
    test = int(test_hours * 3600)
    folds: list[dict] = []
    t = first
    while t + train + test <= last:
        train_end, test_end = t + train, t + train + test
        ranked = sorted(
            (simulate(candles, data, v, stake, cutoff, t, train_end) for v in variants),
            key=lambda r: r.metrics()["pnl"],
            reverse=True,
        )
        best = next((r for r in ranked if r.metrics()["n"] >= min_trades), ranked[0])
        test_res = simulate(candles, data, best.variant, stake, cutoff, train_end, test_end)
        base_res = (
            simulate(candles, data, baseline, stake, cutoff, train_end, test_end) if baseline else None
        )
        folds.append({"train_best": best, "test": test_res, "baseline": base_res,
                      "start": t, "end": test_end})
        progress(
            f"  fold {len(folds)}: pilih {best.variant.name[:34]:34s} "
            f"(train {best.metrics()['pnl']:+8.2f}) -> test {test_res.metrics()['pnl']:+8.2f}"
        )
        t = test_end
    return folds


def _aggregate(folds: list[dict], key: str) -> VariantResult:
    trades: list[Trade] = []
    for fold in folds:
        res = fold.get(key)
        if res:
            trades.extend(res.trades)
    return VariantResult(Variant("OOS gabungan"), trades)


def print_walk_forward(folds: list[dict]) -> None:
    print("\n== WALK-FORWARD (out-of-sample) ==")
    if not folds:
        print("Data tidak cukup untuk satu fold. Perbesar --hours atau kecilkan train/test.")
        return
    for i, fold in enumerate(folds, 1):
        tm = fold["test"].metrics()
        tr = fold["train_best"].metrics()
        bm = fold["baseline"].metrics() if fold["baseline"] else None
        start = datetime.fromtimestamp(fold["start"], timezone.utc).strftime("%d %H:%M")
        print(
            f"Fold {i} ({start}): pilih {fold['train_best'].variant.name[:32]:32s} "
            f"train {tr['pnl']:+8.2f} (N {tr['n']:3d}) -> test {tm['pnl']:+8.2f} "
            f"(N {tm['n']:3d}, win {tm['win_rate'] * 100:4.1f}%, edge {tm['edge'] * 100:+5.1f}%)"
            + (f" | baseline {bm['pnl']:+8.2f}" if bm else "")
        )

    oos = _aggregate(folds, "test").metrics()
    print(
        f"\nOOS total: PnL {oos['pnl']:+.2f} · N {oos['n']} · win {oos['win_rate'] * 100:.1f}% · "
        f"avg odds {oos['avg_odds']:.3f} · edge {oos['edge'] * 100:+.1f}% · "
        f"PF {oos['pf']:.2f} · maxDD {oos['max_dd']:.2f}"
    )
    if any(f["baseline"] for f in folds):
        base = _aggregate(folds, "baseline").metrics()
        print(
            f"Baseline always-UP OOS: PnL {base['pnl']:+.2f} · N {base['n']} · "
            f"win {base['win_rate'] * 100:.1f}% · edge {base['edge'] * 100:+.1f}%"
        )
        print(f"Selisih strategi vs baseline: {oos['pnl'] - base['pnl']:+.2f}")


# --------------------------------------------------------------------------
# Runner
# --------------------------------------------------------------------------
def _load_cache(path: str) -> dict[str, MarketData]:
    try:
        raw = json.loads(Path(path).read_text())
        return {
            slug: MarketData(
                item["slug"],
                int(item["start_ts"]),
                int(item["end_ts"]),
                item.get("resolved"),
                {
                    side: [(int(t), float(p)) for t, p in points]
                    for side, points in (item.get("history") or {}).items()
                },
            )
            for slug, item in raw.items()
        }
    except (OSError, json.JSONDecodeError, KeyError, TypeError, ValueError):
        return {}


def _save_cache(path: str, data: dict[str, MarketData]) -> None:
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(
        json.dumps(
            {
                slug: {
                    "slug": m.slug,
                    "start_ts": m.start_ts,
                    "end_ts": m.end_ts,
                    "resolved": m.resolved,
                    "history": {
                        side: [[t, p] for t, p in points] for side, points in m.history.items()
                    },
                }
                for slug, m in data.items()
            }
        )
    )


def load_data(
    hours: float = 12,
    variants: list[Variant] | None = None,
    sleep_seconds: float = 0.15,
    max_markets: int = 0,
    progress=print,
    cache_path: str = "",
) -> tuple[list[Candle], dict[str, MarketData]]:
    variants = variants or DEFAULT_VARIANTS
    end_ts = int(time.time())
    start_ts = end_ts - int(hours * 3600)
    progress(f"Mengambil candle BTC 1m {hours:g} jam...")
    candles = fetch_btc_candles(start_ts - 3600, end_ts)  # buffer untuk BB
    if not candles:
        raise RuntimeError("tidak ada candle BTC")
    span = datetime.fromtimestamp(candles[0].ts, timezone.utc).strftime("%H:%M")
    span_end = datetime.fromtimestamp(candles[-1].ts, timezone.utc).strftime("%H:%M")
    progress(f"{len(candles)} candle ({span} - {span_end} UTC)")

    needed = candidate_markets(candles, variants)
    progress(f"Market yang perlu data odds: {len(needed)} (dari maks {int(hours * 12)})")

    data: dict[str, MarketData] = _load_cache(cache_path) if cache_path else {}
    cached = len(needed & set(data))
    if cached:
        progress(f"  cache: {cached} market sudah ada")

    client = PredictFunClient()
    slugs = sorted(needed)
    if max_markets:
        slugs = slugs[-max_markets:]
    todo = [s for s in slugs if s not in data]
    for i, slug in enumerate(todo, 1):
        try:
            md = fetch_market_data(client, slug)
        except (HttpError, OSError) as exc:
            progress(f"  ! {slug}: {exc}")
            md = None
        if md is not None:
            data[slug] = md
        if i % 20 == 0:
            progress(f"  ... {i}/{len(todo)} market")
        time.sleep(sleep_seconds)

    if cache_path and todo:
        _save_cache(cache_path, data)
    progress(f"Data odds terkumpul untuk {len(needed & set(data))} market")
    return candles, data


def run_backtest(
    hours: float = 12,
    stake: float = 10.0,
    variants: list[Variant] | None = None,
    sleep_seconds: float = 0.15,
    max_markets: int = 0,
    progress=print,
    cache_path: str = "",
) -> list[VariantResult]:
    variants = variants or DEFAULT_VARIANTS
    candles, data = load_data(hours, variants, sleep_seconds, max_markets, progress, cache_path)
    return [simulate(candles, data, variant, stake) for variant in variants]


def print_report(results: list[VariantResult]) -> None:
    header = (
        f"{'Variant':40s} {'N':>4s} {'W/L':>8s} {'Win%':>6s} {'AvgOdds':>8s} {'Edge':>6s} "
        f"{'PnL':>9s} {'ROI':>7s} {'MaxDD':>8s} {'PF':>5s} {'Skip':>5s}"
    )
    print("\n" + header)
    print("-" * len(header))
    for res in results:
        m = res.metrics()
        pf = "inf" if m["pf"] == float("inf") else f"{m['pf']:.2f}"
        print(
            f"{res.variant.name[:40]:40s} {m['n']:4d} {m['wins']:4d}/{m['losses']:<3d} "
            f"{m['win_rate'] * 100:5.1f}% {m['avg_odds']:8.3f} {m['edge'] * 100:+5.1f}% {m['pnl']:+9.2f} "
            f"{m['roi'] * 100:+6.1f}% {m['max_dd']:8.2f} {pf:>5s} {m['skips']:5d}"
        )
    print(
        "\nEdge = win% - avg odds (edge per trade di atas harga kontrak).\n"
        "Catatan: odds historis = chance Predict per menit (bukan ask penuh); "
        "stake tetap; settle pakai hasil resmi market."
    )


def write_csv(path: str, results: list[VariantResult]) -> None:
    with open(path, "w", newline="") as fh:
        writer = csv.writer(fh)
        writer.writerow(["variant", "slug", "side", "odds", "outcome", "won", "pnl", "stake", "entry_ts"])
        for res in results:
            for t in res.trades:
                writer.writerow(
                    [res.variant.name, t.slug, t.side, t.odds, t.outcome, int(t.won), t.pnl, t.stake, t.entry_ts]
                )


def main(argv: list[str] | None = None) -> int:
    from .config import load_env

    load_env()  # PREDICTFUN_API_KEY dari .env
    parser = argparse.ArgumentParser(description="Backtest strategi BTC Up/Down 5m")
    parser.add_argument("--hours", type=float, default=12, help="panjang data historis (jam)")
    parser.add_argument("--stake", type=float, default=10.0)
    parser.add_argument("--sleep", type=float, default=0.15, help="jeda antar request ke Predict.fun")
    parser.add_argument("--max-markets", type=int, default=0, help="batasi jumlah market (0 = semua)")
    parser.add_argument("--preset", choices=["default", "rsi", "rsi-bb", "extra", "research", "candle", "all"], default="default",
                        help="set varian: default, rsi, rsi-bb, extra (EMA/ROC), research (volume/width), candle (pola candle), all")
    parser.add_argument("--csv", default="", help="simpan daftar trade ke CSV")
    parser.add_argument("--cache", default="", help="file cache data market (JSON) agar iterasi cepat")
    parser.add_argument("--walk-forward", action="store_true",
                        help="mode out-of-sample: pilih parameter di train, ukur di test")
    parser.add_argument("--train-hours", type=float, default=12)
    parser.add_argument("--test-hours", type=float, default=12)
    parser.add_argument("--no-baseline", action="store_true",
                        help="jangan sertakan pembanding always-UP")
    args = parser.parse_args(argv)

    variants = {
        "default": DEFAULT_VARIANTS,
        "rsi": rsi_variants(),
        "rsi-bb": rsi_bb_variants(),
        "extra": extra_variants(),
        "research": research_variants(),
        "candle": candle_variants(),
        "all": DEFAULT_VARIANTS + rsi_variants() + rsi_bb_variants() + extra_variants() + research_variants() + candle_variants(),
    }[args.preset]
    variants = list(variants)
    if not args.no_baseline and not any(v.mode == "always-up" for v in variants):
        variants.append(BASELINE_VARIANT)

    if args.walk_forward:
        candles, data = load_data(args.hours, variants, args.sleep, args.max_markets, cache_path=args.cache)
        folds = run_walk_forward(
            candles, data, variants, args.stake,
            train_hours=args.train_hours, test_hours=args.test_hours,
        )
        print_walk_forward(folds)
        return 0

    results = run_backtest(
        hours=args.hours,
        stake=args.stake,
        variants=variants,
        sleep_seconds=args.sleep,
        max_markets=args.max_markets,
        cache_path=args.cache,
    )
    print_report(results)
    if args.csv:
        write_csv(args.csv, results)
        print(f"Trade disimpan ke {args.csv}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
