"""Test perekam bid/ask asli (quotes.py) dan backtest dengan quote asli."""

import contextlib
import io
import json
import sqlite3
import tempfile
import time
import unittest
from pathlib import Path

from btc_updown.backtest import QuoteBook, QuoteRow, Variant, bucket_report, load_quote_book, simulate
from btc_updown.bot import Bot, StrategyRuntime
from btc_updown.cli import MockFeed, MockOdds
from btc_updown.config import Config, load_config
from btc_updown.engine import PaperEngine
from btc_updown.models import Candle, Market
from btc_updown.quotes import MAX_ATTEMPTS, RESOLVE_DELAY, QuoteRecorder
from btc_updown.strategy import StrategySpec


class Clock:
    def __init__(self, now):
        self.now = now

    def __call__(self):
        return self.now


class FakeOdds:
    """Sumber quote tiruan: book_snapshot() seperti PredictOdds."""

    def __init__(self, bid=0.50, ask=0.55):
        self.bid, self.ask = bid, ask
        self.calls = []  # nilai levels yang diminta

    def book_snapshot(self, market, levels=5):
        self.calls.append(levels)
        return {
            "bid": self.bid, "ask": self.ask, "src": "ws",
            "bids": [[0.49, 40.0], [0.50, 25.0]][:levels], "asks": [[0.55, 30.0], [0.56, 80.0]][:levels],
            "bid_size": 25.0 if levels else None, "ask_size": 30.0 if levels else None,
        }


class RecordingOdds(MockOdds):
    """MockOdds + book_snapshot, untuk test integrasi Bot."""

    def book_snapshot(self, market, levels=5):
        return {"bid": 0.50, "ask": 0.55, "src": "rest", "bids": [], "asks": []}


def make_market(start, slug=None, end=None, resolved=None):
    return Market(
        slug=slug or f"btc-updown-5m-{start}",
        outcomes=["Up", "Down"],
        start_ts=start,
        end_ts=end or start + 300,
        active=True,
        resolved_outcome=resolved,
    )


class RecorderCase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.path = str(Path(self.tmp.name) / "nested" / "quotes.db")
        self.logs = []
        self.calls = []
        self.fetched = []

    def tearDown(self):
        self.tmp.cleanup()

    def recorder(self, odds=None, candles=None, now=1123, **kwargs):
        clock = Clock(now)
        self.clock = clock
        market = make_market(1000)
        self.odds = odds or FakeOdds()

        def market_fn(slug):
            self.fetched.append(slug)
            return self.resolved_market

        self.resolved_market = market
        rec = QuoteRecorder(
            self.path, self.odds, market_fn, lambda limit: candles or [], clock=clock,
            log=lambda *args: self.logs.append(args), **kwargs,
        )
        return rec, market

    def rows(self, sql="SELECT * FROM quotes"):
        db = sqlite3.connect(self.path)
        db.row_factory = sqlite3.Row
        try:
            return [dict(r) for r in db.execute(sql)]
        finally:
            db.close()

    def test_sample_writes_snapshot_after_candle_close(self):
        candle = Candle(1060, 100, 101, 99, 100)  # tutup 1120 = market.start + 120
        rec, market = self.recorder(candles=[candle], now=1123)
        self.assertTrue(rec.sample(market))
        rows = self.rows()
        self.assertEqual(len(rows), 1)
        row = rows[0]
        self.assertEqual((row["ts"], row["slug"], row["candle_ts"]), (1123, "btc-updown-5m-1000", 1060))
        self.assertEqual((row["yes_bid"], row["yes_ask"]), (0.50, 0.55))
        self.assertEqual((row["bid_size"], row["ask_size"]), (25.0, 30.0))
        self.assertEqual(row["src"], "ws")
        self.assertEqual(json.loads(row["levels"]), {"bids": [[0.49, 40.0], [0.50, 25.0]], "asks": [[0.55, 30.0], [0.56, 80.0]]})
        self.assertEqual(
            self.rows("SELECT slug, start_ts, end_ts, resolved FROM quote_markets"),
            [{"slug": "btc-updown-5m-1000", "start_ts": 1000, "end_ts": 1300, "resolved": None}],
        )
        self.assertEqual((rec.rows, rec.last_ts), (1, 1123.0))

    def test_full_snapshot_only_right_after_candle_close(self):
        inside = Candle(1060, 100, 101, 99, 100)      # tutup 1120
        previous = Candle(940, 100, 101, 99, 100)     # tutup 1000 = tepat saat market dibuka
        older = Candle(880, 100, 101, 99, 100)        # tutup 940, milik market sebelumnya
        rec, market = self.recorder(candles=[inside], now=1120 + 15)
        self.assertTrue(rec.sample(market))            # batas atas sample_seconds: snapshot lengkap
        self.clock.now = 1136
        self.assertTrue(rec.sample(market))            # setelahnya: snapshot ringan, tetap tiap tick
        rec.candles_fn = lambda limit: [older]
        self.clock.now = 1005
        self.assertFalse(rec.sample(market))           # candle milik market sebelumnya
        rec.candles_fn = lambda limit: [previous]
        self.assertTrue(rec.sample(market))            # candle yang tutup tepat saat market mulai
        rows = sorted(self.rows(), key=lambda r: r["ts"])
        self.assertEqual([(r["candle_ts"], r["ts"]) for r in rows], [(940, 1005), (1060, 1135), (1060, 1136)])
        self.assertEqual([r["levels"] is None for r in rows], [False, False, True])

    def test_light_row_carries_btc_price_without_order_book(self):
        rec, market = self.recorder(candles=[Candle(1060, 100, 101, 99, 100)], now=1140)
        rec.price_fn = lambda: 45123.5
        self.assertTrue(rec.sample(market))
        row = self.rows()[0]
        self.assertEqual((row["ts"], row["btc"], row["yes_ask"]), (1140, 45123.5, 0.55))
        self.assertIsNone(row["levels"])
        self.assertEqual((row["bid_size"], row["ask_size"]), (None, None))
        self.assertEqual(self.odds.calls, [0])         # order book tidak diminta untuk baris ringan

        def boom():
            raise RuntimeError("harga hilang")

        rec.price_fn = boom
        self.clock.now = 1141
        self.assertTrue(rec.sample(market))            # harga hilang tidak menghentikan rekaman
        self.assertIsNone(self.rows("SELECT btc FROM quotes WHERE ts = 1141")[0]["btc"])

    def test_old_schema_without_btc_column_is_migrated(self):
        Path(self.path).parent.mkdir(parents=True)
        db = sqlite3.connect(self.path)
        db.executescript(
            "CREATE TABLE quotes (ts INTEGER NOT NULL, slug TEXT NOT NULL, candle_ts INTEGER NOT NULL, "
            "yes_bid REAL, yes_ask REAL, bid_size REAL, ask_size REAL, src TEXT, levels TEXT, "
            "PRIMARY KEY (slug, candle_ts, ts)) WITHOUT ROWID;"
        )
        db.execute("INSERT INTO quotes VALUES (1123,'btc-updown-5m-1000',1060,0.50,0.55,25,30,'ws',NULL)")
        db.commit()
        db.close()
        rec, market = self.recorder(candles=[Candle(1060, 100, 101, 99, 100)], now=1124)
        rec.price_fn = lambda: 100.0
        self.assertTrue(rec.sample(market))
        self.assertEqual(
            [(r["ts"], r["btc"], r["yes_ask"]) for r in self.rows("SELECT ts, btc, yes_ask FROM quotes ORDER BY ts")],
            [(1123, None, 0.55), (1124, 100.0, 0.55)],
        )

    def test_same_second_is_not_duplicated(self):
        rec, market = self.recorder(candles=[Candle(1060, 100, 100, 100, 100)], now=1121)
        self.assertTrue(rec.sample(market))
        self.assertFalse(rec.sample(market))
        self.clock.now = 1122
        self.assertTrue(rec.sample(market))
        self.assertEqual([r["ts"] for r in self.rows()], [1121, 1122])
        self.assertEqual(rec.rows, 2)

    def test_no_quote_means_no_row(self):
        rec, market = self.recorder(odds=FakeOdds(bid=None, ask=None), candles=[Candle(1060, 100, 100, 100, 100)])
        self.assertFalse(rec.sample(market))
        self.assertFalse(Path(self.path).exists())  # belum ada yang ditulis, db belum dibuat
        rec.candles_fn = lambda limit: []
        self.assertFalse(rec.sample(market))

    def test_levels_zero_skips_order_book(self):
        rec, market = self.recorder(candles=[Candle(1060, 100, 100, 100, 100)], levels=0)
        self.assertTrue(rec.sample(market))
        self.assertEqual(self.odds.calls, [0])
        row = self.rows()[0]
        self.assertEqual(json.loads(row["levels"]), {"bids": [], "asks": []})
        self.assertEqual((row["bid_size"], row["ask_size"]), (None, None))  # tanpa order book tidak ada ukuran

    def test_finalize_fills_official_outcome_after_market_end(self):
        rec, market = self.recorder(candles=[Candle(1060, 100, 100, 100, 100)])
        rec.sample(market)
        self.clock.now = 1300 + RESOLVE_DELAY - 1
        rec.finalize()
        self.assertEqual(self.fetched, [])             # market baru berakhir, belum diambil
        self.clock.now = 1300 + RESOLVE_DELAY
        self.resolved_market = make_market(1000, resolved="Down")
        rec.finalize()
        self.assertEqual(self.fetched, ["btc-updown-5m-1000"])
        self.assertEqual(
            self.rows("SELECT resolved, attempts FROM quote_markets"), [{"resolved": "Down", "attempts": 1}]
        )
        rec.finalize()
        self.assertEqual(len(self.fetched), 1)         # sudah selesai, tidak diambil lagi
        self.assertEqual(rec.status()["resolved"], 1)

    def test_finalize_gives_up_after_max_attempts(self):
        rec, market = self.recorder(candles=[Candle(1060, 100, 100, 100, 100)])
        rec.sample(market)
        self.clock.now = 5000
        for _ in range(MAX_ATTEMPTS + 2):
            rec.finalize()
        self.assertEqual(len(self.fetched), MAX_ATTEMPTS)
        self.assertEqual(rec.status()["resolved"], 0)

    def test_errors_never_raise_and_log_once(self):
        blocker = Path(self.tmp.name) / "file.txt"
        blocker.write_text("x")
        broken = str(blocker / "quotes.db")  # parent-nya file biasa -> tidak bisa dibuat
        rec = QuoteRecorder(broken, FakeOdds(), lambda s: None, lambda limit: [Candle(1060, 100, 100, 100, 100)], clock=Clock(1121), log=lambda *a: self.logs.append(a))
        market = make_market(1000)
        self.assertFalse(rec.sample(market))
        rec.finalize()
        rec.finalize()
        self.assertEqual(rec.status()["rows"], 0)
        self.assertEqual(len(self.logs), 1)
        rec.close()

    def test_status_does_not_create_db(self):
        rec, _ = self.recorder()
        self.assertEqual(rec.status(), {"rows": 0, "last_age": None, "markets": 0, "resolved": 0})
        self.assertFalse(Path(self.path).exists())


class QuietTelegram:
    enabled = True
    chat_id = "test"

    def send(self, text):
        return True

    def poll(self):
        return []


class BotRecorderTest(unittest.TestCase):
    def make_bot(self, cfg):
        now = int(time.time())
        self.offset = [0.0]
        close_ts = now - 2
        market = make_market(now - 120, slug="btc-updown-5m-test", end=now + 240)
        market.resolved_outcome = None

        class Feed(MockFeed):
            def closed_candles(self, limit=120):
                return self.candles[:-1] + [Candle(close_ts - 60, 100, 100, 100, 100)]

        runtime = StrategyRuntime(
            StrategySpec("rec", 20, 2.0, "rsi14-down", 0.60, low=30, high=45),
            PaperEngine(":memory:", 1000.0, account="rec"),
        )
        return Bot(
            cfg, feed=Feed(), tg=QuietTelegram(), runtimes=[runtime],
            market_fn=lambda slug: market, odds=RecordingOdds({"Up": 0.55, "Down": 0.45}),
            clock=lambda: time.time() + self.offset[0],
        )

    def test_records_on_tick_even_when_paused(self):
        with tempfile.TemporaryDirectory() as tmp:
            cfg = Config(quotes_enabled=True, quotes_db_path=str(Path(tmp) / "quotes.db"))
            bot = self.make_bot(cfg)
            self.assertIsNotNone(bot.recorder)
            bot.tick()
            bot.paused = True
            self.offset[0] = 2  # tick berikutnya, detik berbeda
            bot.tick()
            self.assertEqual(bot.recorder.rows, 2)
            self.assertIn("🗃 Quote: 2 baris", bot.status_text())
            bot.shutdown()
            self.assertIsNone(bot.recorder._db)

    def test_disabled_by_default(self):
        bot = self.make_bot(Config())
        self.assertIsNone(bot.recorder)
        bot.tick()
        self.assertNotIn("Quote", bot.status_text())


class QuoteBookTest(unittest.TestCase):
    def setUp(self):
        self.start = 1_800_000_000 - 1_800_000_000 % 300  # selaras 300 detik
        self.slug = f"btc-updown-5m-{self.start}"
        self.candle = Candle(self.start + 60, 100, 101, 99, 100)  # tutup start+120

    def book(self, rows, outcomes=None, **kwargs):
        return QuoteBook({self.slug: {self.candle.ts: rows}}, outcomes or {self.slug: "Up"}, **kwargs)

    def test_price_uses_first_snapshot_at_or_after_close(self):
        rows = [QuoteRow(self.start + 119, 0.30, 0.70, None), QuoteRow(self.start + 123, 0.40, 0.50, None)]
        book = self.book(rows)
        self.assertEqual(book.price(self.slug, self.candle, "Up", 10), 0.50)
        self.assertEqual(book.price(self.slug, self.candle, "Down", 10), 0.6)
        self.assertEqual(book.outcome(self.slug), "Up")
        self.assertIsNone(self.book(rows, delay=10).price(self.slug, self.candle, "Up", 10))
        self.assertIsNone(book.price("btc-updown-5m-0", self.candle, "Up", 10))
        self.assertIsNone(book.price(self.slug, Candle(self.start + 120, 100, 100, 100, 100), "Up", 10))
        self.assertEqual((book.size, book.resolved_count), (2, 1))

    def test_depth_is_walked_like_the_paper_bot(self):
        thin_top = {"asks": [[0.55, 10.0], [0.56, 200.0]], "bids": [[0.49, 40.0], [0.50, 25.0]]}
        row = QuoteRow(self.start + 121, 0.50, 0.55, thin_top)
        book = self.book([row])
        # $10: $5.50 di 0.55 lalu sisanya di 0.56 -> harga rata-rata di antaranya.
        self.assertAlmostEqual(book.price(self.slug, self.candle, "Up", 10), 10 / (10 + 4.5 / 0.56), places=6)
        self.assertEqual(book.price(self.slug, self.candle, "Down", 10), 0.50)  # 1 - bid 0.50, cukup dalam
        book.depth = False
        self.assertEqual(book.price(self.slug, self.candle, "Up", 10), 0.55)

    def test_too_thin_book_means_no_trade(self):
        row = QuoteRow(self.start + 121, 0.50, 0.55, {"asks": [[0.55, 5.0]], "bids": [[0.50, 5.0]]})
        book = self.book([row])
        self.assertIsNone(book.price(self.slug, self.candle, "Up", 10))   # hanya $2.75 tersedia
        self.assertIsNone(book.price(self.slug, self.candle, "Down", 10))
        self.assertEqual(book.price(self.slug, self.candle, "Up", 2), 0.55)
        missing = QuoteRow(self.start + 121, 0.50, None, None)
        self.assertIsNone(self.book([missing]).price(self.slug, self.candle, "Up", 10))
        self.assertEqual(self.book([missing]).price(self.slug, self.candle, "Down", 10), 0.50)


class SimulateWithQuotesTest(unittest.TestCase):
    def setUp(self):
        self.s = 1_800_000_000 - 1_800_000_000 % 300
        self.candles = [
            Candle(ts, 100 + i * 0.01, 101 + i * 0.01, 99 + i * 0.01, 100 + i * 0.01)
            for i, ts in enumerate(range(self.s - 180, self.s + 1000, 60))
        ]
        self.variant = Variant("always", 20, 2.0, "always-up", 1.01, entry_min=60, entry_max=150)

    def rows(self, market_start, ask):
        candle_ts = market_start + 60
        return [QuoteRow(candle_ts + 61, round(1 - ask - 0.05, 3), ask, None)]

    def test_real_quotes_and_fee_replace_timeseries(self):
        s = self.s
        book = QuoteBook(
            {f"btc-updown-5m-{s}": {s + 60: self.rows(s, 0.50)},
             f"btc-updown-5m-{s + 300}": {s + 360: self.rows(s + 300, 0.50)},
             f"btc-updown-5m-{s + 900}": {s + 960: self.rows(s + 900, 0.50)}},
            {f"btc-updown-5m-{s}": "Up", f"btc-updown-5m-{s + 300}": "Down"},
        )
        res = simulate(self.candles, {}, self.variant, 10.0, quotes=book, fee_rate=0.02)
        won, lost = res.trades
        self.assertEqual((won.slug, won.odds, won.won), (f"btc-updown-5m-{s}", 0.50, True))
        self.assertAlmostEqual(won.fee, 0.20)            # 20 shares x 2% x 0.50
        self.assertAlmostEqual(won.pnl, 9.80)
        self.assertAlmostEqual(lost.pnl, -10.20)
        # market s+600 tanpa quote dan s+900 tanpa hasil resmi -> missing (bukan trade)
        self.assertEqual(res.metrics()["missing"], 2)
        self.assertAlmostEqual(res.metrics()["fees"], 0.40)
        # tanpa quote dan tanpa data timeseries: tidak ada trade (perilaku lama tetap)
        self.assertEqual(simulate(self.candles, {}, self.variant, 10.0).trades, [])

    def test_price_filters_apply_to_quoted_price(self):
        s = self.s
        book = QuoteBook({f"btc-updown-5m-{s}": {s + 60: self.rows(s, 0.62)}}, {f"btc-updown-5m-{s}": "Up"})
        capped = Variant("capped", 20, 2.0, "always-up", 0.60, entry_min=60, entry_max=150)
        res = simulate(self.candles, {}, capped, 10.0, quotes=book)
        self.assertEqual((res.trades, res.skips), ([], 1))
        floored = Variant("floored", 20, 2.0, "always-up", 1.01, min_price=0.65, entry_min=60, entry_max=150)
        self.assertEqual(simulate(self.candles, {}, floored, 10.0, quotes=book).skips, 1)


class LoadQuoteBookTest(unittest.TestCase):
    def test_roundtrip_from_recorder(self):
        s = 1_800_000_000 - 1_800_000_000 % 300
        with tempfile.TemporaryDirectory() as tmp:
            path = str(Path(tmp) / "quotes.db")
            market = make_market(s, resolved="Down")
            recorder = QuoteRecorder(
                path, FakeOdds(), lambda slug: market, lambda limit: [Candle(s + 60, 100, 100, 100, 100)],
                clock=Clock(s + 123), log=lambda *a: None,
            )
            self.assertTrue(recorder.sample(market))
            recorder.clock.now = s + 300 + RESOLVE_DELAY
            recorder.finalize()  # hasil resmi diisi setelah market berakhir
            recorder.close()
            book = load_quote_book(path, s, s + 400)
            self.assertEqual(book.outcome(f"btc-updown-5m-{s}"), "Down")
            candle = Candle(s + 60, 100, 100, 100, 100)
            self.assertEqual(book.price(f"btc-updown-5m-{s}", candle, "Up", 10), 0.55)
            self.assertEqual(book.price(f"btc-updown-5m-{s}", candle, "Down", 10), 0.50)
            self.assertEqual(book.size, 1)
            self.assertEqual(load_quote_book(path, s + 400, s + 500).size, 0)
            with self.assertRaises(RuntimeError):
                load_quote_book(str(Path(tmp) / "none.db"))


class ReportTest(unittest.TestCase):
    def test_bucket_report_groups_by_entry_price(self):
        variant = Variant("v", 20, 2.0, "always-up", 1.01)
        trades = [
            ("a", "Up", 0.45, "Up", True, 11.0, 10.0, 0, 0.0),
            ("b", "Up", 0.75, "Down", False, -10.0, 10.0, 0, 0.0),
        ]
        from btc_updown.backtest import Trade, VariantResult

        res = VariantResult(variant, [Trade(*t) for t in trades])
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            bucket_report([res])
        text = out.getvalue()
        self.assertIn("0.4-0.5  N=   1  WR 100.0%", text)
        self.assertIn("0.7-0.8  N=   1  WR   0.0%", text)
        self.assertIn("EV +11.00", text)


class QuotesConfigTest(unittest.TestCase):
    def test_config_parses_quotes_section(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "config.yaml"
            path.write_text(
                "strategies:\n  - name: s\n    mode: always-up\n"
                "quotes:\n  enabled: true\n  db_path: data/q.db\n  sample_seconds: 20\n  levels: 3\n"
            )
            cfg = load_config(path, env_path=Path(tmp) / "none.env")
            self.assertEqual(
                (cfg.quotes_enabled, cfg.quotes_db_path, cfg.quotes_sample_seconds, cfg.quotes_levels),
                (True, "data/q.db", 20.0, 3),
            )
            path.write_text("strategies: []\n")
            cfg = load_config(path, env_path=Path(tmp) / "none.env")
            self.assertEqual(
                (cfg.quotes_enabled, cfg.quotes_db_path, cfg.quotes_sample_seconds, cfg.quotes_levels),
                (False, "data/quotes.db", 15.0, 5),
            )


if __name__ == "__main__":
    unittest.main()
