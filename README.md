# Bot Trading Futures

Bot trading futures BTC dengan strategi **trend-pullback**: mengikuti tren 4 jam,
masuk setelah harga pullback (mundur sesaat) ke zona EMA di timeframe 15 menit
lalu ditolak kembali searah tren. Ditulis dari nol dalam Python, menggabungkan
strategi yang sudah diuji lewat backtest dan paper trade dengan beberapa ide
operasional tambahan (cooldown setelah rugi, jurnal lengkap, flag log
order-book/long-short ratio, notifikasi Telegram opsional).

> **Mode live MATI secara default.** Bot ini berjalan dalam mode `dry_run`
> (simulasi lokal), `testnet` (Binance Futures Testnet, uang palsu), atau
> `backtest`. Mode `live` ditolak
> kecuali variabel lingkungan `LIVE_TRADING=true` DAN flag
> `--i-understand-the-risk` diberikan, dan implementasi live-nya pun baru
> kerangka yang **belum teruji**. Jangan pakai uang sungguhan berdasarkan
> repo ini.

## Bukti sejauh ini (jujur)

Strategi ini **belum terbukti profit**. Yang sudah diketahui dari pengujian
sebelumnya (backtest modal simulasi $10.000, risiko 0,25%/trade):

- **SHORT** (varian trailing aktivasi 2,0R): expectancy positif di in-sample
  (+$13,00/trade, n=33) dan out-of-sample (+$13,76/trade, n=9). Sampel kecil.
- **LONG** (konfirmasi candle berikutnya + trailing 2,0R): praktis impas di
  out-of-sample (+$1,34/trade, n=26, profit factor 1,06). Belum bukti layak.
- **Paper trade modal nyata $50–60**: kumulatif **+$0,15 dari 9 trade**
  (4 menang, 5 kalah, semuanya SHORT). Praktis impas, sampel terlalu kecil
  untuk kesimpulan.
- Filter teknikal tambahan yang pernah diuji (RSI, wick rejection, Bollinger
  squeeze, VWAP, engulfing, breakout-retest, struktur CHoCH) semuanya
  **ditolak** karena tidak stabil antarperiode — karena itu tidak ada di sini.
- **Gerbang funding** (blokir entry melawan funding ekstrem yang
  menormalisasi) adalah **hipotesis**: di data pengujian sebelumnya funding
  tidak pernah mencapai ambang ±0,05%/4 jam, jadi gerbang ini belum pernah
  aktif dan belum teruji.
- **Cooldown 2 jam setelah rugi** juga **hipotesis** yang belum teruji di
  strategi ini; bisa dimatikan di `config.yaml`.

## Strategi ringkas

1. **Filter tren 4H** (candle tertutup, ditegakkan di kode):
   `SHORT_ONLY` bila close < EMA200, EMA20 < EMA50, dan EMA50 menurun;
   `LONG_ONLY` cerminnya; selain itu `NO_TRADE`.
2. **Filter sideways 4H**: entry diblokir bila pasar sideways (≥2 dari 3
   kondisi: EMA20–EMA50 rapat, slope EMA50 datar, close sering melintasi
   EMA20 — selama 2 candle 4H berurutan). Status awal `UNKNOWN` juga
   memblokir. Saat sideways, order entry tertunda dibatalkan; SL/trailing
   posisi terbuka tetap jalan.
3. **Entry 15m**: harga pullback menyentuh zona EMA20–EMA50, lalu candle
   penolakan close kembali di sisi tren EMA20. Order stop-market dipasang di
   luar ekstrem candle penolakan (+buffer 0,05×ATR), kedaluwarsa 3 candle,
   batal bila harga menembus ekstrem berlawanan atau filter berubah.
   **LONG wajib konfirmasi**: candle 15m berikutnya harus close di atas high
   candle penolakan sebelum order aktif.
4. **Stop & trailing**: stop awal di luar swing pullback + 0,5×ATR14 15m.
   Trailing stop aktif setelah profit mencapai 2,0R, jarak trail 0,5×ATR,
   hanya bergerak mengunci profit, dinilai per candle 15m tertutup. Setelah
   trailing aktif tidak ada take-profit tetap.
5. **Gerbang funding**: funding rate diambil dari exchange beserta periode
   settlement-nya, dinormalisasi ke persen per-4 jam, dan selalu dijurnal.
   SHORT diblokir bila funding < −0,05%/4j dan sedang menormalisasi ke
   netral; LONG diblokir bila > +0,05%/4j dan menormalisasi.
6. **Risiko**: 0,25% ekuitas per trade dihitung ke jarak stop (ukuran posisi
   = anggaran risiko ÷ jarak stop), maks 1 posisi per simbol, batas rugi
   harian terealisasi 1% (berhenti entry hari itu), tanpa martingale dan
   tanpa menambah posisi rugi. Leverage di config hanya batas margin,
   bukan penentu ukuran posisi.

Setiap sinyal (diterima/ditolak + alasan), setiap trade, funding, open
interest, order-book imbalance, dan long/short ratio saat entry dicatat ke
jurnal JSONL (`logs/journal.jsonl`) untuk bahan pengujian berikutnya.
Flag-flag terakhir itu **log-saja, bukan gerbang entry**.

## Cara menjalankan

```bash
pip install -r requirements.txt

# Dashboard web lokal: atur leverage, mode dry_run/testnet/live, TP/SL manual
python3 -m dashboard.server        # lalu buka http://127.0.0.1:8787

# Backtest replay candle historis (data publik, tanpa API key)
python3 -m src.main --mode backtest --days 60

# Paper trade: menunggu candle 15m tertutup, simulasi fill + fee + slippage
python3 -m src.main --mode paper

# Paper trade satu siklus saja (untuk cek cepat)
python3 -m src.main --mode paper --once

# Testnet: order sungguhan ke Binance Futures Testnet (uang palsu).
# Butuh kunci testnet di .env, lihat bagian Testnet di bawah.
python3 -m src.main --mode testnet
```

Data pasar diambil dari API publik provider terpilih di `config.yaml`
(`market_data.provider`) — tidak butuh API key untuk mode paper/backtest:

- **`hyperliquid` (default)**: venue tempat strategi ini awalnya diuji.
  Candle, funding (settlement tiap 1 jam; ekuivalen per-4 jam = rate × 4
  untuk gerbang funding ±0,05%/4j), open interest, dan order book dari
  API info publik Hyperliquid. Long/short ratio dan perubahan OI historis
  tidak tersedia di sana, jadi flag log-nya `null` di jurnal.
- **`binance`**: Binance Futures mainnet (klines, funding, open interest,
  order book, long/short ratio). API publiknya bisa mengembalikan 451
  (geo-block) tergantung lokasi mesin. Memakai Binance adalah perubahan
  venue dari pengujian awal; hasilnya bisa berbeda dan perlu diuji ulang.
- **`binance_testnet`**: Binance Futures Testnet (uang palsu). Endpoint
  publik yang sama di `testnet.binancefuture.com`; long/short ratio dan
  histori OI tidak tersedia di testnet, flag log-nya `null`. Mode
  `testnet` memaksa provider ini apa pun isi config.

## Mode testnet (Binance Futures Testnet)

Tiga mode bot:

| Mode | Order | Uang | Butuh kunci |
|---|---|---|---|
| `dry_run` | tidak ada, fill disimulasikan lokal | simulasi | tidak |
| `testnet` | sungguhan ke Binance Futures Testnet | palsu (faucet testnet) | kunci testnet di `.env` |
| `live` | terkunci, tidak mengirim order | sungguhan | — |

Cara memakai testnet:

1. Buka <https://testnet.binancefuture.com>, login (bisa dengan akun
   GitHub), buat API key di sana. Kunci testnet **berbeda** dari kunci
   live: jangan pakai kunci live di bot ini, dan kunci testnet tidak
   bisa dipakai untuk live.
2. Salin `.env.example` menjadi `.env`, isi `BINANCE_TESTNET_API_KEY`
   dan `BINANCE_TESTNET_API_SECRET`. Di Windows PowerShell, variabel
   lingkungan juga bisa diisi per sesi:
   `$env:BINANCE_TESTNET_API_KEY="..."` lalu jalankan bot dari terminal
   yang sama. Jangan tempel kunci di chat atau commit ke Git.
3. Jalankan `python3 -m src.main --mode testnet` (Windows: `py -m
   src.main --mode testnet`). Mode juga bisa dipilih dari dashboard.
   Tanpa kunci, bot menolak jalan dan mencetak cara mendapatkannya.

Perilaku eksekusi testnet: leverage diatur dari config saat mulai;
entry `STOP_MARKET` dipasang ke exchange begitu sinyal diterima (LONG
setelah konfirmasi L1), kedaluwarsa/invalidasi/sideways = order
di-cancel; SL `STOP_MARKET` reduceOnly dan TP manual
`TAKE_PROFIT_MARKET` reduceOnly dipasang setelah fill; trailing T2
dikelola lokal per candle 15m tertutup dengan cancel+pasang ulang SL.
Tiap siklus posisi di exchange direkonsiliasi (exchange adalah
kebenaran) dan semua order dijurnal dengan order id dan statusnya.
Error API dicatat dengan kode+pesan exchange dan menghentikan entry
baru siklus itu.

Dua hal yang perlu diketahui:

- **Notional minimum BTCUSDT di testnet $50.** Dengan `modal_awal: 50`
  dan risiko 0,25%/trade, kebanyakan sinyal akan ditolak
  `below_min_notional`. Untuk latihan testnet, naikkan `modal_awal`
  (mis. 1000) di config — ekuitas sizing memang memakai `modal_awal`
  config + PnL sesi, bukan saldo faucet testnet yang jauh lebih besar,
  supaya ukuran posisi tetap realistis.
- Hasil testnet **bukan bukti** strategi profit di live: likuiditas,
  slippage, dan funding testnet berbeda dari mainnet.

## Dashboard web

Dashboard lokal (Python stdlib saja, tanpa dependensi baru, tanpa CDN)
bertema gelap untuk melihat analitik performa, status bot, dan mengubah
pengaturan tanpa mengedit YAML manual. Sidebar filter (rentang tanggal,
simbol, mode, tipe exit) menyaring kartu statistik (total trades, win
rate, net PnL + profit factor, avg win/loss, streak, max drawdown
streak, gross profit/loss), equity curve, dan distribusi PnL per trade —
semuanya dihitung dari `logs/journal.jsonl` lewat endpoint `/api/stats`.
Jurnal kosong menampilkan nol dengan pesan jelas, bukan error. Auto-refresh
60 detik bisa dimatikan lewat saklar di header:

```bash
python3 -m dashboard.server                 # http://127.0.0.1:8787
python3 -m dashboard.server --port 9000     # port lain
DASHBOARD_TOKEN=rahasia-acak-panjang python3 -m dashboard.server
```

Yang bisa diatur dari dashboard (tersimpan ke `config.yaml`, backup otomatis
ke `config.yaml.bak`, berlaku pada siklus bot berikutnya — bot yang sedang
jalan perlu dimulai ulang untuk memuatnya):

| Pengaturan | Arti | Batas |
|---|---|---|
| Mode | `dry_run` = simulasi lokal; `testnet` = Binance Futures Testnet, uang palsu (butuh kunci testnet di `.env`); `live` = uang sungguhan (tetap terkunci) | dry_run/testnet/live |
| Modal awal manual | Ekuitas sizing: di `testnet` naikkan mis. 1000 agar order lolos notional minimum $50; di `dry_run` ini modal paper | 10-100000 USDT |
| Leverage maks | Batas margin saja, bukan penentu ukuran posisi | 1-20 |
| Risiko per trade | % ekuitas yang dipertaruhkan ke jarak stop (teruji 0,25%) | 0,05-2% |
| TP manual | `auto` = hanya trailing stop; `manual` = target tetap sekian R dari entry, posisi ditutup di TP atau trailing/SL mana yang kena duluan | 0,5-10R |
| SL manual | `auto` = stop swing + 0,5x ATR (teruji); `manual` = jarak stop pengali x ATR14 15m | 0,5-5x ATR |
| Trailing aktivasi | Profit R sebelum trailing stop aktif (teruji 2,0R) | 0,5-5R |
| Cooldown | Jeda entry setelah trade rugi (hipotesis) | 0-24 jam |
| Simbol & provider | Kontrak dan sumber data (`hyperliquid`/`binance`/`binance_testnet`; mode testnet memaksa `binance_testnet`) | - |

Mengubah parameter dari nilai teruji berarti strategi baru yang harus diuji
ulang (backtest + paper) sebelum dipercaya.

**Keamanan dashboard:**

- Bind bawaan `127.0.0.1:8787` (bagian `dashboard` di `config.yaml`, bisa
  ditimpa env `DASHBOARD_HOST`/`DASHBOARD_PORT`).
- Bila env `DASHBOARD_TOKEN` terisi, semua endpoint `/api/*` wajib header
  `X-Dashboard-Token`; halaman akan meminta token dan menyimpannya di
  `sessionStorage` browser.
- **Jangan expose dashboard ke internet publik tanpa token dan
  reverse-proxy HTTPS.** Siapa pun yang bisa membuka dashboard bisa mengubah
  pengaturan bot.
- Dashboard tidak pernah menampilkan atau menyimpan API key exchange.
- Memilih mode `live` di dashboard **tidak cukup** untuk trading sungguhan:
  bot tetap menolak live tanpa env `LIVE_TRADING=true` DAN flag
  `--i-understand-the-risk`, dan implementasi live-nya baru kerangka belum
  teruji yang tidak mengirim order.


## Konfigurasi

Semua parameter ada di `config.yaml` (terkommentari). Rahasia hanya lewat
variabel lingkungan — salin `.env.example` menjadi `.env` dan isi di sana;
`.env` sudah masuk `.gitignore` dan tidak boleh di-commit:

- `BINANCE_TESTNET_API_KEY` / `BINANCE_TESTNET_API_SECRET` — mode testnet
  saja; dibuat di testnet.binancefuture.com, bukan kunci live.
- `BINANCE_API_KEY` / `BINANCE_API_SECRET` — hanya untuk kerangka mode live.
- `TELEGRAM_BOT_TOKEN` / `TELEGRAM_CHAT_ID` — notifikasi opsional; kosong =
  mati.
- `DASHBOARD_TOKEN` — token dashboard web; kosong = tanpa token (hanya aman
  di localhost).

## Bot terasa lama?

Sebagian memang sifat strateginya, bukan kerusakan:

- **Paper/testnet hanya bertindak tiap candle 15 menit tertutup.** Di
  antara itu bot menunggu; konsol mencetak hitung mundur candle
  berikutnya dan heartbeat tiap 30 detik supaya terlihat hidup. Satu
  baris siklus tiap 15 menit adalah normal.
- **Tiap siklus selalu dicetak** dengan jam WIB: tren, status sideways,
  funding, ekuitas, dan alasan tidak entry (mis. "entry diblokir:
  sideways SIDEWAYS, menunggu konfirmasi tren 4H" atau "sinyal ditolak:
  notional ... below_min_notional"). Status sideways di-seed dari
  riwayat candle 4H saat startup, jadi tidak mulai `UNKNOWN` berjam-jam
  kecuali data memang kurang.
- **Pengambilan data sudah paralel + cache candle** (`logs/cache_*.json`):
  siklus pertama mengambil riwayat penuh, siklus berikutnya hanya candle
  baru. Menghapus file cache aman; bot fetch penuh sekali lagi.
- **Backtest lebih cepat dengan `--days` lebih kecil**, mis.
  `py -m src.main --mode backtest --days 7`. Backtest mencetak tahap
  pengambilan data dan progres replay.

## Peringatan risiko

Trading futures berleverage bisa menghabiskan modal dengan cepat, termasuk
lewat likuidasi. Backtest dan paper trade tidak menjamin hasil live:
slippage, fee, funding, dan perbedaan venue memakan hasil. Sampel pengujian
strategi ini masih kecil dan sebagian besar berasal dari rezim pasar turun;
LONG belum terbukti. Gunakan hanya modal yang siap hilang, dan uji dulu
dalam mode paper dalam waktu yang cukup.

## Struktur

```
config.yaml          parameter strategi & risiko
src/indicators.py    EMA, ATR Wilder, swing fraktal
src/strategy.py      filter tren, filter sideways, sinyal pullback, gerbang funding
src/risk.py          ukuran posisi, batas rugi harian, cooldown
src/market_data.py   data publik Hyperliquid/Binance/Testnet (tanpa API key)
src/exchange_testnet.py eksekutor Binance Futures Testnet (HMAC, rekonsiliasi)
src/paper.py         simulator fill/SL/trailing/ekuitas
src/journal.py       jurnal JSONL (UTC + WIB)
src/notify.py        notifikasi Telegram opsional
src/backtest.py      replay historis + laporan ringkas
src/main.py          CLI dry_run/testnet/backtest (+ kerangka live terkunci)
dashboard/           dashboard web lokal (server stdlib + halaman statis)
tests/               unit test data sintetis
```
