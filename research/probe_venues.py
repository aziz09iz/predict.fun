"""Bandingkan quote market Up/Down 5 menit BTC di Predict vs Polymarket (WebSocket).

Tiga stream dicatat dengan waktu terima lokal:
  - Binance bookTicker (mid spot, acuan settlement)
  - Predict predictTopOfBook (bestBid/bestAsk token Yes = Up)
  - Polymarket market channel (best_bid/best_ask token Up dan Down)
untuk market dengan slug yang sama, btc-updown-5m-<epoch awal window>.
Tujuannya: apakah harga dua venue sering berbeda dan bertahan (arb: ask Up di
satu venue + ask Down di venue lain < 1), dan venue mana yang mengikuti harga
spot lebih dulu (kalau Predict tertinggal dari Polymarket, bot bisa mengikuti
harga Polymarket untuk entry di Predict). Analisisnya di analyze_venues.py.

Pemakaian: .venv/bin/python -I research/probe_venues.py [menit] [out.csv]
Butuh: API key Predict di .env proyek (PREDICTFUN_API_KEY).
"""
import json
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
MINUTES = float(sys.argv[1]) if len(sys.argv) > 1 else 15
OUT = Path(sys.argv[2]) if len(sys.argv) > 2 else ROOT / "data" / "research" / "venues_probe.csv"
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


def predict_id(start):
    data = get(f"https://api.predict.fun/v1/categories/btc-updown-5m-{start}", {"x-api-key": API_KEY}).get("data") or {}
    markets = data.get("markets") or []
    return str(markets[0]["id"]) if markets else None


def polymarket_tokens(start):
    """{asset_id: 'up'|'down'} dari Gamma (outcomes biasanya ["Up", "Down"])."""
    pm = get(f"https://gamma-api.polymarket.com/markets?slug=btc-updown-5m-{start}")
    if not pm:
        return {}
    outcomes = json.loads(pm[0]["outcomes"]) if isinstance(pm[0].get("outcomes"), str) else pm[0].get("outcomes") or []
    ids = json.loads(pm[0]["clobTokenIds"]) if isinstance(pm[0].get("clobTokenIds"), str) else pm[0].get("clobTokenIds") or []
    out = {}
    for name, tok in zip(outcomes, ids):
        n = str(name).lower()
        out[str(tok)] = "up" if n in ("up", "yes") else "down"
    return out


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
                subscribed = set()
                while time.time() < T_END:
                    now = int(time.time())
                    cur = now - now % 300
                    for start in (cur, cur + 300):
                        if start not in ids:
                            mid = predict_id(start)
                            if mid:
                                ids[start] = mid
                                emit(f"{time.time():.3f}", "id", start, mid)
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


def polymarket_loop():
    backoff = 1
    while time.time() < T_END:
        now = int(time.time())
        start = now - now % 300
        try:
            tokens = polymarket_tokens(start)
        except Exception as exc:  # noqa: BLE001
            emit(f"{time.time():.3f}", "err", "polymarket-gamma", type(exc).__name__, "")
            time.sleep(2)
            continue
        if not tokens:
            time.sleep(2)
            continue
        emit(f"{time.time():.3f}", "id", f"pm-{start}", ",".join(f"{v}:{k}" for k, v in tokens.items()))
        last = {}
        try:
            with ws_connect("wss://ws-subscriptions-clob.polymarket.com/ws/market",
                             open_timeout=10, close_timeout=2, max_size=2**22) as ws:
                ws.send(json.dumps({"assets_ids": list(tokens), "type": "market"}))
                backoff = 1
                while time.time() < T_END:
                    if int(time.time()) - int(time.time()) % 300 != start:
                        break  # ganti window: sambung ulang dengan token baru
                    try:
                        raw = ws.recv(timeout=1)
                    except TimeoutError:
                        continue
                    t = time.time()
                    msg = json.loads(raw)
                    for ev in (msg if isinstance(msg, list) else [msg]):
                        et = ev.get("event_type")
                        if et == "book":
                            side = tokens.get(str(ev.get("asset_id")))
                            if not side:
                                continue
                            bids = [float(x["price"]) for x in ev.get("bids") or [] if 0 < float(x["price"]) < 1]
                            asks = [float(x["price"]) for x in ev.get("asks") or [] if 0 < float(x["price"]) < 1]
                            if bids and asks:
                                best = (max(bids), min(asks))
                                if last.get(side) != best:
                                    last[side] = best
                                    emit(f"{t:.3f}", "pm", side, best[0], best[1])
                        elif et == "price_change":
                            for ch in ev.get("price_changes") or []:
                                side = tokens.get(str(ch.get("asset_id")))
                                if not side:
                                    continue
                                bb, ba = ch.get("best_bid"), ch.get("best_ask")
                                if bb in (None, "") or ba in (None, ""):
                                    continue
                                best = (float(bb), float(ba))
                                if last.get(side) != best:
                                    last[side] = best
                                    emit(f"{t:.3f}", "pm", side, best[0], best[1])
        except Exception as exc:  # noqa: BLE001 - observasi best effort
            emit(f"{time.time():.3f}", "err", "polymarket", type(exc).__name__, "")
            time.sleep(backoff)
            backoff = min(backoff * 2, 30)


threads = [threading.Thread(target=f, daemon=True) for f in (binance_loop, predict_loop, polymarket_loop)]
for th in threads:
    th.start()
while any(th.is_alive() for th in threads) and time.time() < T_END:
    time.sleep(5)
print("selesai", OUT)
