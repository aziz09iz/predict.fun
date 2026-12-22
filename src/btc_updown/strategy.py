"""Aturan entry: sinyal Bollinger / arah candle + filter odds maksimum."""

from dataclasses import dataclass, replace
from typing import Callable

from .indicators import bollinger, ema, roc, rsi
from .models import DOWN, UP, Candle
from .patterns import PATTERN_DIRECTIONS, detect_pattern


@dataclass(frozen=True)
class Decision:
    action: str  # "enter" | "skip" | "none"
    side: str | None = None
    ask: float | None = None
    close: float | None = None
    mid: float | None = None
    upper: float | None = None
    lower: float | None = None
    reason: str = ""


@dataclass(frozen=True)
class StrategySpec:
    """Definisi satu strategi (satu akun paper)."""

    name: str
    period: int = 20
    mult: float = 2.0
    mode: str = "breakout"
    max_price: float = 0.60
    low: float = 30.0  # RSI oversold / batas bawah zona
    high: float = 70.0  # RSI overbought / batas atas zona
    rsi_period: int = 14
    min_odds: float = 0.0  # khusus mode "favorite": odds minimum sisi favorit
    min_price: float = 0.0  # odds minimum untuk entry (filter harga bawah)
    entry_min_seconds: int = 0  # jendela entry: detik minimum sejak market dibuka
    entry_max_seconds: int = 0  # detik maksimum (0 = tanpa batas)
    enabled: bool = True
    pattern: str = ""  # khusus mode "candle-pattern": nama pola (lihat patterns.py)


MODES = (
    "breakout", "reversal", "always-up", "always-down", "follow", "fade",
    "rsi-reversal", "rsi-momentum", "rsi-dip",
    "bb-rsi-confirm", "bb-rsi-fade", "bb-rsi-early", "rsi-band-rev",
    "ema-cross", "roc-mom", "favorite", "rsi14-down", "candle-pattern",
)
ALWAYS_MODES = {"always-up", "always-down", "follow", "fade"}
RSI_MODES = {"rsi-reversal", "rsi-momentum"}
DIP_MODE = "rsi-dip"
FAVORITE_MODE = "favorite"
COMBINED_MODES = {"bb-rsi-confirm", "bb-rsi-fade", "bb-rsi-early", "rsi-band-rev"}
TREND_MODES = {"ema-cross", "roc-mom"}
CANDLE_MODE = "candle-pattern"

DEFAULT_STRATEGIES: tuple[StrategySpec, ...] = (
    StrategySpec("BB20x2 60c", 20, 2.0, "breakout", 0.60),
    StrategySpec("RSI5 mom 60c", 5, 2.0, "rsi-momentum", 0.60, 30, 70, 5),
)


def parse_strategies(raw: str) -> list[StrategySpec]:
    """Parse ``STRATEGIES`` env.

    Format: ``nama:period:mult:mode:max_price`` atau (RSI/kombinasi)
    ``nama:period:mult:mode:max_price:low:high[:rsi_period]``, dipisah koma.
    """
    specs: list[StrategySpec] = []
    for part in (raw or "").split(","):
        part = part.strip()
        if not part:
            continue
        bits = [b.strip() for b in part.split(":")]
        if len(bits) not in (5, 7, 8):
            raise ValueError(
                f"format strategi tidak valid: {part!r} "
                "(harus nama:period:mult:mode:max_price[:low:high[:rsi_period]])"
            )
        name, period, mult, mode, max_price = bits[:5]
        low = float(bits[5]) if len(bits) >= 7 else 30.0
        high = float(bits[6]) if len(bits) >= 7 else 70.0
        rsi_period = int(bits[7]) if len(bits) == 8 else 14
        if mode not in MODES:
            raise ValueError(f"mode strategi tidak dikenal: {mode!r}")
        if not (0 < low < high < 100):
            raise ValueError(f"threshold RSI tidak valid: {low}/{high}")
        specs.append(
            StrategySpec(name, int(period), float(mult), mode, float(max_price), low, high, rsi_period)
        )
    return specs or list(DEFAULT_STRATEGIES)


def _apply_odds(
    side: str,
    ask_for: Callable[[str], float | None],
    max_entry_price: float,
    base: dict,
    min_entry_price: float = 0.0,
) -> Decision:
    ask = ask_for(side)
    if ask is None:
        return Decision("skip", side=side, reason="odds tidak tersedia", **base)
    if ask < min_entry_price:
        return Decision(
            "skip",
            side=side,
            ask=ask,
            reason=f"odds {ask:.2f} < minimum {min_entry_price:.2f}",
            **base,
        )
    if ask > max_entry_price:
        return Decision(
            "skip",
            side=side,
            ask=ask,
            reason=f"odds {ask:.2f} > batas {max_entry_price:.2f}",
            **base,
        )
    return Decision("enter", side=side, ask=ask, reason="sinyal + odds OK", **base)


def evaluate(
    closes,
    ask_for: Callable[[str], float | None],
    max_entry_price: float = 0.60,
    period: int = 20,
    mult: float = 2.0,
    mode: str = "breakout",
    low: float = 30.0,
    high: float = 70.0,
    rsi_period: int = 14,
    min_odds: float = 0.0,
    min_entry_price: float = 0.0,
    pattern: str = "",
) -> Decision:
    """Evaluasi candle 1m yang sudah closed.

    ``closes`` boleh berupa daftar harga close (float) atau daftar
    :class:`Candle` lengkap OHLC (dibutuhkan untuk mode ``candle-pattern``).

    Mode Bollinger:
    - breakout: close > upper -> UP, close < lower -> DOWN
    - reversal: kebalikannya
    Mode selalu-entry (tiap candle):
    - always-up / always-down: selalu sisi tersebut
    - follow: ikut arah candle terakhir (close vs close sebelumnya)
    - fade: lawan arah candle terakhir
    Mode pola candle:
    - candle-pattern: nama pola di ``pattern`` (lihat ``patterns.py``).

    Entry hanya kalau odds (ask) sisi tersebut <= max_entry_price.
    """
    items = list(closes)
    if not items:
        return Decision("none", reason="belum ada candle")
    if isinstance(items[0], Candle):
        raw_candles = items
        closes = [c.close for c in items]
    else:
        raw_candles = None
        closes = items

    close = closes[-1]
    bands = bollinger(closes, period, mult)
    base = dict(
        close=close,
        mid=bands[0] if bands else None,
        upper=bands[1] if bands else None,
        lower=bands[2] if bands else None,
    )

    if mode == CANDLE_MODE:
        if pattern not in PATTERN_DIRECTIONS:
            return Decision("none", close=close, reason=f"pola candle tidak dikenal: {pattern!r}")
        if raw_candles is None:
            return Decision("none", close=close, reason="mode pola candle butuh data OHLC")
        if not detect_pattern(raw_candles, pattern):
            return Decision("none", close=close, reason=f"pola {pattern} belum muncul")
        side = PATTERN_DIRECTIONS[pattern]
        decision = _apply_odds(side, ask_for, max_entry_price, base, min_entry_price)
        return replace(decision, reason=f"pola {pattern} · {decision.reason}")

    if mode in ALWAYS_MODES:
        prev = closes[-2] if len(closes) >= 2 else close
        rising = close >= prev
        if mode == "always-up":
            side = UP
        elif mode == "always-down":
            side = DOWN
        elif mode == "follow":
            side = UP if rising else DOWN
        else:  # fade
            side = DOWN if rising else UP
        return _apply_odds(side, ask_for, max_entry_price, base, min_entry_price)

    if mode in RSI_MODES:
        value = rsi(closes, period)
        if value is None:
            return Decision("none", reason=f"butuh {period + 1} candle, ada {len(closes)}")
        if value <= low:
            raw = UP
        elif value >= high:
            raw = DOWN
        else:
            return Decision("none", close=close, reason=f"RSI {value:.1f} netral")
        side = raw if mode == "rsi-reversal" else (DOWN if raw == UP else UP)
        decision = _apply_odds(side, ask_for, max_entry_price, base, min_entry_price)
        return replace(decision, reason=f"RSI {value:.1f} · {decision.reason}")

    if mode == DIP_MODE:
        # Oversold moderat = lanjut turun; oversold ekstrem = pantulan.
        value = rsi(closes, period)
        if value is None:
            return Decision("none", reason=f"butuh {period + 1} candle, ada {len(closes)}")
        if low <= value < high:
            side = DOWN
        elif 100 - high < value <= 100 - low:
            side = UP
        else:
            return Decision("none", close=close, reason=f"RSI {value:.1f} di luar zona")
        decision = _apply_odds(side, ask_for, max_entry_price, base, min_entry_price)
        return replace(decision, reason=f"RSI {value:.1f} · {decision.reason}")

    if mode == "rsi14-down":
        # Dari data paper asli: RSI14 30-45 -> DOWN konsisten positif.
        value = rsi(closes, rsi_period)
        if value is None:
            return Decision("none", reason=f"butuh {rsi_period + 1} candle, ada {len(closes)}")
        if not (low <= value < high):
            return Decision("none", close=close, reason=f"RSI14 {value:.1f} di luar zona")
        decision = _apply_odds(DOWN, ask_for, max_entry_price, base, min_entry_price)
        return replace(decision, reason=f"RSI14 {value:.1f} · {decision.reason}")

    if mode == FAVORITE_MODE:
        # Beli sisi yang sudah dihargai tinggi (favorit), hanya kalau >= min_odds.
        up_ask, down_ask = ask_for(UP), ask_for(DOWN)
        picks = [
            (side, ask)
            for side, ask in ((UP, up_ask), (DOWN, down_ask))
            if ask is not None and min_odds <= ask < 1
        ]
        if not picks:
            return Decision("none", close=close, reason=f"tidak ada sisi >= {min_odds:.2f}")
        side, _ask = max(picks, key=lambda item: item[1])
        decision = _apply_odds(side, ask_for, max_entry_price, base, min_entry_price)
        return replace(decision, reason=f"favorit >= {min_odds:.2f} · {decision.reason}")

    if mode in COMBINED_MODES:
        if bands is None:
            return Decision("none", reason=f"butuh {period} candle, ada {len(closes)}")
        _mid, upper, lower = bands
        value = rsi(closes, rsi_period)
        if value is None:
            return Decision("none", reason=f"butuh {rsi_period + 1} candle, ada {len(closes)}")
        if mode == "bb-rsi-confirm":
            side = UP if (close > upper and value >= high) else DOWN if (close < lower and value <= low) else None
        elif mode == "bb-rsi-fade":
            side = DOWN if (close > upper and value >= high) else UP if (close < lower and value <= low) else None
        elif mode == "bb-rsi-early":
            side = UP if (close > upper and value < high) else DOWN if (close < lower and value > low) else None
        else:  # rsi-band-rev: ekstrem ganda lalu berharap pembalikan
            side = UP if (value <= low and close <= lower) else DOWN if (value >= high and close >= upper) else None
        if side is None:
            return Decision("none", reason=f"RSI {value:.1f} + band belum cocok", **base)
        decision = _apply_odds(side, ask_for, max_entry_price, base, min_entry_price)
        return replace(decision, reason=f"RSI {value:.1f} · {decision.reason}")

    if mode in TREND_MODES:
        if mode == "ema-cross":
            fast = max(2, period // 2)
            fast_value, slow_value = ema(closes, fast), ema(closes, period)
            if fast_value is None or slow_value is None:
                return Decision("none", reason=f"butuh {period} candle, ada {len(closes)}")
            side = UP if fast_value > slow_value else DOWN
        else:  # roc-mom
            value = roc(closes, period)
            if value is None or value == 0:
                return Decision("none", reason="ROC belum tersedia / nol", **base)
            side = UP if value > 0 else DOWN
        return _apply_odds(side, ask_for, max_entry_price, base, min_entry_price)

    if bands is None:
        return Decision("none", reason=f"butuh {period} candle, ada {len(closes)}")
    mid, upper, lower = bands

    if close > upper:
        raw = UP
    elif close < lower:
        raw = DOWN
    else:
        return Decision("none", reason="harga masih di dalam band", **base)

    side = raw if mode == "breakout" else (DOWN if raw == UP else UP)
    return _apply_odds(side, ask_for, max_entry_price, base, min_entry_price)
