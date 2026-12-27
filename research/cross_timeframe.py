"""Konsistensi harga BTC 5m vs BTC 15m di Predict (kontrak harga titik, definisi sama).

Kedua market membandingkan harga BTC pada akhir window dengan harga pada awal
window, jadi harga 5m dan 15m pada saat yang sama harus konsisten:

    z = Phi^-1(mid),  sisa waktu m = (akhir - t) / 60 menit
    L5  = z5 * sigma * sqrt(m5) + ln(start_5m / start_15m)   = ln(P(t) / start_15m) menurut 5m
    L15 = z15 * sigma * sqrt(m15)                            = ln(P(t) / start_15m) menurut 15m
    D   = L15 - L5  (basis poin)

Kalau pasar efisien, D sekitar 0. Selisih besar = harga 5m dan 15m tidak
sepakat soal harga spot saat ini: salah satunya tertinggal. Skrip menguji apakah
selisih itu bisa diambil dengan membeli sisi yang lebih murah di market yang
tertinggal (satu trade per market+sisi, hold sampai settle, fee Predict).

Hasil resmi (outcome, startPrice, endPrice) diambil dari API Predict dan
disimpan ke data/research/ctf_res.json.

Pemakaian: .venv-research/bin/python -I research/cross_timeframe.py [probe.csv]
Butuh: API key Predict di .env proyek (PREDICTFUN_API_KEY).
"""
import bisect
import csv
import json
import os
import sys
import time
import urllib.request
from pathlib import Path

import numpy as np
from scipy.stats import norm

ROOT = Path(__file__).resolve().parents[1]
CSV = Path(sys.argv[1]) if len(sys.argv) > 1 else ROOT / "data" / "research" / "series_probe.csv"
RES_CACHE = ROOT / "data" / "research" / "ctf_res.json"
STAKE, FEE_RATE = 10.0, 0.02
API = "https://api.predict.fun/v1"


def api_key() -> str:
    env = ROOT / ".env"
    for raw in env.read_text().splitlines() if env.exists() else []:
        line = raw.strip()
        if line.startswith("PREDICTFUN_API_KEY="):
            return line.split("=", 1)[1].strip().strip("\"'")
    return os.environ.get("PREDICTFUN_API_KEY", "")


def get(path: str, key: str):
    req = urllib.request.Request(
        API + path,
        headers={"User-Agent": "curl/8.5", "Accept": "application/json", "x-api-key": key},
    )
    with urllib.request.urlopen(req, timeout=20) as resp:
        return json.loads(resp.read())


def load_resolutions() -> dict:
    """{("btc-5m"|"btc-15m", start): {outcome, start, end}} dengan cache JSON."""
    res = {}
    if RES_CACHE.exists():
        for k, v in json.loads(RES_CACHE.read_text()).items():
            s, S = k.split("|")
            res[(s, int(S))] = v
    return res


def fetch_resolutions(starts: dict, res: dict) -> None:
    """Ambil hasil resmi untuk window yang belum ada di cache."""
    key = api_key()
    missing = [(s, S) for s, ss in starts.items() for S in ss if (s, S) not in res]
    for i, (series, S) in enumerate(missing, 1):
        prefix = "btc-updown-15m" if series == "btc-15m" else "btc-updown-5m"
        try:
            data = get(f"/categories/{prefix}-{S}", key)["data"]
            mk = data["markets"][0]
            r = mk.get("resolution") or {}
            vd = mk.get("variantData") or {}
            res[(series, S)] = dict(
                outcome=r.get("name"), start=vd.get("startPrice"), end=vd.get("endPrice"),
                status=mk.get("status"),
            )
        except Exception as exc:  # best effort: window lama bisa 404
            res[(series, S)] = dict(outcome=None, start=None, end=None, status=f"ERR {type(exc).__name__}")
        if i % 10 == 0:
            time.sleep(0.2)
    payload = {f"{k[0]}|{k[1]}": v for k, v in res.items()}
    RES_CACHE.write_text(json.dumps(payload))


def ev(price: float, win: bool) -> float:
    """PnL satu trade $10 net fee Predict (2% x min(p,1-p) x share)."""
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


rows = list(csv.DictReader(open(CSV)))
a15 = sorted((int(r["t"]), int(r["start"]), float(r["price"]), float(r["bid"]), float(r["ask"]),
              float(r["sigma"])) for r in rows if r["series"] == "btc-15m")
a5 = sorted((int(r["t"]), int(r["start"]), float(r["price"]), float(r["bid"]), float(r["ask"]),
             float(r["sigma"])) for r in rows if r["series"] == "btc-5m")
starts = {"btc-5m": sorted({x[1] for x in a5}), "btc-15m": sorted({x[1] for x in a15})}
res = load_resolutions()
fetch_resolutions(starts, res)

ts5 = [x[0] for x in a5]
merged, skipped_price = [], 0
for x in a15:
    t, S15, price, bid15, ask15, sig = x
    S5 = t - t % 300
    if not (S15 <= S5 < S15 + 900):
        continue
    i = bisect.bisect_left(ts5, t)
    cand = [a5[j] for j in range(max(0, i - 2), min(len(a5), i + 2)) if a5[j][1] == S5]
    if not cand:
        continue
    y = min(cand, key=lambda z: abs(z[0] - t))
    if abs(y[0] - t) > 2:
        continue
    r15, r5 = res.get(("btc-15m", S15)) or {}, res.get(("btc-5m", S5)) or {}
    if not (r15.get("outcome") and r5.get("outcome") and r15.get("start") and r5.get("start")):
        continue
    if not (0 < bid15 < ask15 < 1 and 0 < y[3] < y[4] < 1):
        skipped_price += 1
        continue
    merged.append(dict(t=t, S15=S15, S5=S5, seg=(S5 - S15) // 300, price=price, sig=sig,
                        bid15=bid15, ask15=ask15, bid5=y[3], ask5=y[4], P0=r15["start"], Pref=r5["start"]))

print(f"{CSV.name}: {len(a15)} tick 15m, {len(a5)} tick 5m, {len(merged)} tick dipasangkan "
      f"({len({m['S15'] for m in merged})} window 15m, {len({m['S5'] for m in merged})} window 5m)")
assert merged, "tidak ada tick yang bisa dipasangkan"
print(f"window 15m dengan hasil resmi: {len({m['S15'] for m in merged})} · window 5m: {len({m['S5'] for m in merged})}")

# Sanity: rantai harga resmi start 15m -> 5m pertama -> 5m kedua -> 5m ketiga -> end 15m
chain_ok = 0
for S15 in sorted({m["S15"] for m in merged}):
    r15 = res[("btc-15m", S15)]
    r1, r2, r3 = (res.get(("btc-5m", S15 + 300 * k)) or {} for k in (0, 1, 2))
    if all(r.get("start") and r.get("end") for r in (r1, r2, r3)) and r15.get("end"):
        ok = (r1["start"] == r15["start"] and r2["start"] == r1["end"]
              and r3["start"] == r2["end"] and r3["end"] == r15["end"])
        chain_ok += ok
print(f"rantai startPrice/endPrice 15m = 3x 5m: {chain_ok}/{len({m['S15'] for m in merged})} cocok")

for m in merged:
    m5 = (m["S5"] + 300 - m["t"]) / 60.0
    m15 = (m["S15"] + 900 - m["t"]) / 60.0
    mid5 = (m["bid5"] + m["ask5"]) / 2
    mid15 = (m["bid15"] + m["ask15"]) / 2
    z5, z15 = norm.ppf(mid5), norm.ppf(mid15)
    m["mid5"], m["mid15"] = mid5, mid15
    L15 = z15 * m["sig"] * np.sqrt(m15)
    L5 = z5 * m["sig"] * np.sqrt(m5) + np.log(m["Pref"] / m["P0"])
    La = np.log(m["price"] / m["P0"])
    m["D"] = (L15 - L5) * 1e4
    m["r15"] = (L15 - La) * 1e4
    m["r5"] = (L5 - La) * 1e4

D = np.array([m["D"] for m in merged])
r15 = np.array([m["r15"] for m in merged])
r5 = np.array([m["r5"] for m in merged])
print("\n== Selisih log-harga 5m vs 15m (D = L15 - L5, basis poin) ==")
print(f"rata-rata {D.mean():+.2f} · median {np.median(D):+.2f} · sd {D.std():.2f} · p5 {np.percentile(D, 5):+.1f} · "
      f"p95 {np.percentile(D, 95):+.1f} · |D| > 5 bps {100 * np.mean(np.abs(D) > 5):.1f}% · "
      f"|D| > 10 bps {100 * np.mean(np.abs(D) > 10):.1f}%")
print(f"residual terhadap harga spot (basis poin): 15m sd {r15.std():.2f} · 5m sd {r5.std():.2f} · "
      f"korelasi {np.corrcoef(r15, r5)[0, 1]:.3f}")
for seg, label in ((0, "5m pertama (menit 0-5)"), (1, "5m kedua (menit 5-10)"), (2, "5m ketiga (menit 10-15)")):
    sub = [m for m in merged if m["seg"] == seg]
    print(f"   {label:24s} N={len(sub):4d} mkt15={len({m['S15'] for m in sub}):2d} · D sd {np.std([m['D'] for m in sub]):5.2f} bps · "
          f"r15 sd {np.std([m['r15'] for m in sub]):5.2f} · r5 sd {np.std([m['r5'] for m in sub]):5.2f}")

# Lead-lag: perubahan mid per detik (nilai terakhir di tiap detik) 15m vs 5m
def per_sec(key):
    d = {}
    for m in merged:
        d[m["t"]] = m[key]
    ts = np.array(sorted(d))
    return ts, np.array([d[t] for t in ts])

ts15, v15 = per_sec("mid15")
ts5, v5 = per_sec("mid5")
common = np.intersect1d(ts15, ts5)
p15 = dict(zip(ts15, v15))
p5 = dict(zip(ts5, v5))
d15 = np.diff(np.array([p15[t] for t in common]))
d5 = np.diff(np.array([p5[t] for t in common]))
print(f"\n== Lead-lag perubahan mid 1 detik (N={len(common)} detik) ==")
for lag in range(-3, 4):
    if lag >= 0:
        a, b = d15[lag:], d5[:len(d5) - lag] if lag > 0 else d5
    else:
        a, b = d15[:lag], d5[-lag:]
    if len(a) > 10:
        print(f"   lag {lag:+d} dtk: korelasi {np.corrcoef(a, b)[0, 1]:+.3f}")

# Trade uji: market yang tertinggal dibeli sisi yang lebih murah
print("\n== Trade uji (satu trade per market+sisi, hold sampai settle, stake $10, fee Predict) ==")


def eval_target(target: str, thr: float, require_spot: bool) -> None:
    taken = {}
    for m in merged:
        Dv = m["D"]
        if target == "15m":
            if Dv < -thr and (not require_spot or abs(m["r5"]) < abs(m["r15"])):
                side, price = "Up", m["ask15"]
            elif Dv > thr and (not require_spot or abs(m["r5"]) < abs(m["r15"])):
                side, price = "Down", 1 - m["bid15"]
            else:
                continue
            mk = ("btc-15m", m["S15"])
        else:
            if Dv > thr and (not require_spot or abs(m["r15"]) < abs(m["r5"])):
                side, price = "Up", m["ask5"]
            elif Dv < -thr and (not require_spot or abs(m["r15"]) < abs(m["r5"])):
                side, price = "Down", 1 - m["bid5"]
            else:
                continue
            mk = ("btc-5m", m["S5"])
        if (mk, side) not in taken and price < 0.995:
            taken[(mk, side)] = price
    if not taken:
        print(f"   target {target} ambang {thr:.0f} bps: 0 trade")
        return
    evs = np.array([ev(p, res[mk]["outcome"] == side) for (mk, side), p in taken.items()])
    wins = np.mean([res[mk]["outcome"] == side for (mk, side) in taken])
    mks = [mk for mk, _ in taken]
    print(f"   target {target} ambang {thr:.0f} bps (spot {require_spot}): N={len(evs):3d} WR={100 * wins:5.1f}% "
          f"EV={evs.mean():+6.2f} SE={cluster_se(evs, mks):5.2f}")


for target in ("15m", "5m"):
    for thr in (2, 3, 5, 8):
        eval_target(target, thr, True)
