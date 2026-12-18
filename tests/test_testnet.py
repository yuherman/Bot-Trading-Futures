"""Unit test mode Binance Futures Testnet (mock HTTP, tanpa jaringan)."""

from __future__ import annotations

import os
import unittest
from unittest import mock

from dashboard.settings import validasi_settings
from src import market_data
from src.config import Config
from src.exchange_testnet import (KlienTestnet, MesinTestnet, TestnetError,
                                  bulatkan_ke_step, params_entry, params_sl,
                                  params_tp, tandatangan)
from src.indicators import Candle
from src.main import provider_untuk_mode
from src.strategy import Sinyal


class ResponsPalsu:
    def __init__(self, status_code=200, data=None):
        self.status_code = status_code
        self._data = data if data is not None else {}
        self.text = str(self._data)

    def json(self):
        return self._data


class HttpPalsu:
    """Catat request dan jawab dari antrean respons."""

    def __init__(self, respons):
        self.respons = list(respons)
        self.panggilan = []

    def _jawab(self, method, url, params, headers, timeout):
        self.panggilan.append({"method": method, "url": url,
                               "params": dict(params or {}),
                               "headers": dict(headers or {})})
        return self.respons.pop(0)

    def get(self, url, params=None, headers=None, timeout=None):
        return self._jawab("GET", url, params, headers, timeout)

    def post(self, url, params=None, headers=None, timeout=None):
        return self._jawab("POST", url, params, headers, timeout)

    def delete(self, url, params=None, headers=None, timeout=None):
        return self._jawab("DELETE", url, params, headers, timeout)


class TestSigningDanKunci(unittest.TestCase):
    def test_vektor_hmac_diketahui(self):
        # Vektor uji RFC 4231 kasus 2 (HMAC-SHA256).
        self.assertEqual(
            tandatangan("Jefe", "what do ya want for nothing?"),
            "5bdcc146bf60754e6a042426089575c75a003f089d2739839dec58b964ec3843")

    def test_tanpa_kunci_ditolak(self):
        with self.assertRaises(TestnetError) as ctx:
            KlienTestnet("", "")
        self.assertIn("testnet.binancefuture.com", str(ctx.exception))
        with mock.patch.dict(os.environ, {}, clear=True):
            with self.assertRaises(TestnetError):
                KlienTestnet.dari_env()

    def test_request_bertandatangan_ke_testnet(self):
        http = HttpPalsu([ResponsPalsu(200, {"totalWalletBalance": "100"})])
        klien = KlienTestnet("kunci-uji", "rahasia-uji", http=http)
        klien.akun()
        p = http.panggilan[0]
        self.assertTrue(p["url"].startswith(
            "https://testnet.binancefuture.com/fapi/v2/account"))
        self.assertEqual(p["headers"]["X-MBX-APIKEY"], "kunci-uji")
        self.assertIn("timestamp", p["params"])
        self.assertIn("signature", p["params"])

    def test_error_exchange_dengan_kode(self):
        http = HttpPalsu([ResponsPalsu(400, {"code": -2019,
                                             "msg": "Margin is insufficient"})])
        klien = KlienTestnet("k", "s", http=http)
        with self.assertRaises(TestnetError) as ctx:
            klien.pasang_order(params_entry("BTCUSDT", "LONG", 0.01, 100))
        self.assertEqual(ctx.exception.kode, -2019)
        self.assertIn("Margin is insufficient", str(ctx.exception))

    def test_429_berhenti(self):
        http = HttpPalsu([ResponsPalsu(429, {})])
        klien = KlienTestnet("k", "s", http=http)
        with self.assertRaises(TestnetError):
            klien.akun()


class TestPemetaanOrder(unittest.TestCase):
    def test_entry_short_dan_long(self):
        e = params_entry("BTCUSDT", "SHORT", 0.01, 44000.0)
        self.assertEqual((e["side"], e["type"]), ("SELL", "STOP_MARKET"))
        self.assertEqual(e["stopPrice"], "44000")
        e = params_entry("BTCUSDT", "LONG", 0.01, 46000.0)
        self.assertEqual(e["side"], "BUY")

    def test_sl_tp_reduce_only_arah_berlawanan(self):
        sl = params_sl("BTCUSDT", "SHORT", 0.01, 45000.0)
        self.assertEqual((sl["side"], sl["reduceOnly"]), ("BUY", "true"))
        tp = params_tp("BTCUSDT", "LONG", 0.01, 47000.0)
        self.assertEqual((tp["side"], tp["type"], tp["reduceOnly"]),
                         ("SELL", "TAKE_PROFIT_MARKET", "true"))

    def test_bulatkan_ke_step(self):
        self.assertAlmostEqual(bulatkan_ke_step(0.01239, 0.0001), 0.0123)
        self.assertAlmostEqual(bulatkan_ke_step(44000.07, 0.1), 44000.0)


class TestProviderTestnet(unittest.TestCase):
    def test_factory_dan_flag_null(self):
        prov = market_data.buat_provider("binance_testnet")
        self.assertIsInstance(prov, market_data.BinanceTestnetProvider)
        self.assertEqual(prov.base_url,
                         "https://testnet.binancefuture.com")
        self.assertIsNone(prov.long_short_ratio("BTCUSDT"))
        self.assertIsNone(prov.oi_change_persen("BTCUSDT"))

    def test_mode_testnet_memaksa_provider(self):
        cfg = Config()
        cfg.market_data.provider = "hyperliquid"
        nama, dioverride = provider_untuk_mode(cfg, "testnet")
        self.assertEqual(nama, "binance_testnet")
        self.assertTrue(dioverride)
        cfg.market_data.provider = "binance_testnet"
        self.assertEqual(provider_untuk_mode(cfg, "testnet"),
                         ("binance_testnet", False))
        self.assertEqual(provider_untuk_mode(cfg, "dry_run"),
                         ("binance_testnet", False))

    def test_dashboard_menerima_testnet(self):
        saat_ini = {"mode": "dry_run", "provider": "hyperliquid",
                    "simbol": "BTCUSDT", "tp_mode": "auto",
                    "sl_mode": "auto", "leverage_maks": 5.0,
                    "risiko_persen_per_trade": 0.25, "tp_r_multiple": 2.0,
                    "sl_pengali_atr": 1.5, "trailing_aktivasi_r": 2.0,
                    "cooldown_jam": 2.0}
        hasil = validasi_settings(
            {"mode": "testnet", "provider": "binance_testnet"}, saat_ini)
        self.assertEqual(hasil["mode"], "testnet")
        self.assertEqual(hasil["provider"], "binance_testnet")


class KlienPalsu:
    """Antarmuka KlienTestnet untuk uji MesinTestnet."""

    def __init__(self):
        self.order_dipasang = []
        self.order_dibatalkan = []
        self.posisi_ex = None
        self._id = 0

    def filter_simbol(self, simbol):
        return {"tick_size": 0.1, "step_size": 0.0001,
                "min_notional": 50.0}

    def pasang_order(self, params):
        self._id += 1
        self.order_dipasang.append(params)
        return {"orderId": self._id, "status": "NEW", **params}

    def batalkan_order(self, simbol, order_id):
        self.order_dibatalkan.append(order_id)
        return {"orderId": order_id, "status": "CANCELED"}

    def posisi(self, simbol):
        return self.posisi_ex

    def order_terbuka(self, simbol):
        return []

    def status_order(self, simbol, order_id):
        return {"orderId": order_id, "status": "FILLED"}

    def pnl_realisasi(self, simbol, sejak_ms):
        return 12.5


def _sinyal_short():
    return Sinyal(arah="SHORT", ts=0, harga_trigger=44000.0,
                  stop_awal=44500.0, penolakan_high=44400.0,
                  penolakan_low=44100.0, atr=200.0,
                  butuh_konfirmasi=False, alasan="uji")


def _candle(ts, close, high=None, low=None):
    return Candle(ts=ts, open=close, high=high or close + 50,
                  low=low or close - 50, close=close, volume=1.0)


class TestMesinTestnet(unittest.TestCase):
    def _mesin(self, cfg=None):
        cfg = cfg or Config()
        cfg.modal_awal = 1000.0
        klien = KlienPalsu()
        return MesinTestnet(cfg=cfg, klien=klien), klien

    def test_entry_lalu_fill_pasang_sl(self):
        mesin, klien = self._mesin()
        mesin.pasang_order(_sinyal_short(), qty=0.01)
        self.assertEqual(klien.order_dipasang[0]["type"], "STOP_MARKET")
        self.assertEqual(klien.order_dipasang[0]["side"], "SELL")
        # Fill di exchange terdeteksi siklus berikut -> SL dipasang.
        klien.posisi_ex = {"positionAmt": "-0.01", "entryPrice": "43990"}
        kejadian = mesin.proses_candle(_candle(900000, 43900), atr=200)
        self.assertEqual(kejadian[0]["jenis"], "entry")
        sl = klien.order_dipasang[-1]
        self.assertEqual((sl["side"], sl["reduceOnly"]), ("BUY", "true"))
        self.assertEqual(sl["stopPrice"], "44500")

    def test_tp_manual_dipasang_setelah_fill(self):
        cfg = Config()
        cfg.tp_manual.aktif = True
        cfg.tp_manual.r_multiple = 2.0
        mesin, klien = self._mesin(cfg)
        mesin.pasang_order(_sinyal_short(), qty=0.01)
        klien.posisi_ex = {"positionAmt": "-0.01", "entryPrice": "44000"}
        mesin.proses_candle(_candle(900000, 43900), atr=200)
        tp = [o for o in klien.order_dipasang
              if o["type"] == "TAKE_PROFIT_MARKET"]
        self.assertEqual(len(tp), 1)
        # risiko 500, TP 2R di bawah entry: 44000 - 1000.
        self.assertEqual(tp[0]["stopPrice"], "43000")

    def test_below_min_notional_testnet_ditolak(self):
        mesin, _ = self._mesin()
        with self.assertRaises(TestnetError):
            mesin.pasang_order(_sinyal_short(), qty=0.0001)  # notional $4,4

    def test_exit_terdeteksi_pnl_dan_cancel_sisa(self):
        mesin, klien = self._mesin()
        mesin.pasang_order(_sinyal_short(), qty=0.01)
        klien.posisi_ex = {"positionAmt": "-0.01", "entryPrice": "44000"}
        mesin.proses_candle(_candle(900000, 43900), atr=200)
        klien.posisi_ex = None  # SL terisi di exchange
        kejadian = mesin.proses_candle(_candle(1800000, 44600), atr=200)
        self.assertEqual(kejadian[0]["jenis"], "exit")
        self.assertEqual(kejadian[0]["alasan"], "stop_loss")
        self.assertAlmostEqual(mesin.ekuitas, 1012.5)

    def test_order_kedaluwarsa_dibatalkan(self):
        mesin, klien = self._mesin()
        mesin.pasang_order(_sinyal_short(), qty=0.01)
        kejadian = []
        for i in range(1, 6):
            hasil = mesin.proses_candle(
                _candle(i * 900000, 44300, high=44350, low=44250), atr=200)
            kejadian = hasil or kejadian
        self.assertEqual(kejadian[0]["jenis"], "order_batal")
        self.assertEqual(len(klien.order_dibatalkan), 1)
        self.assertIsNone(mesin.order)


if __name__ == "__main__":
    unittest.main()


class TestMuatEnvFile(unittest.TestCase):
    def test_muat_tanpa_menimpa(self):
        import tempfile
        from pathlib import Path

        from src.config import muat_env_file
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / ".env"
            path.write_text(
                "# komentar\nBINANCE_TESTNET_API_KEY=kunci-dari-file\n"
                "BINANCE_TESTNET_API_SECRET='rahasia'\n"
                "SUDAH_ADA=dari-file\n", encoding="utf-8")
            with mock.patch.dict(
                    os.environ, {"SUDAH_ADA": "dari-env"}, clear=True):
                self.assertEqual(muat_env_file(path), 2)
                self.assertEqual(os.environ["BINANCE_TESTNET_API_KEY"],
                                 "kunci-dari-file")
                self.assertEqual(os.environ["BINANCE_TESTNET_API_SECRET"],
                                 "rahasia")
                self.assertEqual(os.environ["SUDAH_ADA"], "dari-env")
