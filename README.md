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
  (`/strategy on|off <nama>`) dan tersimpan di `config.yaml`. Strategi dengan
  `paper_only: true` tidak pernah dipilih akun live.
- **Fitur dari repo referensi `polymarket-up-down`** (30-12-2026): 16
  indikator teknikal, 30 pola candle + alias nama snake_case, 41 mode strategi,
  `EntryFilters` global, `reverse`, filter jendela berbasis fraksi, inline UI
  Telegram (`/report [paper|live|live+paper]`, `/reconcile`, konfirmasi `/set`
  & pause), digest skip, alert service gagal (`alert.py` + unit systemd), dan
  preset backtest baru.
- **Akun seperti akun asli**: kas berkurang saat entry (stake + fee), shares,
  payout 1 per share, fee taker resmi Predict, exposure/equity, riwayat harian.
- **Settlement** dari hasil resmi market; akun paper boleh memakai fallback spot.
- **Live (opt-in)** via SDK resmi Predict: order LIMIT buy di harga cap,
  guardrail stake / rugi harian / jumlah posisi, redeem on-chain.
- **Telegram (HTML + emoji)**: alert entry/skip/settle/error, ringkasan
  harian, dan command interaktif.
- **Library-friendly**: komponen `feed`, `odds`, `engine`, `notifier` bisa
  di-inject untuk integrasi atau backtest.
- **Riset dengan harga asli** (`research/`): model nilai wajar diuji terhadap
  fill paper nyata dan rekaman quote, bukan proksi timeseries.
- **Backtest** historis dengan banyak varian dan walk-forward; mode `--quotes`
  memakai bid/ask asli yang direkam bot.
- **Perekam quote**: menyimpan bid/ask asli order book (`data/quotes.db`) tiap
  tick selama market berjalan (top of book + harga BTC; level order book pada
  detik-detik pertama setelah candle 1m tutup), plus hasil resmi market.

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
| `rsi-dip` | RSI di zona `low..high` → **DOWN** (oversold moderat = lanjut); zona cermin → **UP** (pantulan) | `period`, `low`, `high` |

### Selalu-entry / mengikuti arah

| Mode | Entry | Parameter |
|---|---|---|
| `follow` | ikut arah candle terakhir (close ≥ sebelumnya → UP) | - |
| `fade` | lawan arah candle terakhir | - |
| `always-up` / `always-down` | selalu sisi tersebut | - |
| `favorite` | beli sisi dengan odds tertinggi jika ≥ `min_odds` | `min_odds` |

### Indikator lain

| Mode | Entry | Parameter |
|---|---|---|
| `ema-cross` | EMA(period/2) > EMA(period) → **UP**, selain itu DOWN | `period` |
| `roc-mom` | Rate of Change(period) > 0 → **UP**, < 0 → DOWN | `period` |
| `candle-pattern` | candle terakhir membentuk pola `pattern` → sisi tetap pola (bullish → **UP**, bearish → **DOWN**) | `pattern`, `reverse` |
| `stoch-momentum` / `stoch-reversal` | Stochastic %K ≥ `high` → UP / ≤ `low` → DOWN (momentum) atau kebalikannya (reversal) | `period`, `low`, `high` |
| `macd-cross` | histogram MACD > 0 → UP, < 0 → DOWN | `period` |
| `williams-rev` | Williams %R ≤ -(100−`low`) → UP, ≥ -`high` → DOWN | `period`, `low`, `high` |
| `cci-rev` | CCI ≤ -100 → UP, ≥ +100 → DOWN | `period` |
| `ensemble` | voting ≥2 dari 3 (RSI, MACD histogram, Stochastic) | `period`, `rsi_period`, `low`, `high` |
| `streak-follow` / `streak-fade` | ikut / lawan streak arah close minimal `period` candle | `period` |
| `donchian-break` | tembus channel Donchian(period) → searah | `period` |
| `keltner-break` | close di luar EMA ± `mult`×ATR → searah | `period`, `mult` |
| `adx-trend` | ADX ≥ `low`, arah dari DI+ vs DI- | `period`, `low` |
| `obv-trend` | slope OBV(period) > 0 → UP, < 0 → DOWN | `period` |
| `mfi-momentum` / `mfi-reversal` | MFI ≤ `low` → UP / ≥ `high` → DOWN (momentum) atau kebalikannya (reversal) | `period`, `low`, `high` |
| `cmf-trend` | Chaikin Money Flow > 0 → UP, < 0 → DOWN | `period` |
| `fisher-cross` | Fisher naik → UP, turun → DOWN | `period` |
| `squeeze-break` | lebar Bollinger > 2×`mult`×ATR lalu tembus band → searah | `period`, `mult` |
| `vwap-trend` | close > VWAP(period) → UP, < → DOWN | `period` |
| `longshot-buy` / `favorite-buy` | beli sisi odds ekstrem ≤ `low` / ≥ `high` | `low`, `high` |
| `macd-rsi` / `macd-stoch` / `macd-zero` | histogram MACD dikonfirmasi RSI/Stochastic ekstrem, atau MACD di atas/bawah nol | `period`, `rsi_period`, `low`, `high` |

### Pola candle (`patterns.py`)

30 pola klasik, semuanya dihitung dari candle 1m yang sudah closed. Nama
snake_case dari repo referensi (mis. `shooting_star`, `bullish_harami`,
`three_outside_up`) otomatis dipetakan lewat `resolve_pattern`.

**Bullish → UP**

| Pola | Deskripsi |
|---|---|
| `hammer` | body kecil di atas, lower wick ≥ 2× body, setelah candle bearish |
| `inverted-hammer` | body kecil di bawah, upper wick ≥ 2× body, setelah candle bearish |
| `dragonfly-doji` | doji di level high, lower wick ≥ 60% range, setelah candle bearish |
| `engulfing-bull` | candle bullish yang body-nya menelan body candle bearish sebelumnya |
| `piercing` | candle bullish membuka di bawah close sebelumnya, menutup di atas titik tengah body bearish |
| `harami-bull` | candle bullish kecil di dalam body candle bearish sebelumnya |
| `morning-star` | bearish → body kecil → bullish yang menutup di atas 50% body pertama |
| `three-white-soldiers` | 3 candle bullish berurutan, close makin tinggi, body ≥ 50% range |
| `marubozu-bull` | bullish, body ≥ 80% range, wick ≤ 10% range |
| `tweezer-bottom` | 2 candle (bearish lalu bullish) dengan low yang sama (±10% range) |
| `morning-doji-star` | morning star dengan candle tengah doji |
| `three-inside-up` | harami bullish lalu candle bullish menutup di atas candle harami |
| `three-outside-up` | engulfing bullish lalu candle bullish lanjutan |
| `bullish-abandoned-baby` | bearish → doji gap turun → bullish gap naik |

**Bearish → DOWN**

| Pola | Deskripsi |
|---|---|
| `shooting-star` | body kecil di bawah, upper wick ≥ 2× body, setelah candle bullish |
| `hanging-man` | body kecil di atas, lower wick ≥ 2× body, setelah candle bullish |
| `gravestone-doji` | doji di level low, upper wick ≥ 60% range, setelah candle bullish |
| `engulfing-bear` | candle bearish yang body-nya menelan body candle bullish sebelumnya |
| `dark-cloud-cover` | candle bearish membuka di atas close sebelumnya, menutup di bawah titik tengah body bullish |
| `harami-bear` | candle bearish kecil di dalam body candle bullish sebelumnya |
| `evening-star` | bullish → body kecil → bearish yang menutup di bawah 50% body pertama |
| `three-black-crows` | 3 candle bearish berurutan, close makin rendah, body ≥ 50% range |
| `marubozu-bear` | bearish, body ≥ 80% range, wick ≤ 10% range |
| `tweezer-top` | 2 candle (bullish lalu bearish) dengan high yang sama (±10% range) |
| `bearish-kicker` | candle bullish lalu candle bearish yang membuka lebih rendah dari open sebelumnya |
| `evening-doji-star` | evening star dengan candle tengah doji |
| `three-inside-down` | harami bearish lalu candle bearish menutup di bawah candle harami |
| `three-outside-down` | engulfing bearish lalu candle bearish lanjutan |
| `bearish-abandoned-baby` | bullish → doji gap naik → bearish gap turun |

### Yang aktif sekarang

`config.yaml` - sejak reset 29-12-2026 17:49 WIB berisi **1 akun paper utama**
`Pola marubozu-bear · 45-60c` (odds 0.45-0.60, jendela entry candle 60-150s,
entry aktual ~120-210s setelah market dibuka) sebagai satu-satunya strategi
aktif dengan bukti Predict. Pada 30-12-2026 ditambahkan **4 akun paper
eksploratif** dari repo referensi polymarket-up-down, semuanya dengan
`paper_only: true` (tidak pernah dipilih akun live) dan saldo awal masing-masing
$1000:

| Strategi | Mode | Parameter | Status |
|---|---|---|---|
| `Pola marubozu-bear · 45-60c` | candle-pattern | pola `marubozu-bear` → DOWN, odds 0.45-0.60 | ✅ aktif utama |
| `BB-RSI confirm RSI14 nolim` | bb-rsi-confirm | BB20x2 + RSI14 ≥70/≤30, tanpa batas odds | 🧪 paper_only (30-12) |
| `Squeeze20 break nolim` | squeeze-break | BB20x2 + ekspansi ATR20, tanpa batas odds | 🧪 paper_only (30-12) |
| `ShootingStar Down 60c` | candle-pattern | alias `shooting_star` → DOWN, ≤0.60 | 🧪 paper_only (30-12) |
| `BullHarami Up 60c` | candle-pattern | alias `bullish_harami` → UP, ≤0.60 | 🧪 paper_only (30-12) |
| `Pola engulfing-bull · 45-60c` | candle-pattern | pola `engulfing-bull` → UP | ❌ dihapus 29-12 |
| `Pola tweezer-top · 45-60c` | candle-pattern | pola `tweezer-top` → DOWN | ❌ dihapus 29-12 |
| `Pola <pola> · 60-75c` (5 pola) | candle-pattern | odds 0.60-0.75 | ❌ dihapus 29-12 |

Keempat akun eksploratif belum punya bukti out-of-sample di Predict; jangan
dijadikan live sampai evaluasi paper menunjukkan EV positif.

Alasan penghapusan (bukti lengkap di bagian karakteristik WON vs LOST di bawah
dan `research/README.md` bagian 14):

| Strategi dihapus | N | WR | BE | EV | SE | t | Total | PF |
|---|---:|---:|---:|---:|---:|---:|---:|---:|
| 5 akun pola `60-75c` | 352 | 61.4% | 68.3% | **-$1.03** | 0.44 | -2.34 | -$361.90 | 0.74 |
| `Pola engulfing-bull · 45-60c` | 172 | 50.6% | 54.7% | -$0.82 | 0.73 | -1.12 | -$140.70 | 0.84 |
| `Pola tweezer-top · 45-60c` | 162 | 54.9% | 53.4% | +$0.22 | 0.76 | +0.29 | +$35.00 | 1.05 |
| `Pola marubozu-bear · 45-60c` (dipertahankan) | 96 | 60.4% | 54.8% | **+$1.10** | 0.96 | +1.14 | +$105.40 | 1.27 |

Akun lama non-aktif (`RSI14 down 30-45 · 45-60c`, `Up 45-60c`, `Pola
marubozu-bull · 45-60c`, `Pola tweezer-bottom · 45-60c`) tidak lagi ada di
`config.yaml`. Seluruh riwayat lama tetap tersimpan di
`data/paper.db.bak-20261229-174904-pre-reset` (1.854 posisi resolved, 12 akun);
`data/paper.db` dimulai baru dengan 1 akun bersaldo $1000.

#### Uji out-of-sample: pola yang disetujui pasar (odds 0.60-0.75)

Log bot mencatat setiap sinyal yang dilewati beserta ask aslinya, sehingga
hasil "kalau batas 0.60 dicabut" bisa diukur pada 3.891 observasi pertama per
(strategi, market) dari 22-26 Des (`research/skip_odds.py`):

| Ask sisi sinyal | N | WR | Ask rata-rata | EV per trade $10 |
|---|---:|---:|---:|---:|
| pola, 0.60-0.75 | 542 | +5.6 poin di atas impas (SE 1.9) | 0.66 | **+$0.86** (SE klaster $0.31) |
| pola, 0.45-0.60 | 188 | -1.8 poin | 0.53 | -$0.33 |
| pola, 0.75-0.85 | 190 | -4.4 poin | 0.79 | -$0.57 |
| pola, < 0.45 | 609 | jauh di bawah harga | | rugi |
| strategi lain, 0.60-0.75 | 480 | -3.8 s.d. -11 poin | | -$0.26 s.d. -$1.79 |

Pasar secara keseluruhan terkalibrasi (WR ≈ ask di semua kelompok harga, EV ≈ 0
setelah fee). Yang menyimpang hanyalah pola candle saat pasar setuju sedang:
positif di kelima pola dan di kedua belahan waktu, tapi **masih bukti di dalam
sampel** (2.8 sigma).

**Peringatan dari uji 6 bulan candle** (`research/pattern_edge.py`): di band
0.60-0.75 titik *tanpa* pola pun menang +2.1 poin di atas model random walk
(modelnya kurang yakin, dan pasar sudah memperhitungkannya). Tambahan dari pola
hanya ±0.8 poin (SE 0.5) selama 6 bulan, dan nol pada minggu yang sama dengan
data log. Jadi angka +$0.86 kemungkinan fluktuasi sampel 4 hari; harapan akun
uji sekitar impas. Kelima akun `60-75c` sudah mengujinya ke depan dengan nama
sendiri. Keputusan setelah ≥ 200 trade: dipertahankan kalau EV > 0 dengan ≥ 2 SE;
hasil 29-12-2026 (352 trade) negatif signifikan → kelima akun dihapus.

**Status uji 29-12-2026 17:40 WIB** (ask asli + fee + depth, settle resmi):

| Kelompok | N | WR | Odds rata2 | WR impas | EV/trade | SE | t | Total | PF |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| 5 akun pola `60-75c` | 352 | 61.4% | 0.677 | 68.3% | **-$1.03** | 0.44 | -2.34 | -$361.90 | 0.74 |
| 3 akun pola `45-60c` | 430 | 54.4% | 0.533 | 54.2% | -$0.00 | 0.45 | -0.00 | -$0.30 | 1.00 |
| 3 akun pola `45-60c` (periode sama) | 183 | 50.8% | 0.539 | 54.8% | -$0.76 | 0.66 | -1.15 | -$139.20 | 0.85 |

Keputusan yang dipakai 29-12-2026: band `60-75c` **negatif signifikan**
(t -2.34, kelima pola negatif, PF 0.74) → kelima akun dihapus. Band `45-60c`
secara keseluruhan impas: +$0.56 (SE 0.59, N=247) sebelum 26-12 21:25 WIB,
-$0.76 (SE 0.66, N=183) sesudahnya; satu-satunya yang konsisten positif di
kedua periode adalah `marubozu-bear 45-60c` (N=96, WR 60.4% vs BE 54.8%,
EV +$1.10, SE 0.96, t +1.14, PF 1.27), belum signifikan secara statistik.
Karena itu hanya akun tersebut yang dipertahankan, dan paper DB di-reset
sehingga evaluasi berikutnya bersih dan out-of-sample.

#### Karakteristik WON vs LOST (29-12-2026, `research/win_loss.py`)

Analisis 782 trade strategi aktif (450 WON / 332 LOST) terhadap fitur yang
diketahui saat entry (tanpa lookahead), hasil lengkap di `research/README.md`
bagian 14.

- **Yang menang**: odds lebih tinggi (0.606 vs 0.586 — favorit memang lebih
  sering menang), lebih sering candle ke-1 (60.2% vs 54.5%), lebar Bollinger
  lebih besar (0.357% vs 0.341%), momentum pra-entry positif. Gerak BTC sisa
  window searah: +4.47 bps (WON) vs -6.78 bps (LOST).
- **Yang kalah**: dominan band `60-75c` / odds ≥ 0.70; lebar BB 0.15-0.25%
  (EV -$1.62, SE 0.71, t -2.29); jam 12-24 WIB (EV -$1.09, SE 0.52, t -2.08);
  candle ke-2 (EV -$0.92, SE 0.63); di luar lebar BB 0.30-0.50% setelah 26-12
  (EV -$1.61, SE 0.52, t -3.11).
- **Kandidat peluang tinggi (post hoc, belum terbukti)**: lebar BB 0.30-0.50%
  (N=228, WR 65.4% vs BE 60.9%, EV +$0.67, SE 0.63), odds 0.55-0.60 (N=165,
  EV +$0.66, SE 0.68), candle ke-1 (EV -$0.13 vs -$0.92), jam 00-06 WIB
  (EV +$0.45, SE 0.60). Semua < 1,2 SE → belum bisa disimpulkan.
- **Regresi logistik** (outcome ~ logit(odds) + band 60-75 + lebar BB +
  candle ke-2 + jam 12-24 + sisi Up, SE cluster per market): hanya
  `logit(odds)` signifikan (z +2.58); fitur lain tidak ada yang mencapai
  2 SE setelah dikontrol harga. Artinya seluruh selisih WON/LOST sebagian
  besar sudah tercermin di harga entry.
- **Kesimpulan**: bukti terkuat adalah berhenti band `60-75c`, sehingga 5 akun
  `60-75c` dihapus 29-12-2026. `engulfing-bull 45-60c` (negatif, memburuk
  setelah 26-12: -$2.32, SE 1.03) dan `tweezer-top 45-60c` (positif tipis
  +$0.22, SE 0.76; sesudah 26-12 -$0.14) juga dihapus. Hanya `marubozu-bear
  45-60c` yang dipertahankan. Kandidat filter peluang tinggi (lebar BB
  0.30-0.50%, odds 0.55-0.60, candle ke-1, jam 00-06 WIB) belum ada yang
  mencapai 1,2 SE → tidak dipakai dulu; ledger sudah menyimpan `bb_upper`,
  `bb_lower`, `bb_mid` sehingga kandidat ini bisa dievaluasi out-of-sample
  setelah data baru terkumpul. Target evaluasi: ≥ 200 trade dengan EV > 0 dan
  SE yang memadai sebelum menambah filter/strategi.

#### Kecepatan: order book tertinggal ±130 ms dari harga spot

Probe WebSocket dua sisi 2,5 jam (31 market, `research/probe_lag.py`,
`analyze_lag.py`, `research/README.md` bagian 7): regresi penyimpangan model
terhadap return harga 0,25 / 0,5 detik memberi lag tersirat 95 / 97 ms. Dari
252 lompatan nilai wajar ≥ 1 poin: median lag pengejaran 127 ms, p90 416 ms,
17% > 250 ms, 10% > 500 ms, 7% > 1 s. Sisa edge bersih (setelah fee) median
-0,001; hanya 27% > 0,01. Dengan waktu reaksi 250 ms, 16 dari 252 lompatan bisa
diambil (0,5 per market); hasil nyata 16 trade itu: WR 50%, EV -$0,25 per $10
(SE 3,81). Bot Python di server ini butuh ≥ 100-150 ms untuk menerima harga dan
mengirim order, jadi jendela itu tidak bisa diambil. Maker tidak bayar fee
(dokumentasi Predict), taker bayar 2% × min(p, 1-p) per share.

#### Seri lain di Predict: tidak ada yang jelas lebih tidak efisien

Probe 6 jam (36.778 tick, 1 menit sekali) untuk BTC 5m, ETH 5m, BNB 5m, BTC
15m dengan model nilai wajar masing-masing (`research/probe_series.py`,
`analyze_probe.py`):

| Seri | Market | \|p-mid\| median | korel (p-mid) vs gerak harga | EV edge > 0,02 | EV edge > 0,04 |
|---|---:|---:|---:|---:|---:|
| btc-5m | 73 | 0.035 | -0.013 | -$0.07 (WR 47%) | -$2.28 (WR 40%) |
| eth-5m | 73 | 0.031 | -0.053 | -$2.15 (WR 38%) | -$3.62 (WR 32%) |
| btc-15m | 25 | 0.027 | +0.019 | -$0.89 (WR 48%) | -$0.10 (WR 57%) |
| bnb-5m | 73 | 0.060 | +0.011 | +$2.02 (WR 58%) | +$2.05 (WR 58%) |

BNB 5m satu-satunya positif, tapi hanya 1,2 SE dan harga BNB di model
melompat-lompat karena grid top of book yang kasar. Probe BNB 5m lanjutan 6 jam
(73 market) memberi EV edge > 0,02 +$0,94 (SE 1,27); gabungan 141 trade EV
+$1,38 (SE 0,92, t 1,51) — belum signifikan. Probe ETH 15m dan BNB 15m (25
market masing-masing) juga tidak menunjukkan inefisiensi (EV -$0,95 dan +$0,07,
SE 2,18-2,54). Korelasi nol di semua seri: pasar tidak tertinggal dari spot.

#### Pembalikan lompatan harga jangka pendek: tidak ada

10 hari candle 1 detik Binance (864.000 detik, `research/fetch_1s.py`,
`jump_reversal.py`): setelah lompatan ≥ 3-5 bps dalam 1-15 detik, return 1-60
detik berikutnya searah lompatan +0,1 s.d. +0,4 bps (bukan berbalik). Untuk
lompatan di dalam window 5 menit, hasil sisi murah (melawan lompatan) vs random
walk -0,1 s.d. -2,2 poin. Jadi tidak ada strategi pembalikan dan tidak ada
alasan masuk maker menunggu pembalikan.

#### Predict vs Polymarket: beda harga karena kontraknya beda

Polymarket punya market dengan slug yang sama (`btc-updown-5m-<epoch>`), tapi
aturannya TWAP 60 detik (Chainlink `btc-usd-twap-60s-streams`,
`twapLookbackSeconds: 60`) sedangkan Predict memakai harga titik di awal dan
akhir window. Probe WebSocket 15 menit (4 window, 2.663 titik,
`research/probe_venues.py`, `analyze_venues.py`):

- Selisih mid Predict - Polymarket: median -0,02, p10 -0,17, p90 +0,14;
  \|selisih\| median 0,10 (88% > 0,02, 50% > 0,10).
- Model yang cocok: Predict dengan p titik (median \|mid-model\| 0,0325 vs
  Polymarket 0,1062); Polymarket dengan p TWAP 60 detik **sebelum** window
  (0,0387 vs Predict 0,0741). Jadi selisih harga = selisih definisi kontrak.
- Lead-lag: korelasi perubahan mid 1 detik puncak di tau 0 (+0,756).
- Pasangan lintas venue bukan arb bebas risiko (kontrak beda: bayar 0 kalau
  hasil kedua venue beda merugikan). Dengan 10 hari candle 1 detik (2.878
  window), kedua venue sepakat 87,7%; EV pasangan di harga adil +0,017 per
  share, kalah oleh fee taker (Polymarket 5% × p × (1-p) + Predict 2% ×
  min(p, 1-p) ≈ 0,019-0,022 per share).
- Trade uji "ikuti Polymarket di Predict" (celah > 0,02): N=3, WR 67%,
  EV +$2,12 (SE 6,07) - tidak bermakna.

Rincian: `research/README.md` bagian 9.

#### Riset lanjutan 27-12-2026: lintas timeframe, quote tick-level, pola vs harga pasar

Tiga uji tambahan, semuanya negatif (tidak ada niche baru):

- **BTC 5m vs 15m** (`research/cross_timeframe.py`, 8.598 tick berpasangan,
  25 window 15m): selisih log-harga 5m vs 15m median -0,04 bps, sd 2,66 bps,
  \|selisih\| > 5 bps hanya 5,4%. Korelasi perubahan mid 1 detik puncak di lag
  0 (+0,336; lag ±1 sekitar ±0,06): update bersamaan, tidak ada yang
  tertinggal. Trade uji target 15m EV -$1,19 s.d. -$2,67; target 5m EV +$0,52
  (SE 1,60) / +$6,01 (SE 3,63, N=31) / -$0,17 (N=5): tidak signifikan.
- **Quote tick-level `data/quotes.db`** (`research/quotes_ev.py`, 11.320 quote
  dari 206 market selesai, 27-12 12:29 WIB): pasar terkalibrasi dalam ±5 poin
  di semua kelompok mid. Beli favorit di akhir window (sisa < 60/120 dtk,
  harga ≥ 0,80 / 0,90) EV -$0,18 s.d. -$0,88. Trade model nilai wajar
  (`p - ask` > 0 / 0,02 / 0,04 / 0,06) EV -$0,25 s.d. -$1,27. Semua negatif.
- **Pola candle vs harga pasar nyata** (`research/pattern_price_check.py`,
  `data/market_cache.json`, 1.628 sinyal dengan harga di waktu sinyal): band
  0,60-0,75 EV +$0,34 (SE klaster 0,48, N=316) sedangkan baseline tanpa
  syarat pola EV +$0,00 (SE 0,28, N=578) - tambahan pola < 1 SE. Cermin/fade
  saat sinyal < 0,45: EV -$0,37 (SE 0,50, N=307). Hasil positif
  `skip_odds.py` tidak bereplikasi di harga pasar independen.
- **Sinyal microstructure `quotes.db`** (`research/quotes_signals.py`): edge
  model per sisa waktu, fade awal window, dan reversal mid 15/30/60 dtk
  semuanya negatif. Satu-satunya positif: imbalance top of book (bid_size vs
  ask_size) — koef logistik +0,152 (SE cluster 0,070, z +2,18); trade saat
  \|imbalance\| > 0,6: N=207, WR 58,9%, ask 0,514, EV +$1,05 (SE 0,68).
  EV-nya masih < 2 SE dan ambangnya dipilih setelah melihat data, jadi ini
  kandidat lemah yang dipantau seiring `quotes.db` bertambah, bukan niche.

Probe lanjutan 6 jam juga sudah selesai:

- **BNB 5m** (73 market, 27-12 06:25-12:25 WIB): EV edge > 0,02 +$0,94 (SE
  1,27, WR 53%); edge > 0,04 +$0,01 (SE 1,30). Gabungan dengan probe pertama
  (141 trade) EV +$1,38 (SE 0,92, t 1,51), tidak konsisten antar paruh waktu
  (+$2,54 vs +$0,24) dan antar sisi (Up +$0,33 vs Down +$2,28): belum
  signifikan, belum bukti.
- **ETH 15m** (25 market): EV edge > 0,02 -$0,95 (SE 2,54, WR 37,5%); edge >
  0,04 -$0,23 (SE 2,53).
- **BNB 15m** (25 market): EV edge > 0,02 +$0,07 (SE 2,18, WR 50,0%); edge >
  0,04 -$0,67 (SE 2,23).

Kesimpulan seri lain tetap: tidak ada yang jelas lebih tidak efisien. Rincian
lengkap: `research/README.md` bagian 4, 10-13.

#### Evaluasi paper 93 jam (22-12-2026 21:26 → 26-12-2026 18:27 WIB)

Ask asli + depth + latensi 0.5s + fee Predict, semua settle resmi
(`market-resolved`), stake $10 per trade.

| Strategi | N | Win | Avg odds | BE WR | PF | PnL | Keputusan |
|---|---:|---:|---:|---:|---:|---:|---|
| `Pola marubozu-bear · 45-60c` | 47 | 61.7% | 0.54 | 54.9% | 1.34 | +$61.60 | dipertahankan |
| `Pola engulfing-bull · 45-60c` | 91 | 57.1% | 0.54 | 54.5% | 1.11 | +$44.29 | dipertahankan |
| `Pola tweezer-top · 45-60c` | 97 | 55.7% | 0.52 | 52.9% | 1.09 | +$38.89 | dipertahankan |
| `Pola marubozu-bull · 45-60c` | 46 | 52.2% | 0.52 | 53.3% | 0.94 | -$12.70 | dihapus |
| `Pola tweezer-bottom · 45-60c` | 78 | 51.3% | 0.53 | 53.4% | 0.92 | -$29.94 | dihapus |
| `RSI14 down 30-45 · 45-60c` | 160 | 46.9% | 0.53 | 53.7% | 0.76 | -$209.38 | dihapus |

`Up 45-60c` (off sejak 22-12, WR 45.6%, PF 0.73) ikut dihapus. Riwayat trade akun
yang dihapus tetap tersimpan di `data/paper.db` (tidak tampil di laporan).

**BE WR** = win rate impas pada odds rata-rata termasuk fee. Tiga akun yang
dipertahankan **belum terbukti profit**: win rate-nya hanya 2-7 poin di atas BE
dengan N 47-97 (standard error 5-7 poin). `RSI14 down` sempat +$30 setelah 43
trade, lalu rugi -$209 pada 160 trade berikutnya - contoh sampel kecil menyesatkan.

#### Mengapa hasil paper jauh di bawah backtest

1. **Harga backtest bukan ask.** Backtest memakai metrik `chance` timeseries
   Predict: hanya 2-3 titik per market (jarak 2 menit), granularitas 1%, dan
   bisa 60 detik lebih tua dari sinyal (rata-rata meleset 0,11 dari ask yang
   dibayar saat titik seumur sinyal, 0,15 saat 60 detik lebih tua). Backtest
   juga tanpa fee. Akibatnya, pada periode live yang sama, trade backtest dan
   trade paper hampir tidak tumpang tindih:

   | Strategi | Paper WR (N) | Backtest WR (N) | Sama | Hanya paper | Hanya backtest |
   |---|---:|---:|---:|---:|---:|
   | `engulfing-bull` | 57.1% (91) | 65.3% (49) | 35 | 56 | 14 (WR 78.6%) |
   | `marubozu-bear` | 61.7% (47) | 84.2% (19) | 10 | 37 | 9 (WR 100%) |
   | `tweezer-top` | 55.7% (97) | 67.5% (40) | 34 | 63 | 6 (WR 100%) |
   | `marubozu-bull` | 52.2% (46) | 65.6% (32) | 15 | 31 | 17 (WR 88.2%) |
   | `tweezer-bottom` | 51.3% (78) | 68.8% (48) | 30 | 48 | 18 (WR 83.3%) |
   | `RSI14 down 30-45` | 46.9% (160) | 57.1% (161) | 58 | 102 | 103 (WR 66.0%) |

   "Hanya backtest" = menurut timeseries dihargai 0,45-0,60, tapi bot tidak
   pernah membelinya. 70 dari 167 tercatat di log: 59 dilewati karena ask asli
   >0,60 (kelompok ini menang 91,5%) dan 11 karena ask asli <0,45. 97 sisanya
   tidak tercatat (alert skip hanya sekali per market+sisi) dan menang 66%.
   Jadi backtest "membeli" murah kejadian yang sudah dihargai pasar >0,60.
2. **Filter odds ≤60¢ memilih sinyal yang tidak disetujui pasar.** Akurasi arah
   sinyal stabil selama 8 minggu (1 Nov-26 Des, candle Binance, jendela 60-150s),
   tapi trade hanya terjadi saat odds 0,45-0,60:

   | Sinyal | Arah benar 1 Nov-8 Des | 8-22 Des | 22-26 Des (live) | WR trade paper |
   |---|---:|---:|---:|---:|
   | `marubozu-bull` → UP | 71.6% | 74.3% | 74.7% | 52.2% |
   | `marubozu-bear` → DOWN | 74.1% | 73.3% | 77.5% | 61.7% |
   | `engulfing-bull` → UP | 61.6% | 64.0% | 65.9% | 57.1% |
   | `tweezer-top` → DOWN | 50.2% | 52.5% | 49.0% | 55.7% |
   | `tweezer-bottom` → UP | 46.2% | 50.7% | 47.5% | 51.3% |
   | RSI14 30-45 → DOWN | 66.8% | 64.8% | 61.3% | 46.9% |

   Kejadian yang disetujui pasar dihargai >0,60 (dilewati), sedangkan subset
   yang dihargai ≤0,60 hasilnya mendekati lempar koin dikurangi fee.

Kesimpulan: PF 1,5-2,0 pada tabel riset di bawah adalah overestimate; angka
paper di atas yang valid. Backtest berikutnya memakai rekaman bid/ask asli
bot: `--quotes data/quotes.db` (lihat bagian Backtest).

#### Riset model nilai wajar (26-12-2026)

Pendekatan berbeda dari pola candle: perkirakan probabilitas UP dari keadaan
market (jarak harga ke open, sisa waktu, volatilitas), lalu masuk hanya kalau
model tidak setuju dengan harga ask melebihi fee. Rinciannya di
`research/README.md`.

- **Model terbaik adalah random walk.** Di 206.000 titik keputusan (candle 1m,
  29 Jun-26 Des), pada 20% data terakhir yang tidak dipakai melatih model:
  Φ(d / σ√menit) log loss 0,4704; logistik + momentum + volatilitas 0,4714;
  gradient boosting 0,4833. Momentum dan pola candle tidak menambah informasi.
- **Harga ask sudah memuat informasi itu.** Pada 1.312 fill paper nyata, model
  tidak menambah informasi di luar ask (LR stat 0,5; berguna kalau > 6,6).
- **Harga basi menyesatkan.** Model yang memakai close candle sinyal (2-10
  detik sebelum entry) terlihat yakin tapi salah: pada 151 trade dengan
  p ≥ 0,70 (rata-rata 0,79), win rate nyata hanya 51,7%, karena harga
  berbalik ±6 bps melawan arah trade setelah candle tutup. Ini juga sebabnya backtest berbasis candle terlihat terlalu bagus.

Kesimpulan: untuk BTC 5m pada kecepatan bot sekarang belum ada strategi model
yang terbukti +EV, jadi tidak ada yang dideploy. Perekam quote sudah menguji
11.320 quote dari 206 market selesai: kalibrasi pasar baik dan EV trade model
negatif (-$0,25 s.d. -$1,27). Seri lain di Predict (ETH 5m, BNB 5m, BTC 15m)
diuji dengan probe 6 jam: tidak ada yang jelas lebih tidak efisien (lihat
bagian "Seri lain di Predict" di atas; BNB 5m +$2,02 masih 1,2 SE). Uji lag,
pembalikan lompatan, Predict vs Polymarket, lintas timeframe 5m-15m, dan pola
vs harga pasar juga tidak menemukan niche yang bisa diambil; rincian di
`research/README.md` bagian 4, 7-12.

#### Riset pola candle (backtest 336 jam - tidak tervalidasi)

Data: candle Binance 1m + odds Predict timeseries (`--preset candle`), 4040 market
tersimpan di cache, stake $10, odds entry 0.45-0.60, jendela entry candle 60-150s.
Kolom `W1/W2` = 7 hari pertama / 7 hari terakhir (PF).

| Pola | Sisi | N | Win% | Avg odds | PF | PnL | W1 / W2 PF | Arah harga (336j) |
|---|---|---:|---:|---:|---:|---:|---:|---:|
| `marubozu-bull` | UP | 131 | 69.5% | 0.53 | 2.04 | +$417.53 | 3.55 / 1.23 | 73.7% (n=1270) |
| `engulfing-bull` | UP | 219 | 66.2% | 0.52 | 1.83 | +$611.32 | 1.93 / 1.72 | 64.7% (n=1482) |
| `tweezer-bottom` | UP | 158 | 64.6% | 0.52 | 1.71 | +$398.50 | 1.95 / 1.52 | 55.1% (n=1501) |
| `marubozu-bear` | DOWN | 109 | 61.5% | 0.53 | 1.48 | +$199.80 | 1.36 / 1.61 | 72.8% (n=1224) |
| `tweezer-top` | DOWN | 157 | 61.8% | 0.52 | 1.48 | +$290.84 | 1.11 / 1.81 | 55.7% (n=1365) |

Pola lain (15 sisanya) tidak dideploy karena PF rendah/negatif atau tidak konsisten
antar periode. Pola reversal klasik seperti `hammer`, `inverted-hammer`,
`shooting-star`, `hanging-man`, `harami-bull`, `harami-bear`, dan `gravestone-doji`
justru cenderung salah arah di BTC 1m (hit rate 34-41%): harga lebih sering lanjut
searah candle sebelumnya (momentum/continuation). `three-white-soldiers` (79.2%) dan
`three-black-crows` (94.8%) akurasi arahnya tinggi tetapi kejadiannya terlalu jarang
(<60 kejadian dalam 14 hari).

Tanpa filter jendela entry, kelima pola ini juga lebih baik di backtest (PF 1.66-2.26,
N 243-404); filter jendela dipakai agar konsisten dengan strategi paper yang sudah ada
dan menghindari entry di menit terakhir market.

Varian lain dihapus atau dinonaktifkan karena tidak lolos validasi waktu:
`bb-rsi-early RSI14` (menang 27% di paper), `RSI5 dip 20/30` (berbalik negatif di
periode berikutnya), dan 6 strategi sebelumnya. PF `inf`/0 trade tidak dipakai karena
sampel tidak valid.

Akun live hanya cocok untuk **satu strategi**; bot hanya menjalankan strategi
yang `enabled: true` (kalau lebih dari satu, yang pertama dipakai dan bot
memberi peringatan).

Temuan riset (24-48 jam data historis): varian **momentum/continuation**
konsisten positif, sedangkan **reversal** (BB reversal, RSI reversal, fade,
RSI band reversal) konsisten rugi. Filter odds ≤60¢ menaikkan ROI per trade.
Catatan 26-12: pada data Predict dengan ask asli, filter ≤60¢ belum terbukti
menaikkan ROI (lihat "Mengapa hasil paper jauh di bawah backtest").

### Format `strategies` di `config.yaml`

```yaml
strategies:
  - name: BB20x2 60c
    mode: breakout      # lihat tabel mode di atas
    period: 20          # periode Bollinger / EMA / ROC
    mult: 2.0           # multiplier standar deviasi (Bollinger)
    max_price: 0.60     # odds ask maksimum (1.01 = tanpa batas)
    min_price: 0.0      # opsional: odds minimum (filter harga bawah)
    low: 30             # opsional: threshold RSI oversold
    high: 70            # opsional: threshold RSI overbought
    rsi_period: 5       # opsional: periode RSI
    pattern: hammer     # opsional: nama pola untuk mode "candle-pattern" (kanonik atau alias snake_case)
    reverse: false      # opsional: balik sisi sinyal (uji mean reversion)
    paper_only: false   # opsional: true = tidak pernah dipilih akun live
    entry_min_seconds: 0  # opsional: jendela entry min (waktu open candle, detik sejak market dibuka)
    entry_max_seconds: 0  # opsional: jendela entry max (0 = tanpa batas)
    entry_min_frac: 0.0    # opsional: fraksi window market min (0..1), berbasis waktu close candle
    entry_max_frac: 1.0    # opsional: fraksi window market max
    enabled: true

# Filter entry global opsional (default semua off, lihat EntryFilters di strategy.py):
trading:
  min_entry_price: 0.0          # tolak ask di bawah ini
  skip_price_min: null          # tolak ask di zona rugi [skip_price_min, skip_price_max)
  skip_price_max: null
  blocked_hours_utc: []          # tolak entry pada jam UTC ini (WIB = UTC+7)
  pattern_bb_pos_min: null      # khusus candle-pattern: posisi BB (close-mid)/(upper-lower)
  pattern_bb_pos_max: null      # tolak bila posisi BB masuk [min, max)
```

## Struktur proyek

```
btc-updown-paper/
├── pyproject.toml              # metadata + entry point CLI
├── requirements.txt            # websockets + pyyaml + httpx + predict-sdk
├── config.yaml                 # semua setting bot (bisa diubah via /set)
├── .env.example                # rahasia: Telegram, API key Predict, wallet live
├── README.md
├── data/                       # runtime: paper.db, quotes.db, bot.log (gitignored)
├── deploy/                     # systemd unit + logrotate
├── research/                   # skrip riset model nilai wajar (numpy/sklearn, venv terpisah)
├── src/
│   └── btc_updown/
│       ├── __main__.py         # python -m btc_updown
│       ├── cli.py              # argparse: mock/once/live/live-check/live-setup
│       ├── bot.py              # orkestrasi: market, sinyal, entry, settle
│       ├── backtest.py         # backtest historis + varian + walk-forward
│       ├── config.py           # loader config.yaml + .env
│       ├── models.py           # Candle, Market
│       ├── indicators.py       # SMA, Bollinger, RSI, EMA, ROC, MACD, Stochastic, ADX, ATR, MFI, CMF, Fisher, dll.
│       ├── patterns.py         # 30 detektor pola candle (OHLC 1m) + alias snake_case
│       ├── report.py           # laporan markdown (/report paper|live|live+paper)
│       ├── alert.py            # alert Telegram bila unit systemd gagal (OnFailure=)
│       ├── quotes.py           # perekam bid/ask asli order book (data backtest)
│       ├── strategy.py         # semua aturan entry
│       ├── engine.py           # ledger SQLite (multi-akun)
│       ├── live.py             # eksekusi live via SDK Predict + guardrail
│       ├── feeds/              # http, price (WS/REST), predictfun (WS/REST)
│       └── notify/             # telegram (alert + command)
└── tests/                      # 279 unit test (unittest), tanpa network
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
.venv/bin/python -m btc_updown --no-commands   # tanpa listener command Telegram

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

### Dengan bid/ask asli (dipakai sebagai bukti)

Selama berjalan, bot merekam order book asli ke `data/quotes.db`
(`quotes.enabled`). Backtest memakai rekaman itu sebagai harga entry dan hasil
market, dengan fee Predict dan kedalaman book seperti paper bot:

```bash
# win rate + EV per rentang harga entry: cari rentang yang benar-benar +EV
.venv/bin/python -m btc_updown.backtest --hours 48 --preset candle --quotes data/quotes.db --buckets
# walk-forward dengan harga asli
.venv/bin/python -m btc_updown.backtest --hours 96 --preset candle --quotes data/quotes.db --walk-forward --train-hours 24 --test-hours 24
```

- `--quotes PATH`: harga entry dan hasil market dari `quotes.db` (tanpa timeseries).
- `--quote-delay N`: pakai snapshot pertama setelah `candle close + N` detik.
- `--fee-rate X`: fee taker per share (default `0.02` dengan `--quotes`).
- `--buckets`: win rate dan EV per rentang harga entry (pakai varian tanpa batas odds).
- Kolom **Fee** = total fee; **PnL** bersih setelah fee.

Rekaman tidak terikat strategi: sinyal apa pun (pola candle, RSI, BB) bisa
diuji dengan harga asli. Kalau level yang terekam tidak cukup untuk stake,
trade dianggap tidak terjadi. Rekaman baru terkumpul sejak perekam diaktifkan
(26-12-2026), jadi `--hours` dibatasi data yang sudah ada.

### Dengan timeseries (proksi, bukan bukti)

```bash
.venv/bin/python -m btc_updown.backtest --hours 24 --preset all --cache data/market_cache.json
.venv/bin/python -m btc_updown.backtest --hours 72 --preset all --walk-forward --train-hours 12 --test-hours 12
```

- `--preset`: `default`, `rsi`, `rsi-bb`, `extra` (EMA/ROC), `research` (volume/volatility regime), `indicator` (Stochastic/MACD), `frontier` (Donchian/Keltner/ADX/MFI/CMF/Fisher/Squeeze/VWAP), `creative` (ensemble/streak), `timing` (filter jendela awal/tengah/akhir), `macdfilter`, `extreme` (longshot/favorite), `candle` (30 pola candle × 4 konfigurasi), `all`.
- `--cache`: simpan data market ke JSON agar iterasi varian berikutnya cepat.
- `--walk-forward`: pilih parameter di train, ukur di test (out-of-sample) + baseline always-UP.
- Kolom **Edge** = `win% − avg odds`; **PF** = profit factor; **DD** = max drawdown.

Catatan: odds historis adalah metrik `chance` timeseries (bukan ask order
book, tanpa fee), jadi hasil backtest cenderung optimistis dibanding bot live
yang memakai ask asli. Pada periode 22-26 Des 2026 trade backtest dan trade
paper hampir tidak tumpang tindih (lihat "Mengapa hasil paper jauh di bawah
backtest"). Gunakan backtest ini hanya untuk menyaring sinyal; bukti akhir
adalah `--quotes` atau paper dengan ask asli.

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
| `paper.latency_seconds` | `0.5` | Jeda sebelum order (simulasi latensi reaksi); ask dibaca ulang setelahnya |
| `paper.use_depth` | `true` | Isi order dengan menyusuri kedalaman order book penuh (harga rata-rata & stake bisa terpotong) |
| `paper.db_path` | `data/paper.db` | Ledger SQLite |
| `quotes.enabled` | `false` | Rekam bid/ask asli order book ke `quotes.db` untuk backtest `--quotes` |
| `quotes.db_path` | `data/quotes.db` | SQLite rekaman quote (hanya data riset, aman dihapus) |
| `quotes.sample_seconds` | `15` | Level order book disimpan selama N detik pertama setelah candle 1m tutup (di luar itu hanya top of book) |
| `quotes.levels` | `5` | Level order book yang disimpan (0 = hanya top of book) |
| `strategies` | 2 strategi | Daftar strategi (satu akun per item) |
| `strategies[].min_price` | `0` | Odds minimum untuk entry (dicek ulang setelah latensi & depth) |
| `strategies[].pattern` | `""` | Nama pola untuk `mode: candle-pattern` (kanonik atau alias snake_case; lihat tabel pola candle) |
| `strategies[].reverse` | `false` | Balik sisi sinyal (mis. pola bearish jadi entry UP) |
| `strategies[].paper_only` | `false` | `true` = dilewati saat memilih strategi untuk akun live (`select_specs`) |
| `strategies[].entry_min_frac` / `entry_max_frac` | `0.0` / `1.0` | Filter fraksi window market berdasarkan waktu close candle |
| `strategies[].entry_min_seconds` / `entry_max_seconds` | `0` / `0` | Jendela entry berbasis waktu open candle sinyal (detik sejak market dibuka); entry aktual ~60s setelahnya; `0` = tanpa batas |
| `trading.entry_cutoff_seconds` | `30` | Jangan entry sedekat ini ke akhir market (`/set cutoff`) |
| `trading.settle_fallback_seconds` | `600` | Tunggu sebelum settle fallback |
| `trading.paper_fallback` | `true` | Akun paper boleh settle pakai spot kalau market telat (live selalu menunggu resmi) |
| `trading.min_entry_price` | `0.0` | Filter global: tolak ask di bawah nilai ini |
| `trading.skip_price_min` / `skip_price_max` | `null` | Filter global: tolak ask di zona rugi `[min, max)` |
| `trading.blocked_hours_utc` | `[]` | Filter global: jam UTC yang diblokir (WIB = UTC+7) |
| `trading.pattern_bb_pos_min` / `pattern_bb_pos_max` | `null` | Filter global khusus `candle-pattern`: tolak bila `(close-mid)/(upper-lower)` di rentang ini |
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
| `/status` | Status bot, market, uptime, semua akun, perekam quote |
| `/market` | Detail market sekarang: harga BTC, Bollinger, odds Up/Down |
| `/balance` | Saldo, ROI, PF, win-rate, streak per akun |
| `/pnl` | Profit/loss, drawdown, trade terbaik/terburuk per akun |
| `/daily [n]` | PnL harian `n` hari terakhir (default 7) + statistik |
| `/leaderboard` | Ranking semua akun berdasarkan PnL (alias `/lb`) |
| `/history` | Trade terakhir yang selesai per akun |
| `/positions` | Posisi terakhir per akun |
| `/report [paper|live|live+paper]` | Bot mengirim file `.md` berisi statistik & summary lengkap per akun (mirip summary akun MT5); default semua |
| `/reconcile` | Rekonsiliasi status posisi/akun dengan ledger |
| `/strategy` | Strategi aktif **dan nonaktif** beserta parameternya |
| `/strategy on\|off <nama>` | Aktifkan/nonaktifkan satu strategi (tersimpan di config) |
| `/settings` | Konfigurasi aktif |
| `/set <key> <value>` | Ubah setting (stake, poll, cutoff, skip_alerts, notify, daily_summary, daily_summary_hour); diminta konfirmasi lewat inline button |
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

`data/quotes.db` berisi rekaman bid/ask asli untuk backtest `--quotes`. File ini
hanya data riset: menghapusnya tidak mengganggu akun, tapi backtest kehilangan
data periode sebelumnya.

## Deploy sebagai service

File siap pakai ada di `deploy/` (path contoh memakai
`/home/ubuntu/zcode/btc-updown-paper`):

```bash
cd /home/ubuntu/zcode/btc-updown-paper && python3 -m venv .venv && .venv/bin/pip install -e .
sudo cp deploy/btc-updown-paper.service /etc/systemd/system/
sudo cp deploy/btc-updown-alert@.service /etc/systemd/system/
sudo systemctl daemon-reload
sudo systemctl enable --now btc-updown-paper
sudo journalctl -u btc-updown-paper -f     # atau tail -f data/bot.log
```

Unit `btc-updown-paper.service` dan `btc-updown-live.service` memakai
`OnFailure=btc-updown-alert@%n.service`; bila service berhenti, unit template
`deploy/btc-updown-alert@.service` menjalankan `python -m btc_updown.alert`
dan mengirim pesan ke Telegram.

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
  `entry_stake`, ...); `LiveEngine` menambahkan `redeem`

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
- [ ] Saldo on-chain cocok dengan ledger bot (cek di UI Predict).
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
