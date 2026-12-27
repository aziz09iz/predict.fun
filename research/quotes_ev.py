"""EV tick-level dari rekaman quote asli (data/quotes.db) + model nilai wajar.

Membaca setiap snapshot top-of-book Up (yes_bid/yes_ask) beserta harga BTC saat
itu, lalu menguji:
  1. kalibrasi pasar: WR vs harga rata-rata per kelompok harga (sisi Up di ask
     dan sisi Down di 1 - yes_bid);
  2. EV membeli favorit di akhir window (sisa < 60 / 120 detik);
  3. EV model nilai wajar p = Phi(ln(BTC/open) / (sigma_ewma10 * sqrt(sisa
     menit))) pada tick mana pun: tick pertama per market dengan (p - harga) >
     ambang, satu trade per market, stake $10, fee Predict, hold sampai settle.

Semua trade memakai ask asli (Up = yes_ask, Down = 1 - yes_bid), jadi sudah
termasuk spread. Perekam quote menyimpan 1 snapshot tiap 5 detik, 12 market per
jam (lihat src/btc_updown/quotes.py). Untuk hasil yang bermakna perlu ratusan
market; numerik diulang otomatis saat quotes.db bertambah.

Pemakaian: .venv-research/bin/python -I research/quotes_ev.py [quotes.db]
"""
import sqlite3
import sys
import time
from pathlib import Path

import numpy as np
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
    """Probabilitas Up menurut model nilai wajar; None kalau data candle kurang."""
    k, j = POS.get(t // 60 * 60 - 60), POS.get(start)
    if k is None or j is None or k < 400 or sig[k] <= 0:
        return None
    minutes_left = max((start + 300 - t) / 60.0, 1e-9)
    return float(norm.cdf(np.log(btc / op_arr[j]) / (sig[k] * np.sqrt(minutes_left))))


def ev(price: float, win: bool) -> float:
    shares = STAKE / price
    fee = shares * FEE_RATE * min(price, 1 - price)
    return (shares - STAKE - fee) if win else (-STAKE - fee)


def boot_se(evs: np.ndarray, markets) -> float:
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


con = sqlite3.connect(f"file:{DB}?mode=ro", uri=True)
con.row_factory = sqlite3.Row
resolved = {r["slug"]: r["resolved"] for r in con.execute("select slug, resolved from quote_markets")}
qs = []
for r in con.execute(
    "select ts, slug, candle_ts, btc, yes_bid, yes_ask from quotes "
    "where yes_bid is not null and yes_ask is not null and btc is not null order by ts"
):
    slug = r["slug"]
    start = int(slug.rsplit("-", 1)[1])
    t = int(r["ts"])
    outcome = resolved.get(slug)
    if outcome not in ("Up", "Down"):
        continue
    bid, ask = float(r["yes_bid"]), float(r["yes_ask"])
    if not (0 < bid < ask < 1):
        continue
    qs.append(dict(t=t, slug=slug, S=start, rem=start + 300 - t, btc=float(r["btc"]),
                    bid=bid, ask=ask, outcome=outcome, p=model_p(t, float(r["btc"]), start)))
markets = sorted({q["slug"] for q in qs})
span = (time.strftime("%d-%m %H:%M", time.gmtime(min(q["t"] for q in qs) + 7 * 3600)) + " s.d. "
        + time.strftime("%d-%m %H:%M", time.gmtime(max(q["t"] for q in qs) + 7 * 3600)) + " WIB") if qs else "-"
print(f"== {DB.name}: {len(qs)} quote dari {len(markets)} market selesai ({span}) ==")
if not qs:
    raise SystemExit
print(f"per market: {len(qs) / len(markets):.1f} quote · spread median {np.median([q['ask'] - q['bid'] for q in qs]):.3f} "
      f"· quote dengan model {sum(1 for q in qs if q['p'] is not None)}")

print("\n== 1. Kalibrasi pasar per kelompok mid (semua tick) ==")
print(f"{'mid':>10s} {'N':>5s} {'mid':>6s} {'WR Up':>7s} {'selisih':>8s}")
mid = np.array([(q["bid"] + q["ask"]) / 2 for q in qs])
won_up = np.array([q["outcome"] == "Up" for q in qs], float)
edges = [0, 0.1, 0.2, 0.3, 0.4, 0.5, 0.6, 0.7, 0.8, 0.9, 1.0001]
for lo, hi in zip(edges, edges[1:]):
    sel = (mid >= lo) & (mid < hi)
    if sel.sum() >= 10:
        se = np.sqrt(won_up[sel].mean() * (1 - won_up[sel].mean()) / sel.sum())
        print(f"{lo:5.2f}-{hi:5.2f} {sel.sum():5d} {mid[sel].mean():6.3f} {100 * won_up[sel].mean():6.1f}% "
              f"{100 * (won_up[sel].mean() - mid[sel].mean()):+7.1f} ±{100 * se:.1f}")

print("\n== 2. Beli favorit di akhir window (satu trade per market+sisi, hold sampai settle) ==")
for label, max_rem, min_ask in (("sisa < 60 dtk, harga >= 0.90", 60, 0.90),
                                  ("sisa < 120 dtk, harga >= 0.80", 120, 0.80),
                                  ("sisa < 120 dtk, harga >= 0.90", 120, 0.90)):
    for side in ("Up", "Down"):
        taken = {}
        for q in qs:
            price = q["ask"] if side == "Up" else 1 - q["bid"]
            if q["rem"] < max_rem and price >= min_ask and price < 0.995 and q["slug"] not in taken:
                taken[q["slug"]] = price
        if len(taken) < 5:
            print(f"   {label:32s} {side:4s} N={len(taken):3d} (sedikit)")
            continue
        evs = np.array([ev(p, resolved[s] == side) for s, p in taken.items()])
        wr = np.mean([resolved[s] == side for s in taken])
        print(f"   {label:32s} {side:4s} N={len(evs):3d} WR={100 * wr:5.1f}% ask={np.mean(list(taken.values())):.3f} "
              f"EV={evs.mean():+6.2f} SE={boot_se(evs, list(taken)):5.2f}")

print("\n== 3. Model nilai wajar: tick pertama per market dengan (p - ask) > ambang ==")
sub = [q for q in qs if q["p"] is not None]
print(f"   {len(sub)} quote dengan model dari {len({q['slug'] for q in sub})} market")
for thr in (0.0, 0.02, 0.04, 0.06):
    taken = {}
    for q in sub:
        e_up, e_dn = q["p"] - q["ask"], q["bid"] - q["p"]
        if q["slug"] in taken or max(e_up, e_dn) <= thr:
            continue
        side, price = ("Up", q["ask"]) if e_up >= e_dn else ("Down", 1 - q["bid"])
        if price < 0.995:
            taken[q["slug"]] = (side, price, max(e_up, e_dn))
    if not taken:
        print(f"   ambang {thr:.2f}: 0 trade")
        continue
    evs = np.array([ev(p, resolved[s] == side) for s, (side, p, _) in taken.items()])
    wr = np.mean([resolved[s] == side for s, (side, p, _) in taken.items()])
    print(f"   ambang {thr:.2f}: N={len(evs):3d} WR={100 * wr:5.1f}% ask={np.mean([p for _, p, _ in taken.values()]):.3f} "
          f"EV={evs.mean():+6.2f} SE={boot_se(evs, list(taken)):5.2f}")
