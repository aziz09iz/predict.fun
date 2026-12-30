"""Aturan entry: sinyal teknis, pola candle, filter odds, dan filter global."""

from collections.abc import Callable
from dataclasses import dataclass, replace

from .indicators import (
    adx,
    atr,
    bollinger,
    cci,
    cmf,
    donchian,
    ema,
    fisher,
    macd,
    mfi,
    obv_slope,
    roc,
    rsi,
    stochastic,
    vwap,
    williams_r,
)
from .models import DOWN, UP, Candle
from .patterns import PATTERN_DIRECTIONS, detect_pattern, resolve_pattern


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
    paper_only: bool = False  # true = tidak pernah dipakai akun live
    pattern: str = ""  # khusus mode "candle-pattern": nama pola (lihat patterns.py)
    entry_min_frac: float = 0.0  # filter fraksi window market (0..1)
    entry_max_frac: float = 1.0
    reverse: bool = False  # balik sisi sinyal (uji mean reversion)


@dataclass(frozen=True)
class EntryFilters:
    """Filter entry global (harga, jam UTC, dan posisi Bollinger untuk pola).

    Dibaca dari section ``trading`` di config.yaml dan dicek setelah sinyal
    strategi lolos. Semua default off supaya pemanggil library/test tetap
    berperilaku sama.
    """

    min_price: float = 0.0
    skip_price_min: float | None = None
    skip_price_max: float | None = None
    blocked_hours_utc: tuple[int, ...] = ()
    pattern_bb_pos_min: float | None = None
    pattern_bb_pos_max: float | None = None

    def check(
        self,
        *,
        ask: float,
        hour_utc: int,
        mode: str,
        close: float | None = None,
        mid: float | None = None,
        upper: float | None = None,
        lower: float | None = None,
    ) -> str:
        """Kembalikan alasan skip, atau string kosong kalau entry boleh."""
        if ask < self.min_price:
            return f"odds {ask:.2f} < batas bawah {self.min_price:.2f}"
        if (
            self.skip_price_min is not None
            and self.skip_price_max is not None
            and self.skip_price_min <= ask < self.skip_price_max
        ):
            return (
                f"odds {ask:.2f} di zona rugi "
                f"{self.skip_price_min:.2f}-{self.skip_price_max:.2f}"
            )
        if hour_utc in self.blocked_hours_utc:
            return f"jam {hour_utc:02d}:00 UTC diblokir"
        if (
            mode == "candle-pattern"
            and self.pattern_bb_pos_min is not None
            and self.pattern_bb_pos_max is not None
            and close is not None
            and mid is not None
            and upper is not None
            and lower is not None
            and upper != lower
        ):
            bb_pos = (close - mid) / (upper - lower)
            if self.pattern_bb_pos_min <= bb_pos < self.pattern_bb_pos_max:
                return (
                    f"pola di bb_pos {bb_pos:+.2f} "
                    f"(zona {self.pattern_bb_pos_min:+.2f}..{self.pattern_bb_pos_max:+.2f})"
                )
        return ""

    def label(self) -> str:
        """Ringkasan singkat untuk log/status."""
        parts = []
        if self.min_price > 0:
            parts.append(f"odds >= {self.min_price:.2f}")
        if self.skip_price_min is not None and self.skip_price_max is not None:
            parts.append(f"skip {self.skip_price_min:.2f}-{self.skip_price_max:.2f}")
        if self.blocked_hours_utc:
            parts.append(
                "skip jam "
                + ",".join(f"{h:02d}" for h in self.blocked_hours_utc)
                + " UTC (WIB +7)"
            )
        if self.pattern_bb_pos_min is not None and self.pattern_bb_pos_max is not None:
            parts.append(
                f"pola bb_pos {self.pattern_bb_pos_min:+.2f}..{self.pattern_bb_pos_max:+.2f}"
            )
        return " · ".join(parts) if parts else "tanpa filter tambahan"


MODES = (
    "breakout", "reversal", "always-up", "always-down", "follow", "fade",
    "rsi-reversal", "rsi-momentum", "rsi-dip",
    "bb-rsi-confirm", "bb-rsi-fade", "bb-rsi-early", "rsi-band-rev",
    "ema-cross", "roc-mom", "favorite", "rsi14-down", "candle-pattern",
    "stoch-momentum", "stoch-reversal", "macd-cross", "williams-rev", "cci-rev",
    "ensemble", "streak-follow", "streak-fade",
    "donchian-break", "keltner-break", "adx-trend", "obv-trend",
    "mfi-momentum", "mfi-reversal", "cmf-trend", "fisher-cross",
    "squeeze-break", "vwap-trend", "longshot-buy", "favorite-buy",
    "macd-rsi", "macd-stoch", "macd-zero",
)
ALWAYS_MODES = {"always-up", "always-down", "follow", "fade"}
RSI_MODES = {"rsi-reversal", "rsi-momentum"}
STOCH_MODES = {"stoch-momentum", "stoch-reversal"}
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
    highs=None,
    lows=None,
    volumes=None,
    opens=None,
    timestamps=None,
    reverse: bool = False,
) -> Decision:
    """Evaluasi candle 1m yang sudah closed.

    ``closes`` boleh berupa daftar harga close (float) atau daftar
    :class:`Candle` lengkap OHLC (dibutuhkan untuk mode ``candle-pattern``).
    Untuk mode yang butuh high/low/volume, data diambil dari ``Candle`` atau
    parameter ``highs``/``lows``/``volumes`` (default: tinggi=rendah=close).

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
    raw_candles = None
    if isinstance(items[0], Candle):
        raw_candles = items
        closes = [c.close for c in items]
        highs = [c.high for c in items] if highs is None else list(highs)
        lows = [c.low for c in items] if lows is None else list(lows)
        volumes = [c.volume for c in items] if volumes is None else list(volumes)
        opens = [c.open for c in items] if opens is None else list(opens)
        timestamps = [c.ts for c in items] if timestamps is None else list(timestamps)
    else:
        closes = items
        highs = list(highs) if highs is not None else closes
        lows = list(lows) if lows is not None else closes
        volumes = list(volumes) if volumes is not None else []
        opens = list(opens) if opens is not None else None
        timestamps = list(timestamps) if timestamps is not None else None

    close = closes[-1]
    bands = bollinger(closes, period, mult)
    base = dict(
        close=close,
        mid=bands[0] if bands else None,
        upper=bands[1] if bands else None,
        lower=bands[2] if bands else None,
    )

    if mode == CANDLE_MODE:
        canonical = resolve_pattern(pattern)
        if canonical not in PATTERN_DIRECTIONS:
            return Decision(
                "none", reason=f"pola candle tidak dikenal: {pattern!r}", **base
            )
        if raw_candles is None:
            # Dukung pemanggil yang mengirim array OHLC mentah (mis. backtest).
            if opens is not None and timestamps is not None:
                raw_candles = [
                    Candle(ts, o, h, lo, c, v)
                    for ts, o, h, lo, c, v in zip(
                        timestamps, opens, highs, lows, closes, volumes or [0.0] * len(closes)
                    )
                ]
            else:
                return Decision("none", reason="mode pola candle butuh data OHLC", **base)
        if not detect_pattern(raw_candles, canonical):
            return Decision("none", reason=f"pola {pattern} belum muncul", **base)
        side = PATTERN_DIRECTIONS[canonical]
        if reverse:
            side = DOWN if side == UP else UP
        decision = _apply_odds(side, ask_for, max_entry_price, base, min_entry_price)
        tag = f"{pattern}{' (lawan)' if reverse else ''}"
        return replace(decision, reason=f"pola {tag} · {decision.reason}")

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

    if mode in STOCH_MODES:
        value = stochastic(highs, lows, closes, period)
        if value is None:
            return Decision("none", reason=f"butuh {period + 2} candle, ada {len(closes)}")
        k, _d = value
        if k <= low:
            side = DOWN if mode == "stoch-momentum" else UP
        elif k >= high:
            side = UP if mode == "stoch-momentum" else DOWN
        else:
            return Decision("none", close=close, reason=f"Stoch %K {k:.1f} netral")
        decision = _apply_odds(side, ask_for, max_entry_price, base, min_entry_price)
        return replace(decision, reason=f"Stoch %K {k:.1f} · {decision.reason}")

    if mode == "macd-cross":
        value = macd(closes, max(2, period // 2), period, max(2, period // 4))
        if value is None:
            return Decision("none", reason="butuh candle lebih banyak untuk MACD")
        _line, _signal, hist = value
        side = UP if hist > 0 else DOWN
        decision = _apply_odds(side, ask_for, max_entry_price, base, min_entry_price)
        return replace(decision, reason=f"MACD hist {hist:+.4f} · {decision.reason}")

    if mode == "williams-rev":
        value = williams_r(highs, lows, closes, period)
        if value is None:
            return Decision("none", reason=f"butuh {period} candle, ada {len(closes)}")
        if value <= -(100 - low):
            side = UP
        elif value >= -high:
            side = DOWN
        else:
            return Decision("none", close=close, reason=f"%R {value:.1f} netral")
        decision = _apply_odds(side, ask_for, max_entry_price, base, min_entry_price)
        return replace(decision, reason=f"%R {value:.1f} · {decision.reason}")

    if mode == "cci-rev":
        value = cci(highs, lows, closes, period)
        if value is None:
            return Decision("none", reason=f"butuh {period} candle, ada {len(closes)}")
        if value <= -100:
            side = UP
        elif value >= 100:
            side = DOWN
        else:
            return Decision("none", close=close, reason=f"CCI {value:.1f} netral")
        decision = _apply_odds(side, ask_for, max_entry_price, base, min_entry_price)
        return replace(decision, reason=f"CCI {value:.1f} · {decision.reason}")

    if mode in ("macd-rsi", "macd-stoch", "macd-zero"):
        mv = macd(closes, max(2, period // 2), period, max(2, period // 4))
        if mv is None:
            return Decision("none", reason="butuh candle lebih banyak untuk MACD", **base)
        _line, _sig, hist = mv
        if mode == "macd-zero":
            side = UP if mv[0] > 0 else DOWN
        else:
            if mode == "macd-rsi":
                confirm = rsi(closes, rsi_period)
            else:
                stoch = stochastic(highs, lows, closes, rsi_period)
                confirm = stoch[0] if stoch is not None else None
            if confirm is None:
                return Decision("none", reason="konfirmasi belum siap", **base)
            ok_up, ok_down = confirm >= high, confirm <= low
            if hist > 0 and ok_up:
                side = UP
            elif hist < 0 and ok_down:
                side = DOWN
            else:
                return Decision("none", reason=f"MACD {hist:+.3f} tanpa konfirmasi", **base)
        decision = _apply_odds(side, ask_for, max_entry_price, base, min_entry_price)
        return replace(decision, reason=f"MACD hist {hist:+.3f} · {decision.reason}")

    if mode == "squeeze-break":
        bands = bollinger(closes, period, mult)
        band = atr(highs, lows, closes, period)
        if bands is None or band is None:
            return Decision("none", reason=f"butuh {period + 1} candle", **base)
        _mid, upper, lower = bands
        if (upper - lower) < 2 * mult * band:
            return Decision("none", reason="squeeze - tunggu ekspansi", **base)
        if close > upper:
            side = UP
        elif close < lower:
            side = DOWN
        else:
            return Decision("none", reason="belum menembus band", **base)
        decision = _apply_odds(side, ask_for, max_entry_price, base, min_entry_price)
        return replace(decision, reason=f"ekspansi ATR {band:.2f} · {decision.reason}")

    if mode == "vwap-trend":
        value = vwap(closes, volumes, period)
        if value is None:
            return Decision("none", reason="butuh volume/candle lebih banyak", **base)
        decision = _apply_odds(UP if close > value else DOWN, ask_for, max_entry_price, base, min_entry_price)
        return replace(decision, reason=f"VWAP {value:.2f} · {decision.reason}")

    if mode in ("longshot-buy", "favorite-buy"):
        ask_up, ask_down = ask_for(UP), ask_for(DOWN)
        if ask_up is None or ask_down is None:
            return Decision("none", reason="odds tidak tersedia", **base)
        if mode == "longshot-buy":
            pick = UP if ask_up <= low else DOWN if ask_down <= low else None
            label = "longshot"
        else:
            pick = UP if ask_up >= high else DOWN if ask_down >= high else None
            label = "favorit"
        if pick is None:
            return Decision("none", reason=f"tidak ada {label} ekstrem", **base)
        decision = _apply_odds(pick, ask_for, max_entry_price, base, min_entry_price)
        return replace(decision, reason=f"{label} · {decision.reason}")

    if mode in ("mfi-momentum", "mfi-reversal"):
        value = mfi(highs, lows, closes, volumes, period)
        if value is None:
            return Decision("none", reason="butuh volume/candle lebih banyak", **base)
        if value <= low:
            raw = UP
        elif value >= high:
            raw = DOWN
        else:
            return Decision("none", close=close, reason=f"MFI {value:.1f} netral")
        side = raw if mode == "mfi-reversal" else (DOWN if raw == UP else UP)
        decision = _apply_odds(side, ask_for, max_entry_price, base, min_entry_price)
        return replace(decision, reason=f"MFI {value:.1f} · {decision.reason}")

    if mode == "cmf-trend":
        value = cmf(highs, lows, closes, volumes, period)
        if value is None:
            return Decision("none", reason="butuh volume/candle lebih banyak", **base)
        if value == 0:
            return Decision("none", close=close, reason="CMF nol", **base)
        decision = _apply_odds(UP if value > 0 else DOWN, ask_for, max_entry_price, base, min_entry_price)
        return replace(decision, reason=f"CMF {value:+.3f} · {decision.reason}")

    if mode == "fisher-cross":
        value = fisher(highs, lows, closes, period)
        if value is None:
            return Decision("none", reason=f"butuh {period} candle", **base)
        current, previous = value
        side = UP if current > previous else DOWN
        decision = _apply_odds(side, ask_for, max_entry_price, base, min_entry_price)
        return replace(decision, reason=f"Fisher {current:+.2f} · {decision.reason}")

    if mode == "donchian-break":
        channel = donchian(highs, lows, period)
        if channel is None:
            return Decision("none", reason=f"butuh {period + 1} candle", **base)
        upper, lower = channel
        if close > upper:
            side = UP
        elif close < lower:
            side = DOWN
        else:
            return Decision("none", close=close, reason="di dalam channel Donchian")
        decision = _apply_odds(side, ask_for, max_entry_price, base, min_entry_price)
        return replace(decision, reason=f"Donchian {lower:.2f}-{upper:.2f} · {decision.reason}")

    if mode == "keltner-break":
        mid = ema(closes, period)
        band = atr(highs, lows, closes, period)
        if mid is None or band is None:
            return Decision("none", reason=f"butuh {period + 1} candle", **base)
        if close > mid + mult * band:
            side = UP
        elif close < mid - mult * band:
            side = DOWN
        else:
            return Decision("none", close=close, reason="di dalam Keltner")
        decision = _apply_odds(side, ask_for, max_entry_price, base, min_entry_price)
        return replace(decision, reason=f"ATR {band:.2f} · {decision.reason}")

    if mode == "adx-trend":
        value = adx(highs, lows, closes, period)
        if value is None:
            return Decision("none", reason=f"butuh {2 * period + 1} candle", **base)
        strength, di_plus, di_minus = value
        if strength < low:  # low = ambang ADX minimum
            return Decision("none", close=close, reason=f"ADX {strength:.1f} lemah")
        side = UP if di_plus > di_minus else DOWN
        decision = _apply_odds(side, ask_for, max_entry_price, base, min_entry_price)
        return replace(
            decision, reason=f"ADX {strength:.1f} DI+{di_plus:.0f}/DI-{di_minus:.0f} · {decision.reason}"
        )

    if mode == "obv-trend":
        slope = obv_slope(closes, volumes, period)
        if slope is None:
            return Decision("none", reason="volume belum tersedia", **base)
        if slope == 0:
            return Decision("none", close=close, reason="OBV datar", **base)
        side = UP if slope > 0 else DOWN
        decision = _apply_odds(side, ask_for, max_entry_price, base, min_entry_price)
        return replace(decision, reason=f"OBV {slope:+.0f} · {decision.reason}")

    if mode == "ensemble":
        rv = rsi(closes, rsi_period)
        mv = macd(closes, max(2, period // 2), period, max(2, period // 4))
        sv = stochastic(highs, lows, closes, period)
        if rv is None or mv is None or sv is None:
            return Decision("none", reason="indikator ensemble belum siap", **base)
        k, hist = sv[0], mv[2]
        up_votes = int(rv >= high) + int(hist > 0) + int(k >= high)
        down_votes = int(rv <= low) + int(hist < 0) + int(k <= low)
        if up_votes >= 2:
            side = UP
        elif down_votes >= 2:
            side = DOWN
        else:
            return Decision("none", reason=f"ensemble netral (U{up_votes}/D{down_votes})", **base)
        decision = _apply_odds(side, ask_for, max_entry_price, base, min_entry_price)
        return replace(decision, reason=f"ensemble U{up_votes}/D{down_votes} · {decision.reason}")

    if mode in ("streak-follow", "streak-fade"):
        streak = 0
        for i in range(len(closes) - 1, 0, -1):
            if closes[i] > closes[i - 1]:
                direction = 1
            elif closes[i] < closes[i - 1]:
                direction = -1
            else:
                break
            if streak and (streak > 0) != (direction > 0):
                break
            streak += direction
        if abs(streak) < period:
            return Decision("none", reason=f"streak {streak:+d} < {period}", **base)
        rising = streak > 0
        if mode == "streak-follow":
            side = UP if rising else DOWN
        else:
            side = DOWN if rising else UP
        decision = _apply_odds(side, ask_for, max_entry_price, base, min_entry_price)
        return replace(decision, reason=f"streak {streak:+d} · {decision.reason}")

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
