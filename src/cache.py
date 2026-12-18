"""Cache candle antar-siklus paper/testnet.

Siklus pertama mengambil `limit_awal` candle penuh; siklus berikutnya
hanya mengambil candle yang belum ada di cache (limit kecil) lalu
menggabungkannya. Cache disimpan juga ke file JSON (logs/cache_*.json)
agar restart bot tidak fetch ulang penuh. File cache yang rusak atau
terlalu basi diabaikan dan fetch penuh dilakukan lagi — cache tidak
pernah mengubah isi data, hanya mengurangi jumlah candle yang diminta.
"""

from __future__ import annotations

import json
import time
from pathlib import Path

from .indicators import Candle


def gabung_candle(lama: list[Candle], baru: list[Candle],
                  maks: int) -> list[Candle]:
    """Gabung dua daftar candle: unik per ts (yang baru menang), urut,
    simpan `maks` candle terakhir."""
    unik = {c.ts: c for c in lama}
    for c in baru:
        unik[c.ts] = c
    hasil = [unik[ts] for ts in sorted(unik)]
    return hasil[-maks:] if maks > 0 else hasil


class CacheCandle:
    """Cache satu seri candle (provider+simbol+interval)."""

    def __init__(self, provider_nama: str, simbol: str, interval: str,
                 interval_ms: int, limit_awal: int,
                 folder: str | Path = "logs"):
        self.interval = interval
        self.interval_ms = interval_ms
        self.limit_awal = limit_awal
        self.simbol = simbol
        self._candles: list[Candle] = []
        nama = f"cache_{provider_nama}_{simbol}_{interval}.json"
        self.path = Path(folder) / nama
        self._muat_file()

    def _muat_file(self) -> None:
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
            candles = [Candle(ts=int(d["ts"]), open=float(d["open"]),
                              high=float(d["high"]), low=float(d["low"]),
                              close=float(d["close"]),
                              volume=float(d.get("volume", 0.0)))
                       for d in data]
        except Exception:
            return  # tidak ada / rusak -> fetch penuh nanti
        candles.sort(key=lambda c: c.ts)
        # Terlalu basi (celah lebih besar dari jendela) -> tidak berguna.
        sekarang_ms = int(time.time() * 1000)
        if candles and sekarang_ms - candles[-1].ts \
                > self.limit_awal * self.interval_ms:
            return
        self._candles = candles[-self.limit_awal:]

    def _simpan_file(self) -> None:
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            tmp = self.path.with_suffix(".tmp")
            tmp.write_text(json.dumps(
                [{"ts": c.ts, "open": c.open, "high": c.high,
                  "low": c.low, "close": c.close, "volume": c.volume}
                 for c in self._candles]), encoding="utf-8")
            tmp.replace(self.path)
        except Exception:
            pass  # cache file gagal bukan alasan bot berhenti

    def ambil(self, provider) -> list[Candle]:
        """Candle terbaru (termasuk yang belum tutup, seperti klines())."""
        if not self._candles:
            baru = provider.klines(self.simbol, self.interval,
                                   limit=self.limit_awal)
            self._candles = gabung_candle([], baru, self.limit_awal)
        else:
            sekarang_ms = int(time.time() * 1000)
            celah = (sekarang_ms - self._candles[-1].ts) // self.interval_ms
            # Candle terakhir di cache mungkin belum tutup saat disimpan,
            # jadi selalu minta beberapa candle terakhir untuk diperbarui.
            limit = int(min(self.limit_awal, max(5, celah + 3)))
            baru = provider.klines(self.simbol, self.interval, limit=limit)
            self._candles = gabung_candle(self._candles, baru,
                                          self.limit_awal)
        self._simpan_file()
        return list(self._candles)
