"""Dua cek pada trade paper (fill ask nyata):

1. Apakah hasil resmi market sama dengan hasil dari candle Binance (open candle
   pertama vs close candle terakhir)?
2. Apakah model nilai wajar dengan harga LIVE saat entry (candle 1 detik
   Binance) cocok dengan harga ask, berbeda dari model dengan close candle
   sinyal yang sudah basi 2-10 detik?

Pemakaian: .venv-research/bin/python -I research/fv_checks.py
"""
import json
import sqlite3
import sys
import time
import urllib.request
from pathlib import Path

import numpy as np
from scipy.stats import norm
from sklearn.linear_model import LogisticRegression

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(Path(__file__).resolve().parent))  # -I: path modul riset ditambahkan eksplisit
import fvdata as D  # noqa: E402

data = D.load()
ts, op, cl = data["ts"], data["op"], data["cl"]
lr = np.zeros(len(cl))
lr[1:] = np.log(cl[1:] / cl[:-1])
SIG = D.ewma_std(lr, 10)
IDX = {int(t): k for k, t in enumerate(ts)}

con = sqlite3.connect(f"file:{ROOT / 'data' / 'paper.db'}?mode=ro", uri=True)
con.row_factory = sqlite3.Row
trades = [dict(r) for r in con.execute(
    "select market_slug, side, odds, pnl, entry_ts, candle_ts, btc_price from positions "
    "where status != 'OPEN' and candle_ts is not null order by entry_ts")]


def klines_1s(t0, t1):
    url = (f"https://api.binance.com/api/v3/klines?symbol=BTCUSDT&interval=1s"
           f"&startTime={t0 * 1000}&endTime={t1 * 1000}&limit=1000")
    with urllib.request.urlopen(url, timeout=20) as resp:
        rows = json.loads(resp.read())
    return {int(r[0]) // 1000: float(r[4]) for r in rows}  # ts -> close


recs, mismatch, checked = [], 0, 0
batch_key, cache = None, {}
for p in trades:
    if p["candle_ts"] + 60 > int(ts[-1]) + 60:
        continue
    start = int(p["market_slug"].rsplit("-", 1)[1])
    j = IDX.get(start)
    if j is None or j + 4 >= len(cl):
        continue
    side_up = p["side"] == "Up"
    won = (p["pnl"] or 0) > 0
    checked += 1
    mismatch += (won if side_up else not won) != (cl[j + 4] > op[j]) and cl[j + 4] != op[j]

    key = p["entry_ts"] - 90  # satu unduhan candle 1 detik mencakup beberapa trade berdekatan
    if key != batch_key:
        cache = klines_1s(key, p["entry_ts"] + 5)
        batch_key = key
        time.sleep(0.12)
    live = cache.get(p["entry_ts"]) or cache.get(p["entry_ts"] - 1)
    if live is None:
        continue
    close_px = p["btc_price"] or cl[IDX[p["candle_ts"]]]
    scale = SIG[IDX[p["candle_ts"]]] * np.sqrt((start + 300 - p["entry_ts"]) / 60.0)
    to_side = lambda v: v if side_up else 1 - v  # noqa: E731
    recs.append(dict(
        won=won, ask=p["odds"], pnl=p["pnl"] or 0.0,
        p_close=to_side(norm.cdf(np.log(close_px / op[j]) / scale)),
        p_live=to_side(norm.cdf(np.log(live / op[j]) / scale)),
        against=np.log(live / close_px) * (1 if side_up else -1) * 1e4,  # bps melawan arah trade
    ))

print(f"== 1. Label: {checked} trade dicek ==")
print(f"hasil resmi != hasil candle Binance: {mismatch} ({100 * mismatch / max(checked, 1):.2f}%)")

won = np.array([r["won"] for r in recs], float)
ask = np.array([r["ask"] for r in recs])
print(f"\n== 2. Harga live saat entry (candle 1 detik), {len(recs)} trade ==")
for key, label in (("p_close", "model pakai close candle sinyal (basi 2-10 detik)"),
                   ("p_live", "model pakai harga live saat entry")):
    ps = np.array([r[key] for r in recs])
    X = np.column_stack([D.logit(ps), D.logit(ask)])
    full = LogisticRegression(max_iter=2000).fit(X, won)
    only_ask = LogisticRegression(max_iter=2000).fit(X[:, 1:], won)
    ll_full = -np.mean(D.nll(full.predict_proba(X)[:, 1], won))
    ll_ask = -np.mean(D.nll(only_ask.predict_proba(X[:, 1:])[:, 1], won))
    print(f"\n-- {label} --")
    print(f"   rata-rata (model - ask) {np.mean(ps - ask):+.4f} · sd {np.std(ps - ask):.4f} · korelasi model-ask {np.corrcoef(ps, ask)[0, 1]:.3f}")
    print(f"   regresi: koef logit(model) {full.coef_[0][0]:+.3f} · koef logit(ask) {full.coef_[0][1]:+.3f} · "
          f"LR stat {2 * len(won) * (ll_full - ll_ask):.1f} (model berguna kalau > 6.6)")
    print(f"   log loss: ask saja {ll_ask:.5f} · model saja {-np.mean(D.nll(ps, won)):.5f} · keduanya {ll_full:.5f}")
    bins = np.array([0, .3, .4, .45, .5, .55, .6, .7, 1.0001])
    idx = np.digitize(ps, bins) - 1
    print(f"   {'p_model':>12s} {'N':>5s} {'model':>7s} {'nyata':>7s} {'ask':>6s}")
    for b in range(len(bins) - 1):
        sel = idx == b
        if sel.sum() >= 20:
            print(f"   {bins[b]:.2f}-{bins[b + 1]:.2f} {sel.sum():5d} {ps[sel].mean():7.3f} {won[sel].mean():7.3f} {ask[sel].mean():6.3f}")

against = np.array([r["against"] for r in recs])
confident = np.array([r["p_close"] for r in recs]) >= 0.70
print(f"\nPergerakan harga dari close candle sinyal ke harga saat entry, melawan arah trade: "
      f"rata-rata {against.mean():+.2f} bps · pada trade model-close >= 0.70 (N={confident.sum()}): {against[confident].mean():+.2f} bps")

pnl = np.array([r["pnl"] for r in recs])
print("\n== 3. Filter edge pada trade paper nyata: hanya ambil (model - ask) > ambang ==")
print("   EV = PnL nyata dari ledger per trade (net fee) · kanan = trade yang dilewati")
for key, label in (("p_live", "model harga live"), ("p_close", "model close candle (basi)")):
    edge = np.array([r[key] - r["ask"] for r in recs])
    print(f"   [{label}]")
    print(f"   {'ambang':>7s} {'N':>5s} {'WR':>7s} {'EV/trade':>9s} | {'dilewai':>8s} {'WR':>6s} {'EV/trade':>9s}")
    for thr in (0.0, 0.02, 0.04):
        sel = edge > thr
        print(f"   {thr:7.2f} {sel.sum():5d} {100 * won[sel].mean():6.1f}% {pnl[sel].mean():+9.2f} | "
              f"{(~sel).sum():8d} {100 * won[~sel].mean():5.1f}% {pnl[~sel].mean():+9.2f}")
