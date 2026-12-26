"""Apakah pola candle membawa informasi di luar random walk? (6 bulan, tanpa harga pasar)

Di tiap candle 1m yang tutup sebagai candle ke-1 atau ke-2 dalam window 5 menit
(sama seperti jendela entry bot), semua pola dideteksi, lalu hasil window
dibandingkan dengan model nilai wajar di close itu:
p = Phi(ln(close/open window) / (sigma_ewma10 * sqrt(sisa menit))).
Edge = P(menang | pola, p) - p. Kalau pasar sebaik model, edge inilah yang bisa
diambil dari pasar. Ini uji independen atas temuan log 4 hari (skip_odds.py):
kalau di sini nol, temuan itu kemungkinan derau.

Pemakaian: .venv-research/bin/python -I research/pattern_edge.py
"""
import math
import sys
from collections import defaultdict
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))  # -I: path paket ditambahkan eksplisit
from btc_updown.models import DOWN, UP, Candle  # noqa: E402
from btc_updown.patterns import PATTERN_DIRECTIONS, detect_patterns  # noqa: E402

TOP5 = ("engulfing-bull", "marubozu-bear", "marubozu-bull", "tweezer-top", "tweezer-bottom")
candles = []
with open(ROOT / "data" / "research" / "btc_1m.csv") as fh:
    next(fh)
    for line in fh:
        p = line.split(",")
        candles.append(Candle(int(p[0]), float(p[1]), float(p[2]), float(p[3]), float(p[4]), float(p[5])))
cl = np.array([c.close for c in candles])
lr = np.zeros(len(cl))
lr[1:] = np.log(cl[1:] / cl[:-1])
lam = 0.5 ** 0.1
var = np.zeros(len(lr))
var[:60] = np.mean(lr[:60] ** 2)
for k in range(60, len(lr)):
    var[k] = lam * var[k - 1] + (1 - lam) * lr[k] ** 2
sig = np.sqrt(var)
POS = {c.ts: i for i, c in enumerate(candles)}
print(f"{len(candles)} candle, {len(POS)} menit unik")


def phi(z):
    return 0.5 * (1 + math.erf(z / math.sqrt(2)))


obs = []  # (pattern, k, p_side, win, fwd_bps, start)
for i in range(10, len(candles) - 6):
    c = candles[i]
    S = c.ts - c.ts % 300
    k = (c.ts - S) // 60
    if k not in (1, 2) or sig[i] <= 0:
        continue
    j, e = POS.get(S), POS.get(S + 240)
    if j is None or e is None:
        continue
    op, end = candles[j].open, candles[e].close
    if end == op:
        continue
    up_won = end > op
    p_up = phi(math.log(c.close / op) / (sig[i] * math.sqrt(4 - k)))
    names = detect_patterns(candles[i - 9:i + 1])
    if not names:
        continue
    fwd = math.log(end / c.close) * 1e4
    for name in names:
        side = PATTERN_DIRECTIONS[name]
        up = side == UP
        obs.append((name, k, p_up if up else 1 - p_up, up_won == up, fwd if up else -fwd, S))
print(f"{len(obs)} sinyal pola pada candle ke-1/ke-2 window\n")


def report(name, sel):
    if len(sel) < 30:
        return
    p = np.array([o[2] for o in sel])
    w = np.array([o[3] for o in sel], float)
    f = np.array([o[4] for o in sel])
    edge = w - p
    t_fwd = f.mean() / (f.std(ddof=1) / np.sqrt(len(f)))
    print(f"   {name:34s} N={len(sel):5d} p={p.mean():.3f} hasil={w.mean():.3f} edge={100 * edge.mean():+5.1f} poin "
          f"(SE {100 * edge.std() / np.sqrt(len(edge)):.1f}) · lanjutan {f.mean():+5.1f} bps (t {t_fwd:+.1f})")


BANDS = ((0, 0.45), (0.45, 0.60), (0.60, 0.75), (0.75, 0.85), (0.85, 1.01))
print("== Edge menurut band nilai wajar p (seluruh 6 bulan, candle ke-1 dan ke-2) ==")
for name in TOP5 + ("(semua 20 pola)",):
    sel_name = [o for o in obs if name.startswith("(") or o[0] == name]
    print(f"-- {name} --")
    for lo, hi in BANDS:
        report(f"p {lo:.2f}-{hi:.2f}", [o for o in sel_name if lo <= o[2] < hi])
pool = [o for o in obs if o[0] in TOP5]
print("\n== Kelima pola bot, band 0,60-0,75: belahan waktu dan nomor candle ==")
mid = (min(o[5] for o in pool) + max(o[5] for o in pool)) // 2
band = [o for o in pool if 0.60 <= o[2] < 0.75]
report("semua", band)
report("belahan pertama", [o for o in band if o[5] < mid])
report("belahan kedua", [o for o in band if o[5] >= mid])
report("candle ke-1 (sisa 3 menit)", [o for o in band if o[1] == 1])
report("candle ke-2 (sisa 2 menit)", [o for o in band if o[1] == 2])
report("sisi UP", [o for o in band if PATTERN_DIRECTIONS[o[0]] == UP])
report("sisi DOWN", [o for o in band if PATTERN_DIRECTIONS[o[0]] == DOWN])
print("\n== pembanding: semua titik tanpa pola, band 0,60-0,75 ==")
allp = []
for i in range(10, len(candles) - 6):
    c = candles[i]
    S = c.ts - c.ts % 300
    k = (c.ts - S) // 60
    if k not in (1, 2) or sig[i] <= 0:
        continue
    j, e = POS.get(S), POS.get(S + 240)
    if j is None or e is None or candles[e].close == candles[j].open:
        continue
    p_up = phi(math.log(c.close / candles[j].open) / (sig[i] * math.sqrt(4 - k)))
    for up in (True, False):
        p = p_up if up else 1 - p_up
        allp.append((None, k, p, (candles[e].close > candles[j].open) == up, 0.0, S))
inband = lambda o: 0.60 <= o[2] < 0.75  # noqa: E731
report("tanpa syarat pola", [o for o in allp if inband(o)])
for k in (1, 2):
    report(f"tanpa pola, candle ke-{k}", [o for o in allp if inband(o) and o[1] == k])
print("   (pembanding pola: candle ke-1 +1,5 poin, candle ke-2 +4,9 poin)")

print("\n== Garis dasar tiap band (tanpa syarat pola) ==")
for lo, hi in BANDS:
    report(f"p {lo:.2f}-{hi:.2f}", [o for o in allp if lo <= o[2] < hi])

print("\n== Hanya minggu log (20-26 Des 2026): pola vs tanpa pola, band 0,60-0,75 ==")
import time  # noqa: E402
w0 = int(time.mktime((2026, 12, 20, 0, 0, 0, 0, 0, -1)))
report("pola (5 pola bot)", [o for o in band if o[5] >= w0])
report("tanpa syarat pola", [o for o in allp if inband(o) and o[5] >= w0])
for name in TOP5:
    report(name, [o for o in pool if inband(o) and o[5] >= w0 and o[0] == name])

# ---- saringan tambahan: selaras tren (return 15/60 menit sebelum sinyal) dan regime vol
print("\n== Saringan pada pola (semua band 0,45-0,85): edge pola vs edge titik tanpa pola dengan kondisi sama ==")
trend, vol = {}, {}
for i in range(10, len(candles) - 6):
    trend[candles[i].ts] = (math.log(cl[i] / cl[i - 15]), math.log(cl[i] / cl[i - 60]))
    vol[candles[i].ts] = sig[i] / (np.median(sig[max(0, i - 720):i]) or 1e-9)
pos_ts = {c.ts: i for i, c in enumerate(candles)}
# titik tanpa pola perlu arah: simpan sebagai (side_is_up, p, win, ts)
base_pts = []
for i in range(10, len(candles) - 6):
    c = candles[i]
    S = c.ts - c.ts % 300
    k = (c.ts - S) // 60
    if k not in (1, 2) or sig[i] <= 0:
        continue
    j, e = POS.get(S), POS.get(S + 240)
    if j is None or e is None or candles[e].close == candles[j].open:
        continue
    p_up = phi(math.log(c.close / candles[j].open) / (sig[i] * math.sqrt(4 - k)))
    up_won = candles[e].close > candles[j].open
    for up in (True, False):
        p = p_up if up else 1 - p_up
        if 0.45 <= p < 0.85:
            base_pts.append((up, p, up_won == up, c.ts))
# semua titik tanpa pola tidak disimpan di allp; hitung ulang ringkas dengan arah
for label, key, buckets in (
    ("tren 15 menit", 0, ("searah", "berlawanan")),
    ("tren 60 menit", 1, ("searah", "berlawanan")),
    ("regime vol (sigma EWMA / median 12 jam)", None, ("rendah <0,7", "sedang", "tinggi >1,4")),
):
    print(f"-- {label} --")
    for b in buckets:
        def match(ts, up):
            if key is not None:
                same = (trend[ts][key] > 0) == up
                return same if b == "searah" else not same
            v = vol[ts]
            return v < 0.7 if b.startswith("rendah") else (v > 1.4 if b.startswith("tinggi") else 0.7 <= v <= 1.4)
        ps = [o for o in pool if 0.45 <= o[2] < 0.85 and o[5] in POS and match(o[5], PATTERN_DIRECTIONS[o[0]] == UP)]
        bs = [x for x in base_pts if match(x[3], x[0])]
        report(f"pola {b:16s}", ps)
        report(f"tanpa pola {b:11s}", [(None, 0, x[1], x[2], 0.0, 0) for x in bs])
