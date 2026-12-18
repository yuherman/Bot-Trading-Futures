"""Orkestrasi satu langkah strategi per candle 15m tertutup.

Dipakai bersama oleh backtest (replay historis) dan paper (data live).
Urutan per candle: perbarui filter 4H bila ada candle 4H baru tertutup ->
proses order/posisi pada candle ini -> cari sinyal baru di close candle ini
(order hasil sinyal baru aktif mulai candle berikutnya, tanpa lookahead).
"""

from __future__ import annotations

from .config import Config
from .indicators import Candle, atr_series, ema_series
from .journal import Jurnal
from .notify import kirim_telegram
from .paper import MesinPaper
from .risk import BatasRugiHarian, Cooldown, hitung_ukuran
from .strategy import (FilterSideways, Tren, deteksi_pullback,
                       gerbang_funding, status_tren)

JENDELA_INDIKATOR = 400  # cukup untuk konvergensi EMA200/ATR


class Pelari:
    def __init__(self, cfg: Config, jurnal: Jurnal | None = None,
                 notifikasi: bool = False, mesin=None,
                 seed_sideways: bool = False):
        # seed_sideways: mode live/paper/testnet mulai di tengah jalan,
        # status sideways di-seed dari riwayat 4H. Backtest tidak: replay
        # memang memberi candle berurutan sejak awal.
        self.seed_sideways = seed_sideways
        self.cfg = cfg
        self.jurnal = jurnal
        self.notifikasi = notifikasi
        # MesinPaper (dry_run/backtest) atau MesinTestnet (order testnet).
        self.mesin = mesin or MesinPaper(cfg=cfg, ekuitas=cfg.modal_awal)
        self.sideways = FilterSideways(cfg)
        self.batas_harian = BatasRugiHarian(cfg)
        self.cooldown = Cooldown(cfg)
        self._ts_4h_terakhir: int | None = None
        self.tren = Tren.NO_TRADE
        self.alasan_tren = "belum ada candle 4H"
        # Alasan siklus terakhir tidak entry (untuk output konsol).
        self.alasan_terakhir = "belum ada siklus"

    def _catat(self, jenis: str, ts: int, **data) -> None:
        if self.jurnal:
            # simbol+mode ikut dicatat agar statistik dashboard bisa
            # menyaring per simbol/mode secara akurat.
            data.setdefault("simbol", self.cfg.simbol)
            data.setdefault("mode", self.cfg.mode)
            self.jurnal.catat(jenis, ts, **data)

    def _perbarui_4h(self, candles4h: list[Candle]) -> None:
        if not candles4h or candles4h[-1].ts == self._ts_4h_terakhir:
            return
        pertama = self._ts_4h_terakhir is None
        self._ts_4h_terakhir = candles4h[-1].ts
        jendela = candles4h[-JENDELA_INDIKATOR:]
        closes = [c.close for c in jendela]
        ema_cepat = ema_series(closes, self.cfg.tren.ema_cepat)
        ema_lambat = ema_series(closes, self.cfg.tren.ema_lambat)
        ema_panjang = ema_series(closes, self.cfg.tren.ema_panjang)
        atr = atr_series(jendela, self.cfg.entry.atr_periode)
        self.tren, self.alasan_tren = status_tren(
            closes[-1], ema_cepat[-1], ema_lambat[-1],
            ema_lambat[-2] if len(ema_lambat) > 1 else None, ema_panjang[-1])
        if pertama and self.seed_sideways:
            status_sw = self.sideways.seed(closes, ema_cepat, ema_lambat,
                                           atr)
            _, detail = self.sideways.kondisi(closes, ema_cepat,
                                               ema_lambat, atr)
            detail["seed_dari_riwayat"] = True
        else:
            status_sw, detail = self.sideways.perbarui(
                closes, ema_cepat, ema_lambat, atr)
        self._catat("filter_4h", candles4h[-1].ts, tren=self.tren.value,
                    alasan_tren=self.alasan_tren, sideways=status_sw,
                    detail_sideways=detail)
        # Sideways/UNKNOWN: batalkan order entry tertunda saja;
        # SL/trailing posisi terbuka dipertahankan.
        if self.sideways.memblokir_entry and self.mesin.order is not None:
            self.mesin.batalkan_order()
            self._catat("order_batal", candles4h[-1].ts,
                        alasan=f"filter sideways {status_sw}")

    def langkah(self, candles4h_tertutup: list[Candle],
                candles15_tertutup: list[Candle],
                funding_persen_per_4j: float | None = None,
                funding_menormalisasi: bool = False,
                funding_detail: dict | None = None,
                abaikan_gerbang_funding: bool = False,
                flag_log: dict | None = None) -> list[dict]:
        """Satu langkah pada candle 15m tertutup terakhir."""
        if not candles15_tertutup:
            return []
        candle = candles15_tertutup[-1]
        self._perbarui_4h(candles4h_tertutup)

        jendela15 = candles15_tertutup[-JENDELA_INDIKATOR:]
        closes15 = [c.close for c in jendela15]
        ema_cepat15 = ema_series(closes15, self.cfg.tren.ema_cepat)
        ema_lambat15 = ema_series(closes15, self.cfg.tren.ema_lambat)
        atr15 = atr_series(jendela15, self.cfg.entry.atr_periode)
        atr_kini = atr15[-1] or 0.0

        ekuitas_sebelum = self.mesin.ekuitas
        try:
            kejadian = self.mesin.proses_candle(candle, atr_kini)
        except Exception as e:
            # Error exchange (testnet): catat, jangan cari sinyal baru
            # siklus ini. 429 pun berhenti di sini per siklus.
            self._catat("error_exchange", candle.ts, pesan=str(e),
                        kode=getattr(e, "kode", None))
            return [{"jenis": "error_exchange", "ts": candle.ts,
                     "pesan": str(e)}]
        for k in kejadian:
            self._catat(k["jenis"], k["ts"],
                        **{kk: vv for kk, vv in k.items()
                           if kk not in ("jenis", "ts")})
            if k["jenis"] == "exit":
                self.batas_harian.catat_pnl(k["ts"], ekuitas_sebelum,
                                            k["pnl_bersih"])
                if k["pnl_bersih"] < 0:
                    self.cooldown.catat_rugi(k["ts"])
                if self.notifikasi:
                    kirim_telegram(
                        f"[{self.cfg.mode}] exit {k['arah']} pnl {k['pnl_bersih']:+.2f} "
                        f"({k['alasan']}), ekuitas {self.mesin.ekuitas:.2f}")

        if kejadian:
            self.alasan_terakhir = "; ".join(
                str(k.get("jenis", "?")) for k in kejadian)
        # Cari sinyal baru hanya bila tidak ada posisi dan tidak ada order.
        if self.mesin.posisi is not None:
            self.alasan_terakhir = "posisi terbuka, mengelola posisi"
        elif self.mesin.order is not None:
            self.alasan_terakhir = "order entry tertunda menunggu terisi"
        if self.mesin.posisi is None and self.mesin.order is None:
            kejadian += self._cari_sinyal(
                candle, jendela15, ema_cepat15, ema_lambat15, atr15,
                funding_persen_per_4j, funding_menormalisasi, funding_detail,
                abaikan_gerbang_funding, flag_log or {})
        return kejadian

    def _cari_sinyal(self, candle, jendela15, ema_cepat15, ema_lambat15,
                     atr15, funding_per_4j, menormalisasi, funding_detail,
                     abaikan_funding, flag_log) -> list[dict]:
        dasar = {"tren": self.tren.value, "sideways": self.sideways.status,
                 "funding": funding_detail, "flag_log": flag_log}
        if self.sideways.memblokir_entry:
            self.alasan_terakhir = (
                f"entry diblokir: sideways {self.sideways.status}, "
                "menunggu konfirmasi tren 4H")
            self._catat("sinyal_ditolak", candle.ts,
                        alasan=f"filter sideways {self.sideways.status}",
                        **dasar)
            return []
        sinyal, alasan = deteksi_pullback(jendela15, ema_cepat15,
                                          ema_lambat15, atr15, self.tren,
                                          self.cfg)
        if sinyal is None:
            # Hanya jurnalkan penolakan yang informatif (bukan "tidak ada
            # pullback" setiap candle) agar jurnal tidak banjir.
            self.alasan_terakhir = f"tidak entry: {alasan}"
            if "penolakan" in alasan or "konfirmasi" in alasan:
                self._catat("sinyal_ditolak", candle.ts, alasan=alasan, **dasar)
            return []

        penolakan: list[str] = []
        if not abaikan_funding:
            lolos, alasan_funding = gerbang_funding(
                sinyal.arah, funding_per_4j, menormalisasi, self.cfg)
            if not lolos:
                penolakan.append(alasan_funding)
        lolos, alasan_batas = self.batas_harian.boleh_entry(
            candle.ts, self.mesin.ekuitas)
        if not lolos:
            penolakan.append(alasan_batas)
        lolos, alasan_cd = self.cooldown.boleh_entry(candle.ts)
        if not lolos:
            penolakan.append(alasan_cd)
        ukuran = hitung_ukuran(self.mesin.ekuitas, sinyal.harga_trigger,
                               sinyal.jarak_stop, self.cfg)
        if not ukuran.diterima:
            penolakan.append(ukuran.alasan)

        if penolakan:
            self.alasan_terakhir = "sinyal ditolak: " + "; ".join(penolakan)
            self._catat("sinyal_ditolak", candle.ts, arah=sinyal.arah,
                        trigger=sinyal.harga_trigger, stop=sinyal.stop_awal,
                        alasan="; ".join(penolakan), **dasar)
            return []

        try:
            self.mesin.pasang_order(sinyal, ukuran.qty)
        except Exception as e:
            self._catat("sinyal_ditolak", candle.ts, arah=sinyal.arah,
                        trigger=sinyal.harga_trigger, stop=sinyal.stop_awal,
                        alasan=f"exchange menolak order: {e}", **dasar)
            return []
        self.alasan_terakhir = f"sinyal {sinyal.arah} diterima"
        self._catat("sinyal_diterima", candle.ts, arah=sinyal.arah,
                    trigger=sinyal.harga_trigger, stop=sinyal.stop_awal,
                    qty=ukuran.qty, notional=ukuran.notional,
                    risiko_usdt=ukuran.risiko_usdt,
                    butuh_konfirmasi=sinyal.butuh_konfirmasi,
                    mode_bot=self.cfg.mode,
                    tp_manual=({"r_multiple": self.cfg.tp_manual.r_multiple}
                               if self.cfg.tp_manual.aktif else None),
                    sl_manual=({"pengali_atr":
                                self.cfg.sl_manual.pengali_atr}
                               if self.cfg.sl_manual.aktif else None),
                    leverage_maks=self.cfg.risiko.leverage_maks,
                    alasan=sinyal.alasan, **dasar)
        if self.notifikasi:
            kirim_telegram(
                f"[{self.cfg.mode}] sinyal {sinyal.arah} trigger "
                f"{sinyal.harga_trigger:.2f} stop {sinyal.stop_awal:.2f}")
        return [{"jenis": "sinyal_diterima", "ts": candle.ts,
                 "arah": sinyal.arah}]
