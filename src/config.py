"""Memuat config.yaml menjadi dataclass bertipe.

Nilai default di sini sama dengan config.yaml; file YAML menimpanya.
Rahasia tidak pernah dibaca dari YAML — hanya dari variabel lingkungan.
"""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path

import yaml


@dataclass
class TrenCfg:
    ema_cepat: int = 20
    ema_lambat: int = 50
    ema_panjang: int = 200


@dataclass
class SidewaysCfg:
    jarak_ema_maks_atr: float = 0.30
    slope_ema_maks_atr: float = 0.15
    lintasan_min: int = 3
    candle_konfirmasi: int = 2


@dataclass
class EntryCfg:
    atr_periode: int = 14
    jendela_pullback: int = 6
    buffer_atr: float = 0.05
    kedaluwarsa_candle: int = 3
    konfirmasi_long: bool = True


@dataclass
class StopCfg:
    buffer_swing_atr: float = 0.5
    trailing_aktivasi_r: float = 2.0
    trailing_jarak_atr: float = 0.5


@dataclass
class FundingCfg:
    ambang_persen_per_4j: float = 0.05


@dataclass
class RisikoCfg:
    persen_per_trade: float = 0.25
    maks_posisi_per_simbol: int = 1
    batas_rugi_harian_persen: float = 1.0
    leverage_maks: float = 5.0
    notional_minimum: float = 10.0
    cooldown_setelah_rugi_jam: float = 2.0


@dataclass
class BiayaCfg:
    fee_taker_bps: float = 5.0
    slippage_bps: float = 5.0


@dataclass
class MarketDataCfg:
    provider: str = "hyperliquid"  # hyperliquid | binance | binance_testnet


@dataclass
class TpManualCfg:
    aktif: bool = False
    r_multiple: float = 2.0


@dataclass
class SlManualCfg:
    aktif: bool = False
    pengali_atr: float = 1.5


@dataclass
class DashboardCfg:
    host: str = "127.0.0.1"
    port: int = 8787


@dataclass
class Config:
    mode: str = "dry_run"  # dry_run | testnet | live (live terkunci)
    simbol: str = "BTCUSDT"
    modal_awal: float = 50.0
    market_data: MarketDataCfg = field(default_factory=MarketDataCfg)
    tren: TrenCfg = field(default_factory=TrenCfg)
    sideways: SidewaysCfg = field(default_factory=SidewaysCfg)
    entry: EntryCfg = field(default_factory=EntryCfg)
    stop: StopCfg = field(default_factory=StopCfg)
    funding: FundingCfg = field(default_factory=FundingCfg)
    risiko: RisikoCfg = field(default_factory=RisikoCfg)
    biaya: BiayaCfg = field(default_factory=BiayaCfg)
    tp_manual: TpManualCfg = field(default_factory=TpManualCfg)
    sl_manual: SlManualCfg = field(default_factory=SlManualCfg)
    dashboard: DashboardCfg = field(default_factory=DashboardCfg)
    jurnal_path: str = "logs/journal.jsonl"


def _isi(dataclass_obj, data: dict) -> None:
    for kunci, nilai in (data or {}).items():
        if hasattr(dataclass_obj, kunci):
            setattr(dataclass_obj, kunci, nilai)


def muat_config(path: str | Path = "config.yaml") -> Config:
    """Baca config.yaml; file tidak ada -> pakai default."""
    cfg = Config()
    p = Path(path)
    if not p.exists():
        return cfg
    data = yaml.safe_load(p.read_text(encoding="utf-8")) or {}
    cfg.mode = str(data.get("mode", cfg.mode)).lower()
    cfg.simbol = data.get("simbol", cfg.simbol)
    cfg.modal_awal = float(data.get("modal_awal", cfg.modal_awal))
    _isi(cfg.market_data, data.get("market_data"))
    _isi(cfg.tren, data.get("tren"))
    _isi(cfg.sideways, data.get("sideways"))
    _isi(cfg.entry, data.get("entry"))
    _isi(cfg.stop, data.get("stop"))
    _isi(cfg.funding, data.get("funding"))
    _isi(cfg.risiko, data.get("risiko"))
    _isi(cfg.biaya, data.get("biaya"))
    _isi(cfg.tp_manual, data.get("tp_manual"))
    _isi(cfg.sl_manual, data.get("sl_manual"))
    _isi(cfg.dashboard, data.get("dashboard"))
    cfg.jurnal_path = (data.get("jurnal") or {}).get("path", cfg.jurnal_path)
    return cfg


def env(nama: str) -> str:
    """Ambil variabel lingkungan (rahasia hanya dari sini)."""
    return os.environ.get(nama, "").strip()


def muat_env_file(path: str | Path = ".env") -> int:
    """Muat KEY=VALUE dari .env ke os.environ (stdlib, tanpa dotenv).

    Variabel yang sudah ada di environment tidak ditimpa. Baris kosong
    dan komentar (#) dilewati; tanda kutip sepasang di nilai dilepas.
    Mengembalikan jumlah variabel yang dimuat.
    """
    p = Path(path)
    if not p.exists():
        return 0
    dimuat = 0
    for baris in p.read_text(encoding="utf-8").splitlines():
        baris = baris.strip()
        if not baris or baris.startswith("#") or "=" not in baris:
            continue
        kunci, nilai = baris.split("=", 1)
        kunci, nilai = kunci.strip(), nilai.strip()
        if len(nilai) >= 2 and nilai[0] == nilai[-1] and nilai[0] in "\"'":
            nilai = nilai[1:-1]
        if kunci and kunci not in os.environ:
            os.environ[kunci] = nilai
            dimuat += 1
    return dimuat
