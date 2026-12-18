"""Unit test statistik dashboard + modal_awal manual + endpoint /api/stats.

Jalankan: python3 -m unittest discover tests
"""

import json
import sys
import tempfile
import threading
import unittest
import urllib.request
from http.server import ThreadingHTTPServer
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from dashboard.server import HandlerDashboard
from dashboard.settings import baca_settings, simpan_settings, validasi_settings
from dashboard.stats import hitung_stats


def exit_(tgl, pnl, alasan="stop_loss", simbol="BTCUSDT", mode="testnet"):
    return {"jenis": "exit", "ts_utc": f"{tgl}T01:00:00Z",
            "ts_wib": f"{tgl} 08:00 WIB", "pnl_bersih": pnl,
            "alasan": alasan, "simbol": simbol, "mode": mode}


JURNAL = [
    exit_("2026-12-16", 10.0, "trailing_stop"),
    exit_("2026-12-16", -4.0),
    exit_("2026-12-17", -2.0),
    exit_("2026-12-17", -1.0),
    exit_("2026-12-18", 6.0, "take_profit_manual"),
    exit_("2026-12-18", 3.0, "trailing_stop"),
    {"jenis": "order_batal", "ts_utc": "2026-12-18T02:00:00Z",
     "simbol": "BTCUSDT", "mode": "testnet", "alasan": "kedaluwarsa"},
    {"jenis": "sinyal_ditolak", "ts_utc": "2026-12-18T03:00:00Z"},
]


class TestStats(unittest.TestCase):
    def test_agregat_dasar(self):
        s = hitung_stats(JURNAL)
        self.assertEqual(s["selesai"], 6)
        self.assertEqual(s["dibatalkan"], 1)
        self.assertEqual(s["total_trades"], 7)
        self.assertEqual(s["timeout"], 0)
        self.assertEqual((s["menang"], s["kalah"]), (3, 3))
        self.assertAlmostEqual(s["win_rate_persen"], 50.0)
        self.assertAlmostEqual(s["net_pnl"], 12.0)
        self.assertAlmostEqual(s["gross_profit"], 19.0)
        self.assertAlmostEqual(s["gross_loss"], -7.0)
        self.assertAlmostEqual(s["profit_factor"], 19.0 / 7.0)
        self.assertAlmostEqual(s["avg_win"], 19.0 / 3)
        self.assertAlmostEqual(s["avg_loss"], -7.0 / 3)
        self.assertEqual(s["streak_kini"], 2)
        self.assertEqual(s["streak_maks_menang"], 2)
        self.assertEqual(s["streak_maks_kalah"], -3)
        self.assertEqual([t["kumulatif"] for t in s["ekuitas_kumulatif"]],
                         [10.0, 6.0, 4.0, 3.0, 9.0, 12.0])
        self.assertEqual(s["pnl_per_trade"],
                         [10.0, -4.0, -2.0, -1.0, 6.0, 3.0])

    def test_jurnal_kosong_nol_bukan_error(self):
        s = hitung_stats([])
        self.assertEqual(s["total_trades"], 0)
        self.assertEqual(s["win_rate_persen"], 0.0)
        self.assertIsNone(s["profit_factor"])
        self.assertTrue(s["pesan"])

    def test_filter_tanggal(self):
        s = hitung_stats(JURNAL, dari="2026-12-17", sampai="2026-12-17")
        self.assertEqual(s["selesai"], 2)
        self.assertAlmostEqual(s["net_pnl"], -3.0)
        self.assertEqual(s["streak_kini"], -2)

    def test_filter_mode_simbol_exit(self):
        jurnal = JURNAL + [exit_("2026-12-18", 100.0, simbol="ETHUSDT",
                                 mode="dry_run")]
        self.assertEqual(hitung_stats(jurnal, mode="dry_run")["selesai"], 1)
        self.assertEqual(hitung_stats(jurnal, simbol="ethusdt")["selesai"], 1)
        s = hitung_stats(jurnal, exit_="trailing_stop")
        self.assertEqual(s["selesai"], 2)
        self.assertEqual(s["dibatalkan"], 0)

    def test_entri_lama_tanpa_simbol_mode_pakai_bawaan(self):
        lama = [{"jenis": "exit", "ts_utc": "2026-12-18T01:00:00Z",
                 "pnl_bersih": 5.0, "alasan": "stop_loss"}]
        s = hitung_stats(lama, simbol="BTCUSDT", mode="testnet",
                         simbol_bawaan="BTCUSDT", mode_bawaan="testnet")
        self.assertEqual(s["selesai"], 1)
        s = hitung_stats(lama, simbol="ETHUSDT",
                         simbol_bawaan="BTCUSDT")
        self.assertEqual(s["selesai"], 0)

    def test_tanggal_filter_salah_ditolak(self):
        with self.assertRaises(ValueError):
            hitung_stats(JURNAL, dari="18-12-2026")


class TestModalAwal(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.path = Path(self.tmp.name) / "config.yaml"
        self.path.write_text(
            "mode: testnet\nsimbol: BTCUSDT\nmodal_awal: 50.0  # komentar\n",
            encoding="utf-8")

    def tearDown(self):
        self.tmp.cleanup()

    def test_simpan_modal_1000_komentar_utuh(self):
        tersimpan = simpan_settings(self.path, {"modal_awal": 1000})
        self.assertEqual(tersimpan["modal_awal"], 1000.0)
        self.assertEqual(baca_settings(self.path)["modal_awal"], 1000.0)
        self.assertIn("# komentar", self.path.read_text(encoding="utf-8"))

    def test_modal_di_luar_batas_ditolak(self):
        saat_ini = baca_settings(self.path)
        for nilai in (5, 100001, "seribu", True):
            with self.assertRaises(ValueError):
                validasi_settings({"modal_awal": nilai}, saat_ini)


class TestEndpointStats(unittest.TestCase):
    def test_stats_dan_settings_via_http(self):
        with tempfile.TemporaryDirectory() as tmp:
            akar = Path(tmp)
            (akar / "logs").mkdir()
            (akar / "logs" / "journal.jsonl").write_text(
                "\n".join(json.dumps(e) for e in JURNAL) + "\n",
                encoding="utf-8")
            config = akar / "config.yaml"
            config.write_text(
                "mode: testnet\nsimbol: BTCUSDT\nmodal_awal: 50.0\n"
                "jurnal:\n  path: logs/journal.jsonl\n", encoding="utf-8")
            import dashboard.server as server_mod
            akar_lama, config_lama = server_mod.AKAR, \
                HandlerDashboard.path_config
            server_mod.AKAR = akar
            HandlerDashboard.path_config = config
            httpd = ThreadingHTTPServer(("127.0.0.1", 0), HandlerDashboard)
            utas = threading.Thread(target=httpd.serve_forever, daemon=True)
            utas.start()
            try:
                port = httpd.server_address[1]
                with urllib.request.urlopen(
                        f"http://127.0.0.1:{port}/api/stats?mode=testnet",
                        timeout=5) as r:
                    data = json.loads(r.read())
                self.assertTrue(data["ok"])
                self.assertEqual(data["stats"]["selesai"], 6)
                with urllib.request.urlopen(
                        f"http://127.0.0.1:{port}/", timeout=5) as r:
                    html = r.read().decode()
                self.assertIn("Modal awal manual", html)
                self.assertIn("Equity Curve", html)
            finally:
                httpd.shutdown()
                httpd.server_close()
                server_mod.AKAR = akar_lama
                HandlerDashboard.path_config = config_lama


if __name__ == "__main__":
    unittest.main()
