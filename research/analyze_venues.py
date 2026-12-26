"""Analisis probe_venues.py: Predict vs Polymarket untuk market BTC Up/Down 5m yang sama.

Masukan: keluaran probe_venues.py (kolom t,src,key,a,b) untuk beberapa window.
Tiap window (btc-updown-5m-<S> di kedua venue) dibandingkan pada grid 0,25 detik
dengan forward fill (nilai lebih tua dari 3 detik dibuang):
  1. Selisih mid: Predict mid (Yes=Up) - Polymarket mid (token Up). Seberapa
     sering dan seberapa besar kedua venue berbeda, seberapa lama bertahan.
  2. Shengan yang lebih dekat ke harga spot: |mid - p| dengan p = nilai wajar
     random walk dari mid Binance (open di awal window, sigma EWMA 10 menit),
     dan lag pengejaran p setelah lompatan (sama seperti analyze_lag.py).
  3. Arb lintas venue: beli Up di satu venue + Down di venue lain; biaya per
     share = ask Up + ask Down. Edge bersih = 1 - biaya - fee Predict taker
     (2% x min(p, 1-p) per share) - tanpa fee kalau sisi Predict jadi maker.
  4. Lead-lag: korelasi silang perubahan mid 1 detik, dan apakah celah
     (mid Polymarket - mid Predict) meramalkan perubahan mid Predict 10 detik
     kemudian (kalau ya, Predict bisa diperdagangkan mengikuti Polymarket).
  5. Trade uji: tick pertama per window di mana celah > ambang -> beli di
     Predict sesuai arah Polymarket, hasil dari harga Binance di S dan S+300.

Pemakaian: .venv-research/bin/python -I research/analyze_venues.py [venues_probe.csv]
"""
import json
import math
import sys
import time
import urllib.request
from pathlib import Path

import numpy as np
from scipy.stats import norm

ROOT = Path(__file__).resolve().parents[1]
CSV = Path(sys.argv[1]) if len(sys.argv) > 1 else ROOT / "data" / "research" / "venues_probe.csv"
FEE, STAKE, STEP, STALE = 0.02, 10.0, 0.25, 3.0

bn_t, bn_mid, pred, pm, ids, errors = [], [], {}, {"up": [], "down": []}, {}, 0
for line in open(CSV, errors="replace"):
    p = line.rstrip("\n").split(",")
    if len(p) < 4:  # baris "id" hanya 4 kolom
        continue
    try:
        t = float(p[0])
    except ValueError:
        continue
    src, key, a = p[1], p[2], p[3]
    b = p[4] if len(p) > 4 else ""
    try:
        if src == "binance":
            bn_t.append(t)
            bn_mid.append((float(a) + float(b)) / 2)
        elif src == "predict":
            pred.setdefault(key, []).append((t, float(a), float(b)))
        elif src == "pm" and key in pm:
            pm[key].append((t, float(a), float(b)))
        elif src == "id" and key.isdigit():
            ids[int(key)] = a
    except ValueError:
        continue
    if src == "err":
        errors += 1
bn_t, bn_mid = np.array(bn_t), np.array(bn_mid)
pm_arr = {k: np.array(sorted(v)) for k, v in pm.items()}
print(f"{CSV.name}: {len(bn_t)} update Binance, {sum(len(v) for v in pred.values())} Predict, "
      f"{len(pm['up']) + len(pm['down'])} Polymarket, {len(ids)} window, {errors} error")

# sigma EWMA (paruh umur 10 menit) dari candle 1m
kl = {}
with open(ROOT / "data" / "research" / "btc_1m.csv") as fh:
    next(fh)
    for line in fh:
        q = line.split(",")
        kl[int(q[0])] = (float(q[1]), float(q[4]))
kl_ts = sorted(kl)
LAM = 0.5 ** 0.1


def sigma_at(S):
    """Sigma EWMA (paruh umur 10 menit) dari candle yang sudah tutup sebelum S."""
    i = np.searchsorted(kl_ts, S)  # candle terakhir yang dibuka sebelum S = tutup di S
    if i < 61:
        return None
    rets = [math.log(kl[kl_ts[j]][1] / kl[kl_ts[j - 1]][1]) for j in range(i - 120, i)]
    v = sum(r * r for r in rets[:60]) / 60
    for r in rets[60:]:
        v = LAM * v + (1 - LAM) * r * r
    return math.sqrt(v)


def at(series, tq, stale=STALE):
    """Nilai terakhir series (N,>=3: t, bid, ask) pada waktu tq; NaN kalau basi."""
    out = np.full((len(tq), 2), np.nan)
    if not len(series):
        return out
    idx = np.searchsorted(series[:, 0], tq, side="right") - 1
    ok = idx >= 0
    ok[ok] &= (tq[ok] - series[idx[ok], 0]) <= stale
    out[ok] = series[idx[ok], 1:3]
    return out


def at1(t_arr, v_arr, tq, stale=STALE):
    out = np.full(len(tq), np.nan)
    idx = np.searchsorted(t_arr, tq, side="right") - 1
    ok = idx >= 0
    ok[ok] &= (tq[ok] - t_arr[idx[ok]]) <= stale
    out[ok] = v_arr[idx[ok]]
    return out


def phi(z):
    return norm.cdf(z)


def klines_1s(start, end):
    """Close 1 detik Binance BTCUSDT untuk [start, end) langsung dari API."""
    url = (f"https://api.binance.com/api/v3/klines?symbol=BTCUSDT&interval=1s"
           f"&startTime={start * 1000}&endTime={(end - 1) * 1000}&limit=1000")
    req = urllib.request.Request(url, headers={"User-Agent": "curl/8.5", "Accept": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=20) as resp:
            rows = json.loads(resp.read())
    except OSError:
        return []
    return [float(r[4]) for r in rows]


samples = []  # per grid point: S, t, p_bid, p_ask, u_bid, u_ask, d_bid, d_ask, p_model, bn, p_twap_prev, p_twap_cur
per_market = []
for S in sorted(ids):
    mid = ids[S]
    sg = sigma_at(S)
    if mid not in pred or not sg:
        continue
    grid = np.arange(S + 3, S + 297, STEP)
    pq = at(np.array(pred[mid]), grid)
    uq = at(pm_arr["up"], grid)
    dq = at(pm_arr["down"], grid)
    bn = at1(bn_t, bn_mid, grid, stale=2.0)
    ok = np.isfinite(pq[:, 0]) & np.isfinite(uq[:, 0])
    if ok.sum() < 20:
        continue
    t = grid[ok]
    i0 = np.searchsorted(bn_t, S)
    op = bn_mid[i0] if i0 < len(bn_t) and bn_t[i0] - S < 2 else kl.get(S, (np.nan,))[0]
    model = phi(np.log(bn[ok] / op) / (sg * np.sqrt(np.maximum((S + 300 - t) / 60.0, 1e-9)))) if op == op else np.full(len(t), np.nan)
    # Kontrak Polymarket = TWAP 60 detik (twapLookbackSeconds 60): TWAP akhir [S+240,S+300]
    # vs TWAP awal. Dua kemungkinan "awal": 60 detik SEBELUM S (lookback) atau 60 detik
    # PERTAMA window. Variansi rata-rata 60 detik Brownian di depan = sigma^2 x
    # ((S+240-t)/60 + 1/3) menit.
    secs = klines_1s(S - 60, S + 60)
    tw_prev = float(np.mean(secs[:60])) if len(secs) >= 120 else np.nan
    tw_cur = float(np.mean(secs[60:120])) if len(secs) >= 120 else np.nan
    sd_twap = sg * np.sqrt((S + 240 - t) / 60.0 + 1.0 / 3.0)
    p_twap_prev = phi(np.log(bn[ok] / tw_prev) / sd_twap) if tw_prev == tw_prev else np.full(len(t), np.nan)
    p_twap_cur = phi(np.log(bn[ok] / tw_cur) / sd_twap) if tw_cur == tw_cur else np.full(len(t), np.nan)
    p_mid = pq[ok].mean(axis=1)
    m_mid = uq[ok].mean(axis=1)
    pq_ok, uq_ok, dq_ok = pq[ok], uq[ok], dq[ok]
    samples.append(np.column_stack([np.full(len(t), S), t, pq_ok, uq_ok, dq_ok, model, bn[ok], p_twap_prev, p_twap_cur]))
    diff = p_mid - m_mid
    per_market.append((S, len(t), float(np.mean(diff)), float(np.median(np.abs(diff))),
                        float(np.mean(np.abs(diff) > 0.02)), float(np.mean(pq_ok[:, 1] - pq_ok[:, 0])),
                        float(np.mean(uq_ok[:, 1] - uq_ok[:, 0]))))

data = np.vstack(samples) if samples else np.zeros((0, 12))
if not len(data):
    print("tidak ada data yang bisa dibandingkan")
    sys.exit(1)
S_, T = data[:, 0], data[:, 1]
p_bid, p_ask, p_mid = data[:, 2], data[:, 3], (data[:, 2] + data[:, 3]) / 2
u_bid, u_ask, u_mid = data[:, 4], data[:, 5], (data[:, 4] + data[:, 5]) / 2
d_bid, d_ask = data[:, 6], data[:, 7]
model = data[:, 8]
tw_prev_m, tw_cur_m = data[:, 10], data[:, 11]
diff = p_mid - u_mid
print(f"\n== 0. Cakupan ==")
for S, n, md, mad, f02, sp, msp in per_market:
    print(f"   window {S} ({time.strftime('%H:%M', time.localtime(S))} WIB) titik={n:4d} "
          f"selisih rata2 {md:+.3f} |selisih| median {mad:.3f} >0,02 {100 * f02:4.0f}% "
          f"spread Predict {sp:.3f} Polymarket {msp:.3f}")
print(f"   total {len(data)} titik dari {len(per_market)} window")

print("\n== 1. Selisih mid Predict (Up) - Polymarket (Up) ==")
print(f"   rata2 {diff.mean():+.4f} · median {np.median(diff):+.4f} · p10 {np.percentile(diff, 10):+.3f} p90 {np.percentile(diff, 90):+.3f}")
print(f"   |selisih|: median {np.median(np.abs(diff)):.3f} p90 {np.percentile(np.abs(diff), 90):.3f} · "
      f">0,02 {100 * np.mean(np.abs(diff) > 0.02):.0f}% · >0,05 {100 * np.mean(np.abs(diff) > 0.05):.0f}% · "
      f">0,10 {100 * np.mean(np.abs(diff) > 0.10):.0f}%")
print(f"   Polymarket bid+ask token Up+Down: (up_mid + down_mid - 1) rata2 {np.nanmean((u_mid + (data[:, 6] + data[:, 7]) / 2) - 1):+.4f}")

print("\n== 2. Kontrak mana yang dipegang masing-masing venue? (|mid - model|) ==")
print("   Predict  = BTC/USDT harga titik di S dan S+300 (aturan Predict)")
print("   Polymarket = TWAP 60 dtk di akhir vs TWAP 60 dtk di awal (aturan Polymarket)")
for label, mm in (("p titik (Predict)", model), ("p TWAP 60 dtk sebelum S", tw_prev_m), ("p TWAP 60 dtk pertama window", tw_cur_m)):
    ok = np.isfinite(mm)
    if ok.sum() < 20:
        continue
    print(f"   {label:30s} N={ok.sum():4d} · Predict |mid-model| median {np.median(np.abs(p_mid[ok] - mm[ok])):.4f} · "
          f"Polymarket |mid-model| median {np.median(np.abs(u_mid[ok] - mm[ok])):.4f} (rata2 {np.mean(np.abs(u_mid[ok] - mm[ok])):.4f})")


def lag_after_jumps(t_arr, v_arr, label, jump=0.01):
    """Lag (ms) sampai mid venue bergerak >= 50% lompatan p, per lompatan."""
    lags = []
    last_pos, last_neg = -9.0, -9.0
    for i in range(1, len(t_arr) - 1):
        if not np.isfinite(model[i]) or not np.isfinite(model[i - 1]) or not np.isfinite(v_arr[i - 1]):
            continue
        dp = model[i] - model[i - 1]
        if abs(dp) < jump:
            continue
        sgn = 1 if dp > 0 else -1
        if t_arr[i] - (last_pos if sgn > 0 else last_neg) < 1.0:
            continue
        if sgn > 0:
            last_pos = t_arr[i]
        else:
            last_neg = t_arr[i]
        base = v_arr[i - 1]
        fut = np.nonzero((t_arr > t_arr[i]) & ((v_arr - base) * sgn >= 0.5 * abs(dp)) & np.isfinite(v_arr))[0]
        lags.append((t_arr[fut[0]] - t_arr[i]) if len(fut) else 10.0)
    lags = np.array(lags)
    if len(lags):
        print(f"   {label:12s} N={len(lags):4d} median {1000 * np.median(lags):5.0f} ms · p90 {1000 * np.percentile(lags, 90):5.0f} ms · >500ms {100 * np.mean(lags > 0.5):4.0f}%")


print("\n== 2b. Lag pengejaran setelah lompatan nilai wajar >= 0,01 (grid 0,25 dtk) ==")
lag_after_jumps(T, p_mid, "Predict")
lag_after_jumps(T, u_mid, "Polymarket")

print("\n== 3. Pasangan lintas venue (beli Up di satu venue + Down di venue lain), per share ==")
print("   Catatan: kontraknya beda (TWAP vs titik), jadi pasangan ini bayar 1 kalau hasil kedua venue sama,")
print("   2 kalau beda menguntungkan, 0 kalau beda merugikan. Bukan arb bebas risiko.")
# sisi Predict: ask Up = p_ask, ask Down = 1 - p_bid
# fee taker: Predict 2% x min(p, 1-p) per share; Polymarket 5% x p x (1-p) per share (BTC 5m)
c1 = p_ask + d_ask  # Up Predict + Down Polymarket
c2 = u_ask + (1 - p_bid)  # Up Polymarket + Down Predict
fee1 = FEE * np.minimum(p_ask, 1 - p_ask) + 0.05 * d_ask * (1 - d_ask)
fee2 = 0.05 * u_ask * (1 - u_ask) + FEE * np.minimum(1 - p_bid, p_bid)
for label, cost, fee in (("Up Predict + Down Polymarket", c1, fee1), ("Up Polymarket + Down Predict", c2, fee2)):
    net = 1 - cost - fee
    net0 = 1 - cost
    print(f"   {label}: biaya median {np.median(cost):.3f} p10 {np.percentile(cost, 10):.3f} · fee median {np.median(fee):.3f} · "
          f"1-biaya>0 (tanpa fee) {100 * np.mean(net0 > 0):.0f}% · dengan fee: >0 {100 * np.mean(net > 0):.0f}% · "
          f">0,02 {100 * np.mean(net > 0.02):.0f}% · maks {np.max(net):+.3f}")
    # episode berturut-turut dengan edge > 0 setelah fee
    flag = net > 0.0
    runs, run = [], 0
    for f in flag:
        if f:
            run += 1
        elif run:
            runs.append(run * STEP)
            run = 0
    if run:
        runs.append(run * STEP)
    if runs:
        print(f"      episode edge>0 (setelah fee): {len(runs)} · durasi median {np.median(runs):.1f} dtk · total {sum(runs):.0f} dtk")

print("\n== 4. Lead-lag ==")
# korelasi silang perubahan 1 detik pada grid 0,25 dtk
lead = []
for S in sorted({int(x) for x in S_}):
    sel = S_ == S
    tt, pp, uu = T[sel], p_mid[sel], u_mid[sel]
    dp = pp[4:] - pp[:-4]
    du = uu[4:] - uu[:-4]
    good = np.isfinite(dp) & np.isfinite(du)
    lead.append((tt[4:][good], dp[good], du[good]))
lt = np.concatenate([x[0] for x in lead])
ldp = np.concatenate([x[1] for x in lead])
ldu = np.concatenate([x[2] for x in lead])
# korelasi dp(t) dengan du(t + tau): tau > 0 = Predict bergerak dulu, Polymarket menyusul
for lag_steps in (-8, -4, -2, -1, 0, 1, 2, 4, 8):
    sh = lag_steps
    if sh > 0:
        a, b = ldp[:-sh], ldu[sh:]
    elif sh < 0:
        a, b = ldp[-sh:], ldu[:sh]
    else:
        a, b = ldp, ldu
    print(f"   corr(dPredict(t), dPolymarket(t{lag_steps * STEP:+.2f}s)) = {np.corrcoef(a, b)[0, 1]:+.3f}")
print("   (tau negatif: Predict bergerak dulu lalu Polymarket menyusul; tau positif: sebaliknya)")


def gap_forward(thr_list):
    """Celah (mid Polymarket - mid Predict) vs perubahan mid Predict 10 detik berikutnya."""
    rows = []
    for S in sorted({int(x) for x in S_}):
        sel = np.nonzero(S_ == S)[0]
        tt, pp, uu = T[sel], p_mid[sel], u_mid[sel]
        gap = uu - pp
        fut = pp[40:] - pp[:-40] if len(pp) > 40 else np.array([])
        for i in range(len(fut)):
            if np.isfinite(gap[i]) and np.isfinite(fut[i]):
                rows.append((gap[i], fut[i]))
    rows = np.array(rows)
    print("\n== 4b. Celah (mid Polymarket - mid Predict) -> perubahan mid Predict 10 dtk kemudian ==")
    for lo, hi in ((-9, -0.05), (-0.05, -0.02), (-0.02, 0.02), (0.02, 0.05), (0.05, 9)):
        sel = rows[(rows[:, 0] >= lo) & (rows[:, 0] < hi)]
        if len(sel):
            print(f"   celah {lo:+.2f}..{hi:+.2f}: N={len(sel):5d} rata2 celah {sel[:, 0].mean():+.3f} · "
                  f"perubahan Predict +10 dtk rata2 {sel[:, 1].mean():+.4f} median {np.median(sel[:, 1]):+.4f} · "
                  f"searah celah {100 * np.mean(sel[:, 1] * np.sign(sel[:, 0]) > 0):.0f}%")
    return rows


gap_forward(None)

print("\n== 5. Trade uji di Predict mengikuti Polymarket (tick pertama per window dengan celah > ambang) ==")
for thr in (0.02, 0.04):
    taken = []
    for S in sorted({int(x) for x in S_}):
        sel = np.nonzero(S_ == S)[0]
        tt = T[sel]
        i0 = np.searchsorted(bn_t, S)
        i1 = np.searchsorted(bn_t, S + 300)
        if i0 >= len(bn_t) or i1 >= len(bn_t) or bn_t[i1] > S + 301:
            continue
        up_won = bn_mid[i1] > bn_mid[i0]
        for i in sel:
            gap = u_mid[i] - p_mid[i]
            if abs(gap) > thr:
                if gap > 0:
                    side, price = "Up", p_ask[i]
                else:
                    side, price = "Down", 1 - p_bid[i]
                taken.append((int(S), tt[np.nonzero(sel == i)[0][0]], side, price, gap, (side == "Up") == up_won))
                break
    if not taken:
        print(f"   celah > {thr:.2f}: tidak ada trade")
        continue
    wins = np.array([x[5] for x in taken], float)
    price = np.array([x[3] for x in taken])
    sh = STAKE / price
    fee = sh * FEE * np.minimum(price, 1 - price)
    pnl = np.where(wins > 0, sh - STAKE - fee, -STAKE - fee)
    print(f"   celah > {thr:.2f}: N={len(taken)} WR {100 * wins.mean():.1f}% harga rata2 {price.mean():.3f} "
          f"EV/trade {pnl.mean():+.2f} (SE {pnl.std(ddof=1) / np.sqrt(len(pnl)) if len(pnl) > 1 else 0:.2f}) · "
          f"detail: " + ", ".join(f"{time.strftime('%H:%M', time.localtime(x[1]))} {x[2]} @{x[3]:.2f} celah {x[4]:+.2f} {'menang' if x[5] else 'kalah'}" for x in taken))
