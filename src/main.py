"""CLI bot: dry_run (paper lokal), testnet (Binance Futures Testnet,
uang palsu, order sungguhan ke testnet), backtest, dan live terkunci.

Mode bawaan mengikuti config.yaml (`mode: dry_run|testnet|live`, bisa
diubah dari dashboard). Mode testnet memaksa provider binance_testnet
dan butuh kunci testnet di env (BINANCE_TESTNET_API_KEY/SECRET).
Memilih live di dashboard/config TIDAK cukup: mode live DITOLAK kecuali
env LIVE_TRADING=true DAN flag --i-understand-the-risk; implementasinya
pun baru kerangka yang belum teruji dan tidak mengirim order.
"""

from __future__ import annotations

import argparse
import sys
import time
from datetime import datetime, timedelta, timezone

from . import market_data
from .backtest import format_laporan, jalankan_backtest
from .config import env, muat_config, muat_env_file
from .indicators import Candle
from .journal import Jurnal
from .exchange_testnet import KlienTestnet, MesinTestnet, TestnetError
from .cache import CacheCandle
from .runner import Pelari
from .strategy import funding_menormalisasi

MS_15M = 15 * 60 * 1000
MS_4H = 4 * 3600 * 1000
WIB = timezone(timedelta(hours=7))

# Limit fetch awal. 4H tetap 400: EMA200 sensitif terhadap pemotongan
# riwayat (limit 300 menggeser EMA200 ~0,7% pada data uji). 15m cukup
# 200 (EMA50 beda <$0,20 dari limit 400). Siklus berikutnya cache hanya
# meminta candle baru.
LIMIT_4H = 400
LIMIT_15M = 200


def cap(pesan: str) -> None:
    """Cetak dengan jam WIB dan flush — cmd Windows meng-buffer stdout
    bila tidak di-flush, bot terlihat diam padahal bekerja."""
    print(f"[{datetime.now(WIB):%H:%M:%S} WIB] {pesan}", flush=True)


def _buat_cache(cfg, provider) -> dict:
    folder = cfg.jurnal_path.rsplit("/", 1)[0] if "/" in cfg.jurnal_path \
        else "logs"
    return {
        "4h": CacheCandle(provider.nama, cfg.simbol, "4h", MS_4H,
                          LIMIT_4H, folder=folder),
        "15m": CacheCandle(provider.nama, cfg.simbol, "15m", MS_15M,
                           LIMIT_15M, folder=folder),
    }


def _tunggu_candle_berikutnya() -> None:
    """Tidur sampai sesaat setelah candle 15m berikutnya tertutup,
    dengan hitung mundur + heartbeat tiap 30 detik."""
    sekarang = time.time()
    berikut = (int(sekarang // 900) + 1) * 900
    tutup = datetime.fromtimestamp(berikut, WIB)
    sisa = berikut + 5 - sekarang
    cap(f"menunggu candle 15m berikutnya tutup {tutup:%H:%M:%S} WIB "
        f"({int(sisa // 60)}m {int(sisa % 60):02d}d lagi) — bot hanya "
        "bertindak tiap candle 15m tertutup")
    while True:
        sisa = berikut + 5 - time.time()
        if sisa <= 0:
            return
        time.sleep(min(30, sisa))
        sisa = berikut + 5 - time.time()
        if sisa > 30:
            cap(f"  ... masih menunggu, {int(sisa // 60)}m "
                f"{int(sisa % 60):02d}d lagi")


def _hanya_tertutup(candles: list[Candle], interval_ms: int) -> list[Candle]:
    """Buang candle terakhir bila belum tertutup."""
    sekarang_ms = int(time.time() * 1000)
    return [c for c in candles if c.ts + interval_ms <= sekarang_ms]


def provider_untuk_mode(cfg, mode: str) -> tuple[str, bool]:
    """Mode testnet memaksa provider binance_testnet.

    Mengembalikan (nama_provider, dioverride_dari_config).
    """
    if mode == "testnet":
        return "binance_testnet", cfg.market_data.provider != "binance_testnet"
    return cfg.market_data.provider, False


def _siklus_paper(cfg, provider, pelari: Pelari,
                  ts_terakhir: int | None, cache: dict) -> int | None:
    cap("mengambil data pasar (paralel)...")
    t0 = time.time()
    hasil = market_data.ambil_paralel({
        "4h": lambda: cache["4h"].ambil(provider),
        "15m": lambda: cache["15m"].ambil(provider),
    })
    candles4h = _hanya_tertutup(hasil["4h"], MS_4H)
    candles15 = _hanya_tertutup(hasil["15m"], MS_15M)
    if not candles15:
        cap("belum ada candle 15m tertutup.")
        return ts_terakhir
    if ts_terakhir is not None and candles15[-1].ts <= ts_terakhir:
        cap("candle 15m yang sama, menunggu candle berikutnya.")
        return ts_terakhir

    hasil = market_data.ambil_paralel({
        "funding": lambda: provider.funding(cfg.simbol),
        "open_interest": lambda: provider.open_interest(cfg.simbol),
        "oi_change_1h_persen": lambda: provider.oi_change_persen(cfg.simbol),
        "order_book_imbalance":
            lambda: provider.order_book_imbalance(cfg.simbol),
        "long_short_ratio": lambda: provider.long_short_ratio(cfg.simbol),
    })
    f = hasil.pop("funding")
    flag_log = hasil
    kejadian = pelari.langkah(
        candles4h, candles15,
        funding_persen_per_4j=f.persen_per_4j,
        funding_menormalisasi=funding_menormalisasi(
            f.settlement_terakhir_persen, f.settlement_sebelumnya_persen),
        funding_detail={
            "persen_per_periode": f.persen_per_periode,
            "periode_jam": f.periode_jam,
            "persen_per_4j": f.persen_per_4j,
            "sumber": f.sumber},
        flag_log=flag_log)
    cap(f"[{cfg.mode}] close={candles15[-1].close} "
        f"tren={pelari.tren.value} sideways={pelari.sideways.status} "
        f"funding={f.persen_per_4j:+.4f}%/4j "
        f"ekuitas=${pelari.mesin.ekuitas:.2f} "
        f"(data {time.time() - t0:.1f} dtk)")
    cap(f"  {pelari.alasan_terakhir}")
    for k in kejadian:
        cap(f"  kejadian: {k}")
    return candles15[-1].ts


def mode_paper(cfg, sekali: bool) -> int:
    jurnal = Jurnal(cfg.jurnal_path)
    pelari = Pelari(cfg, jurnal=jurnal, notifikasi=True,
                    seed_sideways=True)
    provider = market_data.buat_provider(cfg.market_data.provider)
    cache = _buat_cache(cfg, provider)
    cap(f"Paper trading (dry_run) {cfg.simbol} via {provider.nama} modal "
        f"simulasi ${cfg.modal_awal:.2f} — BUKAN uang sungguhan. "
        "Ctrl+C untuk berhenti.")
    ts_terakhir: int | None = None
    try:
        while True:
            ts_terakhir = _siklus_paper(cfg, provider, pelari, ts_terakhir,
                                        cache)
            if sekali:
                return 0
            _tunggu_candle_berikutnya()
    except market_data.MarketDataError as e:
        print(f"Berhenti: {e}", file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        print("\nDihentikan pengguna.")
        return 0


def mode_testnet(cfg, sekali: bool) -> int:
    jurnal = Jurnal(cfg.jurnal_path)
    nama_provider, dioverride = provider_untuk_mode(cfg, "testnet")
    if dioverride:
        pesan = (f"mode testnet memaksa provider binance_testnet "
                 f"(config: {cfg.market_data.provider})")
        print("Peringatan: " + pesan)
        jurnal.catat("peringatan_mode", int(time.time() * 1000),
                     pesan=pesan)
    try:
        klien = KlienTestnet.dari_env(jurnal=jurnal)
    except TestnetError as e:
        print(str(e), file=sys.stderr)
        return 2
    provider = market_data.buat_provider(nama_provider)
    try:
        saldo = klien.saldo_usdt()
        leverage = max(1, int(cfg.risiko.leverage_maks))
        klien.atur_leverage(cfg.simbol, leverage)
        posisi_awal = klien.posisi(cfg.simbol)
    except TestnetError as e:
        print(f"Berhenti: {e}", file=sys.stderr)
        return 1
    cap(f"TESTNET {cfg.simbol} via Binance Futures Testnet — uang "
          f"palsu, BUKAN live. Saldo testnet ${saldo:.2f}; ekuitas "
          f"sizing ${cfg.modal_awal:.2f} (modal_awal config); leverage "
          f"{leverage}x. Ctrl+C untuk berhenti.")
    if posisi_awal is not None:
        print(f"Peringatan: sudah ada posisi testnet terbuka "
              f"{posisi_awal.get('positionAmt')} {cfg.simbol} — akan "
              "diadopsi dan dikelola bot.")
    if cfg.modal_awal < 500:
        # Perkiraan: risiko 0,25% modal, jarak stop ~1% harga ->
        # notional ~0,25 x modal_awal. Di bawah modal ~$200 notional
        # sering di bawah minimum BTCUSDT testnet $50.
        cap(f"PERINGATAN: modal_awal ${cfg.modal_awal:.2f} kecil untuk "
            "testnet — notional order kemungkinan di bawah minimum "
            "BTCUSDT testnet $50 sehingga sinyal ditolak "
            "below_min_notional. Untuk latihan testnet naikkan "
            "modal_awal (mis. 1000) di dashboard/config; itu uang "
            "palsu, bukan modal live.")
    mesin = MesinTestnet(cfg=cfg, klien=klien, jurnal=jurnal)
    pelari = Pelari(cfg, jurnal=jurnal, notifikasi=True, mesin=mesin,
                    seed_sideways=True)
    cache = _buat_cache(cfg, provider)
    ts_terakhir: int | None = None
    try:
        while True:
            ts_terakhir = _siklus_paper(cfg, provider, pelari, ts_terakhir,
                                        cache)
            if sekali:
                return 0
            _tunggu_candle_berikutnya()
    except market_data.MarketDataError as e:
        print(f"Berhenti: {e}", file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        print("\nDihentikan pengguna. Order/posisi testnet yang terbuka "
              "tetap ada di exchange.")
        return 0


def mode_live(cfg, paham_risiko: bool) -> int:
    if env("LIVE_TRADING") != "true" or not paham_risiko:
        print("Mode live DITOLAK. Butuh env LIVE_TRADING=true DAN flag "
              "--i-understand-the-risk. Strategi ini belum terbukti profit; "
              "pakai mode paper.", file=sys.stderr)
        return 2
    # Kerangka saja — belum teruji, tidak mengirim order apa pun.
    try:
        import ccxt  # noqa: F401  (opsional, lihat requirements.txt)
    except ImportError:
        print("ccxt belum terpasang (lihat requirements.txt).", file=sys.stderr)
        return 2
    if not env("BINANCE_API_KEY") or not env("BINANCE_API_SECRET"):
        print("BINANCE_API_KEY/BINANCE_API_SECRET kosong di environment.",
              file=sys.stderr)
        return 2
    print("Kerangka live belum teruji dan sengaja tidak mengirim order. "
          "Selesaikan dan uji implementasi eksekusi (order, SL/trailing "
          "di exchange, rekonsiliasi posisi) di testnet dulu.",
          file=sys.stderr)
    return 2


def main(argv: list[str] | None = None) -> int:
    try:
        sys.stdout.reconfigure(line_buffering=True)
    except Exception:
        pass
    parser = argparse.ArgumentParser(description="Bot Trading Futures")
    parser.add_argument("--mode",
                        choices=["dry_run", "paper", "testnet",
                                 "backtest", "live"],
                        default=None,
                        help="tanpa flag: ikuti mode di config.yaml "
                             "(dry_run = paper)")
    parser.add_argument("--config", default="config.yaml")
    parser.add_argument("--days", type=int, default=60,
                        help="hari historis untuk backtest")
    parser.add_argument("--once", action="store_true",
                        help="paper/testnet: satu siklus saja")
    parser.add_argument("--provider", default=None,
                        choices=["hyperliquid", "binance",
                                 "binance_testnet"],
                        help="timpa market_data.provider config "
                             "(mis. backtest data testnet)")
    parser.add_argument("--i-understand-the-risk", action="store_true")
    args = parser.parse_args(argv)
    muat_env_file()
    cfg = muat_config(args.config)
    if args.provider:
        cfg.market_data.provider = args.provider
    mode = args.mode or cfg.mode
    if mode in ("dry_run", "paper", "testnet", "live"):
        cfg.mode = mode
    if mode == "backtest":
        try:
            hasil = jalankan_backtest(cfg, hari=args.days,
                                      jurnal=Jurnal(cfg.jurnal_path))
        except market_data.MarketDataError as e:
            print(f"Berhenti: {e}", file=sys.stderr)
            return 1
        print(format_laporan(hasil))
        return 0
    if mode == "live":
        return mode_live(cfg, args.i_understand_the_risk)
    if mode == "testnet":
        return mode_testnet(cfg, sekali=args.once)
    if mode not in ("dry_run", "paper"):
        print(f"Mode tidak dikenal di config: {mode!r} "
              "(pakai dry_run, testnet, atau live).", file=sys.stderr)
        return 2
    return mode_paper(cfg, sekali=args.once)


if __name__ == "__main__":
    raise SystemExit(main())
