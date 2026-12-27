"""Uji sinyal microstructure dari data/quotes.db (selain model nilai wajar).

Empat uji, semuanya dengan harga ask asli, fee Predict, stake $10, hold sampai
settle, satu trade per market per uji:
  1. Imbalance top of book (bid_size vs ask_size): regresi logistik outcome Up
     terhadap logit(mid) + imbalance (SE cluster per market), dan EV trade saat
     |imbalance| melewati ambang (beli sisi yang ditekan);
  2. Edge model nilai wajar menurut sisa waktu window;
  3. Fade awal window: beli lawan saat |mid - model| besar di 60 detik pertama;
  4. Reversal mid jangka pendek: beli lawan arah perubahan mid 15/30/60 detik.

Pemakaian: .venv-research/bin/python -I research/quotes_signals.py [quotes.db]
"""
import sqlite3
import sys
from pathlib import Path

import numpy as np
from scipy.special import expit
from scipy.stats import norm

ROOT = Path(__file__).resolve().parents[1]
DB = Path(sys.argv[1]) if len(sys.argv) > 1 else ROOT / "data" / "quotes.db"
STAKE, FEE_RATE = 10.0, 0.02

# candle 1m Binance: ts -> (open, close)
kl = {}
with open(ROOT / "data" / "research" / "btc_1m.csv") as fh:
    next(fh)
    for line in fh:
        p = line.split(",")
        kl[int(p[0])] = (float(p[1]), float(p[4]))
ts_arr = np.array(sorted(kl))
op_arr = np.array([kl[t][0] for t in ts_arr])
cl_arr = np.array([kl[t][1] for t in ts_arr])
lr = np.zeros(len(cl_arr))
lr[1:] = np.log(cl_arr[1:] / cl_arr[:-1])
lam = 0.5 ** 0.1
var = np.zeros(len(lr))
var[:60] = np.mean(lr[:60] ** 2)
for k in range(60, len(lr)):
    var[k] = lam * var[k - 1] + (1 - lam) * lr[k] ** 2
sig = np.sqrt(var)
POS = {int(t): k for k, t in enumerate(ts_arr)}


def model_p(t: int, btc: float, start: int):
    k, j = POS.get(t // 60 * 60 - 60), POS.get(start)
    if k is None or j is None or k < 400 or sig[k] <= 0:
        return None
    minutes_left = max((start + 300 - t) / 60.0, 1e-9)
    return float(norm.cdf(np.log(btc / op_arr[j]) / (sig[k] * np.sqrt(minutes_left))))


def ev(price: float, win: bool) -> float:
    shares = STAKE / price
    fee = shares * FEE_RATE * min(price, 1 - price)
    return (shares - STAKE - fee) if win else (-STAKE - fee)


def cluster_se(evs: np.ndarray, markets: list) -> float:
    groups = {}
    for k, m in enumerate(markets):
        groups.setdefault(m, []).append(k)
    idx = [np.array(g) for g in groups.values()]
    rng = np.random.default_rng(7)
    boot = np.empty(2000)
    for b in range(len(boot)):
        pick = rng.integers(0, len(idx), len(idx))
        boot[b] = evs[np.concatenate([idx[i] for i in pick])].mean()
    return float(boot.std())


def report(label: str, taken: dict, resolved: dict) -> None:
    if len(taken) < 10:
        print(f"   {label:44s} N={len(taken):3d} (terlalu sedikit)")
        return
    sides = {s: side for s, (side, _, _) in taken.items()}
    prices = {s: price for s, (_, price, _) in taken.items()}
    evs = np.array([ev(prices[s], resolved[s] == sides[s]) for s in taken])
    wins = np.mean([resolved[s] == sides[s] for s in taken])
    print(f"   {label:44s} N={len(evs):3d} WR={100 * wins:5.1f}% ask={np.mean(list(prices.values())):.3f} "
          f"EV={evs.mean():+6.2f} SE={cluster_se(evs, list(taken)):5.2f}")


con = sqlite3.connect(f"file:{DB}?mode=ro", uri=True)
con.row_factory = sqlite3.Row
resolved = {r["slug"]: r["resolved"] for r in con.execute("select slug, resolved from quote_markets")}
qs = []
for r in con.execute(
    "select ts, slug, yes_bid, yes_ask, bid_size, ask_size, btc from quotes "
    "where yes_bid is not null and yes_ask is not null order by ts"
):
    if resolved.get(r["slug"]) not in ("Up", "Down"):
        continue
    bid, ask = float(r["yes_bid"]), float(r["yes_ask"])
    if not (0 < bid < ask < 1):
        continue
    t, S = int(r["ts"]), int(r["slug"].rsplit("-", 1)[1])
    bs, asz = r["bid_size"], r["ask_size"]
    qs.append(dict(
        t=t, slug=r["slug"], S=S, rem=S + 300 - t, bid=bid, ask=ask, mid=(bid + ask) / 2,
        imb=(float(bs) - float(asz)) / (float(bs) + float(asz)) if bs is not None and asz is not None else None,
        p=model_p(t, float(r["btc"]), S) if r["btc"] is not None else None,
        out=resolved[r["slug"]],
    ))
print(f"== {DB.name}: {len(qs)} quote dari {len({q['slug'] for q in qs})} market selesai ==")
print(f"quote dengan ukuran top of book: {sum(q['imb'] is not None for q in qs)} · dengan model: {sum(q['p'] is not None for q in qs)}")

# 1) Imbalance
sub = [q for q in qs if q["imb"] is not None]
if len(sub) >= 30:
    X = np.array([[1.0, np.log(q["mid"] / (1 - q["mid"])), q["imb"]] for q in sub])
    y = np.array([q["out"] == "Up" for q in sub], float)
    beta = np.zeros(3)
    for _ in range(30):
        p = expit(X @ beta)
        beta = beta + np.linalg.solve(X.T @ (X * (p * (1 - p))[:, None]), X.T @ (y - p))
    p = expit(X @ beta)
    resid = y - p
    groups = {}
    for k, q in enumerate(sub):
        groups.setdefault(q["slug"], []).append(k)
    meat = np.zeros((3, 3))
    for idx in groups.values():
        idx = np.array(idx)
        g = X[idx].T @ resid[idx]
        meat += np.outer(g, g)
    bread = np.linalg.inv(X.T @ (X * (p * (1 - p))[:, None]))
    se = np.sqrt(np.diag(bread @ meat @ bread))
    print("\n== 1. Imbalance top of book (positif = bid_size > ask_size) ==")
    print(f"   regresi logistik outcome Up ~ logit(mid) + imbalance: koef imbalance {beta[2]:+.3f} "
          f"(SE cluster {se[2]:.3f}, z {beta[2] / se[2]:+.2f}) · koef logit(mid) {beta[1]:+.3f} (SE {se[1]:.3f})")
    for thr in (0.2, 0.3, 0.4, 0.5, 0.6, 0.7):
        taken = {}
        for q in sub:
            side = "Up" if q["imb"] > thr else ("Down" if q["imb"] < -thr else None)
            if side is None:
                continue
            price = q["ask"] if side == "Up" else 1 - q["bid"]
            if q["slug"] not in taken and price < 0.995:
                taken[q["slug"]] = (side, price, q["imb"])
        report(f"imbalance > {thr:.1f} beli sisi itu", taken, resolved)

# 2) Edge model per sisa waktu
print("\n== 2. Trade pertama per market dengan (model - ask) > 0, per sisa waktu ==")
for lo, hi in ((240, 301), (180, 240), (120, 180), (60, 120), (0, 60)):
    taken = {}
    for q in qs:
        if q["p"] is None or not (lo <= q["rem"] < hi):
            continue
        eu, ed = q["p"] - q["ask"], q["bid"] - q["p"]
        if max(eu, ed) <= 0:
            continue
        side, price = ("Up", q["ask"]) if eu >= ed else ("Down", 1 - q["bid"])
        if q["slug"] not in taken and price < 0.995:
            taken[q["slug"]] = (side, price, max(eu, ed))
    report(f"sisa {lo:3d}-{hi:3d} dtk", taken, resolved)

# 3) Fade awal window
print("\n== 3. Fade awal window (60 dtk pertama): beli lawan saat |mid - model| besar ==")
for thr in (0.05, 0.08, 0.10, 0.15):
    taken = {}
    for q in qs:
        if q["p"] is None or q["rem"] < 240:
            continue
        dev = q["mid"] - q["p"]
        if abs(dev) <= thr:
            continue
        side = "Down" if dev > 0 else "Up"
        price = (1 - q["bid"]) if side == "Down" else q["ask"]
        if q["slug"] not in taken and price < 0.995:
            taken[q["slug"]] = (side, price, abs(dev))
    report(f"|mid-model| > {thr:.2f}", taken, resolved)

# 4) Reversal mid jangka pendek
print("\n== 4. Reversal mid: trade pertama saat mid bergerak >= ambang dalam step, beli lawan ==")
by = {}
for q in qs:
    by.setdefault(q["slug"], []).append(q)
for step in (3, 6, 12):
    for thr in (0.03, 0.05, 0.08, 0.10):
        taken = {}
        for slug, rs in by.items():
            for i in range(step, len(rs)):
                move = rs[i]["mid"] - rs[i - step]["mid"]
                if move <= -thr:
                    side, price = "Up", rs[i]["ask"]
                elif move >= thr:
                    side, price = "Down", 1 - rs[i]["bid"]
                else:
                    continue
                if price < 0.995:
                    taken[slug] = (side, price, move)
                    break
        report(f"step {step} ({step * 5:2d} dtk) ambang {thr:.2f}", taken, resolved)
