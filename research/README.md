# Riset: model nilai wajar market Up/Down

Tujuan: mencari strategi yang benar-benar +EV setelah fee, diuji dengan harga
asli (fill paper nyata + rekaman quote), bukan proksi timeseries.

Skrip di folder ini tidak dipakai bot dan butuh numpy/scipy/scikit-learn, jadi
jalankan di venv terpisah dari akar repo:

```bash
python3 -m venv .venv-research
.venv-research/bin/pip install numpy scipy scikit-learn

python3 -I research/fetch_candles.py                      # candle Binance 1m, 180 hari
.venv-research/bin/python -I research/fv_select.py        # estimator volatilitas + kalibrasi
.venv-research/bin/python -I research/fv_model.py         # random walk vs logistik vs boosting
.venv-research/bin/python -I research/fv_checks.py        # label resmi, harga live, filter edge
.venv-research/bin/python -I research/fv_quotes.py        # model vs ask nyata (ledger + quotes.db)
.venv-research/bin/python -I research/skip_odds.py         # sinyal dilewati: WR menurut ask asli

python3 -I research/probe_series.py 360                   # observasi seri lain, 6 jam (terpisah dari bot)
.venv-research/bin/python -I research/analyze_probe.py    # analisis hasilnya
```

Masukan (semua gitignored): `data/research/btc_1m.csv`, `data/paper.db`,
`data/quotes.db`.

## Pertanyaan riset

Sinyal arah (pola candle, RSI) memang benar arah 62-77%, tapi sebagai trade
hasilnya mendekati lempar koin: entry hanya terjadi saat odds 0,45-0,60, yaitu
saat pasar tidak setuju dengan sinyal. Karena itu pendekatannya diganti:
perkirakan probabilitas UP dari keadaan market, lalu masuk hanya kalau model
tidak setuju dengan harga ask melebihi fee.

Model nilai wajar: `p = Phi(d / (sigma * sqrt(sisa menit)))` dengan
`d = ln(harga / open market)` dan `sigma` = EWMA return 1 menit (paruh umur
10 menit). Label: close candle terakhir market > open candle pertama.

## Hasil (26-12-2026)

### 1. Random walk adalah model terbaik (`fv_select.py`, `fv_model.py`)

206.224 titik keputusan, candle 29 Jun-26 Des 2026. Angka dari 20% data
terakhir (20 Nov-26 Des) yang tidak dipakai saat melatih model:

| Model | Log loss | Brier | Akurasi arah |
|---|---:|---:|---:|
| Phi(d / sigma akar menit), sigma EWMA paruh umur 10 menit | **0,4704** | 0,1570 | 76,3% |
| sama, skala dipelajari dari data train | 0,4719 | 0,1574 | 76,3% |
| regresi logistik pada z saja | 0,4713 | 0,1571 | 76,3% |
| logistik: z + momentum 1/5/15/60 menit + volatilitas + jam | 0,4714 | 0,1571 | 76,4% |
| gradient boosting pada fitur mentah | 0,4833 | 0,1604 | 75,8% |

- Momentum, posisi close dalam candle, dan regime volatilitas tidak menambah
  informasi di luar jarak harga ke open.
- Volatilitas: EWMA paruh umur 10 menit terbaik di validasi (0,4764; std 30
  menit 0,4790; Parkinson 30 menit 0,4899). Faktor skala yang dipelajari di
  data lama tidak berlaku di data baru, jadi dipakai tanpa skala.
- Kalibrasi di data test: kemiringan 1,11 (hasil nyata sedikit lebih ekstrem
  daripada model), bias arah +0,8 poin. Akurasi "arah sekarang bertahan sampai
  selesai": 66,0% / 72,4% / 80,0% / 86,9% untuk sisa 4/3/2/1 menit (teori
  random walk 64,8% / 71,8% / 78,2% / 85,2%).

### 2. Harga ask sudah memuat informasi model (`fv_checks.py`, `fv_quotes.py`)

1.312 trade paper dengan fill ask nyata (20-26 Des 2026):

- Dengan harga live saat entry: korelasi model-ask 0,75, rata-rata
  (model - ask) -0,003 (sd 0,035).
- Regresi hasil terhadap logit(model) + logit(ask): koefisien model +0,32,
  tidak signifikan (LR stat 0,5; berguna kalau > 6,6). Log loss: ask saja
  0,6872, model + ask 0,6870.
- Filter edge dengan model harga live, ambil (model - ask) > 0,02: 290 trade,
  WR 52,1%, EV +$0,08 per trade (standard error +- $0,6, jadi tidak berbeda
  dari nol); yang dilewati WR 50,0%, EV -$0,65. Dengan model harga basi
  filternya justru merugikan (WR 48,7%, EV -$0,75).
- Hasil resmi market sama dengan hasil candle Binance pada 99,47% trade.

Jadi pada BTC 5m dengan kecepatan bot sekarang (tick 5 detik, sinyal dari
candle yang sudah tutup) tidak ada edge dari model nilai wajar: kalau model dan
pasar tidak setuju, harga ask yang lebih dekat kebenaran.

### 3. Jebakan: harga basi

Model yang memakai close candle sinyal (2-10 detik sebelum entry) terlihat
yakin tapi salah. Pada 151 trade dengan p >= 0,70 (rata-rata model 0,79), win
rate nyata hanya 51,7% sedangkan ask-nya 0,553. Sebabnya harga berbalik
rata-rata -6,3 bps melawan arah trade dalam beberapa detik setelah candle
tutup. Inilah mekanisme yang membuat
backtest berbasis candle (termasuk riset pola candle) jauh lebih terlihat baik
daripada kenyataannya.

### 4. Yang masih terbuka

- **Mispricing tick-level di BTC 5m**: apakah quote pasar tertinggal dari harga
  spot pada tingkat yang bisa dikalahkan. Perekam quote menyimpan top of book +
  harga BTC tiap tick ke `data/quotes.db`; setelah +-500 market (+-2 hari)
  bagian 2 `fv_quotes.py` memberi EV nyata dari trade yang dipicu
  (model - harga) > ambang.
- **Seri lain di Predict** (ETH 5m, BNB 5m, BTC 15m): market yang lebih tipis
  mungkin kurang efisien. `probe_series.py` mengamatinya dan
  `analyze_probe.py` menganalisisnya. Pengamatan awal (menitan, 1-2 market per
  seri) belum menunjukkan itu: selisih median (model - mid) ETH 5m 0,016 dan
  BTC 15m 0,009, sebanding dengan BTC 5m (0,026).
  Catatan: BNB 5m terlihat sangat tidak efisien (|p-mid| median 0,067), tapi
  itu artefak grid - top of book BNB (±466) bergerak dalam langkah 0,10 = 2 bps
  ≈ 0,7σ per menit, sehingga nilai wajar dari mid melompat-lompat. Probe memakai
  mid top of book Binance (sama dengan settlement), bukan harga last-trade.

### 5. Sinyal yang dilewati: pola candle saat pasar setuju (`skip_odds.py`)

Log bot mencatat setiap sinyal yang dilewati (odds di luar band entry) beserta
ask asli di tick pertama sinyal. Digabung dengan trade ledger, itu 3.891
observasi pertama per (strategi, market) dari 22-26 Des 2026, jauh lebih besar
dari sampel trade saja, dan mencakup harga yang tidak pernah dibeli bot.

- Pasar secara keseluruhan terkalibrasi: WR ≈ ask di semua kelompok harga
  (0,60-0,65: 62,3% pada N=459; 0,90+: 96,5% pada N=453), EV ≈ 0 setelah fee.
  Longshot rugi (ask < 0,20: WR 2,6%). Jadi mencabut batas 0,60 saja tidak cukup.
- Satu kelompok menyimpang: **pola candle dengan ask sisi sinyal 0,60-0,75**,
  N=542 dari 403 market, WR +5,6 poin di atas titik impas (SE 1,9), EV +$0,86
  per trade $10 (SE klaster $0,31). Positif di kelima pola (+$0,32 s.d.
  +$1,73), di kedua belahan waktu (+$0,94 / +$0,78) dan kedua sisi. Di band lain
  pola yang sama nol atau negatif (0,45-0,60: -$0,33; 0,75-0,85: -$0,57), dan
  strategi lain di band 0,60-0,75 juga nol atau negatif.
- Model nilai wajar (close candle) tidak menjelaskan sisanya: di mana model jauh
  di bawah ask, WR 67,5% - pasar yang benar, model basi yang salah.
- Kesimpulan sementara: sinyal pola hanya bernilai kalau pasar menyetujuinya
  sedang (0,60-0,75). Ini bukti di dalam sampel (2,8 sigma), sedang diuji
  out-of-sample oleh lima akun paper `Pola * · 60-75c` sejak 26-12 21:25.
  Evaluasi: setelah >= 200 trade, jalankan ulang skrip ini (akun baru terbaca
  otomatis sebagai keluarga `pola`); pertahankan kalau EV > 0 dengan >= 2 SE.

Catatan metode: pesan skip memakai `UP`/`DOWN` sedangkan ledger `Up`/`Down`;
versi pertama skrip ini tidak menyamakan keduanya sehingga semua sinyal UP
terbaca terbalik dan tabelnya menunjukkan "mispricing" palsu. Selalu cek contoh
mentah sebelum percaya tabel.

### 6. Uji independent: apakah pola mengalahkan random walk? (`pattern_edge.py`)

Pola dideteksi di setiap candle ke-1/ke-2 window selama 6 bulan (118.826 sinyal),
hasil window dibandingkan model nilai wajar di close candle. Ini tanpa harga
pasar, jadi bebas dari masalah log.

| Band p | Pola (5 pola bot) | Tanpa syarat pola | Tambahan pola |
|---|---:|---:|---:|
| 0,60-0,75 | +2,9 poin (N=14.224) | +2,1 (N=30.829) | +0,8 (SE 0,5) |
| candle ke-1 saja | +1,5 | +1,8 | -0,3 |
| candle ke-2 saja | +4,9 | +2,4 | +2,5 (SE 0,75) |
| minggu 20-26 Des | +2,5 (N=395) | +3,3 (N=1.258) | -0,8 |

Model random walk (EWMA 10 menit) kurang yakin di band 0,45-0,85 (garis dasar
+0,4 s.d. +2,1 poin) dan pas di ekstrem. Tapi pasar sudah terkalibrasi
(bandingkan: strategi non-pola di band 0,60-0,75 EV nol/negatif), jadi garis
dasar itu tidak bisa diambil dari pasar. **Kesimpulan: pola candle hampir tidak
membawa informasi di luar random walk** (hanya +2,5 poin pada candle ke-2).
Angka +$0,86 dari log 4 hari kemungkinan fluktuasi sampel.

### 7. Kecepatan: order book tertinggal ±100 ms dari harga spot (`probe_lag.py`)

WebSocket dua sisi (bookTicker Binance + `predictTopOfBook` Predict) dengan
waktu terima lokal. Regresi penyimpangan (model - mid pasar) terhadap return
harga 0,25 / 0,5 detik memberi lag tersirat 95 / 97 ms (R² 0,11 pada 0,25 s);
median waktu book mengejar lompatan nilai wajar ±100 ms, hanya ~6% lompatan
butuh > 1 s. Bot Python di server ini butuh ≥ 100-150 ms untuk satu putaran
(terima harga → kirim order), jadi jendela itu tidak bisa diambil.
Catatan: "open" settlement = mid Binance di detik awal window (sama dengan open
candle Binance dalam 0,1 USDT); pakai itu, bukan first trade yang terlambat.

Maker tidak bayar fee, taker bayar 2% × min(p, 1-p) per share
(dokumentasi Predict). Di pasar terkalibrasi taker mulai dari -1,7% sampai -2%.

## Skrip

| Skrip | Fungsi |
|---|---|
| `fetch_candles.py` | Unduh candle Binance BTCUSDT 1m (stdlib) |
| `fvdata.py` | Titik keputusan + helper; dipakai skrip `fv_*` |
| `fv_select.py` | Pilih estimator volatilitas, cek kalibrasi di data test |
| `fv_model.py` | Bandingkan random walk, logistik, gradient boosting |
| `fv_checks.py` | Label resmi vs candle, model dengan harga live saat entry, filter edge |
| `fv_quotes.py` | Model vs ask nyata: ledger paper + rekaman quote |
| `probe_series.py` | Observasi seri Up/Down lain (BTC/ETH/BNB 5m, BTC 15m) |
| `analyze_probe.py` | Analisis hasil probe per seri |
| `skip_odds.py` | Sinyal dilewati + trade ledger: WR dan EV per kelompok ask asli |
| `pattern_edge.py` | Pola vs random walk pada 6 bulan candle (tanpa harga pasar) |
| `probe_lag.py` | WebSocket dua sisi: lag book Predict terhadap harga Binance |
| `analyze_lag.py` | Analisis lag pengejaran dan sisa edge setelah lompatan |
| `fetch_1s.py` | Unduh candle Binance BTCUSDT 1 detik (stdlib) |
| `jump_reversal.py` | Apakah lompatan harga jangka pendek berbalik? |
