"""CLI bot: mode dry_run/paper (simulasi data publik) dan backtest.

Mode bawaan mengikuti config.yaml (`mode: dry_run|live`, bisa diubah dari
dashboard). Memilih live di dashboard/config TIDAK cukup: mode live
DITOLAK kecuali env LIVE_TRADING=true DAN flag
--i-understand-the-risk; implementasinya pun baru kerangka ccxt yang
belum teruji dan tidak mengirim order.
"""

from __future__ import annotations

import argparse
import sys
import time

from . import market_data
from .backtest import format_laporan, jalankan_backtest
from .config import env, muat_config
from .indicators import Candle
from .journal import Jurnal
from .runner import Pelari
from .strategy import funding_menormalisasi

MS_15M = 15 * 60 * 1000
MS_4H = 4 * 3600 * 1000


def _hanya_tertutup(candles: list[Candle], interval_ms: int) -> list[Candle]:
    """Buang candle terakhir bila belum tertutup."""
    sekarang_ms = int(time.time() * 1000)
    return [c for c in candles if c.ts + interval_ms <= sekarang_ms]


def _siklus_paper(cfg, provider, pelari: Pelari,
                  ts_terakhir: int | None) -> int | None:
    candles4h = _hanya_tertutup(
        provider.klines(cfg.simbol, "4h", limit=400), MS_4H)
    candles15 = _hanya_tertutup(
        provider.klines(cfg.simbol, "15m", limit=400), MS_15M)
    if not candles15:
        print("Belum ada candle 15m tertutup.")
        return ts_terakhir
    if ts_terakhir is not None and candles15[-1].ts <= ts_terakhir:
        return ts_terakhir  # candle yang sama, tunggu berikutnya

    f = provider.funding(cfg.simbol)
    flag_log = {
        "open_interest": provider.open_interest(cfg.simbol),
        "oi_change_1h_persen": provider.oi_change_persen(cfg.simbol),
        "order_book_imbalance": provider.order_book_imbalance(cfg.simbol),
        "long_short_ratio": provider.long_short_ratio(cfg.simbol),
    }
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
    print(f"[paper] candle {candles15[-1].ts} close={candles15[-1].close} "
          f"tren={pelari.tren.value} sideways={pelari.sideways.status} "
          f"funding={f.persen_per_4j:+.4f}%/4j "
          f"ekuitas=${pelari.mesin.ekuitas:.2f} kejadian={len(kejadian)}")
    for k in kejadian:
        print("   ", k)
    return candles15[-1].ts


def mode_paper(cfg, sekali: bool) -> int:
    jurnal = Jurnal(cfg.jurnal_path)
    pelari = Pelari(cfg, jurnal=jurnal, notifikasi=True)
    provider = market_data.buat_provider(cfg.market_data.provider)
    print(f"Paper trading (dry_run) {cfg.simbol} via {provider.nama} modal simulasi "
          f"${cfg.modal_awal:.2f} — BUKAN uang sungguhan. "
          "Ctrl+C untuk berhenti.")
    ts_terakhir: int | None = None
    try:
        while True:
            ts_terakhir = _siklus_paper(cfg, provider, pelari, ts_terakhir)
            if sekali:
                return 0
            # Tidur sampai sesaat setelah candle 15m berikutnya tertutup.
            sekarang = time.time()
            berikut = (int(sekarang // 900) + 1) * 900 + 5
            time.sleep(max(5, berikut - sekarang))
    except market_data.MarketDataError as e:
        print(f"Berhenti: {e}", file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        print("\nDihentikan pengguna.")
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
    parser = argparse.ArgumentParser(description="Bot Trading Futures")
    parser.add_argument("--mode",
                        choices=["dry_run", "paper", "backtest", "live"],
                        default=None,
                        help="tanpa flag: ikuti mode di config.yaml "
                             "(dry_run = paper)")
    parser.add_argument("--config", default="config.yaml")
    parser.add_argument("--days", type=int, default=60,
                        help="hari historis untuk backtest")
    parser.add_argument("--once", action="store_true",
                        help="paper: satu siklus saja")
    parser.add_argument("--i-understand-the-risk", action="store_true")
    args = parser.parse_args(argv)

    cfg = muat_config(args.config)
    mode = args.mode or cfg.mode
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
    if mode not in ("dry_run", "paper"):
        print(f"Mode tidak dikenal di config: {mode!r} "
              "(pakai dry_run atau live).", file=sys.stderr)
        return 2
    return mode_paper(cfg, sekali=args.once)


if __name__ == "__main__":
    raise SystemExit(main())
