"""Bandingkan model nilai wajar p = Phi(d / (sigma_ewma10 * sqrt(sisa menit))) dengan harga asli.

Sumber harga asli:
  1. ledger paper (data/paper.db): fill nyata + hasil nyata
  2. rekaman quote (data/quotes.db): top of book tiap tick + hasil resmi
     (baru bermakna setelah ratusan market terekam)

Model dipakai dengan harga close candle sinyal. fv_checks.py mengulang dengan
harga live saat entry.

Pemakaian: .venv-research/bin/python -I research/fv_quotes.py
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

# -- candle: CSV + unduhan ulang 6 jam terakhir ------------------------------
data = D.load()
ts0, op0, hi0, lo0, cl0 = (data[k] for k in ("ts", "op", "hi", "lo", "cl"))
now = int(time.time()) // 60 * 60
start = int(ts0[-1]) - 6 * 3600
rows, cursor = [], start * 1000
while cursor < now * 1000:
    url = (f"https://api.binance.com/api/v3/klines?symbol=BTCUSDT&interval=1m&startTime={cursor}"
           f"&endTime={(now + 120) * 1000}&limit=1000")
    with urllib.request.urlopen(url, timeout=20) as resp:
        batch = json.loads(resp.read())
    if not batch:
        break
    rows.extend(batch)
    cursor = int(batch[-1][0]) + 60_000
    time.sleep(0.1)
keep = ts0 < start
ts = np.concatenate([ts0[keep], np.array([int(r[0]) // 1000 for r in rows])])
op = np.concatenate([op0[keep], [float(r[1]) for r in rows]])
cl = np.concatenate([cl0[keep], [float(r[4]) for r in rows]])
lr = np.zeros(len(cl))
lr[1:] = np.log(cl[1:] / cl[:-1])
SIG = D.ewma_std(lr, 10)
IDX = {int(t): k for k, t in enumerate(ts)}


def fair(t, price):
    """(p_up, sigma) pada waktu t dengan harga BTC ``price``; None kalau data kurang."""
    market_start = int(t) // 300 * 300
    i, j = IDX.get(int(t) // 60 * 60 - 60), IDX.get(market_start)  # candle terakhir yang tutup, candle pembuka
    if i is None or j is None or i < 400:
        return None, None
    minutes_left = max((market_start + 300 - t) / 60.0, 1e-9)
    return norm.cdf(np.log(price / op[j]) / (SIG[i] * np.sqrt(minutes_left))), SIG[i]


def show_calibration(ps, won, ask, label):
    print(f"\n{label}")
    print(f"   {'p_model':>12s} {'N':>5s} {'model':>7s} {'nyata':>7s} {'ask':>6s}")
    bins = np.array([0, .3, .4, .45, .5, .55, .6, .7, 1.0001])
    idx = np.digitize(ps, bins) - 1
    for b in range(len(bins) - 1):
        sel = idx == b
        if sel.sum() >= 20:
            print(f"   {bins[b]:.2f}-{bins[b + 1]:.2f} {sel.sum():5d} {ps[sel].mean():7.3f} {won[sel].mean():7.3f} {ask[sel].mean():6.3f}")


def show_incremental(ps, won, ask, label):
    """Apakah model menambah informasi di luar ask? (regresi hasil ~ logit(model) + logit(ask))."""
    X = np.column_stack([D.logit(ps), D.logit(ask)])
    full = LogisticRegression(max_iter=2000).fit(X, won)
    only_ask = LogisticRegression(max_iter=2000).fit(X[:, 1:], won)
    ll_full = -np.mean(D.nll(full.predict_proba(X)[:, 1], won))
    ll_ask = -np.mean(D.nll(only_ask.predict_proba(X[:, 1:])[:, 1], won))
    stat = 2 * len(won) * (ll_full - ll_ask)
    print(f"\n{label}: koef logit(model) {full.coef_[0][0]:+.3f} · koef logit(ask) {full.coef_[0][1]:+.3f} · LR stat {stat:.1f} "
          f"(model berguna kalau > 6.6)")
    print(f"   log loss: ask saja {ll_ask:.5f} · model saja {-np.mean(D.nll(ps, won)):.5f} · keduanya {ll_full:.5f}")


# 1. Ledger paper: fill nyata -------------------------------------------------
con = sqlite3.connect(f"file:{ROOT / 'data' / 'paper.db'}?mode=ro", uri=True)
con.row_factory = sqlite3.Row
recs = []
for p in con.execute(
    "select account, market_slug, side, odds, pnl, candle_ts, btc_price from positions "
    "where status != 'OPEN' and candle_ts is not null order by entry_ts"
):
    if p["candle_ts"] + 60 > int(ts[-1]) + 60:
        continue
    price = p["btc_price"] or cl[IDX[p["candle_ts"]]]
    ph, _ = fair(p["candle_ts"] + 60, price)  # sinyal: penutupan candle sinyal
    if ph is None:
        continue
    side_up = p["side"] == "Up"
    recs.append(dict(
        account=p["account"], won=(p["pnl"] or 0) > 0, pnl=p["pnl"] or 0.0, ask=p["odds"],
        p_side=ph if side_up else 1 - ph,  # probabilitas model untuk sisi yang dibeli
    ))
edge = np.array([r["p_side"] - r["ask"] for r in recs])  # model - ask yang dibayar
won = np.array([r["won"] for r in recs], float)
pnl = np.array([r["pnl"] for r in recs])
ps = np.array([r["p_side"] for r in recs])
ask = np.array([r["ask"] for r in recs])
print(f"== 1. Ledger paper: {len(recs)} trade dengan fill ask nyata ==")
print(f"rata-rata (model - ask) {edge.mean():+.4f} · median {np.median(edge):+.4f} · sd {edge.std():.4f}")
show_calibration(ps, won, ask, "Kalibrasi model pada trade paper (sisi yang dibeli):")
show_incremental(ps, won, ask, "Model menambah informasi di luar ask?")
print("\nKalau hanya ambil trade dengan (model - ask) > ambang (hasil nyata dari ledger, net fee):")
print(f"{'ambang':>8s} {'N':>5s} {'WR':>7s} {'EV/trade':>9s} | {'sisa N':>6s} {'WR':>6s} {'EV':>7s}")
for thr in (0.0, 0.02, 0.04, 0.06, 0.08):
    sel = edge > thr
    if sel.sum() and (~sel).sum():
        print(f"{thr:8.2f} {sel.sum():5d} {100 * won[sel].mean():6.1f}% {pnl[sel].mean():+9.2f} | "
              f"{(~sel).sum():6d} {100 * won[~sel].mean():5.1f}% {pnl[~sel].mean():+7.2f}")

# 2. Rekaman quote tiap tick -------------------------------------------------
qcon = sqlite3.connect(f"file:{ROOT / 'data' / 'quotes.db'}?mode=ro", uri=True)
qcon.row_factory = sqlite3.Row
resolved = {r["slug"]: r["resolved"] for r in qcon.execute("select slug, resolved from quote_markets")}
q = []
for r in qcon.execute(
    "select ts, slug, candle_ts, btc, yes_bid, yes_ask from quotes "
    "where btc is not null and yes_ask is not null and yes_bid is not null order by ts"
):
    t = int(r["ts"])
    start = int(r["slug"].rsplit("-", 1)[1])
    i = IDX.get(int(r["candle_ts"]))
    if i is None or start + 300 > int(ts[-1]) + 60:
        continue
    ph, _ = fair(t, float(r["btc"]))
    if ph is None:
        continue
    q.append(dict(t=t, slug=r["slug"], since=t - (int(r["candle_ts"]) + 60), p=ph,
                  bid=float(r["yes_bid"]), ask=float(r["yes_ask"]),
                  move=np.log(float(r["btc"]) / cl[i]) * 1e4))  # pergerakan sejak candle terakhir tutup (bps)
markets = len({x["slug"] for x in q})
span = (time.strftime("%d %H:%M", time.gmtime(q[0]["t"] + 7 * 3600)) + ".."
        + time.strftime("%d %H:%M", time.gmtime(q[-1]["t"] + 7 * 3600)) + " WIB") if q else "-"
print(f"\n== 2. Rekaman quote: {len(q)} tick dari {markets} market ({span}) ==")
if q:
    mid = np.array([(x["bid"] + x["ask"]) / 2 for x in q])
    spread = np.array([x["ask"] - x["bid"] for x in q])
    p_arr, move, since = np.array([x["p"] for x in q]), np.array([x["move"] for x in q]), np.array([x["since"] for x in q])
    mis = p_arr - mid
    print(f"spread ask-bid: median {np.median(spread):.3f} · p90 {np.percentile(spread, 90):.3f}")
    print(f"model - mid: rata-rata {mis.mean():+.4f} · sd {mis.std():.4f} · |selisih| median {np.median(np.abs(mis)):.4f} "
          f"· p90 {np.percentile(np.abs(mis), 90):.4f}")
    print(f"korelasi (model - mid) dengan pergerakan harga sejak candle tutup: {np.corrcoef(mis, move)[0, 1]:+.3f}")
    print("|model - mid| menurut detik sejak candle terakhir tutup:")
    for lo, hi in ((0, 2), (3, 15), (16, 30), (31, 59)):
        sel = (since >= lo) & (since <= hi)
        if sel.sum() >= 10:
            print(f"   {lo:2d}-{hi:2d} detik  N={sel.sum():5d}  rata-rata {np.abs(mis[sel]).mean():.4f}")
    print("\nSatu trade per market (tick pertama dengan edge = model - harga > ambang), stake $10, fee Predict:")
    print(f"{'ambang':>7s} {'N':>4s} {'Up':>3s} {'Down':>4s} {'WR':>6s} {'EV/trade':>9s}")
    for thr in (0.0, 0.02, 0.04, 0.06):
        taken = {}
        for x in q:
            e_up, e_dn = x["p"] - x["ask"], x["bid"] - x["p"]
            if x["slug"] not in taken and resolved.get(x["slug"]) and max(e_up, e_dn) > thr:
                taken[x["slug"]] = ("Up", x["ask"]) if e_up >= e_dn else ("Down", 1 - x["bid"])
        if not taken:
            continue
        wins = ev = 0.0
        for slug, (side, price) in taken.items():
            is_win = resolved[slug] == side
            wins += is_win
            ev += ((10.0 / price) - 10.0 if is_win else -10.0) - (10.0 / price) * 0.02 * min(price, 1 - price)
        n_up = sum(1 for side, _ in taken.values() if side == "Up")
        print(f"{thr:7.2f} {len(taken):4d} {n_up:3d} {len(taken) - n_up:4d} {100 * wins / len(taken):5.1f}% {ev / len(taken):+9.2f}")
