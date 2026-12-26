"""Analisis hasil probe_series.py: selisih (nilai wajar - mid) per seri.

Nilai wajar p = Phi(ln(harga/open) / (sigma_ewma10 * sqrt(sisa menit))), dengan
harga = mid top of book Binance dan open = open candle 1m di awal window
market. Diagnostik:
  - spread dan |p - mid|: seberapa jauh harga pasar menyimpang dari nilai wajar
  - korelasi (p - mid) dengan pergerakan harga sejak tick sebelumnya: tanda
    harga pasar tertinggal dari harga spot
  - untuk market yang sudah selesai: EV satu trade per market (tick pertama
    dengan edge > ambang), stake $10, fee Predict. Perlu ratusan market supaya
    bermakna.

Pemakaian: .venv-research/bin/python -I research/analyze_probe.py [probe.csv]
"""
import json
import sys
import time
import urllib.request
from pathlib import Path

import numpy as np
from scipy.stats import norm

ROOT = Path(__file__).resolve().parents[1]
CSV = Path(sys.argv[1]) if len(sys.argv) > 1 else ROOT / "data" / "research" / "series_probe.csv"
STEP = {"5m": 300, "15m": 900}


def klines(symbol, start, end):
    url = (f"https://api.binance.com/api/v3/klines?symbol={symbol}&interval=1m"
           f"&startTime={start * 1000}&endTime={end * 1000}&limit=1000")
    with urllib.request.urlopen(url, timeout=20) as resp:
        rows = json.loads(resp.read())
    return {int(r[0]) // 1000: (float(r[1]), float(r[4])) for r in rows}


raw = np.genfromtxt(CSV, delimiter=",", names=True, dtype=None, encoding="utf-8")
rows = [r for r in raw if str(r["series"]) != "series" and not str(r["price"]).startswith("ERR")]
first = min(int(r["start"]) for r in rows)
now = int(time.time())
candle_cache = {}


def candles(symbol):
    if symbol not in candle_cache:
        candle_cache[symbol] = klines(symbol, first - 600, now)
        time.sleep(0.1)
    return candle_cache[symbol]


print(f"{len(rows)} tick dari {CSV.name}")
print(f"{'seri':>9s} {'tick':>5s} {'mkt':>3s} {'spread med':>10s} {'|p-mid| med':>11s} {'p90':>6s} {'rata2 p-mid':>11s} "
      f"{'korel gerak':>11s} {'mkt selesai':>11s}")
for series in sorted({str(r["series"]) for r in rows}):
    sub = [r for r in rows if str(r["series"]) == series]
    kind = series.split("-")[-1]
    symbol = {"btc": "BTCUSDT", "eth": "ETHUSDT", "bnb": "BNBUSDT"}[series.split("-")[0]]
    kl = candles(symbol)
    step = STEP[kind]
    p, mid, move, slug_id, secs = [], [], [], [], []
    prev_price = {}
    for r in sub:
        start, t = int(r["start"]), int(r["t"])
        if start not in kl:
            continue
        m = max((start + step - t) / 60.0, 1e-9)
        p.append(norm.cdf(np.log(float(r["price"]) / kl[start][0]) / (float(r["sigma"]) * np.sqrt(m))))
        mid.append((float(r["bid"]) + float(r["ask"])) / 2)
        move.append(np.log(float(r["price"]) / prev_price[start]) * 1e4 if start in prev_price else np.nan)
        prev_price[start] = float(r["price"])
        slug_id.append(start)
        secs.append(t)
    p, mid, move, slug_id, secs = map(np.array, (p, mid, move, slug_id, secs))
    mis = p - mid
    spread = np.array([float(r["ask"]) - float(r["bid"]) for r in sub if int(r["start"]) in kl])
    done = sum(1 for s in {int(x) for x in slug_id} if s + step + 60 <= now and (s + step - 60) in kl)
    corr = np.corrcoef(mis[~np.isnan(move)], move[~np.isnan(move)])[0, 1] if (~np.isnan(move)).sum() > 10 else float("nan")
    print(f"{series:>9s} {len(p):5d} {len({int(x) for x in slug_id}):3d} {np.median(spread):10.3f} "
          f"{np.median(np.abs(mis)):11.4f} {np.percentile(np.abs(mis), 90):6.3f} {mis.mean():+11.4f} {corr:+11.3f} {done:11d}")

    # satu trade per market yang sudah selesai: tick pertama dengan edge > ambang
    for thr in (0.02, 0.04):
        taken = {}
        for k, s in enumerate(slug_id):
            bid, ask = float(sub[k]["bid"]), float(sub[k]["ask"])
            e_up, e_dn = p[k] - ask, bid - p[k]
            if int(s) not in taken and max(e_up, e_dn) > thr:
                taken[int(s)] = ("Up", ask) if e_up >= e_dn else ("Down", 1 - bid)
        ev, wins, n = 0.0, 0, 0
        for s, (side, price) in taken.items():
            if s + step + 60 > now or (s + step - 60) not in kl:
                continue
            up_won = kl[s + step - 60][1] > kl[s][0]
            is_win = (side == "Up") == up_won
            ev += ((10.0 / price) - 10.0 if is_win else -10.0) - (10.0 / price) * 0.02 * min(price, 1 - price)
            wins += is_win
            n += 1
        if n:
            print(f"          edge > {thr:.2f}: {n} trade selesai · WR {100 * wins / n:.0f}% · EV/trade {ev / n:+.2f}")
