"""Ukur lag order book Predict terhadap harga Binance lewat WebSocket.

Dua stream dicatat dengan waktu terima lokal: bookTicker Binance (mid top of
book, yang dipakai sumber settlement Chainlink) dan predictTopOfBook market 5
menit yang aktif. Market berikutnya di-subscribe sebelum mulai, jadi pergantian
window tidak melewatkan detik pertama. Tujuannya mengetahui apakah quote pasar
tertinggal dari harga spot pada tingkat yang bisa dikalahkan bot yang lebih
cepat. Analisisnya di analyze_lag.py.

Pemakaian: .venv/bin/python -I research/probe_lag.py [menit] [out.csv]
Butuh: API key Predict di .env proyek (PREDICTFUN_API_KEY).
"""
import json
import math
import os
import sys
import threading
import time
import urllib.request
from pathlib import Path

from websockets.sync.client import connect as ws_connect

ROOT = Path(__file__).resolve().parents[1]
for raw in (ROOT / ".env").read_text().splitlines() if (ROOT / ".env").exists() else []:
    line = raw.strip()
    if line.startswith("PREDICTFUN_API_KEY="):
        os.environ.setdefault("PREDICTFUN_API_KEY", line.split("=", 1)[1].strip().strip("\"'"))
API_KEY = os.environ.get("PREDICTFUN_API_KEY", "")
MINUTES = float(sys.argv[1]) if len(sys.argv) > 1 else 120
OUT = Path(sys.argv[2]) if len(sys.argv) > 2 else ROOT / "data" / "research" / "lag_probe.csv"
T_END = time.time() + MINUTES * 60

OUT.parent.mkdir(parents=True, exist_ok=True)
fh = OUT.open("w", buffering=1)
fh.write("t,src,key,a,b\n")
_lock = threading.Lock()


def emit(*fields):
    with _lock:
        fh.write(",".join(str(f) for f in fields) + "\n")


def get(url, headers=None):
    # Cloudflare menolak User-Agent bawaan urllib (error 1010).
    req = urllib.request.Request(url, headers={"User-Agent": "curl/8.5", "Accept": "application/json", **(headers or {})})
    with urllib.request.urlopen(req, timeout=20) as resp:
        return json.loads(resp.read())


def market_id(start):
    data = get(f"https://api.predict.fun/v1/categories/btc-updown-5m-{start}", {"x-api-key": API_KEY}).get("data") or {}
    markets = data.get("markets") or []
    return str(markets[0]["id"]) if markets else None


def window_meta(start, now):
    """Open candle di awal window + sigma EWMA (paruh umur 10 menit) dari candle tutup."""
    rows = get("https://api.binance.com/api/v3/klines?symbol=BTCUSDT&interval=1m"
               f"&startTime={(start - 7800) * 1000}&endTime={(start + 5) * 1000}&limit=200")
    op = next((float(r[1]) for r in rows if int(r[0]) // 1000 == start), None)
    closed = [float(r[4]) for r in rows if int(r[0]) // 1000 + 60 <= now]
    rets = [math.log(b / a) for a, b in zip(closed, closed[1:])]
    lam = 0.5 ** 0.1
    v = sum(r * r for r in rets[:60]) / 60
    for r in rets[60:]:
        v = lam * v + (1 - lam) * r * r
    return op, math.sqrt(v)


def binance_loop():
    backoff = 1
    while time.time() < T_END:
        try:
            with ws_connect("wss://stream.binance.com:9443/ws/btcusdt@bookTicker",
                            open_timeout=10, close_timeout=2, max_size=2**20) as ws:
                backoff = 1
                while time.time() < T_END:
                    msg = json.loads(ws.recv(timeout=5))
                    t = time.time()
                    if "b" in msg:
                        emit(f"{t:.3f}", "binance", "", msg["b"], msg["a"])
        except Exception as exc:  # noqa: BLE001 - observasi best effort
            emit(f"{time.time():.3f}", "err", "binance", type(exc).__name__, "")
            time.sleep(backoff)
            backoff = min(backoff * 2, 30)


def predict_loop():
    ids, backoff, req_id, odd = {}, 1, 0, 0
    while time.time() < T_END:
        try:
            with ws_connect("wss://ws.predict.fun/ws", additional_headers={"x-api-key": API_KEY},
                            open_timeout=10, close_timeout=2, max_size=2**22) as ws:
                backoff = 1
                subscribed, meta_done = set(), None
                while time.time() < T_END:
                    now = int(time.time())
                    cur = now - now % 300
                    for start in (cur, cur + 300):
                        if start not in ids:
                            mid = market_id(start)
                            if mid:
                                ids[start] = mid
                                emit(f"{time.time():.3f}", "id", start, mid)
                    if cur in ids and now - cur >= 3 and meta_done != cur:
                        op, sig = window_meta(cur, now)
                        emit(f"{time.time():.3f}", "meta", cur, op, sig)
                        meta_done = cur
                    for start in (cur, cur + 300):
                        mid = ids.get(start)
                        if mid and mid not in subscribed:
                            req_id += 1
                            ws.send(json.dumps({"method": "subscribe", "requestId": req_id,
                                                "params": [f"predictTopOfBook/{mid}"]}))
                            subscribed.add(mid)
                    try:
                        raw = ws.recv(timeout=1)
                    except TimeoutError:
                        continue
                    t = time.time()
                    msg = json.loads(raw)
                    if msg.get("topic") == "heartbeat":
                        ws.send(json.dumps({"method": "heartbeat", "data": msg.get("data")}))
                        continue
                    data = msg.get("data") or {}
                    if msg.get("type") == "M" and data.get("bestAsk") and data.get("bestBid"):
                        emit(f"{t:.3f}", "predict", data.get("marketId") or msg.get("topic", "").split("/")[-1],
                             data["bestBid"][0], data["bestAsk"][0])
                    elif odd < 5:
                        odd += 1
                        emit(f"{t:.3f}", "ws", msg.get("type"), str(msg)[:120], "")
        except Exception as exc:  # noqa: BLE001 - observasi best effort
            emit(f"{time.time():.3f}", "err", "predict", type(exc).__name__, "")
            time.sleep(backoff)
            backoff = min(backoff * 2, 30)


threads = [threading.Thread(target=binance_loop, daemon=True), threading.Thread(target=predict_loop, daemon=True)]
for th in threads:
    th.start()
while any(th.is_alive() for th in threads) and time.time() < T_END:
    time.sleep(5)
print("selesai", OUT)
