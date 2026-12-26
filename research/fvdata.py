"""Data titik keputusan untuk model nilai wajar (dipakai skrip fv_*.py).

Market 5 menit [S, S+300) dipetakan ke candle 1m S, S+60, ..., S+240.
Candle ke-k (k=0..4) menutup pada S+60*(k+1): k+1 menit berlalu, 4-k menit
tersisa. Candle k=4 menutup tepat di akhir market (labelnya bocor), jadi titik
keputusan hanya k=0..3.
"""
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
DEFAULT_CSV = ROOT / "data" / "research" / "btc_1m.csv"


def rolling_std(x, w):
    c1 = np.cumsum(np.insert(x, 0, 0.0))
    c2 = np.cumsum(np.insert(x * x, 0, 0.0))
    mean = (c1[w:] - c1[:-w]) / w
    var = (c2[w:] - c2[:-w]) / w - mean * mean
    out = np.full(len(x), np.nan)
    out[w - 1:] = np.sqrt(np.maximum(var, 1e-12))
    return out


def rolling_mean(x, w):
    c1 = np.cumsum(np.insert(x, 0, 0.0))
    out = np.full(len(x), np.nan)
    out[w - 1:] = (c1[w:] - c1[:-w]) / w
    return out


def ewma_std(x, halflife):
    """Std EWMA dari return: bobot paruh umur ``halflife`` periode."""
    lam = 0.5 ** (1.0 / halflife)
    out = np.full(len(x), np.nan)
    v = float(np.nanvar(x[:360]))
    out[:360] = np.sqrt(v)
    for k in range(360, len(x)):
        v = lam * v + (1 - lam) * x[k] * x[k]
        out[k] = np.sqrt(max(v, 1e-12))
    return out


def parkinson_std(hi, lo, w):
    """Std dari rentang high-low (lebih efisien daripada close-to-close)."""
    return np.sqrt(rolling_mean(np.log(hi / lo) ** 2 / (4 * np.log(2)), w))


def logit(p):
    p = np.clip(np.asarray(p, float), 1e-9, 1 - 1e-9)
    return np.log(p / (1 - p))


def logloss(p, y):
    p = np.clip(np.asarray(p, float), 1e-6, 1 - 1e-6)
    return -np.mean(y * np.log(p) + (1 - y) * np.log(1 - p))


def nll(p, y):
    """Negative log likelihood per titik (untuk selisih berpasangan)."""
    p = np.clip(np.asarray(p, float), 1e-6, 1 - 1e-6)
    return -(y * np.log(p) + (1 - y) * np.log(1 - p))


def load(csv=DEFAULT_CSV):
    """Return dict: array candle + titik keputusan (``i`` = index candle keputusan)."""
    data = np.loadtxt(csv, delimiter=",", skiprows=1)
    ts, op, hi, lo, cl = data[:, 0].astype(np.int64), data[:, 1], data[:, 2], data[:, 3], data[:, 4]
    n = len(ts)
    assert np.all(np.diff(ts) == 60), "candle tidak berkesinambungan"
    lr = np.zeros(n)
    lr[1:] = np.log(cl[1:] / cl[:-1])
    starts = np.where(ts % 300 == 0)[0]
    starts = starts[(starts + 4 < n) & (starts >= 400)]
    dec, mk, d, m, y = [], [], [], [], []
    for j in starts:
        if ts[j + 4] != ts[j] + 240:
            continue
        final = cl[j + 4]
        if final == op[j]:
            continue  # seri: label ambigu
        for k in (0, 1, 2, 3):
            i = j + k
            if ts[i] != ts[j] + 60 * k:
                continue
            dec.append(i)
            mk.append(j)
            d.append(np.log(cl[i] / op[j]))
            m.append(4 - k)
            y.append(1.0 if final > op[j] else 0.0)
    return dict(
        ts=ts, op=op, hi=hi, lo=lo, cl=cl, lr=lr,
        i=np.array(dec), j=np.array(mk), d=np.array(d), m=np.array(m).astype(int), y=np.array(y),
        t_dec=ts[np.array(dec)], t_mkt=ts[np.array(mk)],
    )


def splits(t_mkt):
    """Split waktu: train 60% awal, validasi 20%, test 20% akhir."""
    cut1, cut2 = np.quantile(t_mkt, [0.6, 0.8])
    return t_mkt < cut1, (t_mkt >= cut1) & (t_mkt < cut2), t_mkt >= cut2, cut2
