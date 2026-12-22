"""Detektor pola candle klasik (OHLC 1 menit) untuk market BTC Up/Down 5m.

Setiap pola langsung menentukan sisi:
- pola bullish  -> ``Up``
- pola bearish  -> ``Down``

Pola dihitung dari candle 1m yang sudah closed. Nama pola dipakai di
``config.yaml`` (``mode: candle-pattern`` + ``pattern: <nama>``), di backtest
(``--preset candle``), dan di ``/strategy``.
"""

from .models import DOWN, UP

# -- daftar pola: nama -> sisi --------------------------------------------
PATTERN_DIRECTIONS: dict[str, str] = {
    # Bullish (-> UP)
    "hammer": UP,
    "inverted-hammer": UP,
    "dragonfly-doji": UP,
    "engulfing-bull": UP,
    "piercing": UP,
    "harami-bull": UP,
    "morning-star": UP,
    "three-white-soldiers": UP,
    "marubozu-bull": UP,
    "tweezer-bottom": UP,
    # Bearish (-> DOWN)
    "shooting-star": DOWN,
    "hanging-man": DOWN,
    "gravestone-doji": DOWN,
    "engulfing-bear": DOWN,
    "dark-cloud-cover": DOWN,
    "harami-bear": DOWN,
    "evening-star": DOWN,
    "three-black-crows": DOWN,
    "marubozu-bear": DOWN,
    "tweezer-top": DOWN,
}

PATTERN_LABELS: dict[str, str] = {
    "hammer": "Hammer (reversal naik setelah candle turun)",
    "inverted-hammer": "Inverted Hammer",
    "dragonfly-doji": "Dragonfly Doji",
    "engulfing-bull": "Bullish Engulfing",
    "piercing": "Piercing Line",
    "harami-bull": "Bullish Harami",
    "morning-star": "Morning Star",
    "three-white-soldiers": "Three White Soldiers",
    "marubozu-bull": "Bullish Marubozu",
    "tweezer-bottom": "Tweezer Bottom",
    "shooting-star": "Shooting Star (reversal turun setelah candle naik)",
    "hanging-man": "Hanging Man",
    "gravestone-doji": "Gravestone Doji",
    "engulfing-bear": "Bearish Engulfing",
    "dark-cloud-cover": "Dark Cloud Cover",
    "harami-bear": "Bearish Harami",
    "evening-star": "Evening Star",
    "three-black-crows": "Three Black Crows",
    "marubozu-bear": "Bearish Marubozu",
    "tweezer-top": "Tweezer Top",
}


# -- komponen candle --------------------------------------------------------
def _parts(candle):
    """(body, range, upper_wick, lower_wick)."""
    body = abs(candle.close - candle.open)
    rng = candle.high - candle.low
    upper = candle.high - max(candle.open, candle.close)
    lower = min(candle.open, candle.close) - candle.low
    return body, rng, upper, lower


def _is_bull(candle) -> bool:
    return candle.close > candle.open


def _is_bear(candle) -> bool:
    return candle.close < candle.open


def _hammer_shape(c) -> bool:
    body, rng, upper, lower = _parts(c)
    return rng > 0 and body > 0 and lower >= 2 * body and lower >= 0.5 * rng and upper <= 0.2 * rng


def _inverted_shape(c) -> bool:
    body, rng, upper, lower = _parts(c)
    return rng > 0 and body > 0 and upper >= 2 * body and upper >= 0.5 * rng and lower <= 0.2 * rng


def _dragonfly_shape(c) -> bool:
    body, rng, upper, lower = _parts(c)
    return rng > 0 and body <= 0.1 * rng and lower >= 0.6 * rng and upper <= 0.1 * rng


def _gravestone_shape(c) -> bool:
    body, rng, upper, lower = _parts(c)
    return rng > 0 and body <= 0.1 * rng and upper >= 0.6 * rng and lower <= 0.1 * rng


def _marubozu_shape(c, bullish: bool) -> bool:
    body, rng, upper, lower = _parts(c)
    direction = _is_bull(c) if bullish else _is_bear(c)
    return rng > 0 and direction and body >= 0.8 * rng and upper <= 0.1 * rng and lower <= 0.1 * rng


def _mid_body(c) -> float:
    return (c.open + c.close) / 2.0


# -- pola 1 candle (+ konteks candle sebelumnya) ---------------------------
def _hammer(candles) -> bool:
    return len(candles) >= 2 and _is_bear(candles[-2]) and _hammer_shape(candles[-1])


def _inverted_hammer(candles) -> bool:
    return len(candles) >= 2 and _is_bear(candles[-2]) and _inverted_shape(candles[-1])


def _dragonfly_doji(candles) -> bool:
    return len(candles) >= 2 and _is_bear(candles[-2]) and _dragonfly_shape(candles[-1])


def _shooting_star(candles) -> bool:
    return len(candles) >= 2 and _is_bull(candles[-2]) and _inverted_shape(candles[-1])


def _hanging_man(candles) -> bool:
    return len(candles) >= 2 and _is_bull(candles[-2]) and _hammer_shape(candles[-1])


def _gravestone_doji(candles) -> bool:
    return len(candles) >= 2 and _is_bull(candles[-2]) and _gravestone_shape(candles[-1])


def _marubozu_bull(candles) -> bool:
    return len(candles) >= 1 and _marubozu_shape(candles[-1], True)


def _marubozu_bear(candles) -> bool:
    return len(candles) >= 1 and _marubozu_shape(candles[-1], False)


# -- pola 2 candle ---------------------------------------------------------
def _engulfing_bull(candles) -> bool:
    if len(candles) < 2:
        return False
    prev, curr = candles[-2], candles[-1]
    if not (_is_bear(prev) and _is_bull(curr)):
        return False
    prev_body, curr_body = abs(prev.close - prev.open), abs(curr.close - curr.open)
    return curr.open <= prev.close and curr.close >= prev.open and curr_body > prev_body


def _engulfing_bear(candles) -> bool:
    if len(candles) < 2:
        return False
    prev, curr = candles[-2], candles[-1]
    if not (_is_bull(prev) and _is_bear(curr)):
        return False
    prev_body, curr_body = abs(prev.close - prev.open), abs(curr.close - curr.open)
    return curr.open >= prev.close and curr.close <= prev.open and curr_body > prev_body


def _piercing(candles) -> bool:
    if len(candles) < 2:
        return False
    prev, curr = candles[-2], candles[-1]
    return (
        _is_bear(prev)
        and _is_bull(curr)
        and curr.open < prev.close
        and _mid_body(prev) < curr.close < prev.open
    )


def _dark_cloud_cover(candles) -> bool:
    if len(candles) < 2:
        return False
    prev, curr = candles[-2], candles[-1]
    return (
        _is_bull(prev)
        and _is_bear(curr)
        and curr.open > prev.close
        and prev.open < curr.close < _mid_body(prev)
    )


def _harami_bull(candles) -> bool:
    if len(candles) < 2:
        return False
    prev, curr = candles[-2], candles[-1]
    if not (_is_bear(prev) and _is_bull(curr)):
        return False
    prev_body, curr_body = abs(prev.close - prev.open), abs(curr.close - curr.open)
    return (
        prev_body > 0
        and curr_body > 0
        and curr_body <= 0.7 * prev_body
        and curr.open >= prev.close
        and curr.close <= prev.open
    )


def _harami_bear(candles) -> bool:
    if len(candles) < 2:
        return False
    prev, curr = candles[-2], candles[-1]
    if not (_is_bull(prev) and _is_bear(curr)):
        return False
    prev_body, curr_body = abs(prev.close - prev.open), abs(curr.close - curr.open)
    return (
        prev_body > 0
        and curr_body > 0
        and curr_body <= 0.7 * prev_body
        and curr.open <= prev.close
        and curr.close >= prev.open
    )


def _tweezer_bottom(candles) -> bool:
    if len(candles) < 2:
        return False
    prev, curr = candles[-2], candles[-1]
    if not (_is_bear(prev) and _is_bull(curr)):
        return False
    prev_rng, curr_rng = _parts(prev)[1], _parts(curr)[1]
    tolerance = 0.1 * max(prev_rng, curr_rng)
    return curr.close > prev.close and abs(prev.low - curr.low) <= tolerance


def _tweezer_top(candles) -> bool:
    if len(candles) < 2:
        return False
    prev, curr = candles[-2], candles[-1]
    if not (_is_bull(prev) and _is_bear(curr)):
        return False
    prev_rng, curr_rng = _parts(prev)[1], _parts(curr)[1]
    tolerance = 0.1 * max(prev_rng, curr_rng)
    return curr.close < prev.close and abs(prev.high - curr.high) <= tolerance


# -- pola 3 candle ---------------------------------------------------------
def _morning_star(candles) -> bool:
    if len(candles) < 3:
        return False
    first, middle, last = candles[-3], candles[-2], candles[-1]
    first_body, middle_body = _parts(first)[0], _parts(middle)[0]
    return (
        _is_bear(first)
        and first_body > 0
        and middle_body <= 0.5 * first_body
        and _is_bull(last)
        and last.close > _mid_body(first)
    )


def _evening_star(candles) -> bool:
    if len(candles) < 3:
        return False
    first, middle, last = candles[-3], candles[-2], candles[-1]
    first_body, middle_body = _parts(first)[0], _parts(middle)[0]
    return (
        _is_bull(first)
        and first_body > 0
        and middle_body <= 0.5 * first_body
        and _is_bear(last)
        and last.close < _mid_body(first)
    )


def _three_white_soldiers(candles) -> bool:
    if len(candles) < 3:
        return False
    c1, c2, c3 = candles[-3], candles[-2], candles[-1]
    if not all(_is_bull(c) for c in (c1, c2, c3)):
        return False
    if not (c2.close > c1.close and c3.close > c2.close):
        return False
    for c in (c1, c2, c3):
        body, rng, upper, _lower = _parts(c)
        if rng <= 0 or body < 0.5 * rng or upper > 0.2 * rng:
            return False
    return c1.open <= c2.open <= c1.close and c2.open <= c3.open <= c2.close


def _three_black_crows(candles) -> bool:
    if len(candles) < 3:
        return False
    c1, c2, c3 = candles[-3], candles[-2], candles[-1]
    if not all(_is_bear(c) for c in (c1, c2, c3)):
        return False
    if not (c2.close < c1.close and c3.close < c2.close):
        return False
    for c in (c1, c2, c3):
        body, rng, _upper, lower = _parts(c)
        if rng <= 0 or body < 0.5 * rng or lower > 0.2 * rng:
            return False
    return c1.close <= c2.open <= c1.open and c2.close <= c3.open <= c2.open


_DETECTORS = {
    "hammer": _hammer,
    "inverted-hammer": _inverted_hammer,
    "dragonfly-doji": _dragonfly_doji,
    "engulfing-bull": _engulfing_bull,
    "piercing": _piercing,
    "harami-bull": _harami_bull,
    "morning-star": _morning_star,
    "three-white-soldiers": _three_white_soldiers,
    "marubozu-bull": _marubozu_bull,
    "tweezer-bottom": _tweezer_bottom,
    "shooting-star": _shooting_star,
    "hanging-man": _hanging_man,
    "gravestone-doji": _gravestone_doji,
    "engulfing-bear": _engulfing_bear,
    "dark-cloud-cover": _dark_cloud_cover,
    "harami-bear": _harami_bear,
    "evening-star": _evening_star,
    "three-black-crows": _three_black_crows,
    "marubozu-bear": _marubozu_bear,
    "tweezer-top": _tweezer_top,
}


def detect_pattern(candles, name: str) -> bool:
    """True kalau candle terakhir membentuk pola ``name``."""
    detector = _DETECTORS.get(name)
    if detector is None or not candles:
        return False
    return bool(detector(candles))


def detect_patterns(candles) -> list[str]:
    """Semua pola yang cocok pada candle terakhir."""
    if not candles:
        return []
    return [name for name in PATTERN_DIRECTIONS if _DETECTORS[name](candles)]
