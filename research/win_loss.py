"""Karakteristik trade WON vs LOST dan strategi yang resolved win/loss.

Membaca data/paper.db (posisi yang sudah resolved: WON/LOST, settle resmi),
mencocokkan dengan candle 1m Binance untuk fitur pra-entry yang benar-benar
diketahui saat entry (tanpa lookahead), lalu melaporkan:
  1. ringkasan per akun/strategi (semua yang resolved, tanda * = aktif di config)
  2. kelompok aktif: band harga 45-60 vs 60-75, pola x band, sisi Up/Down,
     periode yang sama sejak akun 60-75 mulai
  3. karakteristik trade WON vs LOST: odds, titik impas, waktu entry dalam
     window, lebar Bollinger, momentum sebelum entry, gerak BTC sisa window
  4. kelompok: harga entry, candle ke-1/ke-2, blok jam WIB, lebar BB
  5. stabilitas waktu (sebelum/sesudah 26-12-2026 21:25 WIB)
  6. kandidat filter (post hoc, wajib diuji out-of-sample)

Metrik: WR = win rate; BE = titik impas termasuk fee Predict
(odds + 0,02 * min(odds, 1-odds)); exc = WR - BE (poin persen); EV = rata-rata
PnL per trade $10; SE = bootstrap cluster per market (2000 sampel, benih 7);
t = EV / SE; PF = total untung / total rugi.

Pemakaian: .venv-research/bin/python -I research/win_loss.py [paper.db]
"""
import sqlite3
import sys
import time
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
DB = Path(sys.argv[1]) if len(sys.argv) > 1 else ROOT / "data" / "paper.db"
CANDLES = ROOT / "data" / "research" / "btc_1m.csv"
CFG = ROOT / "config.yaml"
OOS_CUTOFF = int(time.mktime((2026, 12, 26, 21, 25, 0, 0, 0, -1)))


def active_strategies(path: Path) -> list:
    """Nama strategi dengan enabled: true di bawah blok strategies: config.yaml."""
    names, cur, in_blk = [], None, False
    for raw in path.read_text().splitlines():
        line = raw.split("#", 1)[0].rstrip()
        if line.startswith("strategies:"):
            in_blk = True
            continue
        if in_blk and line and not line.startswith(" "):
            break
        if not in_blk:
            continue
        s = line.strip()
        if s.startswith("- name:"):
            if cur and cur[1]:
                names.append(cur[0])
            cur = [s.split(":", 1)[1].strip().strip("\"'"), False]
        elif cur is not None and s.startswith("enabled:"):
            cur[1] = s.split(":", 1)[1].strip() == "true"
    if cur and cur[1]:
        names.append(cur[0])
    return names


ACTIVE = set(active_strategies(CFG)) if CFG.exists() else set()

# Candle 1m Binance: ts -> (open, close)
kl = {}
with open(CANDLES) as fh:
    next(fh)
    for line in fh:
        p = line.split(",")
        kl[int(p[0])] = (float(p[1]), float(p[4]))


def open_known_at(t: int):
    """Harga pada saat t tanpa lookahead: open candle menit floor(t/60)."""
    c = kl.get((int(t) // 60) * 60)
    return c[0] if c else None


con = sqlite3.connect(f"file:{DB}?mode=ro", uri=True)
con.row_factory = sqlite3.Row
rows = []
for r in con.execute("select * from positions where status in ('WON', 'LOST') and pnl is not null order by entry_ts"):
    r = dict(r)
    S = int(r["market_slug"].rsplit("-", 1)[1])
    direction = 1.0 if r["side"] == "Up" else -1.0
    p0 = kl.get(S, (None, None))[0]
    p5 = open_known_at(r["entry_ts"] - 300)
    p15 = open_known_at(r["entry_ts"] - 900)
    pend = kl.get(S + 240, (None, None))[1]
    r.update(
        S=S,
        won=r["status"] == "WON",
        be=r["odds"] + 0.02 * min(r["odds"], 1 - r["odds"]),
        entry_s=r["entry_ts"] - S,
        candle_s=r["candle_ts"] - S,
        hour=time.gmtime(r["entry_ts"] + 7 * 3600).tm_hour,
        wid=100.0 * (r["bb_upper"] - r["bb_lower"]) / r["bb_mid"],
        band="45-60" if "45-60c" in r["account"] else ("60-75" if "60-75c" in r["account"] else "lain"),
        pattern=r["account"].split(" · ")[0].replace("Pola ", ""),
        active=r["account"] in ACTIVE,
        mom_start_bps=direction * np.log(r["btc_price"] / p0) * 1e4 if p0 else np.nan,
        mom_5m_bps=direction * np.log(r["btc_price"] / p5) * 1e4 if p5 else np.nan,
        mom_15m_bps=direction * np.log(r["btc_price"] / p15) * 1e4 if p15 else np.nan,
        post_bps=direction * np.log(pend / r["btc_price"]) * 1e4 if pend else np.nan,
    )
    rows.append(r)

act = [r for r in rows if r["active"]]
print(f"== {DB.name}: {len(rows)} posisi resolved ({sum(r['won'] for r in rows)} WON / "
      f"{sum(not r['won'] for r in rows)} LOST) · {len(act)} trade dari {len(ACTIVE)} strategi aktif ==")
print(f"periode: {time.strftime('%d-%m-%Y %H:%M', time.gmtime(min(r['entry_ts'] for r in rows) + 7 * 3600))} s.d. "
      f"{time.strftime('%d-%m-%Y %H:%M', time.gmtime(max(r['entry_ts'] for r in rows) + 7 * 3600))} WIB")


def boot_se(evs: np.ndarray, markets: list, n_boot: int = 2000) -> float:
    groups = {}
    for k, m in enumerate(markets):
        groups.setdefault(m, []).append(k)
    idx = [np.array(g) for g in groups.values()]
    rng = np.random.default_rng(7)
    boot = np.empty(n_boot)
    for b in range(n_boot):
        pick = rng.integers(0, len(idx), len(idx))
        boot[b] = evs[np.concatenate([idx[i] for i in pick])].mean()
    return float(boot.std())


def summ(sub: list) -> str:
    if len(sub) < 2:
        return f"N={len(sub)}"
    pnl = np.array([x["pnl"] for x in sub])
    won = np.array([x["won"] for x in sub])
    odds = np.array([x["odds"] for x in sub])
    be = np.array([x["be"] for x in sub])
    se = boot_se(pnl, [x["market_slug"] for x in sub])
    gains, losses = pnl[pnl > 0].sum(), -pnl[pnl < 0].sum()
    return (f"N={len(sub):4d} W={int(won.sum()):3d} L={int((~won).sum()):3d} WR={100 * won.mean():5.1f}% "
            f"odds={odds.mean():.3f} BE={100 * be.mean():5.1f}% exc={100 * (won.mean() - be.mean()):+5.1f} "
            f"EV={pnl.mean():+6.2f} SE={se:4.2f} t={pnl.mean() / se if se else 0:+5.2f} "
            f"tot={pnl.sum():+7.1f} PF={gains / losses if losses else 0:5.2f}")


print("\n== 1. Per akun/strategi (resolved, * = aktif) ==")
for name in [r[0] for r in con.execute("select name from accounts order by created_at, name")]:
    sub = [r for r in rows if r["account"] == name]
    if sub:
        print(f"{'*' if name in ACTIVE else ' '} {name:36s} {summ(sub)}")

print("\n== 2. Kelompok aktif ==")
print(f"semua aktif                         {summ(act)}")
for band in ("45-60", "60-75"):
    print(f"band {band}                          {summ([r for r in act if r['band'] == band])}")
print("\n-- periode sama sejak 26-12-2026 21:25 WIB (akun 60-75 mulai) --")
for band in ("45-60", "60-75"):
    print(f"band {band}                          {summ([r for r in act if r['band'] == band and r['entry_ts'] >= OOS_CUTOFF])}")
print("\n-- pola x band (aktif) --")
for pat in sorted({r["pattern"] for r in act}):
    for band in ("45-60", "60-75"):
        sub = [r for r in act if r["pattern"] == pat and r["band"] == band]
        if sub:
            print(f"{pat:16s} {band}                      {summ(sub)}")
print("\n-- sisi (aktif) --")
for side in ("Up", "Down"):
    print(f"{side:4s}                                {summ([r for r in act if r['side'] == side])}")

print("\n== 3. Karakteristik trade aktif: WON vs LOST ==")
won_rows = [r for r in act if r["won"]]
lost_rows = [r for r in act if not r["won"]]
for feat, label, fmt in (
    ("odds", "odds entry", "{:.4f}"),
    ("be", "titik impas (odds+fee)", "{:.4f}"),
    ("entry_s", "detik entry dalam window", "{:.1f}"),
    ("candle_s", "candle open (S+60/120)", "{:.1f}"),
    ("wid", "lebar BB (%)", "{:.3f}"),
    ("mom_start_bps", "momentum awal window (bps)", "{:+.2f}"),
    ("mom_5m_bps", "momentum 5 mnt sebelum entry (bps)", "{:+.2f}"),
    ("mom_15m_bps", "momentum 15 mnt sebelum entry (bps)", "{:+.2f}"),
    ("post_bps", "gerak sisa window searah (bps)", "{:+.2f}"),
):
    wv = np.array([r[feat] for r in won_rows if not np.isnan(r[feat])])
    lv = np.array([r[feat] for r in lost_rows if not np.isnan(r[feat])])
    print(f"   {label:38s} WON {fmt.format(wv.mean()):>10s} · LOST {fmt.format(lv.mean()):>10s} "
          f"· selisih {fmt.format(wv.mean() - lv.mean()):>10s}")
print(f"   {'candle ke-1 (entry 120-150 dtk)':38s} WON {100 * np.mean([r['candle_s'] == 60 for r in won_rows]):5.1f}% "
      f"· LOST {100 * np.mean([r['candle_s'] == 60 for r in lost_rows]):5.1f}%")
print(f"   {'sisi Up':38s} WON {100 * np.mean([r['side'] == 'Up' for r in won_rows]):5.1f}% "
      f"· LOST {100 * np.mean([r['side'] == 'Up' for r in lost_rows]):5.1f}%")
print(f"   {'jam 12-24 WIB':38s} WON {100 * np.mean([r['hour'] >= 12 for r in won_rows]):5.1f}% "
      f"· LOST {100 * np.mean([r['hour'] >= 12 for r in lost_rows]):5.1f}%")

print("\n== 4. Kelompok aktif -- harga entry ==")
for lo, hi in ((0.45, 0.50), (0.50, 0.55), (0.55, 0.60), (0.60, 0.65), (0.65, 0.70), (0.70, 0.75)):
    sub = [r for r in act if lo <= r["odds"] < hi]
    print(f"{lo:.2f}-{hi:.2f} ({len(sub):3d} trade)              {summ(sub)}")

print("\n== 5. Kelompok aktif -- waktu entry & jam ==")
for c, label in ((60, "candle ke-1 (entry 120-150 dtk)"), (120, "candle ke-2 (entry 180-210 dtk)")):
    print(f"{label:36s} {summ([r for r in act if r['candle_s'] == c])}")
for lo, hi in ((0, 6), (6, 12), (12, 18), (18, 24)):
    print(f"jam WIB {lo:02d}-{hi:02d} ({len([r for r in act if lo <= r['hour'] < hi]):3d} trade)            "
          f"{summ([r for r in act if lo <= r['hour'] < hi])}")

print("\n== 6. Kelompok aktif -- lebar Bollinger (%) ==")
for lo, hi in ((0.0, 0.15), (0.15, 0.25), (0.25, 0.30), (0.30, 0.50), (0.50, 0.70), (0.70, 3.0)):
    sub = [r for r in act if lo <= r["wid"] < hi]
    print(f"{lo:.2f}-{hi:.2f}% ({len(sub):3d} trade)             {summ(sub)}")

print("\n== 7. Stabilitas waktu (sebelum/sesudah 26-12-2026 21:25 WIB) ==")
print("-- 45-60 per pola --")
for pat in ("engulfing-bull", "marubozu-bear", "tweezer-top"):
    for label, cond in (("sebelum", lambda r: r["entry_ts"] < OOS_CUTOFF),
                         ("sesudah", lambda r: r["entry_ts"] >= OOS_CUTOFF)):
        sub = [r for r in act if r["band"] == "45-60" and r["pattern"] == pat and cond(r)]
        print(f"{pat:16s} {label:7s}             {summ(sub)}")
for band in ("45-60", "60-75"):
    for label, cond in (("sebelum", lambda r: r["entry_ts"] < OOS_CUTOFF),
                         ("sesudah", lambda r: r["entry_ts"] >= OOS_CUTOFF)):
        print(f"band {band} {label:7s}                 {summ([r for r in act if r['band'] == band and cond(r)])}")
for label, cond in (
    ("lebar BB 0,30-0,50% sebelum", lambda r: 0.30 <= r["wid"] < 0.50 and r["entry_ts"] < OOS_CUTOFF),
    ("lebar BB 0,30-0,50% sesudah", lambda r: 0.30 <= r["wid"] < 0.50 and r["entry_ts"] >= OOS_CUTOFF),
    ("lebar BB luar sebelum", lambda r: not (0.30 <= r["wid"] < 0.50) and r["entry_ts"] < OOS_CUTOFF),
    ("lebar BB luar sesudah", lambda r: not (0.30 <= r["wid"] < 0.50) and r["entry_ts"] >= OOS_CUTOFF),
):
    print(f"{label:36s} {summ([r for r in act if cond(r)])}")

print("\n== 8. Kandidat filter (post hoc, wajib uji out-of-sample) ==")
cands = [
    ("hanya marubozu-bear 45-60", lambda r: r["band"] == "45-60" and r["pattern"] == "marubozu-bear"),
    ("45-60 tanpa engulfing-bull", lambda r: r["band"] == "45-60" and r["pattern"] != "engulfing-bull"),
    ("semua 60-75 (kandidat stop)", lambda r: r["band"] == "60-75"),
    ("odds 0,70-0,75 (hindari)", lambda r: 0.70 <= r["odds"] < 0.75),
    ("lebar BB 0,30-0,50%", lambda r: 0.30 <= r["wid"] < 0.50),
    ("45-60 + lebar BB 0,30-0,50%", lambda r: r["band"] == "45-60" and 0.30 <= r["wid"] < 0.50),
    ("60-75 + lebar BB 0,30-0,50%", lambda r: r["band"] == "60-75" and 0.30 <= r["wid"] < 0.50),
    ("jam 00-12 WIB", lambda r: r["hour"] < 12),
    ("jam 12-24 WIB", lambda r: r["hour"] >= 12),
    ("candle ke-1 saja", lambda r: r["candle_s"] == 60),
    ("candle ke-2 saja", lambda r: r["candle_s"] == 120),
]
for label, cond in cands:
    print(f"{label:36s} {summ([r for r in act if cond(r)])}")

print("\n== 9. Regresi logistik outcome Up (1 = menang) ~ logit(odds) + fitur (SE cluster per market) ==")
from scipy.special import expit

feat_names = ["logit_odds", "band60_75", "lebarBB", "(lebarBB-0,30)^2", "candle_ke-2", "jam12-24", "sisiUp"]
X = np.array([
    [1.0,
     np.log(r["odds"] / (1 - r["odds"])),
     1.0 if r["band"] == "60-75" else 0.0,
     r["wid"],
     (r["wid"] - 0.30) ** 2,
     1.0 if r["candle_s"] == 120 else 0.0,
     1.0 if r["hour"] >= 12 else 0.0,
     1.0 if r["side"] == "Up" else 0.0]
    for r in act
])
y = np.array([r["won"] for r in act], float)
beta = np.zeros(X.shape[1])
for _ in range(50):
    p = expit(X @ beta)
    beta = beta + np.linalg.solve(X.T @ (X * (p * (1 - p))[:, None]), X.T @ (y - p))
p = expit(X @ beta)
resid = y - p
groups = {}
for k, r in enumerate(act):
    groups.setdefault(r["market_slug"], []).append(k)
meat = np.zeros((X.shape[1], X.shape[1]))
for idx in groups.values():
    idx = np.array(idx)
    g = X[idx].T @ resid[idx]
    meat += np.outer(g, g)
bread = np.linalg.inv(X.T @ (X * (p * (1 - p))[:, None]))
se = np.sqrt(np.diag(bread @ meat @ bread))
for name, b, s in zip(["const"] + feat_names, beta, se):
    print(f"   {name:18s} {b:+8.3f}  SE {s:6.3f}  z {b / s:+6.2f}")
