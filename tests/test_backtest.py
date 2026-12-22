"""Unit test komponen backtest (tanpa network)."""

import os
import tempfile
import unittest

from btc_updown.backtest import (
    MarketData,
    Variant,
    _load_cache,
    _save_cache,
    iter_candidates,
    simulate,
)
from btc_updown.models import Candle


def ramp(n=39, last=110.0, volume=1.0):
    """Harga datar lalu lonjakan terakhir - menembus upper Bollinger."""
    out = [Candle(i * 60, 100.0, 100.0, 100.0, 100.0, volume) for i in range(n - 1)]
    out.append(Candle((n - 1) * 60, 100.0, last, 100.0, last, volume))
    return out


class TestVolumeFilter(unittest.TestCase):
    def test_blocks_when_volume_is_average(self):
        variant = Variant("v", 20, 2.0, "bb-vol", 1.01, vol_mult=2.0)
        self.assertEqual(list(iter_candidates(ramp(), variant)), [])

    def test_allows_high_volume_candle(self):
        candles = ramp()
        last = candles[-1]
        candles[-1] = Candle(last.ts, last.open, last.high, last.low, last.close, 100.0)
        variant = Variant("v", 20, 2.0, "bb-vol", 1.01, vol_mult=2.0)
        self.assertTrue(list(iter_candidates(candles, variant)))


class TestWidthRegime(unittest.TestCase):
    def test_narrow_filter_blocks_wide_bands(self):
        # spike -> lebar BB ~8.7% dari harga
        variant = Variant("n", 20, 2.0, "bb-width", 1.01, width_min=0, width_max=5)
        self.assertEqual(list(iter_candidates(ramp(), variant)), [])

    def test_wide_filter_allows(self):
        variant = Variant("w", 20, 2.0, "bb-width", 1.01, width_min=5, width_max=999)
        self.assertTrue(list(iter_candidates(ramp(), variant)))


class TestCandlePatternVariants(unittest.TestCase):
    def _candles(self):
        # 5 candle awal datar (menutup market pertama), lalu engulfing bull
        out = [Candle(i * 60, 100.0, 100.2, 99.8, 100.0, 1.0) for i in range(5)]
        out.append(Candle(300, 100.0, 100.5, 96.5, 97.0, 1.0))   # bearish
        out.append(Candle(360, 96.5, 101.5, 96.0, 101.0, 1.0))  # engulfing bull
        return out

    def test_candle_pattern_candidate(self):
        variant = Variant("p", 20, 2.0, "candle-pattern", 0.60, pattern="engulfing-bull")
        found = list(iter_candidates(self._candles(), variant))
        self.assertTrue(found)
        _slug, candle, side, _bands = found[-1]
        self.assertEqual(candle.ts, 360)
        self.assertEqual(side, "Up")

    def test_entry_window_filter(self):
        candles = self._candles()
        # candle sinyal ts=360 berada di market start=300 -> sec_into=60 (lolos)
        inside = Variant("w", 20, 2.0, "candle-pattern", 0.60, pattern="engulfing-bull",
                          entry_min=60, entry_max=150)
        self.assertTrue(list(iter_candidates(candles, inside)))
        outside = Variant("w", 20, 2.0, "candle-pattern", 0.60, pattern="engulfing-bull",
                           entry_min=120, entry_max=150)
        self.assertEqual(list(iter_candidates(candles, outside)), [])

    def test_min_price_filter(self):
        candles = self._candles()
        slug = "btc-updown-5m-300"
        data = {slug: MarketData(slug, 300, 600, "Up", {"Up": [(360, 0.55)], "Down": [(360, 0.45)]})}
        variant = Variant("p", 20, 2.0, "candle-pattern", 0.60, pattern="engulfing-bull",
                          min_price=0.45)
        self.assertEqual(len(simulate(candles, data, variant, 10.0).trades), 1)

        cheap = {slug: MarketData(slug, 300, 600, "Up", {"Up": [(360, 0.40)], "Down": [(360, 0.60)]})}
        res = simulate(candles, cheap, variant, 10.0)
        self.assertEqual(res.trades, [])
        self.assertGreaterEqual(res.skips, 1)

    def test_candle_variants_cover_all_patterns(self):
        from btc_updown.backtest import candle_variants
        from btc_updown.patterns import PATTERN_DIRECTIONS

        variants = candle_variants()
        self.assertEqual(len(variants), 4 * len(PATTERN_DIRECTIONS))
        self.assertTrue(any(v.min_price == 0.45 and v.entry_min == 60 for v in variants))


class TestCache(unittest.TestCase):
    def test_roundtrip(self):
        data = {"m1": MarketData("m1", 0, 300, "Up", {"Up": [(0, 0.5), (60, 0.6)]})}
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "cache.json")
            _save_cache(path, data)
            loaded = _load_cache(path)
        self.assertIn("m1", loaded)
        self.assertEqual(loaded["m1"].resolved, "Up")
        self.assertEqual(loaded["m1"].history["Up"], [(0, 0.5), (60, 0.6)])

    def test_bad_cache_is_ignored(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "cache.json")
            open(path, "w").write("bukan json")
            self.assertEqual(_load_cache(path), {})
            self.assertEqual(_load_cache(os.path.join(tmp, "missing.json")), {})


if __name__ == "__main__":
    unittest.main()
