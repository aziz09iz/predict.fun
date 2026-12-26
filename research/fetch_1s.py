"""Unduh candle Binance BTCUSDT 1 detik (untuk uji pembalikan lompatan jangka pendek).

Pemakaian: python3 -I research/fetch_1s.py [hari] [out.csv]
Keluaran: data/research/btc_1s.csv (gitignored) - ts, open, high, low, close.
"""
import json
import sys
import time
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DAYS = float(sys.argv[1]) if len(sys.argv) > 1 else 10
OUT = Path(sys.argv[2]) if len(sys.argv) > 2 else ROOT / "data" / "research" / "btc_1s.csv"


def get(url):
    # Cloudflare/anomaly bot menolak User-Agent bawaan urllib.
    req = urllib.request.Request(url, headers={"User-Agent": "curl/8.5", "Accept": "application/json"})
    with urllib.request.urlopen(req, timeout=20) as resp:
        return json.loads(resp.read())


end = int(time.time()) // 60 * 60
start = end - int(DAYS * 86400)
rows, cur, reqs, errors = [], start, 0, 0
while cur < end:
    try:
        data = get("https://api.binance.com/api/v3/klines?symbol=BTCUSDT&interval=1s"
                   f"&startTime={cur * 1000}&endTime={end * 1000 - 1}&limit=1000")
    except OSError:
        errors += 1
        time.sleep(2)
        continue
    reqs += 1
    if not isinstance(data, list) or not data:
        cur += 1000  # detik tanpa trade: lewati
        continue
    last = int(data[-1][0]) // 1000
    rows.extend((int(r[0]) // 1000, r[1], r[2], r[3], r[4]) for r in data)
    cur = last + 1
    time.sleep(0.12)
OUT.parent.mkdir(parents=True, exist_ok=True)
with OUT.open("w") as fh:
    fh.write("ts,open,high,low,close\n")
    for r in rows:
        fh.write(",".join(map(str, r)) + "\n")
print(f"{len(rows)} candle 1s ({reqs} request, {errors} error, celah {end - start - len(rows)} detik) -> {OUT}")
