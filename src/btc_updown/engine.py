"""Ledger paper account di SQLite: multi-akun, saldo, posisi, settlement, equity.

Setiap strategi punya akun sendiri (nama akun = nama strategi). Struktur ini
meniru akun trading asli: kas berkurang saat entry (stake + fee), posisi punya
shares, dan hasil settle menambah payout bersih ke kas.
"""

import sqlite3
import time
from datetime import UTC, datetime, timedelta
from pathlib import Path

SCHEMA = """
CREATE TABLE IF NOT EXISTS accounts (
    name          TEXT PRIMARY KEY,
    balance       REAL NOT NULL,
    start_balance REAL NOT NULL,
    created_at    INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS positions (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    account     TEXT NOT NULL,
    market_slug TEXT NOT NULL,
    side        TEXT NOT NULL,
    odds        REAL NOT NULL,
    stake       REAL NOT NULL,
    shares      REAL NOT NULL,
    fee         REAL NOT NULL DEFAULT 0,
    entry_ts    INTEGER NOT NULL,
    candle_ts   INTEGER,
    btc_price   REAL,
    bb_close    REAL,
    bb_mid      REAL,
    bb_upper    REAL,
    bb_lower    REAL,
    status      TEXT NOT NULL DEFAULT 'OPEN',
    order_id    TEXT,
    exit_ts     INTEGER,
    payout      REAL,
    payout_fee  REAL,
    pnl         REAL,
    settle_src  TEXT,
    UNIQUE(account, market_slug)
);
CREATE TABLE IF NOT EXISTS equity (
    id       INTEGER PRIMARY KEY AUTOINCREMENT,
    account  TEXT NOT NULL,
    ts       INTEGER NOT NULL,
    balance  REAL NOT NULL,
    exposure REAL NOT NULL,
    equity   REAL NOT NULL
);
"""

INDEXES = """
CREATE INDEX IF NOT EXISTS idx_positions_status ON positions(status);
CREATE INDEX IF NOT EXISTS idx_positions_account ON positions(account);
"""


class PaperEngine:
    """Akun paper murni lokal - tidak pernah mengirim order uang nyata."""

    def __init__(self, db_path: str = "paper.db", start_balance: float = 1000.0, account: str = "main"):
        self.account = account
        if db_path != ":memory:":
            Path(db_path).parent.mkdir(parents=True, exist_ok=True)
        self.db = sqlite3.connect(db_path, check_same_thread=False)
        self.db.row_factory = sqlite3.Row
        # Bot, recorder, dan analisa bisa mengakses DB bersamaan: tunggu lock
        # sebentar daripada langsung "database is locked".
        self.db.execute("PRAGMA busy_timeout = 5000")
        self.db.executescript(SCHEMA)
        self._migrate()
        self.db.executescript(INDEXES)
        cols = [r[1] for r in self.db.execute("PRAGMA table_info(positions)")]
        if "order_id" not in cols:  # DB lama sebelum limit GTC
            self.db.execute("ALTER TABLE positions ADD COLUMN order_id TEXT")
        self.db.execute(
            "INSERT OR IGNORE INTO accounts (name, balance, start_balance, created_at) VALUES (?, ?, ?, ?)",
            (account, float(start_balance), float(start_balance), int(time.time())),
        )
        self.db.commit()

    # -- migration dari skema v1 (satu akun) --------------------------------
    def _tables(self) -> set[str]:
        return {
            r[0]
            for r in self.db.execute("SELECT name FROM sqlite_master WHERE type = 'table'")
        }

    def _migrate(self) -> None:
        tables = self._tables()
        if "account" not in tables:  # skema lama punya tabel "account" tunggal
            return
        row = self.db.execute("SELECT * FROM account WHERE id = 1").fetchone()
        if row is not None:
            self.db.execute(
                "INSERT OR IGNORE INTO accounts (name, balance, start_balance, created_at) VALUES ('main', ?, ?, ?)",
                (row["balance"], row["start_balance"], row["created_at"]),
            )

        cols = [r[1] for r in self.db.execute("PRAGMA table_info(positions)")]
        if "account" not in cols:
            self.db.execute("ALTER TABLE positions RENAME TO positions_v1")
            self.db.executescript(SCHEMA)
            keep = [c for c in cols if c in {r[1] for r in self.db.execute("PRAGMA table_info(positions)")}]
            joined = ", ".join(keep)
            self.db.execute(
                f"INSERT INTO positions (account, {joined}) SELECT 'main', {joined} FROM positions_v1"
            )
            self.db.execute("DROP TABLE positions_v1")

        ecols = [r[1] for r in self.db.execute("PRAGMA table_info(equity)")]
        if "account" not in ecols:
            self.db.execute("ALTER TABLE equity RENAME TO equity_v1")
            self.db.executescript(SCHEMA)
            keep = [c for c in ecols if c in {r[1] for r in self.db.execute("PRAGMA table_info(equity)")}]
            joined = ", ".join(keep)
            self.db.execute(
                f"INSERT INTO equity (account, {joined}) SELECT 'main', {joined} FROM equity_v1"
            )
            self.db.execute("DROP TABLE equity_v1")

        self.db.execute("DROP TABLE account")
        self.db.commit()

    # -- account -----------------------------------------------------------
    def balance(self, account: str | None = None) -> float:
        name = account or self.account
        row = self.db.execute("SELECT balance FROM accounts WHERE name = ?", (name,)).fetchone()
        return row["balance"] if row else 0.0

    def start_balance(self, account: str | None = None) -> float:
        name = account or self.account
        row = self.db.execute("SELECT start_balance FROM accounts WHERE name = ?", (name,)).fetchone()
        return row["start_balance"] if row else 0.0

    def accounts(self) -> list[str]:
        return [r["name"] for r in self.db.execute("SELECT name FROM accounts ORDER BY created_at")]

    def account_created_at(self, account: str | None = None) -> int | None:
        name = account or self.account
        row = self.db.execute(
            "SELECT created_at FROM accounts WHERE name = ?", (name,)
        ).fetchone()
        return int(row["created_at"]) if row and row["created_at"] is not None else None

    # -- positions ---------------------------------------------------------
    def position_for(self, market_slug: str, account: str | None = None) -> sqlite3.Row | None:
        return self.db.execute(
            "SELECT * FROM positions WHERE account = ? AND market_slug = ? ORDER BY id DESC LIMIT 1",
            (account or self.account, market_slug),
        ).fetchone()

    def open_positions(self, account: str | None = None) -> list[sqlite3.Row]:
        return self.db.execute(
            "SELECT * FROM positions WHERE status = 'OPEN' AND account = ? ORDER BY id",
            (account or self.account,),
        ).fetchall()

    def entry_stake(self, stake: float) -> float:
        """Stake yang benar-benar dipakai untuk entry (akun live membatasi)."""
        return stake

    def open_position(
        self,
        market_slug: str,
        side: str,
        odds: float,
        stake: float,
        candle_ts: int | None = None,
        btc_price: float | None = None,
        bb: tuple[float, float, float] | None = None,
        fee_bps: float = 0.0,
        fee_rate: float | None = None,
        fee_model: str = "taker",
        account: str | None = None,
        max_price: float | None = None,
        token: str | None = None,
        **kwargs,  # field tambahan khusus akun live (market) diabaikan di paper
    ) -> int | None:
        """Buka posisi paper.

        Return None kalau market ini sudah pernah ditradingkan di akun tsb.

        Fee:
        - ``fee_model="predict"``: ``shares * rate * min(p, 1-p)`` (Predict.fun).
        - ``fee_model="taker"``: ``shares * rate * p * (1-p)`` (model taker umum).
        - ``fee_bps``: fee flat persen dari stake (model lama).
        Kas berkurang sebesar stake + fee.
        """
        name = account or self.account
        if odds <= 0 or odds >= 1:
            raise ValueError(f"odds tidak valid: {odds}")
        if self.position_for(market_slug, name) is not None:
            return None

        shares = stake / odds
        if fee_rate is not None and fee_rate > 0:
            if fee_model == "predict":
                fee = round(shares * fee_rate * min(odds, 1 - odds), 5)
            else:
                fee = round(shares * fee_rate * odds * (1 - odds), 5)
        else:
            fee = round(stake * fee_bps / 10_000, 8)
        if self.balance(name) < stake + fee:
            raise ValueError("saldo paper tidak cukup")

        bb_close, bb_mid, bb_upper, bb_lower = bb if bb else (None, None, None, None)
        cur = self.db.execute(
            """INSERT INTO positions
               (account, market_slug, side, odds, stake, shares, fee, entry_ts, candle_ts,
                btc_price, bb_close, bb_mid, bb_upper, bb_lower, status)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'OPEN')""",
            (
                name, market_slug, side, odds, stake, shares, fee, int(time.time()),
                candle_ts, btc_price, bb_close, bb_mid, bb_upper, bb_lower,
            ),
        )
        self.db.execute(
            "UPDATE accounts SET balance = balance - ? WHERE name = ?", (stake + fee, name)
        )
        self.db.commit()
        return int(cur.lastrowid)

    def settle(
        self,
        market_slug: str,
        outcome_side: str,
        source: str = "market-resolved",
        settle_fee_bps: float = 0.0,
        account: str | None = None,
    ) -> dict | None:
        """Selesaikan posisi OPEN berdasarkan hasil market."""
        name = account or self.account
        pos = self.db.execute(
            "SELECT * FROM positions WHERE account = ? AND market_slug = ? AND status = 'OPEN' ORDER BY id DESC LIMIT 1",
            (name, market_slug),
        ).fetchone()
        if pos is None:
            return None

        won = pos["side"] == outcome_side
        payout = float(pos["shares"]) if won else 0.0
        payout_fee = round(payout * settle_fee_bps / 10_000, 8)
        net = payout - payout_fee
        pnl = net - float(pos["stake"]) - float(pos["fee"])
        status = "WON" if won else "LOST"

        self.db.execute(
            """UPDATE positions
               SET status = ?, exit_ts = ?, payout = ?, payout_fee = ?, pnl = ?, settle_src = ?
               WHERE id = ?""",
            (status, int(time.time()), payout, payout_fee, pnl, source, pos["id"]),
        )
        self.db.execute(
            "UPDATE accounts SET balance = balance + ? WHERE name = ?", (net, name)
        )
        self.record_equity(name)
        self.db.commit()
        return {
            "account": name,
            "market_slug": market_slug,
            "side": pos["side"],
            "outcome": outcome_side,
            "odds": pos["odds"],
            "stake": pos["stake"],
            "shares": pos["shares"],
            "fee": pos["fee"],
            "payout": payout,
            "payout_fee": payout_fee,
            "pnl": pnl,
            "status": status,
            "source": source,
        }

    # -- metrics -----------------------------------------------------------
    def record_equity(self, account: str | None = None) -> None:
        name = account or self.account
        exposure = sum(float(p["shares"]) * float(p["odds"]) for p in self.open_positions(name))
        bal = self.balance(name)
        self.db.execute(
            "INSERT INTO equity (account, ts, balance, exposure, equity) VALUES (?, ?, ?, ?, ?)",
            (name, int(time.time()), bal, exposure, bal + exposure),
        )
        self.db.commit()

    def stats(self, account: str | None = None) -> dict:
        name = account or self.account
        rows = self.db.execute(
            "SELECT status, odds, pnl FROM positions WHERE account = ? ORDER BY id", (name,)
        ).fetchall()
        settled = [r for r in rows if r["status"] in ("WON", "LOST")]
        wins = sum(1 for r in settled if r["status"] == "WON")
        losses = len(settled) - wins
        pnls = [float(r["pnl"] or 0) for r in settled]

        gross_win = sum(p for p in pnls if p > 0)
        gross_loss = -sum(p for p in pnls if p < 0)
        peak = cum = max_dd = 0.0
        for p in pnls:
            cum += p
            peak = max(peak, cum)
            max_dd = max(max_dd, peak - cum)

        streak = 0
        for r in reversed(settled):
            won = r["status"] == "WON"
            if streak == 0:
                streak = 1 if won else -1
            elif (streak > 0) == won:
                streak += 1 if won else -1
            else:
                break

        bal = self.balance(name)
        start = self.start_balance(name)
        exposure = sum(float(p["shares"]) * float(p["odds"]) for p in self.open_positions(name))
        return {
            "account": name,
            "balance": bal,
            "start_balance": start,
            "exposure": exposure,
            "equity": bal + exposure,
            "open": sum(1 for r in rows if r["status"] == "OPEN"),
            "wins": wins,
            "losses": losses,
            "win_rate": (wins / len(settled)) if settled else 0.0,
            "pnl": bal - start,
            "roi": ((bal - start) / start) if start else 0.0,
            "avg_odds": (sum(float(r["odds"]) for r in settled) / len(settled)) if settled else 0.0,
            "pf": (gross_win / gross_loss) if gross_loss else float("inf"),
            "max_dd": max_dd,
            "best": max(pnls) if pnls else 0.0,
            "worst": min(pnls) if pnls else 0.0,
            "streak": streak,
        }

    def window_stats(self, since: int, account: str | None = None) -> dict:
        """Statistik trade yang selesai sejak timestamp tertentu."""
        rows = self.db.execute(
            "SELECT status, pnl FROM positions "
            "WHERE account = ? AND status IN ('WON', 'LOST') AND exit_ts >= ?",
            (account or self.account, int(since)),
        ).fetchall()
        wins = sum(1 for r in rows if r["status"] == "WON")
        return {
            "n": len(rows),
            "wins": wins,
            "losses": len(rows) - wins,
            "pnl": sum(float(r["pnl"] or 0) for r in rows),
        }

    def daily_stats(self, days: int = 7, account: str | None = None) -> list[dict]:
        """Ringkasan PnL per hari (UTC) dari trade yang selesai, terbaru dulu."""
        rows = self.db.execute(
            """SELECT date(exit_ts, 'unixepoch') AS day,
                      COUNT(*) AS n,
                      SUM(CASE WHEN status = 'WON' THEN 1 ELSE 0 END) AS wins,
                      COALESCE(SUM(pnl), 0) AS pnl
               FROM positions
               WHERE account = ? AND status IN ('WON', 'LOST') AND exit_ts IS NOT NULL
               GROUP BY day
               ORDER BY day DESC
               LIMIT ?""",
            (account or self.account, int(days)),
        ).fetchall()
        return [
            {
                "day": r["day"],
                "n": r["n"],
                "wins": r["wins"],
                "losses": r["n"] - r["wins"],
                "pnl": r["pnl"],
            }
            for r in rows
        ]

    @staticmethod
    def _fmt_ts(ts) -> str:
        if not ts:
            return "-"
        wib = datetime.fromtimestamp(int(ts), UTC) + timedelta(hours=7)
        return wib.strftime("%m-%d %H:%M")

    def trade_rows(self, account: str | None = None) -> list[sqlite3.Row]:
        """Semua baris posisi satu akun (semua status), urut id."""
        return self.db.execute(
            "SELECT * FROM positions WHERE account = ? ORDER BY id",
            (account or self.account,),
        ).fetchall()

    # status yang masih dianggap posisi belum resolved (bukan riwayat trade)
    UNRESOLVED_STATUSES = ("OPEN", "PENDING", "UNVERIFIED")

    def history_text(self, limit: int = 5, account: str | None = None) -> str:
        rows = self.db.execute(
            "SELECT * FROM positions WHERE account = ? AND status != 'OPEN' ORDER BY id DESC LIMIT ?",
            (account or self.account, limit),
        ).fetchall()
        if not rows:
            return "Belum ada trade yang selesai."
        lines = []
        for p in rows:
            icon = {"WON": "✅", "LOST": "❌"}.get(p["status"], "•")
            # pnl NULL untuk entry gagal / belum settle.
            pnl = f"{p['pnl']:+.2f}" if p["pnl"] is not None else "-"
            entry = self._fmt_ts(p["entry_ts"])
            solved = self._fmt_ts(p["exit_ts"])
            lines.append(
                f"{icon} #{p['id']} {p['side']:<4} @{p['odds']:.2f} "
                f"{p['status']:<6} {pnl:>7} "
                f"entry={entry} solved={solved} · {p['market_slug']}"
            )
        return "\n".join(lines)

    def positions_text(self, limit: int = 10, account: str | None = None) -> str:
        """Hanya posisi yang masih terbuka / belum resolved, tanpa riwayat."""
        placeholders = ",".join("?" for _ in self.UNRESOLVED_STATUSES)
        rows = self.db.execute(
            f"SELECT * FROM positions WHERE account = ? AND status IN ({placeholders}) "
            "ORDER BY id DESC LIMIT ?",
            (account or self.account, *self.UNRESOLVED_STATUSES, limit),
        ).fetchall()
        if not rows:
            return "Tidak ada posisi terbuka."
        lines = []
        for p in rows:
            pnl = "-" if p["pnl"] is None else f"{p['pnl']:+.2f}"
            entry = self._fmt_ts(p["entry_ts"])
            solved = self._fmt_ts(p["exit_ts"])
            lines.append(
                f"#{p['id']} {p['side']:<4} @{p['odds']:.2f} "
                f"stake={p['stake']:.2f} {p['status']:<10} {pnl:>7} "
                f"entry={entry} solved={solved} · {p['market_slug']}"
            )
        return "\n".join(lines)

    def all_positions(self, account: str | None = None) -> list[sqlite3.Row]:
        """Semua baris posisi (untuk laporan), urut dari yang terlama."""
        return self.db.execute(
            "SELECT * FROM positions WHERE account = ? ORDER BY id", (account or self.account,)
        ).fetchall()

    def close(self) -> None:
        self.db.close()
