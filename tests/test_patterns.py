"""Unit test detektor pola candle (tanpa network)."""

import unittest

from btc_updown.models import DOWN, UP
from btc_updown.patterns import (
    PATTERN_DIRECTIONS,
    PATTERN_LABELS,
    detect_pattern,
    detect_patterns,
)
from btc_updown.models import Candle


def c(o, h, l, cl, ts=0):
    return Candle(ts, o, h, l, cl, 1.0)


# Candle referensi
BEAR = c(100, 100.5, 95, 96)       # bearish besar
BULL = c(96, 100.5, 95.5, 100)     # bullish besar


class TestPatternRegistry(unittest.TestCase):
    def test_every_pattern_has_label_and_direction(self):
        self.assertEqual(set(PATTERN_DIRECTIONS), set(PATTERN_LABELS))
        self.assertTrue(all(v in (UP, DOWN) for v in PATTERN_DIRECTIONS.values()))

    def test_unknown_pattern_is_false(self):
        self.assertFalse(detect_pattern([BEAR, BULL], "tidak-ada"))
        self.assertFalse(detect_pattern([], "hammer"))


class TestBullishPatterns(unittest.TestCase):
    def test_hammer(self):
        hammer = c(96, 96.2, 92, 95.5)
        self.assertTrue(detect_pattern([BEAR, hammer], "hammer"))
        # tanpa konteks candle turun -> tidak dianggap hammer reversal
        self.assertFalse(detect_pattern([BULL, hammer], "hammer"))

    def test_inverted_hammer(self):
        inv = c(96, 100, 95.8, 96.2)
        self.assertTrue(detect_pattern([BEAR, inv], "inverted-hammer"))

    def test_dragonfly_doji(self):
        df = c(95, 95.05, 91, 95.02)
        self.assertTrue(detect_pattern([BEAR, df], "dragonfly-doji"))

    def test_engulfing_bull(self):
        prev = c(100, 100.5, 96, 97)
        curr = c(96.5, 101.5, 96, 101)
        self.assertTrue(detect_pattern([prev, curr], "engulfing-bull"))
        # body tidak menelan body sebelumnya
        small = c(97.5, 98.5, 97, 98)
        self.assertFalse(detect_pattern([prev, small], "engulfing-bull"))

    def test_piercing(self):
        prev = c(100, 100.5, 95, 96)
        curr = c(95.5, 99, 95.2, 98.5)
        self.assertTrue(detect_pattern([prev, curr], "piercing"))

    def test_harami_bull(self):
        prev = c(100, 100.5, 95, 96)
        curr = c(96.5, 98.5, 96.2, 98)
        self.assertTrue(detect_pattern([prev, curr], "harami-bull"))

    def test_morning_star(self):
        first = c(100, 100.5, 94, 95)
        middle = c(94.5, 95, 94, 94.5)
        last = c(95, 99, 94.8, 98.5)
        self.assertTrue(detect_pattern([first, middle, last], "morning-star"))

    def test_three_white_soldiers(self):
        trio = [
            c(95, 97.2, 94.9, 97),
            c(96.5, 99.2, 96.4, 99),
            c(98.5, 101.2, 98.4, 101),
        ]
        self.assertTrue(detect_pattern(trio, "three-white-soldiers"))

    def test_marubozu_bull(self):
        m = c(95, 100.1, 94.95, 100)
        self.assertTrue(detect_pattern([m], "marubozu-bull"))

    def test_tweezer_bottom(self):
        prev = c(100, 100.5, 95, 96)
        curr = c(96, 98.5, 95, 98)
        self.assertTrue(detect_pattern([prev, curr], "tweezer-bottom"))


class TestBearishPatterns(unittest.TestCase):
    def test_shooting_star(self):
        star = c(100, 105, 99.8, 100.2)
        self.assertTrue(detect_pattern([BULL, star], "shooting-star"))

    def test_hanging_man(self):
        man = c(100, 100.2, 96, 99.5)
        self.assertTrue(detect_pattern([BULL, man], "hanging-man"))

    def test_gravestone_doji(self):
        gd = c(100, 104, 99.95, 100.02)
        self.assertTrue(detect_pattern([BULL, gd], "gravestone-doji"))

    def test_engulfing_bear(self):
        prev = c(96, 100, 95.5, 99)
        curr = c(99.5, 100, 94.5, 95)
        self.assertTrue(detect_pattern([prev, curr], "engulfing-bear"))

    def test_dark_cloud_cover(self):
        prev = c(96, 100.5, 95.5, 100)
        curr = c(100.5, 100.8, 96.8, 97)
        self.assertTrue(detect_pattern([prev, curr], "dark-cloud-cover"))

    def test_harami_bear(self):
        prev = c(96, 100.5, 95.5, 100)
        curr = c(99.5, 99.8, 97, 97.5)
        self.assertTrue(detect_pattern([prev, curr], "harami-bear"))

    def test_evening_star(self):
        first = c(95, 100, 94.5, 100)
        middle = c(100.5, 101, 100, 100.5)
        last = c(100, 100.2, 95.5, 96)
        self.assertTrue(detect_pattern([first, middle, last], "evening-star"))

    def test_three_black_crows(self):
        trio = [
            c(101, 101.1, 98.8, 99),
            c(99.5, 99.6, 96.8, 97),
            c(97.5, 97.6, 94.8, 95),
        ]
        self.assertTrue(detect_pattern(trio, "three-black-crows"))

    def test_marubozu_bear(self):
        m = c(100, 100.05, 95, 95)
        self.assertTrue(detect_pattern([m], "marubozu-bear"))

    def test_tweezer_top(self):
        prev = c(96, 100, 95.5, 100)
        curr = c(99, 100, 96.5, 97)
        self.assertTrue(detect_pattern([prev, curr], "tweezer-top"))


class TestDetectPatterns(unittest.TestCase):
    def test_returns_all_matching(self):
        flat = [c(100, 100, 100, 100)] * 3
        self.assertEqual(detect_patterns(flat), [])

        # marubozu bear sekaligus? buat candle bearish tegas, hanya marubozu-bear
        names = detect_patterns([c(100, 100.05, 95, 95)])
        self.assertIn("marubozu-bear", names)
        self.assertNotIn("marubozu-bull", names)
        self.assertNotIn("hammer", names)


if __name__ == "__main__":
    unittest.main()
