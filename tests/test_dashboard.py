"""Unit test dashboard settings + TP/SL manual di simulator paper.

Jalankan: python3 -m unittest discover tests
"""

import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from dashboard.settings import baca_settings, simpan_settings, validasi_settings
from src.config import Config, muat_config
from src.indicators import Candle
from src.paper import MesinPaper
from src.strategy import Sinyal, Tren, deteksi_pullback

CONFIG_AWAL = """# komentar yang harus dipertahankan
mode: dry_run
simbol: BTCUSDT

market_data:
  provider: hyperliquid

stop:
  trailing_aktivasi_r: 2.0

risiko:
  persen_per_trade: 0.25
  leverage_maks: 5
  cooldown_setelah_rugi_jam: 2.0
"""


def candle(ts, o, h, l, c):
    return Candle(ts=ts, open=o, high=h, low=l, close=c, volume=1.0)


class TestSettingsDashboard(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.path = Path(self.tmp.name) / "config.yaml"
        self.path.write_text(CONFIG_AWAL, encoding="utf-8")

    def tearDown(self):
        self.tmp.cleanup()

    def test_simpan_dan_muat_kembali(self):
        tersimpan = simpan_settings(self.path, {
            "mode": "live", "leverage_maks": 10,
            "risiko_persen_per_trade": 0.5,
            "tp_mode": "manual", "tp_r_multiple": 3.0,
            "sl_mode": "manual", "sl_pengali_atr": 2.0,
            "trailing_aktivasi_r": 1.5, "cooldown_jam": 4,
            "simbol": "ethusdt", "provider": "binance",
        })
        self.assertEqual(tersimpan["simbol"], "ETHUSDT")
        dimuat = baca_settings(self.path)
        self.assertEqual(dimuat, tersimpan)
        cfg = muat_config(self.path)
        self.assertEqual(cfg.mode, "live")
        self.assertTrue(cfg.tp_manual.aktif)
        self.assertEqual(cfg.tp_manual.r_multiple, 3.0)
        self.assertTrue(cfg.sl_manual.aktif)
        self.assertEqual(cfg.sl_manual.pengali_atr, 2.0)
        self.assertEqual(cfg.risiko.leverage_maks, 10.0)
        # Backup dibuat dan komentar config dipertahankan.
        self.assertTrue(Path(str(self.path) + ".bak").exists())
        self.assertIn("# komentar yang harus dipertahankan",
                      self.path.read_text(encoding="utf-8"))

    def test_simpan_parsial_mempertahankan_sisanya(self):
        simpan_settings(self.path, {"leverage_maks": 3})
        dimuat = baca_settings(self.path)
        self.assertEqual(dimuat["leverage_maks"], 3.0)
        self.assertEqual(dimuat["mode"], "dry_run")
        self.assertEqual(dimuat["tp_mode"], "auto")

    def test_validasi_batas_ditolak(self):
        saat_ini = baca_settings(self.path)
        for data in ({"leverage_maks": 21}, {"leverage_maks": 0},
                     {"risiko_persen_per_trade": 2.5},
                     {"tp_r_multiple": 0.1}, {"sl_pengali_atr": 6},
                     {"trailing_aktivasi_r": 0.1}, {"cooldown_jam": 25},
                     {"mode": "demo"}, {"provider": "okx"},
                     {"simbol": "BTC USDT!"}, {"leverage_maks": "sepuluh"},
                     {"leverage_maks": True}, {"kunci_asing": 1}):
            with self.assertRaises(ValueError, msg=str(data)):
                validasi_settings(data, saat_ini)

    def test_nilai_batas_tepat_diterima(self):
        saat_ini = baca_settings(self.path)
        bersih = validasi_settings(
            {"leverage_maks": 20, "risiko_persen_per_trade": 0.05,
             "tp_r_multiple": 10, "sl_pengali_atr": 0.5,
             "trailing_aktivasi_r": 5, "cooldown_jam": 0}, saat_ini)
        self.assertEqual(bersih["leverage_maks"], 20.0)


class TestTpSlManual(unittest.TestCase):
    def _mesin(self, tp_manual=False, tp_r=2.0):
        cfg = Config()
        cfg.biaya.fee_taker_bps = 0
        cfg.biaya.slippage_bps = 0
        cfg.tp_manual.aktif = tp_manual
        cfg.tp_manual.r_multiple = tp_r
        mesin = MesinPaper(cfg=cfg, ekuitas=1000.0)
        sinyal = Sinyal(arah="SHORT", ts=0, harga_trigger=99.0,
                        stop_awal=101.0, penolakan_high=100.5,
                        penolakan_low=99.2, atr=1.0,
                        butuh_konfirmasi=False, alasan="uji")
        mesin.pasang_order(sinyal, qty=1.0)
        mesin.proses_candle(candle(900000, 100, 100.2, 98.5, 99), 1.0)
        return mesin

    def test_tp_manual_menutup_posisi(self):
        mesin = self._mesin(tp_manual=True, tp_r=2.0)
        # Entry 99, risiko awal 2 -> TP manual di 99 - 2x2 = 95.
        self.assertAlmostEqual(mesin.posisi.target_tp, 95.0)
        kejadian = mesin.proses_candle(
            candle(1800000, 98, 98.2, 94.8, 95.2), 1.0)
        self.assertEqual(kejadian[0]["jenis"], "exit")
        self.assertEqual(kejadian[0]["alasan"], "take_profit_manual")
        self.assertAlmostEqual(kejadian[0]["pnl_bersih"], 4.0)
        self.assertIsNone(mesin.posisi)

    def test_tp_auto_tidak_ada_target_tetap(self):
        mesin = self._mesin(tp_manual=False)
        self.assertIsNone(mesin.posisi.target_tp)

    def test_stop_dan_tp_sama_candle_kena_stop_dulu(self):
        mesin = self._mesin(tp_manual=True, tp_r=2.0)
        kejadian = mesin.proses_candle(
            candle(1800000, 99, 101.5, 94.5, 100), 1.0)
        self.assertEqual(kejadian[0]["alasan"], "stop_loss")

    def test_sl_manual_dari_deteksi_pullback(self):
        # Deret 15m: pullback ke atas EMA lalu penolakan close di bawah.
        cfg = Config()
        cfg.sl_manual.aktif = True
        cfg.sl_manual.pengali_atr = 1.5
        candles = [candle(i * 900000, 100, 100.5, 99.5, 100)
                   for i in range(10)]
        candles.append(candle(10 * 900000, 101, 101.5, 100.5, 101))
        candles.append(candle(11 * 900000, 100.8, 101.2, 99.8, 99.9))
        ema_cepat = [100.0] * len(candles)
        ema_lambat = [100.5] * len(candles)
        atr = [2.0] * len(candles)
        sinyal, _ = deteksi_pullback(candles, ema_cepat, ema_lambat, atr,
                                     Tren.SHORT_ONLY, cfg)
        self.assertIsNotNone(sinyal)
        # Jarak stop persis pengali x ATR, bukan swing + buffer.
        self.assertAlmostEqual(sinyal.jarak_stop, 1.5 * 2.0)


if __name__ == "__main__":
    unittest.main()
