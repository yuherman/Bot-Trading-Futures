"""Manajemen risiko: ukuran posisi dari risiko ke stop, batas rugi harian,
cooldown setelah rugi. Tanpa martingale, tanpa menambah posisi rugi."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone

from .config import Config


@dataclass
class UkuranPosisi:
    diterima: bool
    qty: float = 0.0
    notional: float = 0.0
    risiko_usdt: float = 0.0
    alasan: str = ""


def hitung_ukuran(ekuitas: float, harga_entry: float, jarak_stop: float,
                  cfg: Config) -> UkuranPosisi:
    """Ukuran posisi = anggaran risiko / jarak stop.

    Leverage hanya batas margin: notional tidak boleh melebihi
    ekuitas x leverage_maks. Sinyal ditolak bila notional di bawah
    minimum exchange (terjadi pada modal kecil + stop lebar).
    """
    if ekuitas <= 0 or harga_entry <= 0 or jarak_stop <= 0:
        return UkuranPosisi(False, alasan="ekuitas/harga/jarak stop tidak valid")
    risiko = ekuitas * cfg.risiko.persen_per_trade / 100.0
    qty = risiko / jarak_stop
    notional = qty * harga_entry
    maks_notional = ekuitas * cfg.risiko.leverage_maks
    if notional > maks_notional:
        qty = maks_notional / harga_entry
        notional = maks_notional
        risiko = qty * jarak_stop
    if notional < cfg.risiko.notional_minimum:
        return UkuranPosisi(
            False, qty=qty, notional=notional, risiko_usdt=risiko,
            alasan=(f"notional ${notional:.2f} di bawah minimum "
                    f"${cfg.risiko.notional_minimum:.2f} (below_min_notional)"))
    return UkuranPosisi(True, qty=qty, notional=notional, risiko_usdt=risiko,
                        alasan=f"risiko ${risiko:.4f} ke stop")


class BatasRugiHarian:
    """Berhenti entry setelah rugi terealisasi hari itu mencapai batas.

    Hari dihitung UTC. Ekuitas acuan = ekuitas awal hari.
    """

    def __init__(self, cfg: Config):
        self.cfg = cfg
        self._hari: str | None = None
        self._ekuitas_awal_hari = 0.0
        self._pnl_hari = 0.0

    def _cek_hari(self, ts_ms: int, ekuitas: float) -> None:
        hari = datetime.fromtimestamp(ts_ms / 1000, tz=timezone.utc) \
            .strftime("%Y-%m-%d")
        if hari != self._hari:
            self._hari = hari
            self._ekuitas_awal_hari = ekuitas
            self._pnl_hari = 0.0

    def catat_pnl(self, ts_ms: int, ekuitas_sebelum: float, pnl: float) -> None:
        self._cek_hari(ts_ms, ekuitas_sebelum)
        self._pnl_hari += pnl

    def boleh_entry(self, ts_ms: int, ekuitas: float) -> tuple[bool, str]:
        self._cek_hari(ts_ms, ekuitas)
        batas = self._ekuitas_awal_hari * \
            self.cfg.risiko.batas_rugi_harian_persen / 100.0
        if self._pnl_hari <= -batas:
            return False, (f"batas rugi harian tercapai "
                           f"({self._pnl_hari:+.2f} dari batas -{batas:.2f})")
        return True, "batas rugi harian aman"


class Cooldown:
    """Jeda entry setelah trade rugi (hipotesis, bisa dimatikan di config)."""

    def __init__(self, cfg: Config):
        self.jam = cfg.risiko.cooldown_setelah_rugi_jam
        self._sampai_ms = 0

    def catat_rugi(self, ts_ms: int) -> None:
        if self.jam > 0:
            self._sampai_ms = ts_ms + int(self.jam * 3600 * 1000)

    def boleh_entry(self, ts_ms: int) -> tuple[bool, str]:
        if ts_ms < self._sampai_ms:
            sisa_menit = (self._sampai_ms - ts_ms) / 60000
            return False, f"cooldown setelah rugi, sisa {sisa_menit:.0f} menit"
        return True, "tidak dalam cooldown"
