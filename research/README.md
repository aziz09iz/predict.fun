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
.venv-research/bin/python -I research/skip_odds.py         # sinyal dilewati + ledger per akun
.venv-research/bin/python -I research/pattern_edge.py     # pola vs random walk, 6 bulan candle

python3 -I research/probe_series.py 360                   # observasi seri lain, 6 jam (terpisah dari bot)
python3 -I research/probe_series.py 360 data/research/series_probe_bnb.csv bnb-5m  # hanya satu seri
.venv-research/bin/python -I research/analyze_probe.py    # analisis hasilnya

python3 -I research/fetch_1s.py                           # candle Binance 1 detik, 10 hari
.venv-research/bin/python -I research/jump_reversal.py     # pembalikan setelah lompatan harga?

.venv/bin/python -I research/probe_lag.py 150             # WebSocket: lag book Predict vs spot Binance
.venv-research/bin/python -I research/analyze_lag.py       # analisis lag + sisa edge

.venv/bin/python -I research/probe_venues.py 15            # WebSocket: Predict vs Polymarket, window sama
.venv-research/bin/python -I research/analyze_venues.py    # analisis selisih, kontrak, pasangan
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
  harga BTC tiap tick ke `data/quotes.db`. Uji pada 206 market selesai (bagian
  11): pasar terkalibrasi dan edge model negatif. Data terus bertambah; ulangi
  `quotes_ev.py` setelah ratusan market.
- **Seri lain di Predict** (ETH 5m, BNB 5m, BTC 15m): market yang lebih tipis
  mungkin kurang efisien. `probe_series.py` mengamatinya dan
  `analyze_probe.py` menganalisisnya. Pengamatan awal (menitan, 1-2 market per
  seri) belum menunjukkan itu: selisih median (model - mid) ETH 5m 0,016 dan
  BTC 15m 0,009, sebanding dengan BTC 5m (0,026).
  Catatan: BNB 5m terlihat sangat tidak efisien (|p-mid| median 0,067), tapi
  itu artefak grid - top of book BNB (±466) bergerak dalam langkah 0,10 = 2 bps
  ≈ 0,7σ per menit, sehingga nilai wajar dari mid melompat-lompat. Probe memakai
  mid top of book Binance (sama dengan settlement), bukan harga last-trade.

**Hasil akhir probe 6 jam (36.778 tick, 27-12 01:53 WIB):**

| Seri | Market | |p-mid| median | p90 | korel (p-mid) vs gerak harga | EV edge > 0,02 | EV edge > 0,04 |
|---|---:|---:|---:|---:|---:|---:|
| btc-5m | 73 | 0,035 | 0,103 | -0,013 | -$0,07 (WR 47%, N=73) | -$2,28 (WR 40%, N=72) |
| eth-5m | 73 | 0,031 | 0,091 | -0,053 | -$2,15 (WR 38%, N=72) | -$3,62 (WR 32%, N=72) |
| btc-15m | 25 | 0,027 | 0,095 | +0,019 | -$0,89 (WR 48%, N=25) | -$0,10 (WR 57%, N=23) |
| bnb-5m | 73 | 0,060 | 0,150 | +0,011 | +$2,02 (WR 58%, N=73) | +$2,05 (WR 58%, N=73) |

Tidak ada seri yang jelas lebih tidak efisien. Satu-satunya positif, BNB 5m
(+$2,02/trade, N=73), masih 1,2 SE dan datang dari model yang melompat-lompat
karena grid harga BNB yang kasar, jadi belum bukti. Korelasi (p-mid) dengan
pergerakan harga nol di semua seri: pasar tidak tertinggal dari spot di seri
mana pun.

**Probe lanjutan BNB 5m (360 menit, 27-12 06:25-12:25 WIB, 36.495 tick, 73
market):** `analyze_probe.py data/research/series_probe_bnb.csv` memberi
|p-mid| median 0,0684 · p90 0,168 · korel gerak +0,021; 72 market selesai;
EV edge > 0,02 +$0,94/trade (WR 53%, SE 1,27) dan edge > 0,04 +$0,01 (WR 47%,
SE 1,30). Gabungan dengan probe pertama (141 trade, 146 market): WR 54,6%, ask
0,473, EV +$1,38 (SE 0,92, t +1,51). Tidak konsisten: paruh awal +$2,54 (SE
1,30) vs paruh akhir +$0,24 (SE 1,29); sisi Up +$0,33 (SE 1,37, N=65) vs Down
+$2,28 (SE 1,24, N=76). Jadi tetap belum signifikan dan belum bukti; kesimpulan
"tidak ada seri yang jelas lebih tidak efisien" tidak berubah.

**Probe lanjutan ETH 15m + BNB 15m (360 menit, 27-12 06:56-12:56 WIB, 36.240
tick, 25 market per seri):**

| Seri | Market | Spread med | \|p-mid\| med | p90 | korel gerak | EV edge > 0,02 | EV edge > 0,04 |
|---|---:|---:|---:|---:|---:|---:|---:|
| eth-15m | 25 | 0,010 | 0,0230 | 0,062 | -0,051 | -$0,95 (WR 37,5%, N=24, SE 2,54) | -$0,23 (WR 45,5%, N=22, SE 2,53) |
| bnb-15m | 25 | 0,030 | 0,0388 | 0,120 | +0,027 | +$0,07 (WR 50,0%, N=24, SE 2,18) | -$0,67 (WR 45,8%, N=24, SE 2,23) |

Semua tidak signifikan (t -0,37 s.d. +0,03) dan tidak menunjukkan 15m yang lebih
tipis kurang efisien; spread BNB 15m yang lebar (3 sen) juga tidak menghasilkan
EV positif. Korelasi (p-mid) dengan gerak harga nol.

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

**Status OOS 29-12-2026 17:40 WIB** (bagian "Ledger per akun" di output skrip):

| Kelompok | N | WR | Odds rata2 | WR impas | EV/trade | SE | Total |
|---|---:|---:|---:|---:|---:|---:|---:|
| 5 akun pola 60-75c | 352 | 61,4% | 0,677 | 68,3% | -$1,03 | 0,44 | -$361,90 |
| 3 akun pola 45-60c | 430 | 54,4% | 0,533 | 54,2% | -$0,00 | 0,45 | -$0,30 |

Sudah >200 trade: akun 60-75c rugi signifikan (t -2,34; 5 dari 5 pola negatif),
jadi kriteria "pertahankan kalau EV > 0 dengan >= 2 SE" tidak terpenuhi. Akun
45-60c impas keseluruhan, dan sejak 26-12 21:25 (periode sama dengan 60-75c)
EV -$0,76 (SE 0,66, N=183). Rincian per akun dan per pola: bagian 14
(`research/win_loss.py`).

Dengan data OOS masuk, kelompok pola 0,60-0,75 di log skip + ledger (dihitung
27-12 06:30 WIB) adalah N=617 dari 437 market: WR di atas impas +3,9 poin
(SE 1,8), EV +$0,61 (SE klaster $0,32) - turun dari +5,6 poin / +$0,86 saat
angka pertama dihitung.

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

Saringan tambahan (semua band 0,45-0,85, pola vs titik tanpa pola dengan
kondisi sama):

| Saringan | Pola | Tanpa pola | Tambahan |
|---|---:|---:|---:|
| tren 15 menit searah | +2,1 poin | +0,9 | +1,2 |
| tren 15 menit berlawanan | +2,4 | +1,6 | +0,8 |
| tren 60 menit searah | +1,4 | +0,6 | +0,8 |
| tren 60 menit berlawanan | +3,1 | +1,8 | +1,3 |
| vol rendah (< 0,7x median 12 jam) | -0,4 | -0,9 | +0,5 |
| vol sedang | +2,3 | +1,2 | +1,1 |
| vol tinggi (> 1,4x median) | +5,1 (N=6.730) | +3,0 (N=18.434) | +2,1 |

Vol tinggi memberi tambahan terbesar (+2,1 poin), tapi masih kecil dibanding
fee taker (~1-2 poin) dan satu dari banyak perbandingan yang diuji; tidak
dipakai sebagai bukti.

### 7. Kecepatan: order book tertinggal ±130 ms dari harga spot (`probe_lag.py`, `analyze_lag.py`)

WebSocket dua sisi (bookTicker Binance + `predictTopOfBook` Predict) 2,5 jam:
31 market, 639.896 update Binance, 153.606 update Predict, 0 error, waktu
terima lokal. Regresi penyimpangan (model - mid pasar) terhadap return harga
0,25 / 0,5 detik memberi lag tersirat 95 / 97 ms (R² 0,11 pada 0,25 s).

Dari 252 lompatan nilai wajar ≥ 1 poin yang menempel ≥ 0,25 detik:

| | semua lompatan ≥ 0,01 |
|---|---:|
| N | 252 |
| lag p10 / median / p90 / p99 | -164 / 127 / 416 / 9999 ms |
| > 100 ms | 60% |
| > 250 ms | 17% |
| > 500 ms | 10% |
| > 1 s | 7% |
| sisa edge bersih (setelah fee) median | -0,001 |
| sisa edge > 0,01 / > 0,02 | 27% / 12% |

Kalau bot punya waktu reaksi 250 ms, hanya 16 dari 252 lompatan yang bisa
diambil dengan edge > 0,01 (0,5 per market). Hasil nyata 16 trade itu: WR 50%,
EV -$0,25 per $10 (SE 3,81) - tidak berbeda dari nol. Bot Python di server ini
butuh ≥ 100-150 ms untuk satu putaran (terima harga → kirim order), jadi
jendela itu tidak bisa diambil.

Catatan: "open" settlement = mid Binance di detik awal window (sama dengan open
candle Binance dalam 0,1 USDT); pakai itu, bukan first trade yang terlambat.

Maker tidak bayar fee, taker bayar 2% × min(p, 1-p) per share
(dokumentasi Predict). Di pasar terkalibrasi taker mulai dari -1,7% sampai -2%.

### 8. Pembalikan lompatan jangka pendek: tidak ada (`fetch_1s.py`, `jump_reversal.py`)

10 hari candle 1 detik Binance BTCUSDT (864.000 detik). Lompatan = perubahan
|return| ≥ k dalam W detik (W = 1, 2, 5, 15; k = 3, 4, 5 bps, tidak tumpang
tindih). Return 1-60 detik setelah lompatan, searah lompatan:

| W (dtk) | k (bps) | N | lompatan rata2 | +1s | +10s | +60s |
|---:|---:|---:|---:|---:|---:|---:|
| 1 | 3 | 4.778 | 4,6 bps | +0,2 | +0,3 | +0,2 |
| 2 | 3 | 3.725 | 6,0 | +0,1 | +0,3 | +0,3 |
| 5 | 3 | 2.446 | 8,9 | +0,1 | +0,3 | +0,0 |
| 15 | 4 | 704 | 18,9 | +0,3 | +0,6 | +1,0 |

Tidak ada pembalikan: setelah lompatan, harga cenderung lanjut searah (kecil).
Untuk lompatan di dalam window 5 menit, hasil nyata sisi murah (berlawanan
arah lompatan) dibanding random walk: edge -0,1 s.d. -2,2 poin (SE 0,6-1,6)
untuk semua kombinasi W/k; subset p < 0,25 juga -0,1 s.d. -2,2 poin. Jadi
membeli sisi lawan setelah lompatan tidak memberi keunggulan, dan alasan untuk
entry maker menunggu pembalikan juga tidak ada.

### 9. Predict vs Polymarket: beda harga karena kontraknya beda (`probe_venues.py`, `analyze_venues.py`)

Polymarket juga punya market Up/Down 5 menit BTC dengan slug yang sama
(`btc-updown-5m-<epoch awal window>`), tetapi aturan hasilnya berbeda (Gamma
`cryptoMarketConfig`: `id: btc-5m-twap-60`, `twapEnabled: true`,
`twapLookbackSeconds: 60`, `resolutionSource` =
`https://data.chain.link/streams/btc-usd-twap-60s-streams`):

| | Predict | Polymarket |
|---|---|---|
| Aturan hasil | harga BTC/USDT di akhir window > harga di awal window (harga titik) | TWAP 60 detik di akhir window ≥ TWAP 60 detik di awal window |
| Fee taker | 2% × min(p, 1-p) per share | 5% × p × (1-p) per share |
| Fee maker | 0 | 0 |

Probe WebSocket 15 menit (4 window, 2.663 titik grid 0,25 dtk, 0 error):

1. **Harga kedua venue memang berbeda.** Selisih mid Predict(Up) - Polymarket(Up):
   median -0,02, p10 -0,17, p90 +0,14; |selisih| median 0,10; 88% waktu > 0,02
   dan 50% > 0,10.
2. **Model nilai wajar menjelaskan siapa memegang kontrak apa** (median |mid - model|):

   | Model | Predict | Polymarket |
   |---|---:|---:|
   | p titik (harga S dan S+300), aturan Predict | **0,0325** | 0,1062 |
   | p TWAP 60 dtk sebelum S (lookback), aturan Polymarket | 0,0741 | **0,0387** |
   | p TWAP 60 dtk pertama window | 0,0646 | 0,0938 |

   Jadi harga Polymarket cocok dengan TWAP 60 detik **sebelum** window vs TWAP 60
   detik terakhir, bukan TWAP 60 detik pertama. Selisih harga antar venue =
   selisih definisi kontrak, bukan mispricing. Contoh: di window 06:20-06:25
   Polymarket 12 sen lebih rendah dari Predict saat BTC turun menjelang S; di
   window 06:25-06:30 Polymarket ±10 sen lebih tinggi saat BTC naik menjelang S.
3. **Tidak ada lead-lag yang bisa diambil.** Korelasi perubahan mid 1 detik
   puncaknya di tau 0 (+0,756); tau -0,25 dtk +0,743, tau +0,25 dtk +0,542.
4. **Pasangan lintas venue bukan arb bebas risiko** karena kontraknya beda: beli
   Up di satu venue + Down di venue lain bayar 1 kalau hasil kedua venue sama,
   2 kalau beda menguntungkan, 0 kalau beda merugikan. Di harga adil, EV
   pasangan = 2 × (P(PM Up & Predict Down) - P(Predict Up & PM Down)).
   Dengan 10 hari candle 1 detik (2.878 window): kedua venue sepakat 87,7%;
   P(PM Up & Predict Down) 5,7%; P(Predict Up & PM Down) 6,6%. Angkanya sangat
   bergantung selisih TWAP awal vs harga S:

   | Selisih TWAP awal - harga S | N | P(Predict Up) | P(PM Up) | sepakat | PM Up & Predict Down | Predict Up & PM Down |
   |---|---:|---:|---:|---:|---:|---:|
   | < -3 bps | 537 | 0,546 | 0,361 | 0,812 | 0,002 | 0,186 |
   | -3 s.d. -1 bps | 605 | 0,512 | 0,425 | 0,886 | 0,013 | 0,101 |
   | -1 s.d. +1 bps | 700 | 0,487 | 0,494 | 0,924 | 0,041 | 0,034 |
   | +1 s.d. +3 bps | 546 | 0,502 | 0,584 | 0,907 | 0,088 | 0,005 |
   | > +3 bps | 489 | 0,501 | 0,658 | 0,838 | 0,160 | 0,002 |

   EV pasangan "Up Polymarket + Down Predict" di harga adil +0,017 per share,
   tapi fee taker (±0,019-0,022 pada harga sekitar 0,5) menghabiskannya. Di
   probe: pasangan "Up Predict + Down Polymarket" punya 1 - biaya - fee > 0 pada
   57% tick (episode median 2,5 dtk), "Up Polymarket + Down Predict" 35%.
5. **Trade uji "ikuti Polymarket di Predict"** (tick pertama per window saat
   celah > 0,02): N=3, WR 67%, EV +$2,12 (SE 6,07) - tidak bermakna.

Kesimpulan: selisih harga Predict vs Polymarket yang besar adalah artefak beda
kontrak (harga titik vs TWAP 60 detik), bukan peluang. Cross-venue trading juga
butuh modal di dua venue (USDC Polygon dan USDT BNB Chain), kontraknya tidak
identik, dan fee taker kedua venue lebih besar dari EV pasangannya.

### 10. Lintas timeframe BTC 5m vs 15m: update bersamaan, tidak ada lag (`cross_timeframe.py`)

Kedua market memakai definisi yang sama (harga BTC di akhir window > harga di
awal window), jadi pada detik yang sama harga 5m dan 15m harus konsisten:

```
z = Phi^-1(mid),  sisa waktu m = (akhir - t) / 60 menit
L5  = z5 * sigma * sqrt(m5) + ln(start_5m / start_15m)
L15 = z15 * sigma * sqrt(m15)
D   = L15 - L5   (basis poin)
```

Kalau salah satu market tertinggal dari spot, `D` besar dan membeli sisi yang
lebih murah di market yang tertinggal seharusnya untung. Data: 9.259 tick 15m
dan 9.249 tick 5m (`data/research/series_probe.csv`), 8.598 tick berpasangan
dalam ±2 detik (25 window 15m, 72 window 5m).

| Ukuran | Hasil |
|---|---:|
| D rata-rata / median | -0,27 / -0,04 bps |
| D sd · p5 · p95 | 2,66 · -3,5 · +3,2 bps |
| \|D\| > 5 bps · > 10 bps | 5,4% · 1,7% |
| residual ke spot: sd 15m · 5m · korelasi | 4,13 · 2,56 · 0,782 |
| D sd per sepertiga window (5m ke-1/2/3) | 1,62 · 3,61 · 2,23 bps |
| lead-lag perubahan mid 1 dtk lag -1/0/+1 | +0,077 · **+0,336** · +0,056 |

Puncak korelasi di lag 0: keduanya bergerak bersamaan, tidak ada yang
tertinggal satu detik pun. Trade uji (satu trade per market+sisi, stake $10,
fee Predict, SE bootstrap per market):

| Target | Ambang | N | WR | EV | SE |
|---|---:|---:|---:|---:|---:|
| 15m | 2 bps | 27 | 55,6% | -$2,12 | 1,14 |
| 15m | 3 bps | 17 | 58,8% | -$1,92 | 1,61 |
| 15m | 5 bps | 8 | 62,5% | -$1,19 | 2,78 |
| 15m | 8 bps | 7 | 57,1% | -$2,67 | 2,81 |
| 5m | 2 bps | 67 | 47,8% | +$0,52 | 1,60 |
| 5m | 3 bps | 31 | 61,3% | +$6,01 | 3,63 |
| 5m | 5 bps | 5 | 40,0% | -$0,17 | 5,39 |
| 5m | 8 bps | 1 | 100,0% | +$16,12 | 0,00 |

Tidak ada ambang yang positif signifikan; 5m ambang 8 bps hanya 1 trade (tidak
bermakna). Selisih harga antar timeframe bukan peluang.

Perintah: `.venv-research/bin/python -I research/cross_timeframe.py`
(output lengkap di `data/research/cross_timeframe_out.txt`).

### 11. EV tick-level dari quote asli (`quotes_ev.py`)

`data/quotes.db` menyimpan top of book Up (`yes_bid`/`yes_ask`) + harga BTC
tiap ±5 detik. Hasil per 27-12-2026 12:29 WIB: 11.320 quote dari 206 market
selesai (26-12 19:20 s.d. 27-12 12:29 WIB), 55,0 quote per market, spread
median 0,010. Harga ask asli: Up = `yes_ask`, Down = `1 - yes_bid`; fee
Predict 2% × min(p, 1-p); stake $10.

1. **Kalibrasi pasar** (semua tick, mid Up vs WR Up):

   | Mid Up | N | mid | WR Up | selisih |
   |---|---:|---:|---:|---:|
   | 0,00-0,10 | 936 | 0,048 | 3,8% | -1,0 ±0,6 |
   | 0,10-0,20 | 686 | 0,151 | 18,7% | +3,5 ±1,5 |
   | 0,20-0,30 | 956 | 0,252 | 29,1% | +3,9 ±1,5 |
   | 0,30-0,40 | 1.346 | 0,355 | 37,7% | +2,2 ±1,3 |
   | 0,40-0,50 | 1.655 | 0,453 | 40,8% | -4,5 ±1,2 |
   | 0,50-0,60 | 1.493 | 0,548 | 54,9% | +0,1 ±1,3 |
   | 0,60-0,70 | 1.252 | 0,651 | 65,4% | +0,3 ±1,3 |
   | 0,70-0,80 | 1.089 | 0,747 | 79,3% | +4,6 ±1,2 |
   | 0,80-0,90 | 798 | 0,850 | 87,6% | +2,6 ±1,2 |
   | 0,90-1,00 | 1.109 | 0,951 | 95,4% | +0,3 ±0,6 |

   Gambaran 206 market: pasar berada dalam ±5 poin dari mid, dan selisih itu
   berayun naik-turun antar kelompok harga (bukan edge yang konsisten). SE di
   kolom atas adalah SE per tick; tick dalam market yang sama berkorelasi, jadi
   SE asli lebih besar.

2. **Beli favorit di akhir window** (satu trade per market+sisi):

   | Aturan | Sisi | N | WR | ask | EV | SE |
   |---|---|---:|---:|---:|---:|---:|
   | sisa < 60 dtk, harga ≥ 0,90 | Up | 90 | 92,2% | 0,943 | -$0,24 | 0,30 |
   | sisa < 60 dtk, harga ≥ 0,90 | Down | 90 | 90,0% | 0,939 | -$0,43 | 0,34 |
   | sisa < 120 dtk, harga ≥ 0,80 | Up | 118 | 85,6% | 0,875 | -$0,25 | 0,38 |
   | sisa < 120 dtk, harga ≥ 0,80 | Down | 119 | 79,8% | 0,872 | -$0,88 | 0,42 |
   | sisa < 120 dtk, harga ≥ 0,90 | Up | 107 | 91,6% | 0,932 | -$0,18 | 0,29 |
   | sisa < 120 dtk, harga ≥ 0,90 | Down | 103 | 87,4% | 0,928 | -$0,60 | 0,35 |

   Semua negatif: membeli favorit di menit terakhir tidak memberi EV.

3. **Model nilai wajar** (tick pertama per market dengan `p - ask` > ambang,
   p = Phi(ln(BTC/open) / (sigma_ewma10 × akar sisa menit))):

   | Ambang | N | WR | ask | EV | SE |
   |---:|---:|---:|---:|---:|---:|
   | 0,00 | 206 | 41,3% | 0,462 | -$1,27 | 0,77 |
   | 0,02 | 206 | 46,1% | 0,462 | -$0,25 | 0,77 |
   | 0,04 | 205 | 45,9% | 0,470 | -$0,48 | 0,79 |
   | 0,06 | 203 | 43,8% | 0,462 | -$0,70 | 0,84 |

   Semua negatif: model EWMA 10 menit tidak menemukan mispricing yang bisa
   diambil setelah spread dan fee.

Perintah: `.venv-research/bin/python -I research/quotes_ev.py`
(output lengkap di `data/research/quotes_ev_out.txt`).

### 12. Pola candle vs harga pasar nyata (`pattern_price_check.py`)

Untuk menjawab apakah band 0,60-0,75 dari `skip_odds.py` bertahan saat harga
diambil dari cache timeseries (`data/market_cache.json`, 4.040 market 15-26
Des): 5 pola bot dideteksi pada candle ke-1/ke-2, harga mid token Up diambil
pada waktu sinyal (`c.ts + 60`, saat candle tutup), ask = mid + 0,005 (spread
1 sen), fee Predict, stake $10, SE bootstrap per market.

1.628 sinyal punya harga di waktu sinyal (1.320 market, satu market satu
sinyal per baris; analisis per band):

| Harga mid sisi sinyal | N | ask | WR | EV | SE klaster |
|---|---:|---:|---:|---:|---:|
| 0,00-0,30 | 253 | 0,164 | 16,2% | -$1,86 | 1,49 |
| 0,30-0,45 | 216 | 0,378 | 36,6% | -$0,68 | 0,99 |
| 0,45-0,55 | 180 | 0,504 | 53,9% | +$0,52 | 0,85 |
| 0,55-0,60 | 125 | 0,576 | 63,2% | +$0,82 | 0,92 |
| 0,60-0,65 | 97 | 0,625 | 68,0% | +$0,76 | 0,90 |
| 0,65-0,70 | 110 | 0,675 | 68,2% | -$0,03 | 0,81 |
| 0,70-0,75 | 109 | 0,723 | 75,2% | +$0,33 | 0,75 |
| 0,75-0,85 | 204 | 0,799 | 75,5% | -$0,61 | 0,49 |
| 0,85-1,01 | 313 | 0,922 | 91,7% | -$0,06 | 0,19 |

Band 0,60-0,75: N=316, ask 0,676, WR 70,6%, **EV +$0,34 (SE klaster $0,48)**.
Pembanding tanpa syarat pola (beli Up saat mid Up 0,60-0,75): N=578, ask 0,677,
WR 68,5%, **EV +$0,00 (SE $0,28)**. Tambahan pola hanya +0,34 dengan SE 0,48
(< 1 SE) - pola tidak membawa edge di atas baseline.

Rincian di band 0,60-0,75:

| Potongan | N | WR | EV | SE |
|---|---:|---:|---:|---:|
| candle ke-1 | 200 | 69,5% | +$0,24 | 0,62 |
| candle ke-2 | 116 | 72,4% | +$0,51 | 0,73 |
| sebelum 22 Des 2026 | 295 | 71,2% | +$0,43 | 0,48 |
| 22 Des 2026 ke atas | 21 | 61,9% | -$0,93 | 2,17 |
| engulfing-bull | 96 | 67,7% | -$0,07 | 0,70 |
| marubozu-bear | 45 | 73,3% | +$0,52 | 0,97 |
| marubozu-bull | 66 | 68,2% | -$0,11 | 0,85 |
| tweezer-top | 54 | 72,2% | +$0,84 | 0,95 |
| tweezer-bottom | 55 | 74,5% | +$0,96 | 0,88 |

Cermin (beli sisi lawan saat harga sisi sinyal < 0,45, harga lawan =
1 - mid + 0,005): sinyal 0,20-0,45 N=307, WR 65,1%, EV -$0,37 (SE 0,50);
sinyal Up N=187 EV -$0,22 (SE 0,63); sinyal Down N=120 EV -$0,60 (SE 0,75).
Jadi membalik pola juga tidak memberi edge.

Kesimpulan: hasil positif di `skip_odds.py` (in-sample) tidak muncul di harga
pasar cache yang independen. Sejalan dengan `pattern_edge.py`: pola candle
hampir tidak menambah informasi di atas random walk.

Perintah: `.venv-research/bin/python -I research/pattern_price_check.py`
(output lengkap di `data/research/pattern_price_check_out.txt`).

### 13. Sinyal microstructure `quotes.db` (`quotes_signals.py`)

Data: 11.350 quote dari 208 market selesai; 3.056 quote punya ukuran top of book
(`bid_size`/`ask_size`), 11.320 punya model nilai wajar. Semua trade: ask asli,
fee Predict 2%, stake $10, hold sampai settle, satu trade per market per uji.

1. **Imbalance top of book.** Regresi logistik outcome Up ~ logit(mid) +
   imbalance (SE cluster per market): koef imbalance **+0,152 (SE 0,070,
   z +2,18)**, koef logit(mid) +1,067 (SE 0,115). Koef positif sesuai arah
   (bid lebih besar → Up) dan sekarang > 2 SE.

   | Ambang \|imbalance\| | N | WR | ask | EV | SE |
   |---:|---:|---:|---:|---:|---:|
   | 0,2 | 208 | 53,8% | 0,514 | +$0,20 | 0,67 |
   | 0,3 | 208 | 54,8% | 0,517 | +$0,22 | 0,67 |
   | 0,4 | 208 | 58,2% | 0,521 | +$0,84 | 0,66 |
   | 0,5 | 208 | 58,7% | 0,521 | +$0,94 | 0,66 |
   | 0,6 | 207 | 58,9% | 0,514 | +$1,05 | 0,68 |
   | 0,7 | 206 | 59,2% | 0,507 | +$1,21 | 0,69 |

   Ambang 0,4-0,7 memberi EV positif +$0,84 s.d. +$1,21 tapi hanya ±1,3-1,8 SE
   dan ambangnya dipilih setelah melihat data: **kandidat lemah**, bukan bukti.
   Perlu ratusan market lagi (`quotes.db` terus bertambah; ulangi skrip ini).

2. **Edge model per sisa waktu** (trade pertama per market dengan `p - ask` > 0):
   sisa 240-301 dtk N=206 EV -$1,27 (SE 0,77); 180-240 dtk N=206 -$1,47
   (SE 0,73); 120-180 dtk N=206 -$0,75 (SE 0,98); 60-120 dtk N=203 +$0,46
   (SE 1,37); 0-60 dtk N=176 -$0,26 (SE 1,40). Hanya bucket 60-120 dtk yang
   positif dan tidak signifikan (±0,3 SE); sisanya negatif.

3. **Fade awal window** (60 dtk pertama, beli lawan saat |mid - model| > ambang):
   > 0,05 N=177 EV -$0,79 (SE 0,85); > 0,08 N=108 EV -$0,34 (SE 1,13);
   > 0,10 N=68 EV -$1,64 (SE 1,30); > 0,15 N=22 EV +$0,13 (SE 2,63). Tidak ada.

4. **Reversal mid jangka pendek** (beli lawan saat mid bergerak ≥ ambang dalam
   15/30/60 dtk): 12 kombinasi, EV -$0,84 s.d. +$0,53 (SE 0,85-1,01). Tidak ada.

Perintah: `.venv-research/bin/python -I research/quotes_signals.py`
(output lengkap di `data/research/quotes_signals_out.txt`).

### 14. Karakteristik trade WON vs LOST dan strategi resolved win/loss (`win_loss.py`)

Data `data/paper.db` per 29-12-2026 17:40 WIB: 1.854 posisi resolved (973 WON /
881 LOST), 782 di antaranya dari 8 strategi aktif di `config.yaml`. Metrik: WR;
BE = titik impas termasuk fee Predict (`odds + 0,02 * min(odds, 1 - odds)`);
exc = WR - BE (poin persen); EV = rata-rata PnL per trade $10; SE = bootstrap
cluster per market (2000 sampel, benih 7); t = EV/SE; PF = untung/rugi.

**Per akun aktif (29-12 17:40 WIB):**

| Akun | N | W | L | WR | odds | BE | exc | EV | SE | t | Total | PF |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| engulfing-bull · 45-60c | 172 | 87 | 85 | 50,6% | 0,538 | 54,7% | -4,1 | -$0,82 | 0,73 | -1,12 | -$140,70 | 0,84 |
| marubozu-bear · 45-60c | 96 | 58 | 38 | 60,4% | 0,539 | 54,8% | +5,6 | +$1,10 | 0,96 | +1,14 | +$105,40 | 1,27 |
| tweezer-top · 45-60c | 162 | 89 | 73 | 54,9% | 0,525 | 53,4% | +1,5 | +$0,22 | 0,76 | +0,29 | +$35,00 | 1,05 |
| engulfing-bull · 60-75c | 89 | 56 | 33 | 62,9% | 0,672 | 67,9% | -4,9 | -$0,74 | 0,77 | -0,96 | -$66,20 | 0,80 |
| marubozu-bear · 60-75c | 71 | 47 | 24 | 66,2% | 0,687 | 69,3% | -3,1 | -$0,45 | 0,83 | -0,55 | -$32,20 | 0,87 |
| marubozu-bull · 60-75c | 66 | 38 | 28 | 57,6% | 0,689 | 69,6% | -12,0 | -$1,69 | 0,91 | -1,87 | -$111,80 | 0,60 |
| tweezer-bottom · 60-75c | 56 | 34 | 22 | 60,7% | 0,672 | 67,8% | -7,1 | -$1,10 | 0,96 | -1,14 | -$61,30 | 0,72 |
| tweezer-top · 60-75c | 70 | 41 | 29 | 58,6% | 0,665 | 67,2% | -8,6 | -$1,29 | 0,88 | -1,47 | -$90,30 | 0,69 |

**Kelompok aktif:**

| Kelompok | N | WR | BE | exc | EV | SE | t | Total | PF |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| Semua aktif | 782 | 57,5% | 60,6% | -3,0 | -$0,46 | 0,35 | -1,33 | -$362,10 | 0,89 |
| Band 45-60 | 430 | 54,4% | 54,2% | +0,2 | -$0,00 | 0,45 | -0,00 | -$0,30 | 1,00 |
| Band 60-75 | 352 | 61,4% | 68,3% | -7,0 | -$1,03 | 0,44 | -2,34 | -$361,90 | 0,74 |
| Band 45-60 sejak 26-12 21:25 | 183 | 50,8% | 54,8% | -3,9 | -$0,76 | 0,66 | -1,15 | -$139,20 | 0,85 |
| Band 60-75 sejak 26-12 21:25 | 352 | 61,4% | 68,3% | -7,0 | -$1,03 | 0,44 | -2,34 | -$361,90 | 0,74 |

**Karakteristik WON (450 trade) vs LOST (332 trade) pada strategi aktif:**

| Fitur | WON | LOST | Selisih |
|---|---:|---:|---:|
| odds entry | 0,6064 | 0,5863 | +0,0201 |
| titik impas (odds + fee) | 0,6141 | 0,5943 | +0,0198 |
| detik entry dalam window | 159,7 | 163,1 | -3,4 |
| candle open (S+60/120) | 83,9 | 87,3 | -3,4 |
| lebar Bollinger | 0,357% | 0,341% | +0,016% |
| momentum awal window (bps) | +2,41 | +1,61 | +0,80 |
| momentum 5 menit sebelum entry (bps) | +2,06 | +2,17 | -0,10 |
| momentum 15 menit sebelum entry (bps) | +1,50 | +4,44 | -2,94 |
| gerak sisa window searah trade (bps) | +4,47 | -6,78 | +11,25 |
| candle ke-1 (entry 120-150 dtk) | 60,2% | 54,5% | +5,7 poin |
| sisi Up | 47,8% | 50,6% | -2,8 poin |
| jam 12-24 WIB | 45,8% | 53,3% | -7,5 poin |

**Kelompok berdasarkan fitur (semua trade aktif):**

| Harga entry | N | WR | BE | EV | SE |
|---|---:|---:|---:|---:|---:|
| 0,45-0,50 | 110 | 44,5% | 48,0% | -$0,72 | 1,04 |
| 0,50-0,55 | 128 | 50,0% | 53,1% | -$0,57 | 0,91 |
| 0,55-0,60 | 165 | 61,8% | 58,1% | +$0,66 | 0,68 |
| 0,60-0,65 | 123 | 56,9% | 62,4% | -$0,89 | 0,90 |
| 0,65-0,70 | 120 | 66,7% | 67,5% | -$0,10 | 0,81 |
| 0,70-0,75 | 115 | 61,7% | 72,5% | -$1,50 | 0,76 |

| Potongan | N | WR | BE | EV | SE | t |
|---|---:|---:|---:|---:|---:|---:|
| Candle ke-1 (entry 120-150 dtk) | 452 | 60,0% | 60,5% | -$0,13 | 0,52 | -0,25 |
| Candle ke-2 (entry 180-210 dtk) | 330 | 54,2% | 60,6% | -$0,92 | 0,63 | -1,47 |
| Jam 00-06 WIB | 212 | 62,7% | 60,3% | +$0,45 | 0,60 | +0,75 |
| Jam 06-12 WIB | 187 | 59,4% | 61,3% | -$0,21 | 0,74 | -0,28 |
| Jam 12-18 WIB | 189 | 52,9% | 60,2% | -$1,18 | 0,75 | -1,57 |
| Jam 18-24 WIB | 194 | 54,6% | 60,6% | -$1,00 | 0,76 | -1,32 |
| Lebar BB 0,00-0,15% | 105 | 58,1% | 62,4% | -$0,58 | 1,06 | -0,55 |
| Lebar BB 0,15-0,25% | 206 | 50,5% | 60,9% | -$1,62 | 0,71 | -2,29 |
| Lebar BB 0,25-0,30% | 102 | 56,9% | 61,2% | -$0,59 | 1,02 | -0,58 |
| Lebar BB 0,30-0,50% | 228 | 65,4% | 60,9% | +$0,67 | 0,63 | +1,06 |
| Lebar BB 0,50-0,70% | 91 | 57,1% | 58,2% | -$0,13 | 0,59 | -0,13 |
| Lebar BB 0,70-3,00% | 50 | 52,0% | 57,1% | -$0,97 | 1,20 | -0,80 |

**Stabilitas waktu (cutoff 26-12-2026 21:25 WIB, saat akun 60-75 mulai):**

| Kelompok | Sebelum | Sesudah |
|---|---:|---:|
| Band 45-60 | +$0,56 (SE 0,59, N=247) | -$0,76 (SE 0,66, N=183) |
| Band 60-75 | - | -$1,03 (SE 0,44, N=352) |
| engulfing-bull 45-60 | +$0,37 (SE 0,97, N=96) | -$2,32 (SE 1,03, N=76, t -2,24) |
| marubozu-bear 45-60 | +$1,17 (SE 1,30, N=51) | +$1,02 (SE 1,37, N=45) |
| tweezer-top 45-60 | +$0,44 (SE 0,97, N=100) | -$0,14 (SE 1,21, N=62) |
| Lebar BB 0,30-0,50% | +$0,53 (SE 1,05, N=75) | +$0,74 (SE 0,77, N=153) |
| Lebar BB di luar 0,30-0,50% | +$0,58 (SE 0,74, N=172) | -$1,61 (SE 0,52, N=382, t -3,11) |

**Regresi logistik outcome Up ~ logit(odds) + fitur (SE cluster per market):**
logit(odds) +1,149 (SE 0,445, z +2,58); band 60-75 -0,339 (SE 0,273, z
-1,24); lebar BB +0,370 (SE 0,573, z +0,64); (lebar BB-0,30)² +0,008 (z +0,01);
candle ke-2 -0,251 (SE 0,221, z -1,13); jam 12-24 -0,280 (SE 0,176, z -1,59);
sisi Up -0,203 (SE 0,221, z -0,92). Setelah dikontrol odds, tidak ada satu
fitur pun yang mencapai 2 SE.

**Kesimpulan:**

- Bukti terkuat adalah kerugian band 60-75: 352 trade, WR 61,4% vs titik impas
  68,3% (-7,0 poin), EV -$1,03/trade, SE 0,44 (t -2,34), 5 dari 5 pola negatif.
  Harga 0,70-0,75 paling buruk: WR 61,7% vs 72,5% impas, EV -$1,50 (SE 0,76,
  t -1,98). Menang lebih sering tidak menutupi harga beli yang terlalu mahal.
- Band 45-60 impas keseluruhan (EV -$0,00, SE 0,45). Satu-satunya akun yang
  konsisten positif di kedua paruh waktu adalah marubozu-bear 45-60c (+$1,10,
  SE 0,96, N=96); belum signifikan (t +1,14). tweezer-top 45-60c +$0,22 (SE
  0,76); engulfing-bull 45-60c -$0,82 dan -$2,32 setelah 26-12 (t -2,24).
- Kandidat "peluang tinggi" dari fitur pra-entry: lebar BB 0,30-0,50% memberi
  EV +$0,67 (SE 0,63, t +1,06), positif di kedua band dan kedua paruh waktu;
  harga 0,55-0,60 memberi +$0,66 (SE 0,68, t +0,98); candle ke-1 lebih baik
  dari ke-2 (-$0,13 vs -$0,92). Semua belum signifikan, jadi hanya kandidat
  filter yang harus diuji out-of-sample.
- Karakteristik "antisipasi loss": hindari band 60-75 dan harga >= 0,70;
  waspadai candle ke-2, jam 12-24 WIB (EV -$1,09, SE 0,52, t -2,08), dan
  lebar BB 0,15-0,25% (EV -$1,62, SE 0,71, t -2,29). Di regresi multivariat
  fitur-fitur ini melemah (< 1,6 SE), jadi anggap sebagai peringatan, bukan
  hukum.
- Trade yang menang rata-rata bergerak +4,47 bps searah trade di sisa window
  (kalah -6,78 bps); selisihnya hanya beberapa bps, jadi hasil sangat sensitif
  terhadap harga entry dan fee.

**Keputusan 29-12-2026 yang sudah diterapkan ke `config.yaml`:** 5 akun pola
`60-75c` dihapus, `engulfing-bull 45-60c` dan `tweezer-top 45-60c` dihapus;
hanya `Pola marubozu-bear · 45-60c` yang aktif. Ledger paper lama diarsipkan ke
`data/paper.db.bak-20261229-174904-pre-reset` dan `data/paper.db` dimulai baru
(29-12-2026 17:49 WIB, saldo $1000, 1 akun) agar evaluasi berikutnya bersih
out-of-sample. Kandidat filter (lebar BB 0,30-0,50%, odds 0,55-0,60, candle
ke-1, jam 00-06 WIB) tidak dipakai dulu dan akan dievaluasi setelah data baru
terkumpul (≥ 200 trade).

Perintah: `.venv-research/bin/python -I research/win_loss.py`
(output lengkap di `data/research/win_loss_out.txt`).

## Skrip

| Skrip | Fungsi |
|---|---|
| `fetch_candles.py` | Unduh candle Binance BTCUSDT 1m (stdlib) |
| `fvdata.py` | Titik keputusan + helper; dipakai skrip `fv_*` |
| `fv_select.py` | Pilih estimator volatilitas, cek kalibrasi di data test |
| `fv_model.py` | Bandingkan random walk, logistik, gradient boosting |
| `fv_checks.py` | Label resmi vs candle, model dengan harga live saat entry, filter edge |
| `fv_quotes.py` | Model vs ask nyata: ledger paper + rekaman quote |
| `probe_series.py` | Observasi seri Up/Down lain (BTC/ETH/BNB 5m dan 15m) |
| `analyze_probe.py` | Analisis hasil probe per seri |
| `skip_odds.py` | Sinyal dilewati + trade ledger: WR dan EV per kelompok ask asli |
| `pattern_edge.py` | Pola vs random walk pada 6 bulan candle (tanpa harga pasar) |
| `probe_lag.py` | WebSocket dua sisi: lag book Predict terhadap harga Binance |
| `analyze_lag.py` | Analisis lag pengejaran dan sisa edge setelah lompatan |
| `fetch_1s.py` | Unduh candle Binance BTCUSDT 1 detik (stdlib) |
| `jump_reversal.py` | Apakah lompatan harga jangka pendek berbalik? |
| `probe_venues.py` | WebSocket Predict + Polymarket + Binance untuk window 5m yang sama |
| `analyze_venues.py` | Selisih harga dua venue, kontrak titik vs TWAP, lead-lag, pasangan |
| `cross_timeframe.py` | Konsistensi harga BTC 5m vs 15m, lead-lag, trade uji |
| `quotes_ev.py` | EV tick-level `quotes.db`: kalibrasi, favorit akhir window, edge model |
| `pattern_price_check.py` | Pola candle vs harga pasar nyata (`market_cache.json`), cermin/fade |
| `quotes_signals.py` | Microstructure `quotes.db`: imbalance top of book, edge model per waktu, fade awal, reversal |
| `win_loss.py` | Karakteristik trade WON vs LOST, strategi resolved win/loss, kandidat filter |
