"""Perekam bid/ask asli order book untuk riset dan backtest yang realistis.

Backtest timeseries Predict tidak bisa dipakai sebagai bukti: metrik ``chance``
bukan ask order book (2-3 titik per market, bisa 60 detik basi), sehingga
trade-nya hampir tidak sama dengan trade paper. Modul ini menyimpan apa yang
benar-benar dilihat bot tiap tick selama market 5 menit berjalan:

- snapshot ringan: top-of-book token Yes (UP) + harga BTC terakhir, tiap tick;
- snapshot lengkap: ditambah ``quotes.levels`` level order book, hanya pada
  ``quotes.sample_seconds`` pertama setelah sebuah candle 1m tutup;
- hasil resmi market, diisi setelah market selesai.

Rekaman tidak terikat strategi, jadi bisa dipakai untuk backtest sinyal apa pun
(``python -m btc_updown.backtest --quotes data/quotes.db``).

Skema SQLite (default ``data/quotes.db``)::

    quotes(ts, slug, candle_ts, btc, yes_bid, yes_ask, bid_size, ask_size, src, levels)
    quote_markets(slug, start_ts, end_ts, resolved, attempts, updated_at)

Semua harga quote adalah harga token Yes. Sisi DOWN dicerminkan seperti di
``PredictOdds``: ask DOWN = 1 - yes_bid.
"""

import json
import sqlite3
import time
from pathlib import Path

RESOLVE_DELAY = 20  # detik setelah market berakhir sebelum hasil diambil
MAX_ATTEMPTS = 180  # percobaan ambil hasil resmi (satu per tick = +-15 menit)

SCHEMA = """
CREATE TABLE IF NOT EXISTS quotes (
    ts        INTEGER NOT NULL,  -- waktu snapshot (epoch detik)
    slug      TEXT    NOT NULL,
    candle_ts INTEGER NOT NULL,  -- open time candle 1m terakhir yang sudah tutup
    btc       REAL,              -- harga BTC terakhir saat snapshot
    yes_bid   REAL,
    yes_ask   REAL,
    bid_size  REAL,
    ask_size  REAL,
    src       TEXT,              -- ws | rest
    levels    TEXT,              -- JSON {"bids": [[harga, size], ...], "asks": [...]}; NULL kalau ringan
    PRIMARY KEY (slug, candle_ts, ts)
) WITHOUT ROWID;
CREATE INDEX IF NOT EXISTS quotes_ts ON quotes (ts);
CREATE TABLE IF NOT EXISTS quote_markets (
    slug       TEXT PRIMARY KEY,
    start_ts   INTEGER NOT NULL,
    end_ts     INTEGER NOT NULL,
    resolved   TEXT,             -- Up | Down (hasil resmi), NULL kalau belum
    attempts   INTEGER NOT NULL DEFAULT 0,
    updated_at INTEGER NOT NULL
);
"""

INSERT_QUOTE = (
    "INSERT OR IGNORE INTO quotes (ts, slug, candle_ts, btc, yes_bid, yes_ask, bid_size, ask_size, src, levels) "
    "VALUES (?,?,?,?,?,?,?,?,?,?)"
)


class QuoteRecorder:
    """Rekam snapshot order book tiap tick market 5 menit.

    Semua metode best effort: error DB/jaringan hanya di-log (paling sering
    sekali per 10 menit) dan tidak pernah melempar ke loop bot.
    """

    def __init__(
        self,
        db_path,
        odds,
        market_fn,
        candles_fn,
        candle_limit: int = 120,
        sample_seconds: float = 15.0,
        levels: int = 5,
        clock=time.time,
        log=None,
        price_fn=None,
    ):
        self.db_path = str(db_path)
        self.odds = odds
        self.market_fn = market_fn
        self.candles_fn = candles_fn
        self.price_fn = price_fn  # callable -> harga BTC terakhir (float | None)
        self.candle_limit = candle_limit
        self.sample_seconds = float(sample_seconds)
        self.levels = int(levels)
        self.clock = clock
        self.log = log or (lambda *args: None)
        self._db: sqlite3.Connection | None = None
        self._last_error = 0.0
        self.rows = 0
        self.last_ts = 0.0

    # -- infra ---------------------------------------------------------------
    def _conn(self) -> sqlite3.Connection | None:
        if self._db is None:
            try:
                Path(self.db_path).parent.mkdir(parents=True, exist_ok=True)
                db = sqlite3.connect(self.db_path, timeout=2)
                db.row_factory = sqlite3.Row
                db.execute("PRAGMA journal_mode=WAL")
                db.execute("PRAGMA synchronous=NORMAL")
                db.executescript(SCHEMA)
                if "btc" not in {row["name"] for row in db.execute("PRAGMA table_info(quotes)")}:
                    db.execute("ALTER TABLE quotes ADD COLUMN btc REAL")  # skema lama (sebelum kolom btc)
                    db.commit()
                self._db = db
                self.rows = db.execute("SELECT COUNT(*) FROM quotes").fetchone()[0]
                self.last_ts = float(db.execute("SELECT MAX(ts) FROM quotes").fetchone()[0] or 0)
            except (sqlite3.Error, OSError) as exc:
                self.warn("buka db", exc)
        return self._db

    def warn(self, what: str, exc: BaseException) -> None:
        if self.clock() - self._last_error > 600:
            self._last_error = self.clock()
            self.log(f"quote recorder error ({what}):", exc)

    def close(self) -> None:
        if self._db is not None:
            try:
                self._db.close()
            except sqlite3.Error:
                pass
            self._db = None

    # -- rekam ---------------------------------------------------------------
    def sample(self, market) -> bool:
        """Simpan satu snapshot per detik selama market berjalan.

        Snapshot ringan (top of book + harga BTC) ditulis tiap tick; snapshot
        lengkap dengan level order book hanya selama ``sample_seconds`` pertama
        setelah candle 1m terakhir tutup. Return True kalau baris baru ditulis.
        """
        if not market.slug:
            return False
        now = self.clock()
        try:
            candles = self.candles_fn(self.candle_limit)
        except Exception as exc:  # noqa: BLE001 - best effort
            self.warn("candle", exc)
            return False
        if not candles:
            return False
        candle = candles[-1]
        close_ts = candle.ts + 60
        # Hanya selama candle 1m terakhir milik market ini (termasuk yang tutup
        # tepat saat market dibuka).
        if close_ts < market.start_ts or close_ts > now:
            return False
        full = now - close_ts <= self.sample_seconds
        try:
            snap = self.odds.book_snapshot(market, self.levels if full else 0)
        except Exception as exc:  # noqa: BLE001 - sumber quote best effort
            self.warn("snapshot", exc)
            return False
        if snap.get("ask") is None and snap.get("bid") is None:
            return False  # belum ada quote (mis. WS baru berganti market)
        btc = None
        if self.price_fn is not None:
            try:
                btc = float(self.price_fn())
            except Exception:  # noqa: BLE001 - harga best effort
                btc = None
        db = self._conn()
        if db is None:
            return False
        try:
            cur = db.execute(
                INSERT_QUOTE,
                (
                    int(now), market.slug, candle.ts, btc,
                    snap.get("bid"), snap.get("ask"),
                    snap.get("bid_size"), snap.get("ask_size"),
                    snap.get("src", "none"),
                    json.dumps({"bids": snap.get("bids") or [], "asks": snap.get("asks") or []}) if full else None,
                ),
            )
            db.execute(
                "INSERT OR IGNORE INTO quote_markets (slug, start_ts, end_ts, updated_at) VALUES (?,?,?,?)",
                (market.slug, int(market.start_ts), int(market.end_ts), int(now)),
            )
            db.commit()
        except sqlite3.Error as exc:
            self.warn("tulis", exc)
            return False
        if cur.rowcount:
            self.rows += 1
            self.last_ts = float(int(now))
            return True
        return False

    def finalize(self) -> None:
        """Isi hasil resmi untuk satu market yang sudah berakhir (per tick)."""
        db = self._conn()
        if db is None:
            return
        try:
            row = db.execute(
                "SELECT slug FROM quote_markets WHERE resolved IS NULL AND attempts < ? AND end_ts + ? <= ? "
                "ORDER BY attempts, end_ts LIMIT 1",
                (MAX_ATTEMPTS, RESOLVE_DELAY, int(self.clock())),
            ).fetchone()
            if row is None:
                return
            db.execute(
                "UPDATE quote_markets SET attempts = attempts + 1, updated_at = ? WHERE slug = ?",
                (int(self.clock()), row["slug"]),
            )
            db.commit()
        except sqlite3.Error as exc:
            self.warn("baca pending", exc)
            return
        try:
            market = self.market_fn(row["slug"])
        except Exception as exc:  # noqa: BLE001 - best effort, dicoba lagi tick berikutnya
            self.warn("ambil hasil", exc)
            return
        resolved = getattr(market, "resolved_outcome", None) if market else None
        if not resolved:
            return
        try:
            db.execute(
                "UPDATE quote_markets SET resolved = ?, updated_at = ? WHERE slug = ?",
                (str(resolved), int(self.clock()), row["slug"]),
            )
            db.commit()
        except sqlite3.Error as exc:
            self.warn("tulis hasil", exc)

    def status(self) -> dict:
        out = {"rows": self.rows, "last_age": None, "markets": 0, "resolved": 0}
        if self.last_ts:
            out["last_age"] = self.clock() - self.last_ts
        db = self._db
        if db is not None:
            try:
                total, done = db.execute(
                    "SELECT COUNT(*), SUM(resolved IS NOT NULL) FROM quote_markets"
                ).fetchone()
                out["markets"], out["resolved"] = int(total or 0), int(done or 0)
            except sqlite3.Error:
                pass
        return out
