"""Bandingkan kandidat model nilai wajar P(UP | jarak harga ke open, sisa waktu, volatilitas).

Data: candle Binance BTCUSDT 1m (fetch_candles.py). Tiap market 5 menit
[S, S+300): open_ref = open candle S, close_ref = close candle S+240. Titik
keputusan: penutupan menit ke-1..4 di dalam market (sisa 4..1 menit).

Model:
  M0  random walk: Phi(d / (sigma * sqrt(sisa menit))), tanpa fitting
  M0b sama, dengan satu faktor skala yang dipilih di data train
  M1  regresi logistik pada z saja
  M2  regresi logistik pada z + momentum + volatilitas + jam
  M3  gradient boosting pada fitur mentah (cek nonlinier)

sigma = EWMA return 1 menit, paruh umur 10 menit (terbaik di fv_select.py).
Split waktu: train 60% awal, validasi 20%, test 20% akhir.

Pemakaian: .venv-research/bin/python -I research/fv_model.py [btc_1m.csv]
"""
import sys
import time
from pathlib import Path

import numpy as np
from scipy.stats import norm
from sklearn.ensemble import HistGradientBoostingClassifier
from sklearn.linear_model import LogisticRegression

sys.path.insert(0, str(Path(__file__).resolve().parent))  # -I: path modul riset ditambahkan eksplisit
import fvdata as D  # noqa: E402

data = D.load(sys.argv[1] if len(sys.argv) > 1 else D.DEFAULT_CSV)
ts, op, hi, lo, cl, lr, i, d, m, y, t_dec, t_mkt = (
    data[k] for k in ("ts", "op", "hi", "lo", "cl", "lr", "i", "d", "m", "y", "t_dec", "t_mkt"))
tr, va, te, cut2 = D.splits(t_mkt)
print(f"titik keputusan {len(y)} | train {tr.sum()} · validasi {va.sum()} · test {te.sum()} "
      f"(test mulai {time.strftime('%Y-%m-%d', time.gmtime(cut2))})")

sig = D.ewma_std(lr, 10)[i]
sig360 = D.rolling_std(lr, 360)[i]
z = d / (sig * np.sqrt(m))
r1 = lr[i] / sig
r5 = np.log(cl[i] / cl[i - 5]) / sig
r15 = np.log(cl[i] / cl[i - 15]) / sig360
r60 = np.log(cl[i] / cl[i - 60]) / sig360
rng = hi[i] - lo[i]
pos = np.where(rng > 0, (cl[i] - lo[i]) / np.where(rng > 0, rng, 1), 0.5)
hour = (t_dec % 86400) / 3600.0
hsin, hcos = np.sin(2 * np.pi * hour / 24), np.cos(2 * np.pi * hour / 24)

p0 = norm.cdf(z)
base = D.nll(p0, y)


def report(name, p_all):
    p, yv = p_all[te], y[te]
    diff = D.nll(p, yv) - base[te]  # negatif = lebih baik dari random walk
    print(f"{name:34s} logloss {D.logloss(p, yv):.5f} · brier {np.mean((p - yv) ** 2):.5f} · "
          f"akurasi {100 * np.mean((p > 0.5) == (yv == 1)):5.2f}% · "
          f"Δ vs M0 {diff.mean():+.5f} ± {diff.std() / np.sqrt(len(diff)):.5f}")
    return p_all


print("\n== TEST out-of-sample (20% data terakhir) ==")
report("M0 random walk Phi(z)", p0)
best_s, best_ll = 1.0, D.logloss(p0[tr], y[tr])
for s in np.arange(0.80, 1.401, 0.02):
    ll = D.logloss(norm.cdf(z[tr] / s), y[tr])
    if ll < best_ll:
        best_s, best_ll = s, ll
report(f"M0b Phi(z/{best_s:.2f}) skala dari train", norm.cdf(z / best_s))

m1 = LogisticRegression(max_iter=2000).fit(z[tr].reshape(-1, 1), y[tr])
report("M1 logistik(z)", m1.predict_proba(z.reshape(-1, 1))[:, 1])

names = ["z", "r1", "r5", "r15", "r60", "ln sigma", "ln sigma360", "sisa menit", "posisi", "jam sin", "jam cos"]
X2 = np.column_stack([z, r1, r5, r15, r60, np.log(sig), np.log(sig360), (m - 2.5) / 1.5, pos, hsin, hcos])
mu, sd = X2[tr].mean(axis=0), X2[tr].std(axis=0)
X2s = (X2 - mu) / sd
m2 = LogisticRegression(max_iter=5000).fit(X2s[tr], y[tr])
print("\nKoefisien M2 (fitur terstandarisasi): " + ", ".join(
    f"{nm} {c:+.3f}" for nm, c in sorted(zip(names, m2.coef_[0]), key=lambda t: -abs(t[1]))))
p2 = report("M2 logistik(z + momentum + vol)", m2.predict_proba(X2s)[:, 1])

raw = np.column_stack([d * 1e4, m, sig * 1e4, sig360 * 1e4, r1, r5, r15, r60, pos, hsin, hcos])
m3 = HistGradientBoostingClassifier(
    max_iter=400, learning_rate=0.05, max_leaf_nodes=15, min_samples_leaf=200,
    early_stopping=True, random_state=0,
)
m3.fit(raw[tr], y[tr])
p3 = report("M3 gradient boosting", m3.predict_proba(raw)[:, 1])
print(f"   (M3 berhenti pada iterasi {m3.n_iter_})")

yte, p1t, p3t, mt, dte = y[te], m1.predict_proba(z.reshape(-1, 1))[:, 1][te], p3[te], m[te], d[te]
print("\n== Per sisa menit (test) ==")
print(f"{'sisa':>4s} {'N':>7s} {'logloss M0':>10s} {'logloss M2':>10s} {'logloss M3':>10s} "
      f"{'akurasi':>8s} {'|d| median bps':>14s}")
for mm in (4, 3, 2, 1):
    sel = mt == mm
    print(f"{mm:4d} {sel.sum():7d} {D.logloss(p0[te][sel], yte[sel]):10.5f} {D.logloss(p2[te][sel], yte[sel]):10.5f} "
          f"{D.logloss(p3t[sel], yte[sel]):10.5f} {100 * np.mean((p0[te][sel] > .5) == (yte[sel] == 1)):7.2f}% "
          f"{1e4 * np.median(np.abs(dte[sel])):14.1f}")

print("\n== Kalibrasi M0 di test: probabilitas model vs hasil nyata ==")
bins = np.array([0, .02, .05, .10, .20, .30, .40, .50, .60, .70, .80, .90, .95, .98, 1.0001])
idx = np.digitize(p0[te], bins) - 1
for b in range(len(bins) - 1):
    sel = idx == b
    if sel.sum() < 100:
        continue
    real = yte[sel].mean()
    print(f"   p {bins[b]:.2f}-{bins[b + 1]:.2f}  N={sel.sum():6d}  model {p0[te][sel].mean():.3f}  nyata {real:.3f}  "
          f"selisih {p0[te][sel].mean() - real:+.3f}")
