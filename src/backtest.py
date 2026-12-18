"""Backtest: replay candle historis publik lewat mesin strategi yang sama
dengan paper trading. Gerbang funding memakai riwayat settlement asli
bila tersedia; bila tidak, gerbang dilewati dan dinyatakan di laporan.
"""

from __future__ import annotations

from . import market_data
from .config import Config
from .journal import Jurnal
from .runner import Pelari
from .strategy import funding_menormalisasi

MS_15M = 15 * 60 * 1000
MS_4H = 4 * 3600 * 1000


def jalankan_backtest(cfg: Config, hari: int = 60,
                      jurnal: Jurnal | None = None,
                      progress: bool = True) -> dict:
    def _cap(pesan: str) -> None:
        if progress:
            print(pesan, flush=True)

    provider = market_data.buat_provider(cfg.market_data.provider)
    _cap(f"Mengambil data historis {hari} hari {cfg.simbol} via "
         f"{provider.nama} (15m + 4h + funding, paralel)...")

    def _funding():
        try:
            return provider.funding_historis(cfg.simbol, hari)
        except market_data.MarketDataError:
            return []

    hasil = market_data.ambil_paralel({
        "15m": lambda: provider.klines_historis(cfg.simbol, "15m", hari),
        "4h": lambda: provider.klines_historis(cfg.simbol, "4h", hari),
        "funding": _funding,
    })
    candles15, candles4h = hasil["15m"], hasil["4h"]
    riwayat_funding = hasil["funding"]
    _cap(f"Data siap: {len(candles15)} candle 15m, {len(candles4h)} "
         f"candle 4h, {len(riwayat_funding)} settlement funding. "
         "Memutar ulang strategi...")
    # Periode settlement dari jarak dua settlement pertama.
    periode_jam = 8.0
    if len(riwayat_funding) >= 2:
        periode_jam = (riwayat_funding[1][0]
                       - riwayat_funding[0][0]) / 3600000.0 or 8.0

    pelari = Pelari(cfg, jurnal=jurnal)
    kurva_ekuitas: list[float] = []
    idx_4h = 0
    idx_funding = 0
    # Pemanasan: lewati candle sampai indikator 4H/15m masuk akal.
    mulai = min(300, max(0, len(candles15) - 1))
    for i in range(mulai, len(candles15)):
        candle = candles15[i]
        tutup_15 = candle.ts + MS_15M
        while idx_4h < len(candles4h) \
                and candles4h[idx_4h].ts + MS_4H <= tutup_15:
            idx_4h += 1
        while idx_funding < len(riwayat_funding) \
                and riwayat_funding[idx_funding][0] <= tutup_15:
            idx_funding += 1

        funding_per_4j = None
        menormalisasi = False
        detail = None
        if idx_funding >= 2:
            terakhir = riwayat_funding[idx_funding - 1][1]
            sebelumnya = riwayat_funding[idx_funding - 2][1]
            funding_per_4j = terakhir * 4.0 / periode_jam
            menormalisasi = funding_menormalisasi(terakhir, sebelumnya)
            detail = {"persen_per_periode": terakhir,
                      "periode_jam": periode_jam,
                      "persen_per_4j": funding_per_4j,
                      "sumber": f"{provider.nama} funding historis"}

        # Pelari hanya memakai 400 candle terakhir; kirim jendela itu
        # saja (hasil identik, tanpa menyalin seluruh riwayat tiap candle).
        pelari.langkah(
            candles4h[max(0, idx_4h - 400):idx_4h],
            candles15[max(0, i + 1 - 400):i + 1],
            funding_persen_per_4j=funding_per_4j,
            funding_menormalisasi=menormalisasi,
            funding_detail=detail,
            abaikan_gerbang_funding=not riwayat_funding)
        kurva_ekuitas.append(pelari.mesin.ekuitas)
        if progress and (i - mulai) % max(1, (len(candles15) - mulai)
                                          // 10 or 1) == 0 and i > mulai:
            persen = (i - mulai) / max(1, len(candles15) - mulai) * 100
            print(f"  replay {persen:.0f}% ({i - mulai}/"
                  f"{len(candles15) - mulai} candle)", flush=True)

    if candles15:
        pelari.mesin.tutup_di_akhir(candles15[-1])

    trades = pelari.mesin.trades
    menang = [t for t in trades if t.pnl_bersih > 0]
    kalah = [t for t in trades if t.pnl_bersih <= 0]
    kotor_menang = sum(t.pnl_bersih for t in menang)
    kotor_kalah = abs(sum(t.pnl_bersih for t in kalah))
    puncak, dd_maks = cfg.modal_awal, 0.0
    for e in kurva_ekuitas:
        puncak = max(puncak, e)
        dd_maks = max(dd_maks, (puncak - e) / puncak * 100 if puncak else 0)
    return {
        "simbol": cfg.simbol, "hari": hari, "provider": provider.nama,
        "modal_awal": cfg.modal_awal,
        "ekuitas_akhir": pelari.mesin.ekuitas,
        "pnl_bersih": pelari.mesin.ekuitas - cfg.modal_awal,
        "jumlah_trade": len(trades),
        "win_rate_persen": (len(menang) / len(trades) * 100) if trades else 0,
        "expectancy_per_trade": (sum(t.pnl_bersih for t in trades)
                                 / len(trades)) if trades else 0,
        "profit_factor": (kotor_menang / kotor_kalah) if kotor_kalah else None,
        "max_drawdown_persen": dd_maks,
        "gerbang_funding_aktif": bool(riwayat_funding),
        "trades": trades,
    }


def format_laporan(hasil: dict) -> str:
    pf = hasil["profit_factor"]
    baris = [
        f"Backtest {hasil['simbol']} {hasil['hari']} hari "
        f"via {hasil.get('provider', '?')} "
        f"(simulasi, bukan uang sungguhan)",
        f"Modal awal      : ${hasil['modal_awal']:.2f}",
        f"Ekuitas akhir   : ${hasil['ekuitas_akhir']:.2f}",
        f"PnL bersih      : ${hasil['pnl_bersih']:+.2f}",
        f"Jumlah trade    : {hasil['jumlah_trade']}",
        f"Win rate        : {hasil['win_rate_persen']:.1f}%",
        f"Expectancy      : ${hasil['expectancy_per_trade']:+.4f}/trade",
        f"Profit factor   : {pf:.2f}" if pf else "Profit factor   : -",
        f"Max drawdown    : {hasil['max_drawdown_persen']:.2f}%",
        "Gerbang funding : " + ("aktif (riwayat settlement asli)"
                                if hasil["gerbang_funding_aktif"]
                                else "DILEWATI (riwayat funding tidak ada)"),
        "Catatan: sampel kecil tidak membuktikan strategi profit.",
    ]
    return "\n".join(baris)
