"""Test kecepatan/responsivitas: fetch paralel, cache candle, seed sideways."""

from __future__ import annotations

import tempfile
import time
import unittest
from pathlib import Path

from src import market_data
from src.cache import CacheCandle, gabung_candle
from src.config import Config
from src.indicators import Candle, atr_series, ema_series
from src.strategy import FilterSideways

MS_15M = 15 * 60 * 1000


def _candle(ts: int, close: float = 100.0) -> Candle:
    return Candle(ts=ts, open=close, high=close + 1, low=close - 1,
                  close=close, volume=1.0)


class TestGabungCandle(unittest.TestCase):
    def test_unik_urut_dan_baru_menang(self):
        lama = [_candle(0, 100), _candle(MS_15M, 101)]
        baru = [_candle(MS_15M, 999), _candle(2 * MS_15M, 102)]
        hasil = gabung_candle(lama, baru, maks=10)
        self.assertEqual([c.ts for c in hasil], [0, MS_15M, 2 * MS_15M])
        self.assertEqual(hasil[1].close, 999)  # versi baru menang

    def test_dipotong_ke_maks_terakhir(self):
        lama = [_candle(i * MS_15M) for i in range(10)]
        hasil = gabung_candle(lama, [_candle(10 * MS_15M)], maks=3)
        self.assertEqual([c.ts for c in hasil],
                         [8 * MS_15M, 9 * MS_15M, 10 * MS_15M])


class _ProviderPalsu:
    nama = "palsu"

    def __init__(self, candles):
        self.candles = candles
        self.limit_diminta = []

    def klines(self, simbol, interval, limit=500, end_time_ms=None):
        self.limit_diminta.append(limit)
        return self.candles[-limit:]


class TestCacheCandle(unittest.TestCase):
    def test_siklus_kedua_hanya_minta_sedikit(self):
        sekarang = int(time.time() * 1000)
        awal = sekarang - 199 * MS_15M
        candles = [_candle(awal + i * MS_15M) for i in range(200)]
        prov = _ProviderPalsu(candles)
        with tempfile.TemporaryDirectory() as tmp:
            cache = CacheCandle("palsu", "BTCUSDT", "15m", MS_15M,
                                limit_awal=200, folder=tmp)
            hasil1 = cache.ambil(prov)
            self.assertEqual(len(hasil1), 200)
            self.assertEqual(prov.limit_diminta, [200])
            hasil2 = cache.ambil(prov)
            self.assertEqual(len(hasil2), 200)
            # Siklus kedua: hanya candle baru + penyegar, bukan 200 lagi.
            self.assertLessEqual(prov.limit_diminta[-1], 5)
            # Restart: cache file terbaca, tetap hanya minta sedikit.
            cache2 = CacheCandle("palsu", "BTCUSDT", "15m", MS_15M,
                                 limit_awal=200, folder=tmp)
            hasil3 = cache2.ambil(prov)
            self.assertEqual(len(hasil3), 200)
            self.assertLessEqual(prov.limit_diminta[-1], 5)

    def test_cache_rusak_diabaikan(self):
        sekarang = int(time.time() * 1000)
        candles = [_candle(sekarang - i * MS_15M) for i in range(10)][::-1]
        prov = _ProviderPalsu(candles)
        with tempfile.TemporaryDirectory() as tmp:
            Path(tmp, "cache_palsu_BTCUSDT_15m.json").write_text(
                "bukan json", encoding="utf-8")
            cache = CacheCandle("palsu", "BTCUSDT", "15m", MS_15M,
                                limit_awal=200, folder=tmp)
            self.assertEqual(len(cache.ambil(prov)), 10)
            self.assertEqual(prov.limit_diminta, [200])  # fetch penuh


class TestAmbilParalel(unittest.TestCase):
    def test_bersamaan_bukan_berurutan(self):
        def lambat(nilai):
            time.sleep(0.3)
            return nilai

        t0 = time.time()
        hasil = market_data.ambil_paralel({
            "a": lambda: lambat(1), "b": lambda: lambat(2),
            "c": lambda: lambat(3)})
        self.assertEqual(hasil, {"a": 1, "b": 2, "c": 3})
        self.assertLess(time.time() - t0, 0.7)  # berurutan = 0,9 dtk

    def test_error_429_diteruskan(self):
        def kena_limit():
            raise market_data.MarketDataError("rate limit (429) — berhenti")

        with self.assertRaises(market_data.MarketDataError):
            market_data.ambil_paralel(
                {"a": lambda: 1, "b": kena_limit})


class TestSeedSideways(unittest.TestCase):
    def _seri(self, closes):
        candles = [_candle(i * 4 * 3600 * 1000, c)
                   for i, c in enumerate(closes)]
        return (closes, ema_series(closes, 20), ema_series(closes, 50),
                atr_series(candles, 14))

    def test_seed_tren_kuat_langsung_trending(self):
        # Harga naik konsisten: EMA berjauhan, slope curam -> TRENDING,
        # bukan UNKNOWN seperti startup lama.
        closes = [100.0 * (1.01 ** i) for i in range(300)]
        f = FilterSideways(Config())
        status = f.seed(*self._seri(closes))
        self.assertEqual(status, "TRENDING")
        self.assertFalse(f.memblokir_entry)

    def test_seed_datar_langsung_sideways(self):
        closes = [100.0 + (0.1 if i % 2 else -0.1) for i in range(300)]
        f = FilterSideways(Config())
        self.assertEqual(f.seed(*self._seri(closes)), "SIDEWAYS")

    def test_seed_data_kurang_tetap_unknown(self):
        closes = [100.0 + i for i in range(10)]  # EMA/ATR belum siap
        f = FilterSideways(Config())
        self.assertEqual(f.seed(*self._seri(closes)), "UNKNOWN")
        self.assertTrue(f.memblokir_entry)


if __name__ == "__main__":
    unittest.main()
