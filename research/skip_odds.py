"""Sinyal yang dilewati karena odds di luar 0,45-0,60: apakah mencabut batas itu +EV?

Log bot (data/bot.log) mencatat setiap sinyal yang dilewati beserta ask asli
saat evaluasi, jadi ini sampel "sinyal + harga pasar nyata" di luar rentang
entry bot. Digabung dengan trade yang benar-benar diambil (ledger paper.db),
lalu untuk tiap (strategi, market) diambil observasi pertama - itulah trade
yang akan terjadi kalau batas odds dicabut. Hasil market dari candle Binance.

Cara baca: kalau WR(odds) = odds di semua kelompok, pasar sudah terkalibrasi
terhadap sinyal ini dan mencabut batas tidak menambah EV. Strategi "Up 45-60c"
tidak punya sinyal (selalu UP di detik ke-60), jadi kelompoknya adalah ukuran
kalibrasi pasar murni menurut tingkat harga.

Pemakaian: .venv-research/bin/python -I research/skip_odds.py [bot.log]
"""
import math
import re
import sqlite3
import sys
import time
from collections import Counter
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
LOG = Path(sys.argv[1]) if len(sys.argv) > 1 else ROOT / "data" / "bot.log"
STAKE, FEE_RATE = 10.0, 0.02

# candle 1m Binance: ts -> (open, close)
kl = {}
with open(ROOT / "data" / "research" / "btc_1m.csv") as fh:
    next(fh)
    for line in fh:
        p = line.split(",")
        kl[int(p[0])] = (float(p[1]), float(p[4]))
LAST = max(kl) + 60


def day_base(start):
    """Awal hari lokal (WIB) dari sebuah epoch, untuk tanggal di log yang hanya jam."""
    lt = time.localtime(start)
    return start - lt.tm_hour * 3600 - lt.tm_min * 60 - lt.tm_sec


def outcome(start, window):
    """True = UP menang, False = DOWN menang, None = seri/belum selesai."""
    if start not in kl or start + window - 60 not in kl or start + window > LAST:
        return None
    o, c = kl[start][0], kl[start + window - 60][1]
    return None if o == c else c > o


LINE = re.compile(r"^(\d\d):(\d\d):(\d\d) .*SKIP (UP|DOWN).*?btc-updown-(\d+)m-(\d+).*?👥 (.+?) 📝 (.*)$")
# bot.log memotong pesan Telegram di 220 karakter (bot.py: _send_alert), jadi baris
# dengan banyak strategi bisa terpotong di tengah angka ("odds 0."). Hanya terima
# odds lengkap dengan dua desimal (format bot: f"{ask:.2f}"), sisanya dihitung
# sebagai baris tak terbaca.
ODDS = re.compile(r"odds (\d\.\d\d)")


def parse_skips():
    rows, unparsed, seen = [], 0, 0
    for raw in open(LOG, errors="replace"):
        if "SKIP" not in raw or "odds" not in raw:
            continue
        m = LINE.match(raw)
        if not m:
            unparsed += 1
            continue
        h, mi, s, side, window, start, names, reason = m.groups()
        window, start = int(window) * 60, int(start)
        if window != 300:
            unparsed += 1
            continue
        t = day_base(start) + int(h) * 3600 + int(mi) * 60 + int(s)
        if t < start - 10:
            t += 86400
        elif t > start + 900:
            t -= 86400
        found = ODDS.findall(reason)
        if not found:
            unparsed += 1
            continue
        o = float(found[0])
        kind = "high" if ("batas" in reason and "&lt;" not in reason and "minimum" not in reason) else "low"
        for name in names.split(", "):
            rows.append(dict(t=t, name=name.strip(), side=side, start=start, odds=o, kind=kind))
            seen += 1
    return rows, unparsed


def ledger():
    con = sqlite3.connect(f"file:{ROOT / 'data' / 'paper.db'}?mode=ro", uri=True)
    con.row_factory = sqlite3.Row
    out = []
    for r in con.execute("select account, market_slug, side, odds, entry_ts, status, pnl from positions where candle_ts is not null"):
        start = int(r["market_slug"].rsplit("-", 1)[1])
        out.append(dict(t=int(r["entry_ts"]), name=r["account"], side=r["side"], start=start,
                        odds=float(r["odds"]), kind="taken", status=r["status"], pnl=float(r["pnl"] or 0.0)))
    return out


def ledger_summary(taken):
    """Per akun, semua trade yang sudah settle: N, WR, odds rata-rata, WR impas, EV +- SE, total PnL."""
    print("\n== Ledger per akun (trade settle, stake $10, ask asli + fee + depth) ==")
    print(f"   {'akun':34s} {'N':>4s} {'WR':>6s} {'odds':>6s} {'impas':>6s} {'EV/trade':>9s} {'SE':>6s} {'PnL':>9s}")
    for name in sorted({r["name"] for r in taken if r["status"] in ("WON", "LOST")}):
        sub = [r for r in taken if r["name"] == name and r["status"] in ("WON", "LOST")]
        e = np.array([r["pnl"] for r in sub])
        o = np.mean([r["odds"] for r in sub])
        w = np.mean([r["status"] == "WON" for r in sub])
        se = e.std(ddof=1) / np.sqrt(len(e)) if len(e) > 1 else 0.0
        print(f"   {name:34s} {len(sub):4d} {100 * w:5.1f}% {o:6.3f} {100 * o:5.1f}% {e.mean():+9.2f} {se:6.2f} {e.sum():+9.2f}")
    sub = [r for r in taken if r["status"] in ("WON", "LOST") and r["name"].lower().startswith("pola ")]
    for label, cond in (("semua pola 45-60c", lambda n: n.endswith("45-60c")), ("semua pola 60-75c", lambda n: n.endswith("60-75c"))):
        ss = [r for r in sub if cond(r["name"])]
        if not ss:
            continue
        e = np.array([r["pnl"] for r in ss])
        print(f"   {label:34s} {len(ss):4d} {100 * np.mean([r['status'] == 'WON' for r in ss]):5.1f}% "
              f"{np.mean([r['odds'] for r in ss]):6.3f} {100 * np.mean([r['odds'] for r in ss]):5.1f}% "
              f"{e.mean():+9.2f} {e.std(ddof=1) / np.sqrt(len(e)) if len(e) > 1 else 0:6.2f} {e.sum():+9.2f}")


def family(name):
    n = name.lower()
    if n.startswith("pola "):
        return "pola"
    if n.startswith("up "):
        return "up-always"
    if n.startswith("rsi"):
        return "rsi"
    return "lain"


def ev(win, o):
    sh = STAKE / o
    fee = sh * FEE_RATE * min(o, 1 - o)
    return sh - STAKE - fee if win else -STAKE - fee


def table(obs, title, edges):
    print(f"\n== {title} ==")
    print(f"{'odds':>11s} {'N':>5s} {'WR':>6s} {'+-':>5s} {'ask':>6s} {'EV/trade':>9s} {'+-':>6s} {'detik':>6s}")
    for lo, hi in zip(edges, edges[1:]):
        sel = [r for r in obs if lo <= r["odds"] < hi]
        if len(sel) < 5:
            continue
        w = np.array([r["won"] for r in sel], float)
        o = np.array([r["odds"] for r in sel])
        e = np.array([ev(r["won"], r["odds"]) for r in sel])
        print(f"{lo:5.2f}-{hi:5.2f} {len(sel):5d} {100 * w.mean():5.1f}% {100 * w.std(ddof=1) / np.sqrt(len(w)):5.1f} "
              f"{o.mean():6.3f} {e.mean():+9.2f} {e.std(ddof=1) / np.sqrt(len(e)):6.2f} "
              f"{np.mean([r['t'] - r['start'] for r in sel]):6.0f}")


skips, unparsed = parse_skips()
taken = ledger()
ledger_summary(taken)
first = {}
for r in sorted(skips + taken, key=lambda r: r["t"]):
    first.setdefault((r["name"], r["start"]), r)
obs = []
for r in first.values():
    up = outcome(r["start"], 300)
    if up is None:
        continue
    # log memakai "UP"/"DOWN", ledger "Up"/"Down": samakan dulu, kalau tidak hasilnya terbalik
    r["won"] = up if r["side"].lower() == "up" else not up
    r["fam"] = family(r["name"])
    obs.append(r)

print(f"log {LOG.name}: {len(skips)} sinyal dilewati ({unparsed} baris tak terbaca) + {len(taken)} trade ledger")
print(f"observasi pertama per (strategi, market) yang sudah selesai: {len(obs)} · {len({r['start'] for r in obs})} market")
print("strategi:", ", ".join(f"{k} {v}" for k, v in Counter(r["name"] for r in obs).most_common()))

EDGES = [0, 0.20, 0.30, 0.35, 0.40, 0.45, 0.50, 0.55, 0.60, 0.65, 0.70, 0.75, 0.80, 0.85, 0.90, 1.01]
for fam in ("up-always", "pola", "rsi", "lain"):
    sub = [r for r in obs if r["fam"] == fam]
    if len(sub) >= 30:
        table(sub, f"{fam} (N={len(sub)})", EDGES)
table(obs, "semua strategi", EDGES)

# per pola, odds >= 0.60: hanya kelompok yang relevan untuk mencabut batas
print("\n== per strategi pola, odds >= 0,60 vs < 0,60 ==")
for name in sorted({r["name"] for r in obs if r["fam"] == "pola"}):
    sub = [r for r in obs if r["name"] == name]
    line = f"{name[:28]:28s}"
    for lo, hi in ((0, 0.60), (0.60, 0.70), (0.70, 0.80), (0.80, 1.01)):
        sel = [r for r in sub if lo <= r["odds"] < hi]
        if len(sel) < 5:
            line += f" | {lo:.2f}+: -"
            continue
        w = np.mean([r["won"] for r in sel])
        e = np.mean([ev(r["won"], r["odds"]) for r in sel])
        line += f" | {lo:.2f}-{hi:.2f}: N={len(sel)} WR {100 * w:.0f}% EV {e:+.2f}"
    print(line)


# ---- uji ketahanan kelompok yang menyimpang: pola, ask 0,60-0,75 -----------------
# EV dihitung dari ask asli; tanda apakah sinyal benar-benar menambah informasi di
# luar harga adalah WR di atas titik impas (ask + fee), bukan sekadar EV > 0.
def be_prob(o):
    sh = STAKE / o
    return (STAKE + sh * FEE_RATE * min(o, 1 - o)) / sh


def excess(sub, label):
    if len(sub) < 10:
        print(f"   {label:34s} N={len(sub):4d} (terlalu sedikit)")
        return
    w = np.array([r["won"] for r in sub], float)
    x = w - np.array([be_prob(r["odds"]) for r in sub])
    e = np.array([ev(r["won"], r["odds"]) for r in sub])
    # bootstrap klaster per market: beberapa strategi di market yang sama tidak independen
    groups = {}
    for k, r in enumerate(sub):
        groups.setdefault(r["start"], []).append(k)
    idx = [np.array(g) for g in groups.values()]
    rng = np.random.default_rng(7)
    boot = np.empty(2000)
    for b in range(len(boot)):
        pick = rng.integers(0, len(idx), len(idx))
        sel = np.concatenate([idx[i] for i in pick])
        boot[b] = e[sel].mean()
    print(f"   {label:34s} N={len(sub):4d} market={len(idx):4d} ask={np.mean([r['odds'] for r in sub]):.3f} "
          f"WR di atas impas={100 * x.mean():+5.1f} poin (SE {100 * x.std() / np.sqrt(len(x)):.1f}) "
          f"EV={e.mean():+5.2f} (SE klaster {boot.std():.2f})")


band = [r for r in obs if r["fam"] == "pola" and 0.60 <= r["odds"] < 0.75]
print("\n== Uji ketahanan: pola, ask 0,60-0,75 ==")
excess(band, "semua")
starts = sorted({r["start"] for r in band})
half = starts[len(starts) // 2]
excess([r for r in band if r["start"] < half], f"belahan waktu awal (<{time.strftime('%d %H:%M', time.localtime(half))})")
excess([r for r in band if r["start"] >= half], "belahan waktu akhir")
for lo, hi, lab in ((55, 70, "sinyal candle 1 (detik 60)"), (115, 130, "sinyal candle 2 (detik 120)"), (0, 300, "semua waktu")):
    if lo == 0:
        continue
    excess([r for r in band if lo <= r["t"] - r["start"] < hi], lab)
for side in ("UP", "DOWN"):
    excess([r for r in band if r["side"] == side], f"sisi {side}")
for name in sorted({r["name"] for r in band}):
    excess([r for r in band if r["name"] == name], name.replace("Pola ", "")[:22])

# band pembanding: apakah ini khas pola, atau semua strategi begitu di ask 0,60-0,75?
print("\n== pembanding: strategi lain di ask 0,60-0,75 ==")
for fam in ("rsi", "lain", "up-always"):
    excess([r for r in obs if r["fam"] == fam and 0.60 <= r["odds"] < 0.75], fam)
print("\n== pola di band lain (pembanding) ==")
for lo, hi in ((0.45, 0.60), (0.75, 0.85), (0.85, 1.01)):
    excess([r for r in obs if r["fam"] == "pola" and lo <= r["odds"] < hi], f"pola ask {lo:.2f}-{hi:.2f}")

# ---- apakah model nilai wajar (close candle sinyal) menjelaskan sisanya? --------
ts_arr = np.array(sorted(kl))
op_arr = np.array([kl[t][0] for t in ts_arr])
cl_arr = np.array([kl[t][1] for t in ts_arr])
lr = np.zeros(len(cl_arr))
lr[1:] = np.log(cl_arr[1:] / cl_arr[:-1])
lam = 0.5 ** (1 / 10)
var = np.zeros(len(lr))
var[:60] = np.mean(lr[:60] ** 2)
for k in range(60, len(lr)):
    var[k] = lam * var[k - 1] + (1 - lam) * lr[k] ** 2
sig = np.sqrt(var)
POS = {int(t): k for k, t in enumerate(ts_arr)}
print("\n== pola ask >= 0,60 menurut (model close candle - ask) ==")
for r in obs:
    c_ts = (r["t"] // 60) * 60 - 60
    k, j = POS.get(c_ts), POS.get(r["start"])
    if k is None or j is None or sig[k] <= 0:
        r["p_close"] = None
        continue
    m = max((r["start"] + 300 - r["t"]) / 60.0, 1e-9)
    z = np.log(cl_arr[k] / op_arr[j]) / (sig[k] * np.sqrt(m))
    p_up = 0.5 * (1 + np.vectorize(math.erf)(z / np.sqrt(2)))
    r["p_close"] = p_up if r["side"] == "UP" else 1 - p_up
for lo, hi in ((-9, -0.10), (-0.10, -0.04), (-0.04, 0.0), (0.0, 0.04), (0.04, 0.10), (0.10, 9)):
    sub = [r for r in obs if r["fam"] == "pola" and r["odds"] >= 0.45 and r["p_close"] is not None
           and lo <= r["p_close"] - r["odds"] < hi]
    if len(sub) >= 15:
        w = np.mean([r["won"] for r in sub])
        e = np.mean([ev(r["won"], r["odds"]) for r in sub])
        print(f"   model-ask {lo:+5.2f}..{hi:+5.2f}: N={len(sub):4d} WR {100 * w:5.1f}% ask {np.mean([r['odds'] for r in sub]):.3f} "
              f"model {np.mean([r['p_close'] for r in sub]):.3f} EV {e:+5.2f}")

# ---- pasangan cermin: pasar TIDAK setuju -> beli sisi lawan --------------------
# Harga sisi lawan dianggap 1 - (ask sinyal - spread): satu token, jadi ask Down
# = 1 - bid Up. Spread 1 sen adalah yang paling sering teramati; 2 sen dihitung
# sebagai versi konservatif. "won" sini = sisi lawan menang.
print("\n== Pasangan cermin: pola dengan ask sisi sinyal < 0,45, beli sisi LAWAN ==")
for spread in (0.01, 0.02):
    fade = []
    for r in obs:
        if r["fam"] != "pola" or not (0.20 <= r["odds"] < 0.45):
            continue
        c = dict(r)
        c["odds"] = 1 - (r["odds"] - spread)
        c["won"] = not r["won"]
        fade.append(c)
    print(f"-- spread {spread:.2f} --")
    excess(fade, "semua (sinyal 0,20-0,45)")
    starts_f = sorted({r["start"] for r in fade})
    half_f = starts_f[len(starts_f) // 2]
    excess([r for r in fade if r["start"] < half_f], "belahan waktu awal")
    excess([r for r in fade if r["start"] >= half_f], "belahan waktu akhir")
    for lo, hi in ((0.20, 0.35), (0.35, 0.40), (0.40, 0.45)):
        sub = []
        for r in obs:
            if r["fam"] == "pola" and lo <= r["odds"] < hi:
                c = dict(r)
                c["odds"] = 1 - (r["odds"] - spread)
                c["won"] = not r["won"]
                sub.append(c)
        excess(sub, f"sinyal {lo:.2f}-{hi:.2f}")
    if spread == 0.01:
        for name in sorted({r["name"] for r in fade}):
            excess([r for r in fade if r["name"] == name], name.replace("Pola ", "")[:22])
        for side in ("UP", "DOWN"):
            excess([r for r in fade if r["side"] == side], f"sinyal {side} (lawan yang dibeli)")
print("\n== pembanding: strategi lain, sinyal 0,20-0,45, beli sisi lawan (spread 0,01) ==")
for fam in ("rsi", "lain"):
    sub = []
    for r in obs:
        if r["fam"] == fam and 0.20 <= r["odds"] < 0.45:
            c = dict(r)
            c["odds"] = 1 - (r["odds"] - 0.01)
            c["won"] = not r["won"]
            sub.append(c)
    excess(sub, fam)

# ---- regime volatilitas: apakah harga pasar keliru saat vol tinggi/rendah? ------
# regulator = sigma EWMA10 saat sinyal / median 720 menit sebelumnya. Kalau maker
# memakai estimator vol yang lebih lambat, saat lonjakan vol harga favoritnya
# terlalu murah (WR di atas ask) dan saat vol turun terlalu mahal.
med = np.array([np.median(sig[max(0, k - 720):k]) if k > 720 else np.nan for k in range(len(sig))])
for r in obs:
    k = POS.get((r["t"] // 60) * 60 - 60)
    r["vol"] = sig[k] / med[k] if k is not None and k > 720 and med[k] > 0 else np.nan
print("\n== Semua observasi (ask asli) menurut regime volatilitas saat sinyal ==")
for lo, hi, lab in ((0, 0.7, "vol rendah (<0,7x median)"), (0.7, 1.4, "vol sedang"), (1.4, 9, "vol tinggi (>1,4x median)")):
    sel = [r for r in obs if np.isfinite(r.get("vol", np.nan)) and lo <= r["vol"] < hi]
    excess(sel, lab)
    for blo, bhi in ((0.40, 0.60), (0.60, 0.80), (0.80, 1.01)):
        excess([r for r in sel if blo <= r["odds"] < bhi], f"   {lab[:10]} ask {blo:.2f}-{bhi:.2f}")
print("\n== sama, dibagi arah: model close candle lebih yakin dari ask atau tidak (semua strategi) ==")
for lo, hi, lab in ((0, 0.7, "vol rendah"), (0.7, 1.4, "vol sedang"), (1.4, 9, "vol tinggi")):
    for dlo, dhi in ((-9, -0.03), (-0.03, 0.03), (0.03, 9)):
        excess([r for r in obs if np.isfinite(r.get("vol", np.nan)) and lo <= r["vol"] < hi
                and r["p_close"] is not None and dlo <= r["p_close"] - r["odds"] < dhi],
               f"{lab} model-ask {dlo:+.2f}..{dhi:+.2f}")
