"""Unit test data sintetis: filter tren, sideways, sizing, gerbang funding,
trailing ratchet, konfirmasi LONG. Jalankan: python3 -m pytest tests/
atau python3 -m unittest discover tests
"""

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from src import market_data
from src.config import Config
from src.indicators import Candle, atr_series, ema_series
from src.paper import MesinPaper
from src.risk import Cooldown, hitung_ukuran
from src.strategy import (FilterSideways, Sinyal, Tren, gerbang_funding,
                          status_tren)


def candle(ts, o, h, l, c):
    return Candle(ts=ts, open=o, high=h, low=l, close=c, volume=1.0)


class TestTren(unittest.TestCase):
    def test_short_only(self):
        tren, _ = status_tren(90, 95, 100, 101, 110)
        self.assertIs(tren, Tren.SHORT_ONLY)

    def test_long_only(self):
        tren, _ = status_tren(110, 105, 100, 99, 90)
        self.assertIs(tren, Tren.LONG_ONLY)

    def test_no_trade_campuran(self):
        tren, _ = status_tren(110, 95, 100, 101, 90)
        self.assertIs(tren, Tren.NO_TRADE)

    def test_data_kurang(self):
        tren, _ = status_tren(110, None, 100, 99, 90)
        self.assertIs(tren, Tren.NO_TRADE)


class TestSideways(unittest.TestCase):
    def _deret_datar(self, n=60):
        closes = [100.0 + (0.1 if i % 2 else -0.1) for i in range(n)]
        candles = [candle(i * 14400000, c, c + 0.2, c - 0.2, c)
                   for i, c in enumerate(closes)]
        return closes, ema_series(closes, 20), ema_series(closes, 50), \
            atr_series(candles, 14)

    def test_awal_unknown_memblokir(self):
        f = FilterSideways(Config())
        self.assertTrue(f.memblokir_entry)

    def test_pasar_datar_jadi_sideways(self):
        closes, e20, e50, atr = self._deret_datar()
        f = FilterSideways(Config())
        status = None
        for i in range(50, len(closes)):
            status, _ = f.perbarui(closes[:i + 1], e20[:i + 1],
                                   e50[:i + 1], atr[:i + 1])
        self.assertEqual(status, "SIDEWAYS")
        self.assertTrue(f.memblokir_entry)

    def test_pasar_tren_jadi_trending(self):
        closes = [100.0 + i * 2 for i in range(80)]
        candles = [candle(i * 14400000, c, c + 1, c - 1, c)
                   for i, c in enumerate(closes)]
        e20, e50 = ema_series(closes, 20), ema_series(closes, 50)
        atr = atr_series(candles, 14)
        f = FilterSideways(Config())
        status = None
        for i in range(55, len(closes)):
            status, _ = f.perbarui(closes[:i + 1], e20[:i + 1],
                                   e50[:i + 1], atr[:i + 1])
        self.assertEqual(status, "TRENDING")
        self.assertFalse(f.memblokir_entry)


class TestRisiko(unittest.TestCase):
    def test_sizing_dari_risiko_ke_stop(self):
        cfg = Config()  # risiko 0,25%, notional min $10, leverage maks 5
        u = hitung_ukuran(ekuitas=10000, harga_entry=50000,
                          jarak_stop=500, cfg=cfg)
        self.assertTrue(u.diterima)
        self.assertAlmostEqual(u.risiko_usdt, 25.0)       # 0,25% x 10000
        self.assertAlmostEqual(u.qty, 0.05)               # 25 / 500
        self.assertAlmostEqual(u.notional, 2500.0)

    def test_ditolak_below_min_notional(self):
        cfg = Config()
        # modal $50, stop lebar -> notional jauh di bawah $10
        u = hitung_ukuran(ekuitas=50, harga_entry=50000,
                          jarak_stop=2000, cfg=cfg)
        self.assertFalse(u.diterima)
        self.assertIn("below_min_notional", u.alasan)

    def test_leverage_hanya_batas_margin(self):
        cfg = Config()
        u = hitung_ukuran(ekuitas=100, harga_entry=100,
                          jarak_stop=0.01, cfg=cfg)  # stop sangat rapat
        self.assertTrue(u.diterima)
        self.assertLessEqual(u.notional, 100 * cfg.risiko.leverage_maks)

    def test_cooldown(self):
        cd = Cooldown(Config())  # 2 jam
        cd.catat_rugi(0)
        self.assertFalse(cd.boleh_entry(3600 * 1000)[0])
        self.assertTrue(cd.boleh_entry(3 * 3600 * 1000)[0])


class TestFunding(unittest.TestCase):
    def test_blokir_short_squeeze_risk(self):
        lolos, _ = gerbang_funding("SHORT", -0.08, True, Config())
        self.assertFalse(lolos)

    def test_short_lolos_bila_tidak_menormalisasi(self):
        lolos, _ = gerbang_funding("SHORT", -0.08, False, Config())
        self.assertTrue(lolos)

    def test_blokir_long_funding_ekstrem(self):
        lolos, _ = gerbang_funding("LONG", 0.08, True, Config())
        self.assertFalse(lolos)

    def test_funding_tidak_diketahui_blokir(self):
        lolos, _ = gerbang_funding("LONG", None, False, Config())
        self.assertFalse(lolos)

    def test_funding_netral_lolos(self):
        for arah in ("LONG", "SHORT"):
            lolos, _ = gerbang_funding(arah, 0.01, True, Config())
            self.assertTrue(lolos)


class TestPaper(unittest.TestCase):
    def _mesin_short(self):
        cfg = Config()
        cfg.biaya.fee_taker_bps = 0
        cfg.biaya.slippage_bps = 0
        mesin = MesinPaper(cfg=cfg, ekuitas=1000.0)
        sinyal = Sinyal(arah="SHORT", ts=0, harga_trigger=99.0,
                        stop_awal=101.0, penolakan_high=100.5,
                        penolakan_low=99.2, atr=1.0,
                        butuh_konfirmasi=False, alasan="uji")
        mesin.pasang_order(sinyal, qty=1.0)
        return mesin

    def test_fill_dan_stop_loss(self):
        mesin = self._mesin_short()
        kejadian = mesin.proses_candle(candle(900000, 100, 100.2, 98.5, 99), 1.0)
        self.assertEqual(kejadian[0]["jenis"], "entry")
        kejadian = mesin.proses_candle(
            candle(1800000, 99, 101.5, 98.8, 101), 1.0)
        self.assertEqual(kejadian[0]["jenis"], "exit")
        self.assertEqual(kejadian[0]["alasan"], "stop_loss")
        self.assertAlmostEqual(kejadian[0]["pnl_bersih"], -2.0)  # 99 -> 101
        self.assertAlmostEqual(mesin.ekuitas, 998.0)

    def test_trailing_ratchet_satu_arah(self):
        mesin = self._mesin_short()
        mesin.proses_candle(candle(900000, 100, 100.2, 98.5, 99), 1.0)
        # harga jatuh ke 94: profit 5 = 2,5R (risiko awal 2) -> trailing aktif
        mesin.proses_candle(candle(1800000, 99, 99.1, 94.0, 94.5), 1.0)
        self.assertTrue(mesin.posisi.trailing_aktif)
        stop1 = mesin.posisi.stop
        self.assertAlmostEqual(stop1, 94.5)  # 94 + 0,5 x ATR
        # harga memantul sedikit lalu jatuh lagi lebih dalam: stop ikut turun
        mesin.proses_candle(candle(2700000, 94.5, 94.4, 92.0, 92.5), 1.0)
        self.assertLess(mesin.posisi.stop, stop1)
        stop2 = mesin.posisi.stop
        # candle datar di bawah stop tidak boleh melonggarkan stop
        mesin.proses_candle(candle(3600000, 92.3, 92.45, 92.1, 92.3), 1.0)
        self.assertEqual(mesin.posisi.stop, stop2)
        # tembus trailing stop -> exit profit terkunci
        kejadian = mesin.proses_candle(
            candle(4500000, 92.8, 93.0, 92.6, 92.9), 1.0)
        self.assertEqual(kejadian[0]["alasan"], "trailing_stop")
        self.assertGreater(kejadian[0]["pnl_bersih"], 0)

    def test_order_kedaluwarsa(self):
        mesin = self._mesin_short()
        kejadian = []
        for i in range(1, 8):
            kejadian = mesin.proses_candle(
                candle(i * 900000, 100, 100.4, 99.5, 100), 1.0)
            if kejadian:
                break
        self.assertIsNone(mesin.order)
        self.assertEqual(kejadian[0]["jenis"], "order_batal")

    def test_konfirmasi_long(self):
        cfg = Config()
        cfg.biaya.fee_taker_bps = 0
        cfg.biaya.slippage_bps = 0
        mesin = MesinPaper(cfg=cfg, ekuitas=1000.0)
        sinyal = Sinyal(arah="LONG", ts=0, harga_trigger=101.0,
                        stop_awal=99.0, penolakan_high=100.8,
                        penolakan_low=99.5, atr=1.0,
                        butuh_konfirmasi=True, alasan="uji")
        mesin.pasang_order(sinyal, qty=1.0)
        # candle berikut belum close di atas high penolakan -> belum aktif
        kejadian = mesin.proses_candle(
            candle(900000, 100.5, 101.5, 100.2, 100.6), 1.0)
        self.assertEqual(kejadian, [])
        self.assertIsNone(mesin.posisi)
        # close di atas high penolakan -> terkonfirmasi, trigger naik
        kejadian = mesin.proses_candle(
            candle(1800000, 100.6, 101.2, 100.4, 101.0), 1.0)
        self.assertEqual(kejadian[0]["jenis"], "konfirmasi_long")
        self.assertGreater(mesin.order.sinyal.harga_trigger, 101.2)


class TestProviderHyperliquid(unittest.TestCase):
    """Parsing provider Hyperliquid dengan mock _post (tanpa jaringan)."""

    def _provider(self, respons):
        prov = market_data.HyperliquidProvider()
        prov._post = lambda payload, percobaan=3: respons[payload["type"]]
        return prov

    def test_klines_parse(self):
        prov = self._provider({"candleSnapshot": [
            {"t": 900000, "o": "100", "h": "101", "l": "99",
             "c": "100.5", "v": "12.5"},
            {"t": 0, "o": "99", "h": "100", "l": "98",
             "c": "99.5", "v": "10"}]})
        candles = prov.klines("BTCUSDT", "15m", limit=2,
                              end_time_ms=1800000)
        self.assertEqual([c.ts for c in candles], [0, 900000])
        self.assertEqual(candles[1].close, 100.5)

    def test_funding_per_jam_ke_per_4j(self):
        prov = self._provider({
            "metaAndAssetCtxs": [
                {"universe": [{"name": "ETH"}, {"name": "BTC"}]},
                [{"funding": "0", "openInterest": "1"},
                 {"funding": "0.0002", "openInterest": "12345"}]],
            "fundingHistory": [
                {"time": 3600000, "fundingRate": "0.0001"},
                {"time": 7200000, "fundingRate": "0.00015"}]})
        f = prov.funding("BTCUSDT")
        self.assertEqual(f.periode_jam, 1.0)
        self.assertAlmostEqual(f.persen_per_periode, 0.02)
        self.assertAlmostEqual(f.persen_per_4j, 0.08)
        self.assertAlmostEqual(f.settlement_terakhir_persen, 0.015)
        self.assertEqual(prov.open_interest("BTCUSDT"), 12345.0)

    def test_imbalance_dan_flag_null(self):
        prov = self._provider({"l2Book": {"levels": [
            [{"px": "100", "sz": "3"}], [{"px": "101", "sz": "1"}]]}})
        self.assertAlmostEqual(prov.order_book_imbalance("BTCUSDT"), 0.5)
        self.assertIsNone(prov.long_short_ratio("BTCUSDT"))
        self.assertIsNone(prov.oi_change_persen("BTCUSDT"))

    def test_provider_tidak_dikenal(self):
        with self.assertRaises(market_data.MarketDataError):
            market_data.buat_provider("entah")
        self.assertIsInstance(market_data.buat_provider("hyperliquid"),
                              market_data.HyperliquidProvider)
        self.assertIsInstance(market_data.buat_provider("binance"),
                              market_data.BinanceProvider)


if __name__ == "__main__":
    unittest.main()
