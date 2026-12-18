"""Server web dashboard bot (Python stdlib saja, tanpa dependensi baru).

Jalankan dari folder repo:
    python3 -m dashboard.server

Bind bawaan 127.0.0.1:8787 (config.yaml bagian `dashboard`, bisa ditimpa
env DASHBOARD_HOST/DASHBOARD_PORT atau flag --host/--port).

Keamanan:
- Bila env DASHBOARD_TOKEN terisi, semua endpoint /api/* wajib header
  X-Dashboard-Token yang sama. Halaman meminta token dan menyimpannya di
  sessionStorage browser.
- JANGAN expose dashboard ke internet publik tanpa token dan
  reverse-proxy HTTPS. Dashboard tidak pernah menampilkan/menyimpan
  API key exchange.
- Memilih mode live di dashboard TIDAK mengaktifkan trading sungguhan:
  bot tetap menolak live tanpa env LIVE_TRADING=true dan flag
  --i-understand-the-risk.
"""

from __future__ import annotations

import argparse
import hmac
import json
import os
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

from src.config import env, muat_config, muat_env_file

from .settings import baca_settings, settings_dari_config, simpan_settings
from .stats import hitung_stats

AKAR = Path(__file__).resolve().parent.parent
BERKAS_INDEX = Path(__file__).resolve().parent / "static" / "index.html"
MAKS_BODY = 64 * 1024


def _baca_jurnal(path: Path, maks_baris: int = 2000) -> list[dict]:
    if not path.exists():
        return []
    entri = []
    try:
        baris = path.read_text(encoding="utf-8", errors="replace") \
            .splitlines()[-maks_baris:]
    except OSError:
        return []
    for b in baris:
        try:
            data = json.loads(b)
        except json.JSONDecodeError:
            continue
        if isinstance(data, dict):
            entri.append(data)
    return entri


def status_bot(path_config: Path) -> dict:
    """Ringkasan status dari config + jurnal terakhir."""
    cfg = muat_config(path_config)
    path_jurnal = Path(cfg.jurnal_path)
    if not path_jurnal.is_absolute():
        path_jurnal = AKAR / path_jurnal
    jurnal = _baca_jurnal(path_jurnal)

    ekuitas = cfg.modal_awal
    posisi = None
    tren = sideways = funding = None
    for e in jurnal:
        jenis = e.get("jenis")
        if jenis == "filter_4h":
            tren = e.get("tren", tren)
            sideways = e.get("sideways", sideways)
        if isinstance(e.get("funding"), dict):
            funding = e["funding"]
        if e.get("tren"):
            tren = e["tren"]
        if e.get("sideways"):
            sideways = e["sideways"]
        if jenis == "entry":
            posisi = {
                "arah": e.get("arah"), "harga_entry": e.get("harga"),
                "qty": e.get("qty"), "stop": e.get("stop"),
                "target_tp": e.get("target_tp"),
                "waktu_wib": e.get("ts_wib"),
            }
        elif jenis == "exit":
            posisi = None
            if isinstance(e.get("ekuitas"), (int, float)):
                ekuitas = e["ekuitas"]

    return {
        "mode": cfg.mode,
        "simbol": cfg.simbol,
        "provider": cfg.market_data.provider,
        "ekuitas_paper_terakhir": ekuitas,
        "posisi_terbuka": posisi,
        "tren_terakhir": tren,
        "sideways_terakhir": sideways,
        "funding_terakhir": funding,
        "live_env_aktif": env("LIVE_TRADING") == "true",
        "peringatan_live": (
            "Mode live di dashboard saja tidak cukup: bot tetap menolak "
            "trading sungguhan tanpa env LIVE_TRADING=true dan flag "
            "--i-understand-the-risk."),
        "pengaturan": settings_dari_config(cfg),
        "jurnal_terakhir": jurnal[-20:],
    }


class HandlerDashboard(BaseHTTPRequestHandler):
    server_version = "DashboardBot/1.0"
    path_config: Path = AKAR / "config.yaml"

    # -- util -------------------------------------------------------------
    def _kirim(self, kode: int, body: bytes, tipe: str) -> None:
        self.send_response(kode)
        self.send_header("Content-Type", tipe)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def _json(self, kode: int, data: dict) -> None:
        self._kirim(kode, json.dumps(data, ensure_ascii=False).encode(),
                    "application/json; charset=utf-8")

    def _token_ok(self) -> bool:
        token = os.environ.get("DASHBOARD_TOKEN", "").strip()
        if not token:
            return True
        diberikan = self.headers.get("X-Dashboard-Token", "")
        return hmac.compare_digest(diberikan, token)

    def _wajib_token(self) -> bool:
        if self._token_ok():
            return True
        self._json(401, {"ok": False, "pesan":
                         "Token dashboard salah atau belum diisi."})
        return False

    def log_message(self, format, *args):  # noqa: A002 - nama stdlib
        pass  # jangan banjiri terminal; jurnal bot adalah catatan utama

    # -- endpoint ---------------------------------------------------------
    def do_GET(self):  # noqa: N802 - nama stdlib
        terurai = urlparse(self.path)
        path, query = terurai.path, parse_qs(terurai.query)
        if path in ("/", "/index.html", "/static/index.html"):
            if BERKAS_INDEX.exists():
                self._kirim(200, BERKAS_INDEX.read_bytes(),
                            "text/html; charset=utf-8")
            else:
                self._json(404, {"ok": False,
                                 "pesan": "Halaman dashboard tidak ditemukan."})
            return
        if path == "/api/status":
            if self._wajib_token():
                self._json(200, {"ok": True,
                                 "status": status_bot(self.path_config)})
            return
        if path == "/api/stats":
            if self._wajib_token():
                cfg = muat_config(self.path_config)
                path_jurnal = Path(cfg.jurnal_path)
                if not path_jurnal.is_absolute():
                    path_jurnal = AKAR / path_jurnal
                ambil = lambda k: (query.get(k) or [""])[0].strip()
                try:
                    stats = hitung_stats(
                        _baca_jurnal(path_jurnal, maks_baris=20000),
                        dari=ambil("dari"), sampai=ambil("sampai"),
                        simbol=ambil("simbol"), mode=ambil("mode"),
                        exit_=ambil("exit"),
                        simbol_bawaan=cfg.simbol, mode_bawaan=cfg.mode)
                except ValueError as e:
                    self._json(400, {"ok": False, "pesan": str(e)})
                    return
                self._json(200, {"ok": True, "stats": stats})
            return
        if path == "/api/settings":
            if self._wajib_token():
                self._json(200, {"ok": True,
                                 "settings": baca_settings(self.path_config)})
            return
        self._json(404, {"ok": False, "pesan": "Endpoint tidak dikenal."})

    def do_POST(self):  # noqa: N802 - nama stdlib
        if self.path != "/api/settings":
            self._json(404, {"ok": False, "pesan": "Endpoint tidak dikenal."})
            return
        if not self._wajib_token():
            return
        try:
            panjang = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            panjang = 0
        if panjang <= 0 or panjang > MAKS_BODY:
            self._json(400, {"ok": False,
                             "pesan": "Body permintaan tidak valid."})
            return
        try:
            data = json.loads(self.rfile.read(panjang).decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError):
            self._json(400, {"ok": False,
                             "pesan": "Body harus JSON yang valid."})
            return
        try:
            tersimpan = simpan_settings(self.path_config, data)
        except ValueError as e:
            self._json(400, {"ok": False, "pesan": str(e)})
            return
        except OSError as e:
            self._json(500, {"ok": False,
                             "pesan": f"Gagal menulis config: {e}"})
            return
        self._json(200, {
            "ok": True,
            "pesan": "Pengaturan tersimpan ke config.yaml (backup "
                     "config.yaml.bak). Berlaku pada siklus bot berikutnya; "
                     "bot yang sedang jalan perlu dimulai ulang untuk "
                     "memuatnya.",
            "settings": tersimpan,
        })


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Dashboard web bot")
    parser.add_argument("--config", default=str(AKAR / "config.yaml"))
    parser.add_argument("--host", default=None)
    parser.add_argument("--port", type=int, default=None)
    args = parser.parse_args(argv)
    muat_env_file(AKAR / ".env")
    cfg = muat_config(args.config)
    host = args.host or env("DASHBOARD_HOST") or cfg.dashboard.host
    port = args.port or int(env("DASHBOARD_PORT") or cfg.dashboard.port)
    HandlerDashboard.path_config = Path(args.config)

    server = ThreadingHTTPServer((host, port), HandlerDashboard)
    token_aktif = bool(os.environ.get("DASHBOARD_TOKEN", "").strip())
    print(f"Dashboard bot: http://{host}:{port} "
          f"(token {'aktif' if token_aktif else 'tidak aktif'})")
    if host not in ("127.0.0.1", "localhost", "::1") and not token_aktif:
        print("PERINGATAN: dashboard terikat di luar localhost tanpa "
              "token. Jangan expose ke internet publik tanpa token dan "
              "reverse-proxy HTTPS.")
    print("Ctrl+C untuk berhenti.")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nDihentikan pengguna.")
    finally:
        server.server_close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
