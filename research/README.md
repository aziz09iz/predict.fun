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

**Hasil akhir probe 6 jam (36.778 tick, 27-12 01:53 WIB):**

| Seri | Market | |p-mid| median | p90 | korel (p-mid) vs gerak harga | EV edge > 0,02 | EV edge > 0,04 |
|---|---:|---:|---:|---:|---:|---:|
| btc-5m | 73 | 0,035 | 0,103 | -0,013 | -$0,07 (WR 47%, N=73) | -$2,28 (WR 40%, N=72) |
| eth-5m | 73 | 0,031 | 0,091 | -0,053 | -$2,15 (WR 38%, N=72) | -$3,62 (WR 32%, N=72) |
| btc-15m | 25 | 0,027 | 0,095 | +0,019 | -$0,89 (WR 48%, N=25) | -$0,10 (WR 57%, N=23) |
| bnb-5m | 73 | 0,060 | 0,150 | +0,011 | +$2,02 (WR 58%, N=73) | +$2,05 (WR 58%, N=73) |

Tidak ada seri yang jelas lebih tidak efisien. Satu-satunya positif, BNB 5m
(+$2,02/trade, N=73), masih 1,2 SE dan datang dari model yang melompat-lompat
karena grid harga BNB yang kasar, jadi belum bukti; probe BNB 6 jam tambahan
sedang berjalan. Korelasi (p-mid) dengan pergerakan harga nol di semua seri:
pasar tidak tertinggal dari spot di seri mana pun.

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

**Status OOS 27-12 06:30 WIB** (bagian "Ledger per akun" di output skrip):

| Kelompok | N | WR | Odds rata2 | WR impas | EV/trade | SE | Total |
|---|---:|---:|---:|---:|---:|---:|---:|
| 5 akun pola 60-75c | 73 | 52,1% | 0,665 | 66,5% | -$2,28 | 0,89 | -$166,40 |
| 3 akun pola 45-60c (periode sama) | 34 | 64,7% | 0,542 | 54,2% | +$1,63 | 1,53 | +$55,44 |

Belum 200 trade, jadi belum diputuskan; sejauh ini akun 60-75c negatif
(sekitar -2,6 SE), sejalan dengan uji 6 bulan candle di bawah.

Dengan data OOS masuk, kelompok pola 0,60-0,75 sekarang N=617 dari 437 market:
WR di atas impas +3,9 poin (SE 1,8), EV +$0,61 (SE klaster $0,32) - turun dari
+5,6 poin / +$0,86 saat angka pertama dihitung.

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
| `probe_venues.py` | WebSocket Predict + Polymarket + Binance untuk window 5m yang sama |
| `analyze_venues.py` | Selisih harga dua venue, kontrak titik vs TWAP, lead-lag, pasangan |
