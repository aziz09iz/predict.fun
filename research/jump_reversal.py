"""Apakah lompatan harga jangka pendek (detik) berbalik? (candle Binance 1 detik)

Model nilai wajar sebelumnya menguji momentum 1-60 menit, bukan skala detik.
Di sini: setiap lompatan |return W detik| >= k x sigma_harian*akar(W) diukur
perubahan harga berikutnya (searah lompatan; negatif = berbalik), dan untuk
lompatan yang jatuh di dalam window 5 menit: hasil window dibandingkan dengan
probabilitas random walk p = Phi(ln(harga/open) / (sigma_ewma10 * akar(sisa
menit))). Membelah sisi yang murah setelah lompatan hanya +EV kalau hasil nyata
di atas p. Event tidak tumpang tindih (lewati 60 detik setelah tiap event).

Pemakaian: .venv-research/bin/python -I research/jump_reversal.py [btc_1s.csv]
Butuh: data/research/btc_1s.csv (fetch_1s.py) dan btc_1m.csv (fetch_candles.py).
"""
import sys
from pathlib import Path

import numpy as np
from scipy.stats import norm

ROOT = Path(__file__).resolve().parents[1]
CSV = Path(sys.argv[1]) if len(sys.argv) > 1 else ROOT / "data" / "research" / "btc_1s.csv"
HORIZONS = (1, 2, 5, 10, 15, 30, 60)

raw = np.genfromtxt(CSV, delimiter=",", names=True, dtype=None, encoding="utf-8")
ts = raw["ts"].astype(np.int64)
x = np.log(raw["close"].astype(float))
N = len(ts)
print(f"{N} detik, {(ts[-1] - ts[0]) / 86400:.1f} hari")

# sigma per detik per hari UTC (normalisasi ambang lompatan menurut regime vol)
day = ts // 86400
r1 = np.full(N, np.nan)
contig = np.diff(ts) == 1
r1[1:][contig] = np.diff(x)[contig]
sd1 = np.zeros(N)
for d in np.unique(day):
    sel = day == d
    sd1[sel] = np.nanstd(r1[sel])

# model random walk window 5 menit: open window, sigma_ewma10 per menit, close akhir
kl = {}
with open(ROOT / "data" / "research" / "btc_1m.csv") as fh:
    next(fh)
    for line in fh:
        p = line.split(",")
        kl[int(p[0])] = (float(p[1]), float(p[4]))
mts = np.array(sorted(kl))
mcl = np.array([kl[t][1] for t in mts])
lr = np.zeros(len(mcl))
lr[1:] = np.log(mcl[1:] / mcl[:-1])
lam = 0.5 ** 0.1
var = np.zeros(len(lr))
var[:60] = np.mean(lr[:60] ** 2)
for k in range(60, len(lr)):
    var[k] = lam * var[k - 1] + (1 - lam) * lr[k] ** 2
msig = np.sqrt(var)
MPOS = {int(t): i for i, t in enumerate(mts)}


def ahead(i, h):
    """Indeks i+h kalau detiknya berurutan, kalau tidak None."""
    j = i + h
    return j if j < N and ts[j] - ts[i] == h else None


def events(W, k):
    """Daftar event (indeks akhir lompatan, arah, ukuran) tanpa tumpang tindih."""
    out = []
    i = W
    while i < N - 61:
        j = i - W
        if ts[i] - ts[j] != W or sd1[i] <= 0:
            i += 1
            continue
        size = x[i] - x[j]
        z = size / (sd1[i] * np.sqrt(W))
        if abs(z) >= k:
            out.append((i, 1 if size > 0 else -1, size))
            i += W + 60
        else:
            i += 1
    return out


print("\n== Perubahan harga setelah lompatan (bps, searah lompatan; negatif = berbalik) ==")
print(f"{'W':>2s} {'k':>2s} {'N':>5s} {'lompatan':>9s} | " + " | ".join(f"{h:>2d}s" for h in HORIZONS))
for W in (1, 2, 5, 15):
    for k in (3, 4, 5):
        ev = events(W, k)
        if len(ev) < 15:
            continue
        cells = []
        for h in HORIZONS:
            f = np.array([s * (x[ahead(i, h)] - x[i]) for i, s, _ in ev if ahead(i, h) is not None]) * 1e4
            cells.append(f"{f.mean():+5.1f}({f.mean() / (f.std(ddof=1) / np.sqrt(len(f))):+.0f})")
        size = np.mean([abs(sz) for _, _, sz in ev]) * 1e4
        print(f"{W:2d} {k:2d} {len(ev):5d} {size:9.1f} | " + " | ".join(f"{c:>10s}" for c in cells))

print("\n== Lompatan di dalam window 5 menit: hasil nyata vs random walk ==")
print("membelah sisi murah (berlawanan arah lompatan). edge = hasil - p (poin probabilitas)")
print(f"{'W':>2s} {'k':>2s} {'N':>5s} {'p rata2':>8s} {'hasil':>6s} {'edge':>7s} {'SE':>5s} | hanya p < 0,25 (murah)")
for W in (1, 2, 5, 15):
    for k in (3, 4, 5):
        ev = events(W, k)
        rows = []
        for i, s, _ in ev:
            S = int(ts[i]) - int(ts[i]) % 300
            b, e = MPOS.get(int(ts[i]) // 60 * 60), MPOS.get(S + 240)
            if b is None or e is None or S not in kl or ts[i] >= S + 270 or msig[b] <= 0:
                continue
            m = (S + 300 - int(ts[i])) / 60.0
            z = (x[i] - np.log(kl[S][0])) / (msig[b] * np.sqrt(m))
            p_up = norm.cdf(z)
            up_won = kl[S + 240][1] > kl[S][0]
            # sisi murah: lompatan turun -> beli Up, lompatan naik -> beli Down
            p = p_up if s < 0 else 1 - p_up
            won = up_won if s < 0 else not up_won
            rows.append((p, won))
        if len(rows) < 15:
            continue
        p = np.array([r[0] for r in rows])
        w = np.array([r[1] for r in rows], float)
        edge = w - p
        cheap = p < 0.25
        extra = (f"N={int(cheap.sum()):4d} p {p[cheap].mean():.3f} hasil {w[cheap].mean():.3f} edge {100 * edge[cheap].mean():+.1f}"
                 if cheap.sum() >= 10 else "N kecil")
        print(f"{W:2d} {k:2d} {len(rows):5d} {p.mean():8.3f} {w.mean():6.3f} {100 * edge.mean():+7.1f} "
              f"{100 * edge.std() / np.sqrt(len(edge)):5.1f} | {extra}")
