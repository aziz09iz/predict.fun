"""Unit test parsing data WebSocket (tanpa koneksi jaringan)."""

import json
import unittest

from btc_updown.feeds.price import CandleStore, parse_binance_kline
from btc_updown.models import Candle


class TestBinanceKline(unittest.TestCase):
    def test_parse(self):
        raw = json.dumps(
            {
                "stream": "btcusdt@kline_1m",
                "data": {
                    "e": "kline",
                    "k": {
                        "t": 1796773500000,
                        "o": "47000.1",
                        "h": "47100",
                        "l": "46900",
                        "c": "47050.5",
                        "v": "12.3",
                        "s": "BTCUSDT",
                    },
                },
            }
        )
        c = parse_binance_kline(raw)
        self.assertEqual(c.ts, 1796773500)
        self.assertAlmostEqual(c.open, 47000.1)
        self.assertAlmostEqual(c.high, 47100.0)
        self.assertAlmostEqual(c.low, 46900.0)
        self.assertAlmostEqual(c.close, 47050.5)
        self.assertAlmostEqual(c.volume, 12.3)

    def test_invalid_messages(self):
        self.assertIsNone(parse_binance_kline("bukan json"))
        self.assertIsNone(parse_binance_kline(json.dumps({"data": {}})))
        self.assertIsNone(
            parse_binance_kline(json.dumps({"data": {"k": {"t": 1, "c": "1", "s": "ETHUSDT"}}}))
        )
        self.assertIsNone(parse_binance_kline(json.dumps({"data": {"k": {"t": 1}}})))


class TestCandleStore(unittest.TestCase):
    def test_upsert_and_replace(self):
        store = CandleStore()
        store.upsert(Candle(2, 1, 2, 1, 2))
        store.upsert(Candle(1, 1, 2, 1, 2))
        store.upsert(Candle(2, 1, 3, 1, 3))  # update candle yang sama
        self.assertEqual([c.ts for c in store.all()], [1, 2])
        self.assertEqual(store.all()[-1].close, 3.0)
        self.assertGreater(store.last_update, 0)

        store.replace([Candle(10, 1, 1, 1, 1)])
        self.assertEqual([c.ts for c in store.all()], [10])
        self.assertEqual(store.all(limit=0)[0].ts, 10)


if __name__ == "__main__":
    unittest.main()
