"""Analisis hasil probe_lag.py: apakah order book Predict tertinggal dari harga Binance?

Satu "lompatan" = perubahan nilai wajar p (dari mid Binance) >= 1 poin dalam
250 ms yang menempel minimal 250 ms berikutnya (pembalikan cepat tidak dibaca
sebagai lag). Untuk tiap lompatan:
  - lag = waktu sampai mid Predict bergerak >= 50% lompatan itu;
  - sisa edge di akhir lompatan = p - ask (beli Up) atau bid - p (beli Down)
    di harga quote saat itu, dikurangi fee. Ini yang bisa diambil bot yang
    bereaksi cepat, selama quote belum bergerak (lag > waktu reaksi bot).
Dibandingkan dengan hasil settlement (mid Binance di akhir window) supaya
diketahui WR nyatanya, bukan sekadar menurut model.

Pemakaian: .venv-research/bin/python -I research/analyze_lag.py [lag_probe.csv]
"""
import sys
from pathlib import Path

import numpy as np
from scipy.stats import norm

ROOT = Path(__file__).resolve().parents[1]
CSV = Path(sys.argv[1]) if len(sys.argv) > 1 else ROOT / "data" / "research" / "lag_probe.csv"
FEE, STAKE = 0.02, 10.0
JUMP, REACT = 0.01, (0.1, 0.25, 0.5)

bn_t, bn_mid, pr, ids, meta, errors = [], [], {}, {}, {}, 0
for line in open(CSV, errors="replace"):
    p = line.rstrip("\n").split(",")
    if len(p) < 4:  # baris "id" hanya 4 kolom
        continue
    if p[1] == "binance":
        try:
            bn_t.append(float(p[0]))
            bn_mid.append((float(p[3]) + float(p[4])) / 2)
        except ValueError:
            continue
    elif p[1] == "predict":
        try:
            pr.setdefault(p[2], []).append((float(p[0]), float(p[3]), float(p[4])))
        except ValueError:
            continue
    elif p[1] == "id":
        ids[int(p[2])] = p[3]
    elif p[1] == "meta":
        meta[int(p[2])] = (float(p[3]), float(p[4]))
    elif p[1] == "err":
        errors += 1
bn_t, bn_mid = np.array(bn_t), np.array(bn_mid)
print(f"{CSV.name}: {len(bn_t)} update Binance, {sum(len(v) for v in pr.values())} update Predict, "
      f"{len(meta)} market, {errors} error")

events = []  # (S, up, |dp|, lag_s, price, p_side, edge_net, pre_dev)
devs = []  # (p - mid) semua tick: seberapa jauh model dari harga pasar
for S, (op_candle, sig) in sorted(meta.items()):
    quotes = pr.get(ids.get(S, ""))
    if not quotes or sig <= 0:
        continue
    # "Open" settlement = mid Binance di detik awal window (Chainlink), bukan open
    # candle (first trade). Beda 0,5-1 bps sudah menggeser p beberapa poin.
    i0 = np.searchsorted(bn_t, S)
    op = bn_mid[i0] if i0 < len(bn_t) and bn_t[i0] - S < 1 else op_candle
    q = np.array(quotes)
    qt, qmid, qask, qbid = q[:, 0], (q[:, 1] + q[:, 2]) / 2, q[:, 2], q[:, 1]
    lo, hi = np.searchsorted(bn_t, S - 1), np.searchsorted(bn_t, S + 301)
    t, m = bn_t[lo:hi], bn_mid[lo:hi]
    if len(t) < 100:
        continue
    p = norm.cdf(np.log(m / op) / (sig * np.sqrt(np.maximum((S + 300 - t) / 60.0, 1e-9))))
    k = np.searchsorted(qt, t, side="right") - 1
    j = np.searchsorted(bn_t, t - 0.25) - 1 - lo  # indeks lokal
    good = (k >= 0) & (j >= 0) & (t >= S + 1) & (t < S + 270)
    inside = good & (t >= S + 5)
    devs.extend((p[inside] - qmid[k[inside]]).tolist())
    dp = np.where(good, p - p[np.maximum(j, 0)], 0.0)
    last = {1: -9.0, -1: -9.0}
    for i in np.nonzero(good)[0]:
        if abs(dp[i]) < JUMP:
            continue
        sgn = 1 if dp[i] > 0 else -1
        if t[i] - last[sgn] < 1.0:
            continue
        last[sgn] = t[i]
        i2 = np.searchsorted(t, t[i] + 0.25)
        if np.min((p[i:i2 + 1] - p[j[i]]) * sgn) < 0.5 * abs(dp[i]):
            continue
        k0 = np.searchsorted(qt, t[j[i]], side="right") - 1  # kutipan sebelum lompatan
        if k0 < 0:
            continue
        # hanya lompatan yang quote sebelumnya masih wajar (|p - mid| <= 0,02)
        pre_dev = abs(p[j[i]] - qmid[k0])
        if pre_dev > 0.02:
            continue
        after = np.nonzero((qt > t[j[i]]) & ((qmid - qmid[k0]) * sgn >= 0.5 * abs(dp[i])))[0]
        lag = (qt[after[0]] - t[i]) if len(after) else 10.0
        up = sgn > 0
        price = qask[k[i]] if up else 1 - qbid[k[i]]
        p_side = p[i] if up else 1 - p[i]
        edge = p_side - price - FEE * min(price, 1 - price)
        events.append((S, up, abs(dp[i]), lag, price, p_side, edge, pre_dev))

ev = np.array(events) if events else np.zeros((0, 8))
n_mkt = len({e[0] for e in events}) or len(meta)
devs = np.array(devs)
print(f"model vs mid pasar, semua tick setelah detik ke-5: rata-rata {devs.mean():+.4f} median {np.median(devs):+.4f} "
      f"p10 {np.percentile(devs, 10):+.3f} p90 {np.percentile(devs, 90):+.3f} · |dev| > 0,02: {100 * np.mean(np.abs(devs) > 0.02):.0f}%")
opens = {S: v[0] for S, v in meta.items()}
ends = {}
for S in opens:
    i = np.searchsorted(bn_t, S + 300)
    if i < len(bn_t):
        ends[S] = bn_mid[i] > opens[S]

print(f"\n== 1. Lag pengejaran mid Predict setelah lompatan nilai wajar ({n_mkt} market) ==")
print(f"{'lompatan p':>12s} {'N':>5s} {'p10':>6s} {'median':>7s} {'p90':>6s} {'p99':>6s} {'>100ms':>7s} {'>250ms':>7s} {'>500ms':>7s} {'>1s':>6s}")
for lo, hi in ((JUMP, 0.02), (0.02, 0.04), (0.04, 9), (JUMP, 9)):
    sel = ev[(ev[:, 2] >= lo) & (ev[:, 2] < hi)] if len(ev) else ev
    if not len(sel):
        continue
    ms = sel[:, 3] * 1000
    pc = np.percentile(np.minimum(ms, 9999), [10, 50, 90, 99])
    print(f"{lo:5.2f}-{hi:5.2f} {len(sel):5d} {pc[0]:6.0f} {pc[1]:7.0f} {pc[2]:6.0f} {pc[3]:6.0f} "
          f"{100 * np.mean(ms > 100):6.0f}% {100 * np.mean(ms > 250):6.0f}% {100 * np.mean(ms > 500):6.0f}% {100 * np.mean(ms > 1000):5.0f}%")

print("\n== 2. Sisa edge bersih (setelah fee) di akhir lompatan, pada harga quote saat itu ==")
print(f"{'lompatan p':>12s} {'N':>5s} {'edge med':>9s} {'>0,01':>6s} {'>0,02':>6s} | bisa diambil (lag > reaksi & edge > 0,01)")
for lo, hi in ((JUMP, 0.02), (0.02, 0.04), (0.04, 9), (JUMP, 9)):
    sel = ev[(ev[:, 2] >= lo) & (ev[:, 2] < hi)] if len(ev) else ev
    if not len(sel):
        continue
    edge = sel[:, 6]
    cap = " | ".join(f"r={int(r * 1000)}ms: {np.sum((sel[:, 3] > r) & (edge > 0.01)):4d}" for r in REACT)
    print(f"{lo:5.2f}-{hi:5.2f} {len(sel):5d} {np.median(edge):+9.3f} {100 * np.mean(edge > 0.01):5.0f}% {100 * np.mean(edge > 0.02):5.0f}% | {cap}")

print(f"\n== 3. Hasil nyata: lompatan dengan lag > 250 ms dan sisa edge > 0,01 (trade di harga basi) ==")
for lo, hi in ((JUMP, 0.02), (0.02, 0.04), (JUMP, 9)):
    sel = ev[(ev[:, 2] >= lo) & (ev[:, 2] < hi) & (ev[:, 3] > 0.25) & (ev[:, 6] > 0.01)] if len(ev) else ev
    if len(sel) < 3:
        print(f"{lo:5.2f}-{hi:5.2f}: N={len(sel)} (terlalu sedikit)")
        continue
    sel = sel[[int(e[0]) in ends for e in sel]]  # hanya market yang sudah selesai
    if len(sel) < 3:
        print(f"{lo:5.2f}-{hi:5.2f}: N={len(sel)} market selesai (terlalu sedikit)")
        continue
    won = np.array([ends[int(e[0])] == (e[1] == 1) for e in sel], float)
    price, pm = sel[:, 4], sel[:, 5]
    sh = STAKE / price
    fee = sh * FEE * np.minimum(price, 1 - price)
    pnl = np.where(won, sh - STAKE - fee, -STAKE - fee)
    print(f"{lo:5.2f}-{hi:5.2f}: N={len(sel)} ({len(sel) / n_mkt:.0f} per market) harga {price.mean():.3f} p {pm.mean():.3f} "
          f"WR {100 * won.mean():.1f}% (+-{100 * won.std() / np.sqrt(len(won)):.1f}) EV/trade {pnl.mean():+.2f} "
          f"(+-{pnl.std() / np.sqrt(len(pnl)):.2f}) · menurut model {np.mean(sel[:, 6] * sh):+.2f}")
