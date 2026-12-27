"""Uji pola candle terhadap harga pasar nyata dari data/market_cache.json.

Deteksi 5 pola bot pada candle ke-1/ke-2 yang baru tutup, lalu bandingkan
harga pasar (mid token Up pada waktu sinyal) dengan hasil resmi market:
  - sisi sinyal per band harga (ask = mid + 0,005; spread 1 sen)
  - sisi sinyal di band 0,60-0,75 (kandidat utama) dipecah candle ke-1/ke-2
  - sisi lawan (fade) saat harga sisi sinyal < 0,45
  - pembanding: semua titik candle tanpa syarat pola di band 0,60-0,75

Cache timeseries hanya punya 2-3 titik per market (selang 2 menit), jadi hanya
sebagian sinyal yang punya harga tepat pada waktu sinyal. Harga cache adalah
metrik "chance" (mid), bukan ask asli; ask asli ada di data/quotes.db dan log
bot (skip_odds.py).

Pemakaian: .venv-research/bin/python -I research/pattern_price_check.py
"""
import json
import sys
import time
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))  # -I: path paket ditambahkan eksplisit
from btc_updown.models import UP, Candle  # noqa: E402
from btc_updown.patterns import PATTERN_DIRECTIONS, detect_patterns  # noqa: E402

STAKE, FEE_RATE, HALF_SPREAD = 10.0, 0.02, 0.005
TOP5 = ("engulfing-bull", "marubozu-bear", "marubozu-bull", "tweezer-top", "tweezer-bottom")

candles = []
with open(ROOT / "data" / "research" / "btc_1m.csv") as fh:
    next(fh)
    for line in fh:
        p = line.split(",")
        candles.append(Candle(int(p[0]), float(p[1]), float(p[2]), float(p[3]), float(p[4]), float(p[5])))
cache = json.load(open(ROOT / "data" / "market_cache.json"))
pup = {slug: {t: p for t, p in (m.get("history") or {}).get("Up", [])} for slug, m in cache.items()}
idxs = {c.ts: i for i, c in enumerate(candles)}


def ev(price: float, win: bool) -> float:
    shares = STAKE / price
    fee = shares * FEE_RATE * min(price, 1 - price)
    return (shares - STAKE - fee) if win else (-STAKE - fee)


def boot_se(evs: np.ndarray, markets: list) -> float:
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


sigs = []
for i in range(10, len(candles) - 6):
    c = candles[i]
    S = c.ts - c.ts % 300
    k = (c.ts - S) // 60
    if k not in (1, 2):
        continue
    slug = f"btc-updown-5m-{S}"
    m = cache.get(slug)
    if not m or m.get("resolved") not in ("Up", "Down"):
        continue
    p = pup[slug].get(c.ts + 60)  # sinyal terjadi saat candle tutup
    if p is None or not (0 < p < 1):
        continue
    names = [n for n in detect_patterns(candles[i - 9:i + 1]) if n in TOP5]
    for name in names:
        side = PATTERN_DIRECTIONS[name]
        sigs.append(dict(name=name, side="Up" if side == UP else "Down", k=k, S=S, t=c.ts + 60,
                         p_up=p, p_sig=(p if side == UP else 1 - p), res=m["resolved"]))
print(f"data/market_cache.json: {len(cache)} market · sinyal 5 pola bot dengan harga di waktu sinyal: {len(sigs)} "
      f"({len({s['S'] for s in sigs})} market)")


def report(label: str, sub: list, mirror: bool = False) -> None:
    if len(sub) < 10:
        print(f"   {label:44s} N={len(sub):4d} (terlalu sedikit)")
        return
    evs, wins, prices, markets = [], [], [], []
    for s in sub:
        if mirror:
            price = (1 - s["p_sig"]) + HALF_SPREAD
            win = s["res"] != s["side"]
        else:
            price = s["p_sig"] + HALF_SPREAD
            win = s["res"] == s["side"]
        if price >= 0.995:
            continue
        evs.append(ev(price, win))
        wins.append(win)
        prices.append(price)
        markets.append(s["S"])
    evs = np.array(evs)
    if len(evs) < 10:
        print(f"   {label:44s} N={len(evs):4d} (terlalu sedikit)")
        return
    print(f"   {label:44s} N={len(evs):4d} mkt={len(set(markets)):4d} ask={np.mean(prices):.3f} "
          f"WR={100 * np.mean(wins):5.1f}% EV={evs.mean():+6.2f} (SE klaster {boot_se(evs, markets):.2f})")


print("\n== Sisi sinyal menurut harga mid saat sinyal (ask = mid + 0,005) ==")
for lo, hi in ((0.0, 0.30), (0.30, 0.45), (0.45, 0.55), (0.55, 0.60), (0.60, 0.65),
                (0.65, 0.70), (0.70, 0.75), (0.75, 0.85), (0.85, 1.01)):
    report(f"p_sig {lo:.2f}-{hi:.2f}", [s for s in sigs if lo <= s["p_sig"] < hi])

band = [s for s in sigs if 0.60 <= s["p_sig"] < 0.75]
print("\n== Sinyal di band 0,60-0,75 ==")
report("semua", band)
for k in (1, 2):
    report(f"candle ke-{k}", [s for s in band if s["k"] == k])
cut = int(time.mktime((2026, 12, 22, 0, 0, 0, 0, 0, -1)))
report("sebelum 22 Des 2026", [s for s in band if s["S"] < cut])
report("22 Des 2026 ke atas", [s for s in band if s["S"] >= cut])
for name in TOP5:
    report(name, [s for s in band if s["name"] == name])

print("\n== Cermin: beli sisi LAWAN saat harga sisi sinyal < 0,45 (harga lawan = 1 - mid + 0,005) ==")
for lo, hi in ((0.0, 0.30), (0.30, 0.40), (0.40, 0.45), (0.20, 0.45)):
    report(f"sinyal {lo:.2f}-{hi:.2f}", [s for s in sigs if lo <= s["p_sig"] < hi], mirror=True)
for side in ("Up", "Down"):
    report(f"sinyal {side} 0.20-0.45", [s for s in sigs if 0.20 <= s["p_sig"] < 0.45 and s["side"] == side], mirror=True)

# Pembanding baseline: semua candle (tanpa syarat pola), pakai harga Up pada waktu yang sama
base = []
for i in range(10, len(candles) - 6):
    c = candles[i]
    S = c.ts - c.ts % 300
    k = (c.ts - S) // 60
    if k not in (1, 2):
        continue
    slug = f"btc-updown-5m-{S}"
    m = cache.get(slug)
    if not m or m.get("resolved") not in ("Up", "Down"):
        continue
    p = pup[slug].get(c.ts + 60)
    if p is None or not (0 < p < 1):
        continue
    base.append((S, p, m["resolved"] == "Up"))
print("\n== Pembanding tanpa syarat pola: beli Up saat mid Up 0,60-0,75 ==")
sub = [(S, p, w) for S, p, w in base if 0.60 <= p < 0.75]
evs = np.array([ev(min(p + HALF_SPREAD, 0.999), w) for _, p, w in sub])
print(f"   N={len(sub)} mkt={len({S for S, _, _ in sub})} ask={np.mean([min(p + HALF_SPREAD, 0.999) for _, p, _ in sub]):.3f} "
      f"WR={100 * np.mean([w for _, _, w in sub]):5.1f}% EV={evs.mean():+6.2f} "
      f"(SE klaster {boot_se(evs, [S for S, _, _ in sub]):.2f})")
