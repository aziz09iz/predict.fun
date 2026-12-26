"""Pilih estimator volatilitas untuk z = d / (sigma * sqrt(sisa menit)) dan cek kalibrasinya.

Pemilihan memakai set validasi (20% tengah); angka akhir dilaporkan di set test
(20% akhir) yang tidak dipakai saat memilih.

Pemakaian: .venv-research/bin/python -I research/fv_select.py [btc_1m.csv]
"""
import sys
import time
from pathlib import Path

import numpy as np
from scipy.stats import norm
from sklearn.linear_model import LogisticRegression

sys.path.insert(0, str(Path(__file__).resolve().parent))  # -I: path modul riset ditambahkan eksplisit
import fvdata as D  # noqa: E402

data = D.load(sys.argv[1] if len(sys.argv) > 1 else D.DEFAULT_CSV)
ts, hi, lo, lr, i, d, m, y, t_mkt = (data[k] for k in ("ts", "hi", "lo", "lr", "i", "d", "m", "y", "t_mkt"))
tr, va, te, cut2 = D.splits(t_mkt)
print(f"titik keputusan {len(y)} | train {tr.sum()} · validasi {va.sum()} · test {te.sum()} "
      f"(test mulai {time.strftime('%Y-%m-%d', time.gmtime(cut2))})")

cands = {}
for w in (15, 30, 60, 120, 360):
    cands[f"std {w}m"] = D.rolling_std(lr, w)
for hl in (10, 20, 40, 80):
    cands[f"ewma hl{hl}"] = D.ewma_std(lr, hl)
for w in (15, 30, 60):
    cands[f"parkinson {w}m"] = D.parkinson_std(hi, lo, w)
s30, s360, s60, p30 = cands["std 30m"], cands["std 360m"], cands["std 60m"], cands["parkinson 30m"]
cands["blend std30+std360"] = np.sqrt(0.5 * s30 ** 2 + 0.5 * s360 ** 2)
cands["blend std60+std360"] = np.sqrt(0.5 * s60 ** 2 + 0.5 * s360 ** 2)
cands["blend park30+std360"] = np.sqrt(0.5 * p30 ** 2 + 0.5 * s360 ** 2)

print("\n== Log loss Phi(z) per estimator volatilitas (z = d / (sigma sqrt(sisa menit))) ==")
print(f"{'estimator':24s} {'validasi':>9s} {'test':>9s} {'skala train':>11s} {'validasi skala':>14s} {'test skala':>10s}")
rows = []
for name, series in cands.items():
    z = d / (series[i] * np.sqrt(m))
    p = norm.cdf(z)
    best_s, best = 1.0, D.logloss(p[tr], y[tr])
    for s in np.arange(0.80, 1.401, 0.02):
        ll = D.logloss(norm.cdf(z[tr] / s), y[tr])
        if ll < best:
            best_s, best = s, ll
    rows.append((D.logloss(p[va], y[va]), name))
    print(f"{name:24s} {D.logloss(p[va], y[va]):9.5f} {D.logloss(p[te], y[te]):9.5f} {best_s:11.2f} "
          f"{D.logloss(norm.cdf(z[va] / best_s), y[va]):14.5f} {D.logloss(norm.cdf(z[te] / best_s), y[te]):10.5f}")

rows.sort()
best_name = rows[0][1]
print(f"\nterbaik di validasi: {best_name}")
z = d / (cands[best_name][i] * np.sqrt(m))
p0 = norm.cdf(z)

print("\n== Kalibrasi di test ==")
bins = np.array([0, .02, .05, .10, .20, .30, .40, .50, .60, .70, .80, .90, .95, .98, 1.0001])
idx = np.digitize(p0[te], bins) - 1
for b in range(len(bins) - 1):
    sel = idx == b
    if sel.sum() < 100:
        continue
    real = y[te][sel].mean()
    print(f"   p {bins[b]:.2f}-{bins[b + 1]:.2f}  N={sel.sum():6d}  model {p0[te][sel].mean():.3f}  nyata {real:.3f}  "
          f"selisih {p0[te][sel].mean() - real:+.3f} ± {np.sqrt(real * (1 - real) / sel.sum()):.3f}")

cal = LogisticRegression(max_iter=2000).fit(D.logit(p0[te]).reshape(-1, 1), y[te])
print(f"\nslope kalibrasi di test (ideal 1.00): {cal.coef_[0][0]:.3f} · intercept (ideal 0): {cal.intercept_[0]:+.3f}")
print(f"bias arah di test: rata-rata p - rata-rata hasil = {p0[te].mean() - y[te].mean():+.4f} "
      f"(frekuensi UP {100 * y[te].mean():.2f}%)")

print("\n== Per sisa menit (test): akurasi arah sekarang vs teori random walk ==")
print(f"{'sisa':>4s} {'N':>7s} {'logloss':>8s} {'teori':>7s} {'nyata':>7s}")
for mm in (4, 3, 2, 1):
    sel = te & (m == mm)
    theory = 0.5 + np.arctan(np.sqrt((5 - mm) / mm)) / np.pi
    actual = np.mean((p0[sel] > 0.5) == (y[sel] == 1))
    print(f"{mm:4d} {sel.sum():7d} {D.logloss(p0[sel], y[sel]):8.5f} {100 * theory:6.2f}% {100 * actual:6.2f}%")
