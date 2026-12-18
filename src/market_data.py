"""Data pasar publik (tanpa API key) dari provider terpilih.

Dua provider di belakang antarmuka yang sama:
- Hyperliquid (default): POST https://api.hyperliquid.xyz/info —
  candleSnapshot, metaAndAssetCtxs, fundingHistory, l2Book. Venue tempat
  strategi ini awalnya diuji. Funding settlement tiap 1 jam.
- Binance Futures: REST fapi.binance.com — klines, premiumIndex,
  fundingRate, openInterest(+hist), depth, globalLongShortAccountRatio.
  Catatan: API publik Binance bisa mengembalikan 451 (geo-block)
  tergantung lokasi mesin.
- Binance Futures TESTNET (binance_testnet): endpoint fapi yang sama di
  testnet.binancefuture.com (uang palsu). Endpoint futures/data/*
  (long/short ratio, histori OI) tidak tersedia di testnet -> flag log
  null.

Provider dipilih lewat config.yaml: market_data.provider.
Retry terbatas dengan backoff; gagal terus atau kena 429 ->
MarketDataError, pemanggil berhenti dengan pesan jelas.
"""

from __future__ import annotations

import threading
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass

import requests

from .indicators import Candle

BINANCE_BASE = "https://fapi.binance.com"
BINANCE_TESTNET_BASE = "https://testnet.binancefuture.com"
HYPERLIQUID_BASE = "https://api.hyperliquid.xyz/info"

INTERVAL_MS = {"15m": 15 * 60 * 1000, "1h": 3600 * 1000,
               "4h": 4 * 3600 * 1000}

TIMEOUT_DETIK = 10  # per request; retry terbatas tetap berlaku

# Session per thread: koneksi HTTP dipakai ulang (keep-alive) tanpa
# berbagi objek Session antar-thread.
_lokal = threading.local()


def _session() -> requests.Session:
    if not hasattr(_lokal, "session"):
        _lokal.session = requests.Session()
    return _lokal.session


def ambil_paralel(tugas: dict) -> dict:
    """Jalankan callable independen bersamaan, kembalikan {nama: hasil}.

    Error pertama (urutan dict) diteruskan apa adanya — termasuk
    MarketDataError 429 yang berarti berhenti. Tugas lain yang sudah
    terlanjur jalan dibiarkan selesai di latar belakang.
    """
    if len(tugas) <= 1:
        return {nama: fn() for nama, fn in tugas.items()}
    with ThreadPoolExecutor(max_workers=len(tugas)) as pool:
        futures = {nama: pool.submit(fn) for nama, fn in tugas.items()}
        return {nama: f.result() for nama, f in futures.items()}


class MarketDataError(RuntimeError):
    pass


@dataclass
class Funding:
    persen_per_periode: float      # funding berjalan, persen per settlement
    periode_jam: float             # jarak antar-settlement (jam)
    persen_per_4j: float           # normalisasi ekuivalen per 4 jam
    settlement_terakhir_persen: float
    settlement_sebelumnya_persen: float
    sumber: str = ""


def _klines_historis_dari(ambil_batch, interval: str,
                          hari: int) -> list[Candle]:
    """Paginasi mundur memakai fungsi batch(end_time_ms) -> list[Candle]."""
    per_hari = {"15m": 96, "1h": 24, "4h": 6}.get(interval, 96)
    target = hari * per_hari + 300  # ekstra untuk pemanasan indikator
    semua: list[Candle] = []
    end: int | None = None
    while len(semua) < target:
        batch = ambil_batch(end)
        if not batch:
            break
        baru = [c for c in batch if not semua or c.ts < semua[0].ts]
        if not baru:
            break
        semua = baru + semua
        end = batch[0].ts - 1
    unik = {c.ts: c for c in semua}
    return [unik[ts] for ts in sorted(unik)]


class BinanceProvider:
    """Provider Binance Futures (REST publik)."""

    nama = "binance"
    base_url = BINANCE_BASE
    label_sumber = "Binance Futures"

    def _get(self, path: str, params: dict | None = None,
             percobaan: int = 3):
        galat_terakhir: Exception | None = None
        for i in range(percobaan):
            try:
                r = _session().get(self.base_url + path,
                                   params=params or {},
                                   timeout=TIMEOUT_DETIK)
                if r.status_code == 429:
                    raise MarketDataError(
                        "rate limit Binance (429) — berhenti")
                if r.status_code == 451:
                    raise MarketDataError(
                        "Binance menolak dari lokasi ini (451 geo-block) — "
                        "ganti market_data.provider ke hyperliquid atau "
                        "binance_testnet di config.yaml")
                r.raise_for_status()
                return r.json()
            except MarketDataError:
                raise
            except Exception as e:  # jaringan / HTTP sementara
                galat_terakhir = e
                time.sleep(2 ** i)
        raise MarketDataError(f"gagal mengambil {path}: {galat_terakhir}")

    def klines(self, simbol: str, interval: str, limit: int = 500,
               end_time_ms: int | None = None) -> list[Candle]:
        """Candle terlama ke terbaru; yang terakhir bisa belum tutup."""
        params = {"symbol": simbol, "interval": interval, "limit": limit}
        if end_time_ms is not None:
            params["endTime"] = end_time_ms
        data = self._get("/fapi/v1/klines", params)
        return [Candle(ts=int(k[0]), open=float(k[1]), high=float(k[2]),
                       low=float(k[3]), close=float(k[4]),
                       volume=float(k[5])) for k in data]

    def klines_historis(self, simbol: str, interval: str,
                        hari: int) -> list[Candle]:
        return _klines_historis_dari(
            lambda end: self.klines(simbol, interval, limit=1500,
                                    end_time_ms=end),
            interval, hari)

    def funding(self, simbol: str) -> Funding:
        """Funding berjalan + periode settlement + dua settlement terakhir."""
        hasil = ambil_paralel({
            "premium": lambda: self._get("/fapi/v1/premiumIndex",
                                         {"symbol": simbol}),
            "riwayat": lambda: self._get("/fapi/v1/fundingRate",
                                         {"symbol": simbol, "limit": 5}),
        })
        premium, riwayat = hasil["premium"], hasil["riwayat"]
        rate_berjalan = float(premium["lastFundingRate"]) * 100.0
        if len(riwayat) < 2:
            raise MarketDataError("riwayat funding tidak cukup")
        riwayat.sort(key=lambda x: x["fundingTime"])
        terakhir, sebelumnya = riwayat[-1], riwayat[-2]
        periode_jam = (int(terakhir["fundingTime"])
                       - int(sebelumnya["fundingTime"])) / 3600000.0
        if periode_jam <= 0:
            periode_jam = 8.0
        return Funding(
            persen_per_periode=rate_berjalan,
            periode_jam=periode_jam,
            persen_per_4j=rate_berjalan * 4.0 / periode_jam,
            settlement_terakhir_persen=float(terakhir["fundingRate"]) * 100.0,
            settlement_sebelumnya_persen=(
                float(sebelumnya["fundingRate"]) * 100.0),
            sumber=f"{self.label_sumber} premiumIndex + fundingRate",
        )

    def funding_historis(self, simbol: str,
                         hari: int) -> list[tuple[int, float]]:
        """Riwayat settlement funding (ts_ms, persen) untuk backtest."""
        mulai = int((time.time() - hari * 86400) * 1000)
        data = self._get("/fapi/v1/fundingRate",
                         {"symbol": simbol, "startTime": mulai,
                          "limit": 1000})
        return sorted((int(d["fundingTime"]),
                       float(d["fundingRate"]) * 100.0) for d in data)

    def open_interest(self, simbol: str) -> float:
        data = self._get("/fapi/v1/openInterest", {"symbol": simbol})
        return float(data["openInterest"])

    def oi_change_persen(self, simbol: str,
                         periode: str = "1h") -> float | None:
        """Perubahan OI (%); None bila tidak tersedia. Flag log saja."""
        try:
            data = self._get("/futures/data/openInterestHist",
                             {"symbol": simbol, "period": periode,
                              "limit": 5})
            if len(data) < 2:
                return None
            awal = float(data[0]["sumOpenInterestValue"])
            akhir = float(data[-1]["sumOpenInterestValue"])
            return (akhir / awal - 1) * 100 if awal else None
        except Exception:
            return None

    def order_book_imbalance(self, simbol: str,
                             limit: int = 100) -> float | None:
        """(bid-ask)/(bid+ask) dari kedalaman order book. Flag log saja."""
        try:
            data = self._get("/fapi/v1/depth",
                             {"symbol": simbol, "limit": limit})
            bid = sum(float(q) for _, q in data.get("bids", []))
            ask = sum(float(q) for _, q in data.get("asks", []))
            return (bid - ask) / (bid + ask) if (bid + ask) > 0 else None
        except Exception:
            return None

    def long_short_ratio(self, simbol: str,
                         periode: str = "15m") -> float | None:
        """Rasio akun long/short global. Flag log saja."""
        try:
            data = self._get(
                "/futures/data/globalLongShortAccountRatio",
                {"symbol": simbol, "period": periode, "limit": 1})
            return float(data[-1]["longShortRatio"]) if data else None
        except Exception:
            return None


class BinanceTestnetProvider(BinanceProvider):
    """Binance Futures Testnet: data publik uang palsu.

    futures/data/* (globalLongShortAccountRatio, openInterestHist)
    mengembalikan 301 di testnet, jadi kedua flag log itu null.
    """

    nama = "binance_testnet"
    base_url = BINANCE_TESTNET_BASE
    label_sumber = "Binance Futures TESTNET"

    def oi_change_persen(self, simbol: str,
                         periode: str = "1h") -> float | None:
        return None

    def long_short_ratio(self, simbol: str,
                         periode: str = "15m") -> float | None:
        return None


def _coin_hyperliquid(simbol: str) -> str:
    """BTCUSDT -> BTC (nama coin Hyperliquid tanpa suffix quote)."""
    s = simbol.upper()
    for suffix in ("USDT", "USDC", "USD"):
        if s.endswith(suffix) and len(s) > len(suffix):
            return s[:-len(suffix)]
    return s


def _parse_candle_hyperliquid(k: dict) -> Candle:
    return Candle(ts=int(k["t"]), open=float(k["o"]), high=float(k["h"]),
                  low=float(k["l"]), close=float(k["c"]),
                  volume=float(k["v"]))


class HyperliquidProvider:
    """Provider Hyperliquid (API info publik, tanpa key).

    Funding settlement tiap 1 jam; ekuivalen per-4j = rate per jam x 4,
    dipakai untuk gerbang funding +/-0,05%/4j. Long/short ratio dan
    perubahan OI historis tidak tersedia di API publik Hyperliquid ->
    flag log null (bukan gerbang entry).
    """

    nama = "hyperliquid"

    def __init__(self):
        # metaAndAssetCtxs dipakai funding() dan open_interest() dalam
        # siklus yang sama; cache singkat menghindari request dobel.
        self._ctx_cache: tuple[float, object] | None = None
        self._ctx_lock = threading.Lock()

    def _post(self, payload: dict, percobaan: int = 3):
        galat_terakhir: Exception | None = None
        for i in range(percobaan):
            try:
                r = _session().post(HYPERLIQUID_BASE, json=payload,
                                    timeout=TIMEOUT_DETIK)
                if r.status_code == 429:
                    raise MarketDataError(
                        "rate limit Hyperliquid (429) — berhenti")
                r.raise_for_status()
                return r.json()
            except MarketDataError:
                raise
            except Exception as e:  # jaringan / HTTP sementara
                galat_terakhir = e
                time.sleep(2 ** i)
        raise MarketDataError(
            f"gagal mengambil {payload.get('type')}: {galat_terakhir}")

    def klines(self, simbol: str, interval: str, limit: int = 500,
               end_time_ms: int | None = None) -> list[Candle]:
        """Candle terlama ke terbaru; yang terakhir bisa belum tutup."""
        if interval not in INTERVAL_MS:
            raise MarketDataError(f"interval tidak didukung: {interval}")
        end = end_time_ms or int(time.time() * 1000)
        start = end - limit * INTERVAL_MS[interval]
        data = self._post({"type": "candleSnapshot", "req": {
            "coin": _coin_hyperliquid(simbol), "interval": interval,
            "startTime": start, "endTime": end}})
        candles = [_parse_candle_hyperliquid(k) for k in data]
        candles.sort(key=lambda c: c.ts)
        return candles[-limit:]

    def klines_historis(self, simbol: str, interval: str,
                        hari: int) -> list[Candle]:
        # candleSnapshot maks ~5000 candle per permintaan.
        return _klines_historis_dari(
            lambda end: self.klines(simbol, interval, limit=5000,
                                    end_time_ms=end),
            interval, hari)

    def _asset_ctx(self, simbol: str) -> dict:
        with self._ctx_lock:
            if self._ctx_cache and time.time() - self._ctx_cache[0] < 20:
                meta, ctxs = self._ctx_cache[1]
            else:
                meta, ctxs = self._post({"type": "metaAndAssetCtxs"})
                self._ctx_cache = (time.time(), (meta, ctxs))
        coin = _coin_hyperliquid(simbol)
        for i, aset in enumerate(meta.get("universe", [])):
            if aset.get("name") == coin:
                return ctxs[i]
        raise MarketDataError(f"coin {coin} tidak ada di Hyperliquid")

    def funding(self, simbol: str) -> Funding:
        """Funding berjalan (per jam) + dua settlement terakhir."""
        hasil = ambil_paralel({
            "ctx": lambda: self._asset_ctx(simbol),
            "riwayat": lambda: self.funding_historis(simbol, hari=2),
        })
        ctx, riwayat = hasil["ctx"], hasil["riwayat"]
        rate_berjalan = float(ctx["funding"]) * 100.0  # persen per 1 jam
        if len(riwayat) < 2:
            raise MarketDataError("riwayat funding tidak cukup")
        return Funding(
            persen_per_periode=rate_berjalan,
            periode_jam=1.0,
            persen_per_4j=rate_berjalan * 4.0,
            settlement_terakhir_persen=riwayat[-1][1],
            settlement_sebelumnya_persen=riwayat[-2][1],
            sumber="Hyperliquid metaAndAssetCtxs + fundingHistory "
                   "(settlement per 1 jam)",
        )

    def funding_historis(self, simbol: str,
                         hari: int) -> list[tuple[int, float]]:
        """Riwayat settlement funding per jam (ts_ms, persen)."""
        mulai = int((time.time() - hari * 86400) * 1000)
        data = self._post({"type": "fundingHistory",
                           "coin": _coin_hyperliquid(simbol),
                           "startTime": mulai})
        return sorted((int(d["time"]),
                       float(d["fundingRate"]) * 100.0) for d in data)

    def open_interest(self, simbol: str) -> float:
        return float(self._asset_ctx(simbol)["openInterest"])

    def oi_change_persen(self, simbol: str,
                         periode: str = "1h") -> float | None:
        # API publik Hyperliquid tidak menyediakan histori OI.
        return None

    def order_book_imbalance(self, simbol: str,
                             limit: int = 100) -> float | None:
        """(bid-ask)/(bid+ask) dari l2Book. Flag log saja."""
        try:
            data = self._post({"type": "l2Book",
                               "coin": _coin_hyperliquid(simbol)})
            bids, asks = data["levels"][0], data["levels"][1]
            bid = sum(float(x["sz"]) for x in bids[:limit])
            ask = sum(float(x["sz"]) for x in asks[:limit])
            return (bid - ask) / (bid + ask) if (bid + ask) > 0 else None
        except Exception:
            return None

    def long_short_ratio(self, simbol: str,
                         periode: str = "15m") -> float | None:
        # Hyperliquid tidak menyediakan long/short ratio publik.
        return None


_PROVIDER = {"hyperliquid": HyperliquidProvider,
             "binance": BinanceProvider,
             "binance_testnet": BinanceTestnetProvider}


def buat_provider(nama: str):
    """Buat provider dari nama config; nama tak dikenal -> error jelas."""
    kelas = _PROVIDER.get((nama or "").strip().lower())
    if kelas is None:
        raise MarketDataError(
            f"market_data.provider tidak dikenal: {nama!r} "
            "(pilih hyperliquid, binance, atau binance_testnet)")
    return kelas()
