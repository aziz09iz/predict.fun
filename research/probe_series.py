"""Pengamatan beberapa seri Up/Down Predict: apakah ada yang lebih tidak efisien?

Tiap seri diambil bergantian (jeda 0,35 detik antar request): level teratas
order book (REST Predict) + mid top of book Binance (REST). Analisisnya di
analyze_probe.py. Untuk hasil yang bermakna jalankan beberapa jam (satu market
5 menit = satu sampel EV).

Pemakaian: python3 -I research/probe_series.py [menit] [out.csv] [seri,seri,...]
Butuh: API key Predict di .env proyek (PREDICTFUN_API_KEY).
"""
import json
import math
import os
import sys
import time
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
for raw in (ROOT / ".env").read_text().splitlines() if (ROOT / ".env").exists() else []:
    line = raw.strip()
    if line.startswith("PREDICTFUN_API_KEY="):
        os.environ.setdefault("PREDICTFUN_API_KEY", line.split("=", 1)[1].strip().strip("\"'"))
API_KEY = os.environ.get("PREDICTFUN_API_KEY", "")
MINUTES = float(sys.argv[1]) if len(sys.argv) > 1 else 12
OUT = Path(sys.argv[2]) if len(sys.argv) > 2 else ROOT / "data" / "research" / "series_probe.csv"
# nama seri -> (prefix slug, panjang window detik, simbol Binance)
SERIES = {
    "btc-5m": ("btc-updown-5m", 300, "BTCUSDT"),
    "eth-5m": ("eth-updown-5m", 300, "ETHUSDT"),
    "bnb-5m": ("bnb-updown-5m", 300, "BNBUSDT"),
    "btc-15m": ("btc-updown-15m", 900, "BTCUSDT"),
    "eth-15m": ("eth-updown-15m", 900, "ETHUSDT"),
    "bnb-15m": ("bnb-updown-15m", 900, "BNBUSDT"),
}
if len(sys.argv) > 3:  # hanya seri tertentu, mis. "bnb-5m"
    SERIES = {k: v for k, v in SERIES.items() if k in sys.argv[3].split(",")}


def get(url, headers=None):
    # Cloudflare menolak User-Agent bawaan urllib (error 1010).
    req = urllib.request.Request(url, headers={"User-Agent": "curl/8.5", "Accept": "application/json", **(headers or {})})
    with urllib.request.urlopen(req, timeout=20) as resp:
        return json.loads(resp.read())


def predict(path):
    return get(f"https://api.predict.fun/v1{path}", {"x-api-key": API_KEY}).get("data") or {}


def klines(symbol, start, end):
    rows = get("https://api.binance.com/api/v3/klines"
               f"?symbol={symbol}&interval=1m&startTime={start * 1000}&endTime={end * 1000}&limit=1000")
    return {int(r[0]) // 1000: (float(r[1]), float(r[4])) for r in rows}


def levels(raw):
    out = []
    for level in raw or []:
        price, size = (level.get("price"), level.get("size")) if isinstance(level, dict) else level[:2]
        price, size = float(price), float(size)
        if 0 < price < 1 and size > 0:
            out.append(price)
    return sorted(out)


def sigma_ewma(closes, halflife=10):
    rets = [math.log(b / a) for a, b in zip(closes, closes[1:])]
    lam = 0.5 ** (1.0 / halflife)
    v = sum(r * r for r in rets[:60]) / 60
    for r in rets[60:]:
        v = lam * v + (1 - lam) * r * r
    return math.sqrt(v)


candles, venues = {}, {}


def sample(name, prefix, step, symbol):
    """Satu pengamatan; return baris CSV atau None kalau datanya belum ada."""
    t = int(time.time())
    start = t - t % step
    if (name, start) not in venues:
        market = predict(f"/categories/{prefix}-{start}")
        if not market.get("markets"):
            return None  # market untuk window ini belum terdaftar
        venues[(name, start)] = market["markets"][0]["id"]
        candles[name] = klines(symbol, start - 7200, t)
    kl = candles[name]
    if start not in kl:
        # Baru berganti window: candle pembuka belum muncul di Binance. Coba lagi tick berikutnya.
        candles[name] = klines(symbol, start - 7200, t)
        return None
    book = predict(f"/markets/{venues[(name, start)]}/orderbook")
    asks, bids = levels(book.get("asks")), levels(book.get("bids"))
    if not asks or not bids:
        return None  # satu sisi kosong (mis. harga sudah 0.01)
    # Harga spot = mid top of book Binance, sama dengan yang dipakai sumber settlement
    # (Chainlink BTC/USDT dst. = mid bid/ask Binance). Harga last-trade melompat-lompat
    # pada instrumen ber-tick besar (mis. BNB 0,1) dan bikin nilai wajar palsu.
    book = get(f"https://api.binance.com/api/v3/ticker/bookTicker?symbol={symbol}")
    price = (float(book["bidPrice"]) + float(book["askPrice"])) / 2
    closed = [v[1] for k, v in sorted(kl.items()) if k + 60 <= t]
    return f"{t},{name},{start},{price},{bids[-1]},{asks[0]},{sigma_ewma(closed)}\n"


t_end = time.time() + MINUTES * 60
OUT.parent.mkdir(parents=True, exist_ok=True)
with OUT.open("w") as fh:
    fh.write("t,series,start,price,bid,ask,sigma\n")
    while time.time() < t_end:
        for name, (prefix, step, symbol) in SERIES.items():
            if time.time() >= t_end:
                break
            try:
                row = sample(name, prefix, step, symbol)
            except OSError as exc:  # observasi best effort
                row = f"{int(time.time())},{name},{int(time.time()) - int(time.time()) % step},ERR,{type(exc).__name__},,\n"
                time.sleep(1)
            if row:
                fh.write(row)
                fh.flush()
            time.sleep(0.35)  # jeda di setiap jalur supaya tidak membebani API
print("selesai", OUT)
