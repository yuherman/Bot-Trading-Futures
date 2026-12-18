"""Pengaturan dashboard: baca, validasi, dan simpan ke config.yaml.

Dashboard hanya boleh mengubah daftar pengaturan di bawah ini. Nilai di
luar batas wajar ditolak dengan pesan Bahasa Indonesia. Penyimpanan
mempertahankan komentar config.yaml (penggantian baris per kunci) dan
membuat backup config.yaml.bak sebelum menulis.
"""

from __future__ import annotations

import os
import re
import shutil
from pathlib import Path

from src.config import Config, muat_config

# Batas wajar tiap pengaturan numerik: (minimum, maksimum, label).
BATAS = {
    "modal_awal": (10.0, 100000.0, "Modal awal (testnet/paper)"),
    "leverage_maks": (1.0, 20.0, "Leverage maks"),
    "risiko_persen_per_trade": (0.05, 2.0, "Risiko per trade (%)"),
    "tp_r_multiple": (0.5, 10.0, "TP manual (R)"),
    "sl_pengali_atr": (0.5, 5.0, "SL manual (x ATR)"),
    "trailing_aktivasi_r": (0.5, 5.0, "Trailing aktivasi (R)"),
    "cooldown_jam": (0.0, 24.0, "Cooldown setelah rugi (jam)"),
}

PILIHAN = {
    "mode": ("dry_run", "testnet", "live"),
    "tp_mode": ("auto", "manual"),
    "sl_mode": ("auto", "manual"),
    "provider": ("hyperliquid", "binance", "binance_testnet"),
}

KUNCI = tuple(PILIHAN) + tuple(BATAS) + ("simbol",)


def settings_dari_config(cfg: Config) -> dict:
    """Ubah Config menjadi dict datar untuk dashboard/API."""
    return {
        "mode": cfg.mode if cfg.mode in PILIHAN["mode"] else "dry_run",
        "modal_awal": cfg.modal_awal,
        "simbol": cfg.simbol,
        "provider": cfg.market_data.provider,
        "leverage_maks": cfg.risiko.leverage_maks,
        "risiko_persen_per_trade": cfg.risiko.persen_per_trade,
        "tp_mode": "manual" if cfg.tp_manual.aktif else "auto",
        "tp_r_multiple": cfg.tp_manual.r_multiple,
        "sl_mode": "manual" if cfg.sl_manual.aktif else "auto",
        "sl_pengali_atr": cfg.sl_manual.pengali_atr,
        "trailing_aktivasi_r": cfg.stop.trailing_aktivasi_r,
        "cooldown_jam": cfg.risiko.cooldown_setelah_rugi_jam,
    }


def baca_settings(path_config: str | Path) -> dict:
    return settings_dari_config(muat_config(path_config))


def validasi_settings(data, saat_ini: dict) -> dict:
    """Gabungkan `data` ke pengaturan saat ini lalu validasi semuanya.

    Mengembalikan dict bersih; melempar ValueError berpesan Bahasa
    Indonesia bila ada nilai yang tidak wajar.
    """
    if not isinstance(data, dict):
        raise ValueError("Data pengaturan harus berupa objek JSON.")
    asing = set(data) - set(KUNCI)
    if asing:
        raise ValueError(
            "Pengaturan tidak dikenal: " + ", ".join(sorted(asing)) + ".")
    hasil = dict(saat_ini)
    hasil.update(data)
    # Kunci numerik yang belum ada (config lama) memakai nilai bawaan
    # strategi, bukan error.
    bawaan = {"modal_awal": 50.0, "leverage_maks": 5.0,
              "risiko_persen_per_trade": 0.25, "tp_r_multiple": 2.0,
              "sl_pengali_atr": 1.5, "trailing_aktivasi_r": 2.0,
              "cooldown_jam": 2.0}
    for kunci, nilai in bawaan.items():
        hasil.setdefault(kunci, nilai)

    for kunci, pilihan in PILIHAN.items():
        nilai = hasil.get(kunci)
        if not isinstance(nilai, str) or nilai.lower() not in pilihan:
            raise ValueError(
                f"{kunci} harus salah satu dari: {', '.join(pilihan)}.")
        hasil[kunci] = nilai.lower()

    simbol = hasil.get("simbol")
    if not isinstance(simbol, str) or not re.fullmatch(
            r"[A-Za-z0-9]{3,20}", simbol.strip()):
        raise ValueError(
            "Simbol harus 3-20 karakter huruf/angka, misalnya BTCUSDT.")
    hasil["simbol"] = simbol.strip().upper()

    for kunci, (minimum, maksimum, label) in BATAS.items():
        nilai = hasil.get(kunci)
        # bool adalah subclass int di Python; tolak eksplisit.
        if isinstance(nilai, bool) or not isinstance(nilai, (int, float)):
            raise ValueError(f"{label} harus berupa angka.")
        nilai = float(nilai)
        if nilai != nilai or nilai in (float("inf"), float("-inf")):
            raise ValueError(f"{label} harus berupa angka yang valid.")
        if not minimum <= nilai <= maksimum:
            raise ValueError(
                f"{label} harus antara {minimum:g} dan {maksimum:g} "
                f"(diterima: {nilai:g}).")
        hasil[kunci] = nilai
    return hasil


# Pemetaan pengaturan datar -> (seksi YAML atau None, kunci YAML, format).
_PETA_YAML = {
    "mode": (None, "mode"),
    "modal_awal": (None, "modal_awal"),
    "simbol": (None, "simbol"),
    "provider": ("market_data", "provider"),
    "leverage_maks": ("risiko", "leverage_maks"),
    "risiko_persen_per_trade": ("risiko", "persen_per_trade"),
    "tp_r_multiple": ("tp_manual", "r_multiple"),
    "sl_pengali_atr": ("sl_manual", "pengali_atr"),
    "trailing_aktivasi_r": ("stop", "trailing_aktivasi_r"),
    "cooldown_jam": ("risiko", "cooldown_setelah_rugi_jam"),
}


def _format_nilai(nilai) -> str:
    if isinstance(nilai, bool):
        return "true" if nilai else "false"
    if isinstance(nilai, float):
        return repr(nilai)
    return str(nilai)


def _perbarui_baris_yaml(teks: str, seksi: str | None, kunci: str,
                         nilai) -> str:
    """Ganti nilai satu kunci YAML, pertahankan komentar sebaris."""
    baris = teks.splitlines()
    pola_kunci = re.compile(
        r"^(\s*)" + re.escape(kunci) + r"\s*:\s*[^#\n]*?(#[^\n]*)?$")
    if seksi is None:
        for i, b in enumerate(baris):
            m = pola_kunci.match(b)
            if m and m.group(1) == "":
                komentar = f"  {m.group(2)}" if m.group(2) else ""
                baris[i] = f"{kunci}: {_format_nilai(nilai)}{komentar}"
                return "\n".join(baris) + "\n"
        baris.insert(0, f"{kunci}: {_format_nilai(nilai)}")
        return "\n".join(baris) + "\n"

    pola_seksi = re.compile(r"^" + re.escape(seksi) + r"\s*:\s*(#.*)?$")
    awal = None
    for i, b in enumerate(baris):
        if pola_seksi.match(b):
            awal = i
            break
    if awal is None:
        if baris and baris[-1].strip():
            baris.append("")
        baris.append(f"{seksi}:")
        baris.append(f"  {kunci}: {_format_nilai(nilai)}")
        return "\n".join(baris) + "\n"
    akhir = len(baris)
    for i in range(awal + 1, len(baris)):
        if baris[i] and not baris[i][0].isspace() and \
                not baris[i].startswith("#"):
            akhir = i
            break
    for i in range(awal + 1, akhir):
        m = pola_kunci.match(baris[i])
        if m and m.group(1):
            komentar = f"  {m.group(2)}" if m.group(2) else ""
            baris[i] = f"{m.group(1)}{kunci}: {_format_nilai(nilai)}{komentar}"
            return "\n".join(baris) + "\n"
    baris.insert(awal + 1, f"  {kunci}: {_format_nilai(nilai)}")
    return "\n".join(baris) + "\n"


def simpan_settings(path_config: str | Path, settings: dict) -> dict:
    """Validasi lalu tulis settings ke config.yaml (+ backup .bak).

    Mengembalikan settings bersih yang tersimpan. Perubahan berlaku pada
    siklus bot berikutnya (bot membaca config saat mulai/siklus baru).
    """
    path = Path(path_config)
    bersih = validasi_settings(settings, baca_settings(path))
    teks = path.read_text(encoding="utf-8") if path.exists() else ""
    for kunci, (seksi, kunci_yaml) in _PETA_YAML.items():
        teks = _perbarui_baris_yaml(teks, seksi, kunci_yaml, bersih[kunci])
    teks = _perbarui_baris_yaml(
        teks, "tp_manual", "aktif", bersih["tp_mode"] == "manual")
    teks = _perbarui_baris_yaml(
        teks, "sl_manual", "aktif", bersih["sl_mode"] == "manual")

    if path.exists():
        shutil.copyfile(path, path.with_suffix(path.suffix + ".bak"))
    path.parent.mkdir(parents=True, exist_ok=True)
    sementara = path.with_suffix(path.suffix + ".tmp")
    sementara.write_text(teks, encoding="utf-8")
    os.replace(sementara, path)
    return bersih
