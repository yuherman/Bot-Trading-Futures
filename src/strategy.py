"""Logika strategi: filter tren 4H, filter sideways, sinyal pullback 15m,
gerbang funding. Semua ditegakkan di kode — tidak ada keputusan diskresioner.

Fungsi-fungsi di sini murni: menerima candle tertutup + nilai indikator,
mengembalikan keputusan + alasan (untuk jurnal).
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import Enum

from .config import Config
from .indicators import Candle, hitung_lintasan, swing_high, swing_low


class Tren(Enum):
    LONG_ONLY = "LONG_ONLY"
    SHORT_ONLY = "SHORT_ONLY"
    NO_TRADE = "NO_TRADE"


def status_tren(close: float, ema_cepat: float | None, ema_lambat: float | None,
                ema_lambat_sebelumnya: float | None,
                ema_panjang: float | None) -> tuple[Tren, str]:
    """Filter tren 4H dari nilai EMA candle tertutup terakhir."""
    if None in (ema_cepat, ema_lambat, ema_lambat_sebelumnya, ema_panjang):
        return Tren.NO_TRADE, "data 4H belum cukup untuk EMA"
    if (close < ema_panjang and ema_cepat < ema_lambat
            and ema_lambat < ema_lambat_sebelumnya):
        return Tren.SHORT_ONLY, "close<EMA200, EMA20<EMA50, EMA50 turun"
    if (close > ema_panjang and ema_cepat > ema_lambat
            and ema_lambat > ema_lambat_sebelumnya):
        return Tren.LONG_ONLY, "close>EMA200, EMA20>EMA50, EMA50 naik"
    return Tren.NO_TRADE, "syarat tren 4H tidak terpenuhi"


class FilterSideways:
    """Mesin status sideways 4H.

    Kandidat bila >=2 dari 3 kondisi terpenuhi pada candle 4H tertutup:
    A) |EMA20-EMA50| <= 0,30 x ATR14
    B) |EMA50 - EMA50 3 candle lalu| <= 0,15 x ATR14
    C) >=3 lintasan EMA20 dalam 8 transisi terakhir
    SIDEWAYS setelah `candle_konfirmasi` kandidat berurutan; keluar setelah
    jumlah yang sama non-kandidat. Status awal UNKNOWN memblokir entry.
    """

    def __init__(self, cfg: Config):
        self.cfg = cfg.sideways
        self.status = "UNKNOWN"  # UNKNOWN | TRENDING | SIDEWAYS
        self._kandidat_berurutan = 0
        self._nonkandidat_berurutan = 0

    def kondisi(self, closes: list[float], ema_cepat: list[float | None],
                ema_lambat: list[float | None],
                atr: list[float | None]) -> tuple[bool, dict]:
        """Nilai kandidat sideways pada candle tertutup terakhir."""
        if not closes or ema_cepat[-1] is None or ema_lambat[-1] is None \
                or atr[-1] is None or atr[-1] <= 0 or len(ema_lambat) < 4 \
                or ema_lambat[-4] is None:
            return False, {"cukup_data": False}
        a = abs(ema_cepat[-1] - ema_lambat[-1]) <= \
            self.cfg.jarak_ema_maks_atr * atr[-1]
        b = abs(ema_lambat[-1] - ema_lambat[-4]) <= \
            self.cfg.slope_ema_maks_atr * atr[-1]
        lintasan = hitung_lintasan(closes, ema_cepat, transisi=8)
        c = lintasan >= self.cfg.lintasan_min
        return (a + b + c) >= 2, {"A_ema_rapat": a, "B_slope_datar": b,
                                  "C_lintasan": lintasan, "cukup_data": True}

    def perbarui(self, closes: list[float], ema_cepat: list[float | None],
                 ema_lambat: list[float | None],
                 atr: list[float | None]) -> tuple[str, dict]:
        """Masukkan satu candle 4H tertutup; kembalikan (status, detail)."""
        kandidat, detail = self.kondisi(closes, ema_cepat, ema_lambat, atr)
        detail["kandidat"] = kandidat
        if not detail.get("cukup_data"):
            return self.status, detail
        if kandidat:
            self._kandidat_berurutan += 1
            self._nonkandidat_berurutan = 0
        else:
            self._nonkandidat_berurutan += 1
            self._kandidat_berurutan = 0
        n = self.cfg.candle_konfirmasi
        if self._kandidat_berurutan >= n:
            self.status = "SIDEWAYS"
        elif self._nonkandidat_berurutan >= n:
            self.status = "TRENDING"
        detail["status"] = self.status
        return self.status, detail

    def seed(self, closes: list[float], ema_cepat: list[float | None],
             ema_lambat: list[float | None],
             atr: list[float | None], maks_candle: int = 80) -> str:
        """Inisialisasi status dari riwayat candle 4H yang sudah ada.

        Memutar ulang mesin status atas candle-candle terakhir riwayat,
        seolah bot sudah berjalan sejak dulu — jadi startup tidak mulai
        UNKNOWN dan memblokir entry berjam-jam menunggu candle 4H baru.
        UNKNOWN hanya tersisa bila riwayat memang belum cukup untuk
        menilai kondisi (EMA/ATR belum siap).
        """
        mulai = max(0, len(closes) - maks_candle)
        for i in range(mulai, len(closes)):
            self.perbarui(closes[:i + 1], ema_cepat[:i + 1],
                          ema_lambat[:i + 1], atr[:i + 1])
        return self.status

    @property
    def memblokir_entry(self) -> bool:
        return self.status != "TRENDING"


@dataclass
class Sinyal:
    """Sinyal entry hasil deteksi pullback (belum tentu diterima risiko)."""

    arah: str                 # "LONG" | "SHORT"
    ts: int                   # waktu buka candle penolakan (ms UTC)
    harga_trigger: float      # level stop-market
    stop_awal: float
    penolakan_high: float
    penolakan_low: float
    atr: float
    butuh_konfirmasi: bool    # LONG: tunggu candle berikut close > high
    alasan: str

    @property
    def jarak_stop(self) -> float:
        return abs(self.harga_trigger - self.stop_awal)


def deteksi_pullback(candles15: list[Candle], ema_cepat: list[float | None],
                     ema_lambat: list[float | None], atr: list[float | None],
                     tren: Tren, cfg: Config) -> tuple[Sinyal | None, str]:
    """Cari sinyal pullback pada candle 15m tertutup terakhir.

    Syarat: dalam jendela pullback harga menyentuh zona EMA20-EMA50 dan
    sempat berada di sisi berlawanan EMA20; candle terakhir (penolakan)
    close kembali di sisi tren EMA20.
    """
    if tren is Tren.NO_TRADE:
        return None, "tren NO_TRADE"
    if len(candles15) < cfg.entry.jendela_pullback + 2:
        return None, "data 15m belum cukup"
    if ema_cepat[-1] is None or ema_lambat[-1] is None or atr[-1] is None \
            or atr[-1] <= 0:
        return None, "indikator 15m belum siap"

    penolakan = candles15[-1]
    jendela = candles15[-cfg.entry.jendela_pullback - 1:-1]
    zona_bawah = min(ema_cepat[-1], ema_lambat[-1])
    zona_atas = max(ema_cepat[-1], ema_lambat[-1])
    sentuh_zona = any(c.high >= zona_bawah and c.low <= zona_atas
                      for c in jendela)
    if not sentuh_zona:
        return None, "pullback tidak menyentuh zona EMA20-EMA50"

    buffer = cfg.entry.buffer_atr * atr[-1]
    buffer_stop = cfg.stop.buffer_swing_atr * atr[-1]

    if tren is Tren.SHORT_ONLY:
        sempat_di_atas = any(c.close > ema_cepat[-1] for c in jendela)
        if not sempat_di_atas:
            return None, "tidak ada pullback ke atas EMA20"
        if penolakan.close >= ema_cepat[-1]:
            return None, "candle penolakan belum close di bawah EMA20"
        swing = swing_high(candles15[-12:]) or max(c.high for c in jendela)
        trigger = penolakan.low - buffer
        # SL manual (dashboard): jarak stop = pengali x ATR dari trigger,
        # menggantikan stop swing + buffer strategi teruji.
        stop_awal = (trigger + cfg.sl_manual.pengali_atr * atr[-1]
                     if cfg.sl_manual.aktif else swing + buffer_stop)
        sinyal = Sinyal(
            arah="SHORT", ts=penolakan.ts,
            harga_trigger=trigger,
            stop_awal=stop_awal,
            penolakan_high=penolakan.high, penolakan_low=penolakan.low,
            atr=atr[-1], butuh_konfirmasi=False,
            alasan="pullback zona EMA + penolakan close<EMA20 (SHORT_ONLY)")
    else:  # LONG_ONLY
        sempat_di_bawah = any(c.close < ema_cepat[-1] for c in jendela)
        if not sempat_di_bawah:
            return None, "tidak ada pullback ke bawah EMA20"
        if penolakan.close <= ema_cepat[-1]:
            return None, "candle penolakan belum close di atas EMA20"
        swing = swing_low(candles15[-12:]) or min(c.low for c in jendela)
        trigger = penolakan.high + buffer
        stop_awal = (trigger - cfg.sl_manual.pengali_atr * atr[-1]
                     if cfg.sl_manual.aktif else swing - buffer_stop)
        sinyal = Sinyal(
            arah="LONG", ts=penolakan.ts,
            harga_trigger=trigger,
            stop_awal=stop_awal,
            penolakan_high=penolakan.high, penolakan_low=penolakan.low,
            atr=atr[-1], butuh_konfirmasi=cfg.entry.konfirmasi_long,
            alasan="pullback zona EMA + penolakan close>EMA20 (LONG_ONLY)")

    if sinyal.jarak_stop <= 0:
        return None, "jarak stop tidak valid"
    return sinyal, sinyal.alasan


def gerbang_funding(arah: str, funding_persen_per_4j: float | None,
                    menormalisasi: bool, cfg: Config) -> tuple[bool, str]:
    """Blokir entry melawan funding ekstrem yang menormalisasi ke netral.

    Hipotesis yang belum teruji: funding sangat negatif = short ramai;
    bila mulai menormalisasi, risiko short squeeze naik, jadi SHORT
    diblokir. Cermin untuk LONG. Funding tidak diketahui -> blokir
    (aturan tetap: cek funding sebelum posisi apa pun).
    """
    if funding_persen_per_4j is None:
        return False, "funding tidak diketahui — entry diblokir"
    ambang = cfg.funding.ambang_persen_per_4j
    if arah == "SHORT" and funding_persen_per_4j < -ambang and menormalisasi:
        return False, (f"funding {funding_persen_per_4j:+.4f}%/4j ekstrem "
                       "negatif dan menormalisasi — risiko squeeze")
    if arah == "LONG" and funding_persen_per_4j > ambang and menormalisasi:
        return False, (f"funding {funding_persen_per_4j:+.4f}%/4j ekstrem "
                       "positif dan menormalisasi — risiko long squeeze")
    return True, f"funding {funding_persen_per_4j:+.4f}%/4j lolos gerbang"


def funding_menormalisasi(settlement_terakhir: float,
                          settlement_sebelumnya: float) -> bool:
    """True bila funding bergerak mendekati nol dari settlement sebelumnya."""
    return abs(settlement_terakhir) < abs(settlement_sebelumnya)
