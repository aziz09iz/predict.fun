"""Ambil candle Binance BTCUSDT 1m ke CSV (stdlib saja).

Pemakaian: python3 -I research/fetch_candles.py [hari] [out.csv]
"""
import json
import sys
import time
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
days = int(sys.argv[1]) if len(sys.argv) > 1 else 180
out = Path(sys.argv[2]) if len(sys.argv) > 2 else ROOT / "data" / "research" / "btc_1m.csv"
end = int(time.time()) // 60 * 60
cursor = (end - days * 86400) * 1000
rows = []
while cursor < end * 1000:
    url = (f"https://api.binance.com/api/v3/klines?symbol=BTCUSDT&interval=1m"
           f"&startTime={cursor}&endTime={end * 1000}&limit=1000")
    for attempt in range(5):
        try:
            with urllib.request.urlopen(url, timeout=20) as resp:
                batch = json.loads(resp.read())
            break
        except OSError as exc:  # gangguan jaringan
            print("retry", exc, flush=True)
            time.sleep(2 * (attempt + 1))
    else:
        sys.exit("gagal mengambil candle")
    if not batch:
        break
    rows.extend(batch)
    cursor = int(batch[-1][0]) + 60_000
    time.sleep(0.15)
out.parent.mkdir(parents=True, exist_ok=True)
with out.open("w") as fh:
    fh.write("ts,open,high,low,close,volume\n")
    for r in rows:
        fh.write(f"{int(r[0]) // 1000},{r[1]},{r[2]},{r[3]},{r[4]},{r[5]}\n")


def day(ts_ms):
    return time.strftime("%Y-%m-%d", time.gmtime(ts_ms // 1000))


print(f"{len(rows)} candle -> {out} ({day(int(rows[0][0]))} .. {day(int(rows[-1][0]))})")
