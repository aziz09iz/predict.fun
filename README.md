# BTC Up/Down 5m · Trading Bot

Bot untuk market **Bitcoin Up or Down 5 menit** di **Predict.fun** (BNB Chain).
Bisa berjalan sebagai **paper trading** (ledger lokal, tanpa uang) atau **live**
lewat SDK resmi `predict-sdk`. Data market memakai API Predict (WebSocket
top-of-book sebagai sumber utama) dan harga BTC dari Binance; strategi memakai
**Bollinger Band / RSI**; semua aktivitas bisa dikirim ke **Telegram**.

Live memakai uang sungguhan - baca [Live trading](#live-trading-opt-in---tutorial-lengkap)
sebelum mengaktifkannya.

## Fitur

- **WebSocket sebagai sumber data utama**
  - Harga BTC 1m: WebSocket Binance (`btcusdt@kline_1m`), fallback REST
    Binance → OKX → Coinbase.
  - Odds Up/Down: WebSocket top-of-book Predict (`predictTopOfBook/{marketId}`),
    fallback REST quote/order book.
  - Reconnect otomatis dengan exponential backoff.
- **Market 5m** dari API Predict lewat slug deterministik
  `btc-updown-5m-<epoch aligned 300s>` (termasuk market yang sudah tutup untuk
  settlement).
- **Multi-strategi & multi-akun**: satu akun per strategi, saldo dan statistik
  terpisah. Tiap strategi bisa diaktifkan/dinonaktifkan dari Telegram
  (`/strategy on|off <nama>`) dan tersimpan di `config.yaml`.
- **Akun seperti akun asli**: kas berkurang saat entry (stake + fee), shares,
  payout 1 per share, fee taker resmi Predict, exposure/equity, riwayat harian.
- **Settlement** dari hasil resmi market; akun paper boleh memakai fallback spot.
- **Live (opt-in)** via SDK resmi Predict: order LIMIT buy di harga cap,
  guardrail stake / rugi harian / jumlah posisi, redeem on-chain.
- **Telegram (HTML + emoji)**: alert entry/skip/settle/error, ringkasan
  harian, dan command interaktif.
- **Library-friendly**: komponen `feed`, `odds`, `engine`, `notifier` bisa
  di-inject untuk integrasi atau backtest.
- **Backtest** historis dengan banyak varian dan walk-forward.

## Strategi yang tersedia

Setiap strategi berjalan di akun sendiri dan hanya boleh punya **1 posisi per
market**. Semua keputusan memakai candle 1m yang sudah **closed**, lalu difilter
`max_price` (odds ask maksimum; `1.01` = tanpa batas).

### Berbasis Bollinger Band

| Mode | Entry | Parameter |
|---|---|---|
| `breakout` | close > upper band → **UP**; close < lower → **DOWN** | `period`, `mult`, `max_price` |
| `reversal` | kebalikannya (close > upper → DOWN, close < lower → UP) | `period`, `mult` |
| `bb-rsi-confirm` | breakout **dikonfirmasi** RSI ekstrem searah | `period`, `mult`, `rsi_period`, `low`, `high` |
| `bb-rsi-early` | breakout yang **belum overextended** | sama |
| `bb-rsi-fade` | breakout saat RSI ekstrem → ambil arah **lawan** | sama |
| `rsi-band-rev` | ekstrem ganda: RSI ≤ low **dan** close ≤ lower → UP; sebaliknya | sama |

### Berbasis RSI

| Mode | Entry | Parameter |
|---|---|---|
| `rsi-momentum` | RSI ≥ high → **UP**; RSI ≤ low → **DOWN** | `rsi_period`, `low`, `high` |
| `rsi-reversal` | RSI ≤ low → **UP**; RSI ≥ high → **DOWN** | `rsi_period`, `low`, `high` |

### Selalu-entry / mengikuti arah

| Mode | Entry | Parameter |
|---|---|---|
| `follow` | ikut arah candle terakhir (close ≥ sebelumnya → UP) | - |
| `fade` | lawan arah candle terakhir | - |
| `always-up` / `always-down` | selalu sisi tersebut | - |

### Indikator lain

| Mode | Entry | Parameter |
|---|---|---|
| `ema-cross` | EMA(period/2) > EMA(period) → **UP**, selain itu DOWN | `period` |
| `roc-mom` | Rate of Change(period) > 0 → **UP**, < 0 → DOWN | `period` |

### Yang aktif sekarang

`config.yaml` - 6 akun paper, dipilih dari backtest 24 jam Predict timeseries
dengan **PF ≥ 2.0** (PF `inf` dan 0 trade dilewati):

| Strategi | Mode | Parameter | PF |
|---|---|---|---|
| `BB20x2 60c` | breakout | BB 20/2σ, ≤60¢ | 5.24 |
| `BB20x2 nolim` | breakout | BB 20/2σ, tanpa batas | 2.54 |
| `RSI5 25/75 60c` | rsi-momentum | RSI 5, 25/75, ≤60¢ | 2.89 |
| `RSI5 20/80 60c` | rsi-momentum | RSI 5, 20/80, ≤60¢ | 2.96 |
| `bb-rsi-confirm 60c` | bb-rsi-confirm | BB 20/2σ + RSI 5 30/70, ≤60¢ | 5.24 |
| `bb-rsi-confirm nolim` | bb-rsi-confirm | BB 20/2σ + RSI 5 30/70, tanpa batas | 2.50 |

Akun live hanya cocok untuk **satu strategi**; bot hanya menjalankan strategi
yang `enabled: true` (kalau lebih dari satu, yang pertama dipakai dan bot
memberi peringatan).

Temuan riset (24-48 jam data historis): varian **momentum/continuation**
konsisten positif, sedangkan **reversal** (BB reversal, RSI reversal, fade,
RSI band reversal) konsisten rugi. Filter odds ≤60¢ menaikkan ROI per trade.

### Format `strategies` di `config.yaml`

```yaml
strategies:
  - name: BB20x2 60c
    mode: breakout      # lihat tabel mode di atas
    period: 20          # periode Bollinger / EMA / ROC
    mult: 2.0           # multiplier standar deviasi (Bollinger)
    max_price: 0.60     # odds ask maksimum (1.01 = tanpa batas)
    low: 30             # opsional: threshold RSI oversold
    high: 70            # opsional: threshold RSI overbought
    rsi_period: 5       # opsional: periode RSI
    enabled: true
```

## Struktur proyek

```
btc-updown-paper/
├── pyproject.toml              # metadata + entry point CLI
├── requirements.txt            # websockets + pyyaml + httpx + predict-sdk
├── config.yaml                 # semua setting bot (bisa diubah via /set)
├── .env.example                # rahasia: Telegram, API key Predict, wallet live
├── README.md
├── data/                       # runtime: paper.db + bot.log (gitignored)
├── deploy/                     # systemd unit + logrotate
├── src/
│   └── btc_updown/
│       ├── __main__.py         # python -m btc_updown
│       ├── cli.py              # argparse: mock/once/live/live-check/live-setup
│       ├── bot.py              # orkestrasi: market, sinyal, entry, settle
│       ├── backtest.py         # backtest historis + varian + walk-forward
│       ├── config.py           # loader config.yaml + .env
│       ├── models.py           # Candle, Market
│       ├── indicators.py       # SMA, Bollinger, RSI, EMA, ROC
│       ├── strategy.py         # semua aturan entry
│       ├── engine.py           # ledger SQLite (multi-akun)
│       ├── live.py             # eksekusi live via SDK Predict + guardrail
│       ├── feeds/              # http, price (WS/REST), predictfun (WS/REST)
│       └── notify/             # telegram (alert + command)
└── tests/                      # 158 unit test (unittest), tanpa network
```

## Instalasi

```bash
python3 -m venv .venv
.venv/bin/pip install -e .        # atau: pip install -r requirements.txt
cp .env.example .env             # isi TELEGRAM_BOT_TOKEN / CHAT_ID (opsional)
```

Butuh **Python 3.10+**. Dependency utama: `websockets` (WebSocket; tanpa itu
fallback REST), `pyyaml` (config.yaml), `httpx` (satu client HTTP bersama),
`eth-account` (tanda tangan login) dan `predict-sdk` (hanya untuk mode live).

## Menjalankan

```bash
.venv/bin/python -m btc_updown                  # bot paper jalan terus
.venv/bin/python -m btc_updown --once --verbose
.venv/bin/python -m btc_updown --mock           # simulasi 2 akun tanpa network
.venv/bin/python -m btc_updown --test-telegram
.venv/bin/python -m btc_updown --no-telegram
.venv/bin/python -m btc_updown --config /path/config.yaml

# live (lihat tutorial di bawah)
.venv/bin/python -m btc_updown --live-setup     # approval trading on-chain (sekali)
.venv/bin/python -m btc_updown --live-check     # cek wallet/saldo/approval
.venv/bin/python -m btc_updown --live           # trading uang nyata
```

Test:

```bash
.venv/bin/python -m pytest -q
```

## Backtest

```bash
.venv/bin/python -m btc_updown.backtest --hours 24 --preset all --cache data/market_cache.json
.venv/bin/python -m btc_updown.backtest --hours 72 --preset all --walk-forward --train-hours 12 --test-hours 12
```

- `--preset`: `default`, `rsi`, `rsi-bb`, `extra` (EMA/ROC), `research` (volume/volatility regime), `all`.
- `--cache`: simpan data market ke JSON agar iterasi varian berikutnya cepat.
- `--walk-forward`: pilih parameter di train, ukur di test (out-of-sample) + baseline always-UP.
- Kolom **Edge** = `win% − avg odds`; **PF** = profit factor; **DD** = max drawdown.

Catatan: odds historis adalah harga mid/trade (bukan ask penuh), jadi hasil
backtest cenderung optimistis dibanding bot live yang memakai ask order book.

## Konfigurasi

Dua file, dipisah jelas:

- **`config.yaml`** - semua setting bot. Bisa diubah dari Telegram dengan
  `/set <key> <value>` (komentar dan isi lain file tetap dipertahankan).
- **`.env`** - hanya rahasia & identitas: token Telegram, API key Predict,
  private key wallet live. Jangan commit `.env` (sudah di-gitignore).

| Key `config.yaml` | Default | Arti |
|---|---|---|
| `paper.start_balance` | `1000` | Modal awal tiap akun baru |
| `paper.stake` | `10` | Taruhan per entry (`/set stake`); live dibatasi `live.max_stake` |
| `paper.fee_model` / `paper.fee_rate` | `predict` / `0.02` | Fee taker resmi Predict: `fee = shares × rate × min(p, 1−p)` (2%) |
| `paper.fee_bps` | `0` | Fee flat, hanya jika `fee_model: bps` |
| `paper.settle_fee_bps` / `paper.slippage_bps` | `0` / `0` | Fee settle & slippage (Predict tidak memungut fee settle) |
| `paper.db_path` | `data/paper.db` | Ledger SQLite |
| `strategies` | 2 strategi | Daftar strategi (satu akun per item) |
| `trading.entry_cutoff_seconds` | `30` | Jangan entry sedekat ini ke akhir market (`/set cutoff`) |
| `trading.settle_fallback_seconds` | `600` | Tunggu sebelum settle fallback |
| `trading.paper_fallback` | `true` | Akun paper boleh settle pakai spot kalau market telat (live selalu menunggu resmi) |
| `market.price_provider` | `binance` | Provider harga utama |
| `market.prefer_websocket` | `true` | Pakai WS kalau tersedia |
| `market.ws_stale_seconds` | `90` | Stream dianggap basi → refresh REST |
| `runtime.poll_seconds` | `5` | Interval loop (`/set poll`) |
| `runtime.candle_limit` | `120` | Jumlah candle |
| `notifications.level` | `all` | Level notifikasi (`/notify`) |
| `notifications.skip_alerts` | `digest` | `digest`, `each`, atau `off` (`/set skip_alerts`) |
| `notifications.daily_summary` | `true` | Ringkasan harian (`/set daily_summary on`) |
| `notifications.daily_summary_hour` | `0` | Jam UTC ringkasan (`/set daily_summary_hour 3`) |
| `live.enabled` | `false` | Aktifkan eksekusi live (butuh credential + `--live`) |
| `live.max_stake` | `5` | Maksimum USDT per order live (minimal 1 USDT + harga) |
| `live.max_daily_loss` | `25` | Blok entry kalau rugi harian tercapai |
| `live.max_open_positions` | `2` | Maksimum posisi live terbuka |
| `live.auto_redeem` | `false` | Coba redeem kemenangan on-chain (butuh BNB gas) |

## Command Telegram

| Command | Fungsi |
|---|---|
| `/help` | Daftar semua command (dikelompokkan) |
| `/status` | Status bot, market, uptime, semua akun |
| `/market` | Detail market sekarang: harga BTC, Bollinger, odds Up/Down |
| `/balance` | Saldo, ROI, PF, win-rate, streak per akun |
| `/pnl` | Profit/loss, drawdown, trade terbaik/terburuk per akun |
| `/daily [n]` | PnL harian `n` hari terakhir (default 7) + statistik |
| `/leaderboard` | Ranking semua akun berdasarkan PnL (alias `/lb`) |
| `/history` | Trade terakhir yang selesai per akun |
| `/positions` | Posisi terakhir per akun |
| `/reconcile` | Cocokkan shares on-chain vs ledger live |
| `/strategy` | Strategi aktif & parameternya |
| `/strategy on\|off <nama>` | Aktifkan/nonaktifkan satu strategi (tersimpan di config) |
| `/settings` | Konfigurasi aktif |
| `/set <key> <value>` | Ubah setting (stake, poll, cutoff, skip_alerts, notify, daily_summary, daily_summary_hour) |
| `/notify [level]` | Level notifikasi: `all`, `trades`, `settle`, `errors`, `off` |
| `/pause` | Berhenti buka posisi baru (posisi lama tetap settle) |
| `/resume` | Lanjut setelah pause |

Untuk menghentikan bot: `Ctrl+C` di terminal atau `sudo systemctl stop btc-updown-paper`
(sengaja tidak ada `/stop` dari Telegram). Chat id dideteksi otomatis dari pesan
terakhir yang masuk; kirim `/start` sekali ke bot.

## Persistensi

Semua akun, saldo, posisi, dan riwayat tersimpan di `data/paper.db` (SQLite).
Restart/stop tidak me-reset apa pun: akun yang sudah ada dilanjutkan, posisi
OPEN tetap OPEN dan disettle saat market selesai. Log bot ada di `data/bot.log`.
Untuk mulai dari nol, hentikan bot lalu hapus `data/paper.db`.

## Deploy sebagai service

File siap pakai ada di `deploy/` (asumsi proyek di `/opt/btc-updown-paper`):

```bash
sudo cp -r btc-updown-paper /opt/
cd /opt/btc-updown-paper && python3 -m venv .venv && .venv/bin/pip install -e .
sudo cp deploy/btc-updown-paper.service /etc/systemd/system/
sudo systemctl daemon-reload
sudo systemctl enable --now btc-updown-paper
sudo journalctl -u btc-updown-paper -f     # atau tail -f data/bot.log
```

Service memakai `Restart=always`. Logrotate (`deploy/btc-updown-paper.logrotate`)
merotasi `data/bot.log` harian, menyimpan 14 file terkompresi:

```bash
sudo cp deploy/btc-updown-paper.logrotate /etc/logrotate.d/btc-updown-paper
```

## Alur data

```
tiap POLL_SECONDS:
  Telegram commands ──► pause / resume / set / notify / daily / ...
  settle posisi OPEN ──► market resolved? ──► engine.settle ──► alert ──► redeem
  market sekarang   ──► Predict /v1/categories/btc-updown-5m-<ts>
       └─► WS predictTopOfBook/{marketId} (odds real-time)
  candle BTC 1m     ──► Binance WS ──(stale/putus)──► REST Binance/OKX/Coinbase
  tiap strategi     ──► sinyal (BB / RSI / follow / ...) ──► odds ≤ max_price?
       └─► buka posisi (paper / live LIMIT) ──► alert Telegram
```

## Integrasi sebagai library

```python
from btc_updown.bot import Bot
from btc_updown.config import load_config

bot = Bot(load_config("config.yaml"))
bot.run()                     # atau bot.tick() satu siklus

# Inject komponen sendiri (backtest / data lain / notifier lain):
# Bot(cfg, feed=..., odds=..., tg=..., runtimes=..., market_fn=..., verbose=True)
```

Kontrak komponen:

- `feed`: `closed_candles(limit)`, `get_candles(limit)`, `stop()`
- `odds`: `update_market(market)`, `entry_ask(market, side) -> (harga, sumber)`, `stop()`
- `tg`: `send(text)`, `poll() -> [(chat_id, text)]`, opsional `set_commands`, `start_listener`, `stop_listener`, `drain`
- `engine`: `PaperEngine` (`open_position`, `settle`, `stats`, `daily_stats`,
  `entry_stake`, ...); `LiveEngine` menambahkan `redeem`, `reconcile`

## Live trading (opt-in) - tutorial lengkap

Default **mati**. Bot tidak akan mengirim order nyata tanpa `live.enabled: true`
**dan** flag `--live`.

Live memakai wallet di **BNB Chain** (chain id 56) lewat SDK resmi
`predict-sdk`. Predict account (smart wallet Kernel yang dibuat web app Predict)
dipakai kalau `PREDICT_ACCOUNT` diisi; kalau tidak, wallet biasa dipakai
langsung sebagai maker. Order ditandatangani EIP-712, login memakai JWT 24 jam
yang diperbarui otomatis.

```bash
# 1) isi .env: PREDICTFUN_API_KEY, LIVE_PRIVATE_KEY (+ PREDICT_ACCOUNT opsional)
# 2) set live.enabled: true di config.yaml
python -m btc_updown --live-setup   # approval on-chain (sekali; butuh BNB gas)
python -m btc_updown --live-check   # cek akun, saldo USDT, approval
python -m btc_updown --live         # mulai trading
```

> ⚠️ **Risiko**: trading live memakai uang nyata. Mulai dari `max_stake` kecil,
> pantau terus, dan jangan pernah memakai wallet utama.

### 0. Prasyarat

- Akun Predict (predict.fun) dan API key dari
  [developers.predict.fun](https://developers.predict.fun).
- **USDT** (18 desimal di BNB Chain) di wallet/akun Predict.
- Sedikit **BNB** untuk gas approval dan redeem.
- `predict-sdk` terpasang (sudah menjadi dependency proyek).

### 1. Wallet & signer

- `LIVE_PRIVATE_KEY` - private key wallet penanda tangan.
- `PREDICT_ACCOUNT` - opsional: alamat Predict account (lihat
  predict.fun/portfolio). Kalau diisi, `maker`/`signer` order adalah alamat
  akun ini dan signature memakai format akun Predict (Kernel/ERC-1271).
  Private key-nya adalah Privy wallet yang bisa diekspor dari
  predict.fun/account/settings.
- JWT dibuat otomatis: `GET /v1/auth/message` → tanda tangan → `POST /v1/auth`.
  Berlaku 24 jam dan diperbarui otomatis saat API membalas `401`.

### 2. Isi USDT

Deposit lewat UI Predict ke wallet/akun Predict. Bot tidak melakukan deposit.

### 3. Approval trading

`--live-setup` menjalankan `run_approvals` dari SDK: approve allowance USDT dan
ERC1155 ke exchange (termasuk neg-risk adapter bila perlu). Ini transaksi
**on-chain**, jadi butuh BNB untuk gas. Cukup sekali per wallet.

### 4. Isi `.env`

```bash
TELEGRAM_BOT_TOKEN=...
TELEGRAM_CHAT_ID=...

# API key Predict (REST + WebSocket)
PREDICTFUN_API_KEY=pred_sk_...

# Wallet live (jangan commit!)
LIVE_PRIVATE_KEY=0x...
# Opsional: alamat Predict account (smart wallet)
PREDICT_ACCOUNT=0x...
```

Jangan commit `.env` (sudah di-gitignore) dan set permission: `chmod 600 .env`.

### 5. Atur limit di `config.yaml`

```yaml
live:
  enabled: true
  max_stake: 2           # mulai kecil! (nilai order minimum 1 USDT)
  max_daily_loss: 5
  max_open_positions: 1
  auto_redeem: false     # nyalakan setelah yakin
```

Hanya strategi dengan `enabled: true` yang dijalankan di akun live. Kalau lebih
dari satu aktif, bot memakai yang pertama dan memberi peringatan (akun live
dirancang untuk satu strategi). Stake entry live = `min(paper.stake, live.max_stake)`.

### 6. Preflight (tidak mengirim order)

```bash
python -m btc_updown --live-check
```

Menampilkan alamat akun, signer, saldo USDT, status approval, dan mengirim
hasilnya ke Telegram. Kalau muncul `⛔ live error`, credential belum benar.

### 7. Jalankan live

```bash
python -m btc_updown --live
```

Bot akan: preflight → alert "LIVE TRADING AKTIF" → jalankan strategi dengan akun
`LIVE <nama strategi>` → pasang **LIMIT buy** di `max_price` strategi. Kalau book
punya ask di bawah harga itu, order langsung match; sisanya tetap resting di
book. Sisa order dilacak tiap tick (fill parsial dicatat ke ledger) dan
dibatalkan otomatis saat `entry_cutoff_seconds` atau akhir market. Saldo ledger
live dimulai dari saldo USDT sebenarnya di wallet.

### 8. Redeem otomatis (opsional)

Set `live.auto_redeem: true` **setelah** yakin:

- Saat market live disettle, bot mencoba `redeem_positions(...)` lewat SDK.
- Ini transaksi on-chain: butuh **BNB** untuk gas.
- Akun live **tidak** memakai fallback spot: posisi menunggu resolusi resmi.
  Redeem yang gagal dicoba ulang otomatis dengan backoff.

### 9. Menghentikan & memantau

- `/pause` di Telegram = berhenti buka posisi baru (posisi lama tetap settle).
- `/resume` = lanjut.
- Berhenti total: `Ctrl+C` atau `sudo systemctl stop btc-updown-paper`.
- Pantau `/balance`, `/pnl`, `/daily`, dan alert settle/redeem.

### Checklist sebelum menaikkan stake

- [ ] Berjalan minimal beberapa hari dengan stake minimum.
- [ ] Fill rate & harga entry sesuai ekspektasi (bandingkan dengan paper).
- [ ] Tidak ada order ditolak / redeem gagal.
- [ ] Saldo on-chain cocok dengan ledger bot (`/reconcile`).
- [ ] Baru naikkan `max_stake` bertahap.

## Kontrak & alamat (BNB Chain, chain id 56)

Dokumentasi lengkap: https://dev.predict.fun. Exchange yang dipakai untuk
signing order (domain `predict.fun CTF Exchange`, versi `1`):

| Market | Exchange |
|---|---|
| Reguler | `0x8BC070BEdAB741406F4B1Eb65A72bee27894B689` |
| Negative-risk | `0x365fb81bd4A24D6303cd2F19c349dE6894D8d58A` |
| Yield-bearing | `0x6bEb5a40C032AFc305961162d8204CDA16DECFa5` |
| Negative-risk + yield-bearing | `0x8A289d458f5a134bA40015085A8F50Ffb681B41d` |

USDT di BNB Chain memakai 18 desimal (bukan 6 seperti USDC di chain lain).
Alamat kontrak lain diambil otomatis oleh `predict-sdk` (`ADDRESSES_BY_CHAIN_ID`),
jadi bot tidak menyimpannya manual.

## FAQ

**Spek VPS minimum?** 1 vCPU, 512 MB RAM (1 GB lebih nyaman), disk 5-10 GB,
Linux dengan Python 3.10+, dan koneksi keluar saja (tidak perlu port terbuka).
Bot ringan (~100-200 MB RAM, CPU hampir idle); pemakaian disk terbesar ada di
venv (termasuk `predict-sdk`/`web3`, ~300-500 MB); DB SQLite dan log kecil
(log di-rotate).

**Bisa 1 akun menjalankan 2 strategi?** Bisa secara teknis, tapi tidak
disarankan: `positions` unik per `(akun, market)`, jadi dua strategi di akun yang
sama akan saling memblokir entry di market yang sama, dan statistik PnL/win-rate
tercampur sehingga tidak bisa dibandingkan. Desain bot ini sengaja **1 akun per
strategi** agar tiap strategi punya saldo, riwayat, dan metrik sendiri.

## Catatan & asumsi

- **Paper mode** tidak menyentuh uang nyata; **live mode** (`--live`) memakai
  USDT sungguhan di wallet BNB Chain.
- Harga entry memakai **ask** (harga beli sebenarnya), bukan mid price.
- Fee mengikuti formula resmi Predict (`shares × rate × min(p, 1−p)`, taker
  only, `feeRateBps` 200 = 2%); tidak ada fee saat settle. Di live, fee
  dihitung dari fill aktual dengan formula yang sama.
- Bollinger/RSI memakai harga spot Binance/USDT, bukan oracle Chainlink yang
  dipakai resolusi - ini pendekatan strategi, bukan replikasi resolusi.
- Fallback settlement (harga akhir vs pembuka) hanyalah perkiraan dan tidak
  dipakai akun live.
- Profitabilitas tidak dijamin. Uji dengan stake minimum.
