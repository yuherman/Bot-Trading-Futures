"""Eksekutor Binance Futures TESTNET (uang palsu, order sungguhan).

Base URL testnet di-hardcode: mode ini secara fisik tidak bisa menyentuh
mainnet. Kunci hanya dari env BINANCE_TESTNET_API_KEY /
BINANCE_TESTNET_API_SECRET — kunci live TIDAK boleh dipakai di sini
(testnet punya kunci sendiri, dibuat di testnet.binancefuture.com).

Pilihan entry: STOP_MARKET dipasang ke exchange begitu sinyal diterima
(SHORT) atau setelah konfirmasi L1 (LONG), stopPrice = harga trigger
strategi. Expiry 3 candle / invalidasi / filter sideways = cancel order.
SL = STOP_MARKET reduceOnly, TP manual = TAKE_PROFIT_MARKET reduceOnly.
Trailing dikelola lokal per candle 15m tertutup (aturan T2 sama seperti
paper): bila stop ratchet bergerak, SL lama di-cancel dan dipasang ulang.

Rekonsiliasi tiap siklus: posisi & order di exchange adalah kebenaran.
Semua order dijurnal (order id, status, fill). Error API dicatat dengan
kode+pesan exchange dan menghentikan entry baru siklus itu; 429 berhenti.
"""

from __future__ import annotations

import hashlib
import hmac
import math
import time
from dataclasses import dataclass, field
from urllib.parse import urlencode

import requests

from .config import Config, env
from .indicators import Candle
from .paper import Posisi, TradeSelesai
from .strategy import Sinyal

TESTNET_BASE = "https://testnet.binancefuture.com"

PESAN_TANPA_KUNCI = (
    "Kunci Binance Futures TESTNET belum ada. Cara mendapatkannya: "
    "buka https://testnet.binancefuture.com, login (bisa dengan akun "
    "GitHub), buat API key di sana, lalu isi BINANCE_TESTNET_API_KEY "
    "dan BINANCE_TESTNET_API_SECRET di file .env (salin dari "
    ".env.example). Kunci testnet berbeda dari kunci live — jangan "
    "pakai kunci live di sini, dan jangan tempel kunci di chat.")


class TestnetError(RuntimeError):
    def __init__(self, pesan: str, kode: int | None = None):
        super().__init__(pesan)
        self.kode = kode


def tandatangan(secret: str, query: str) -> str:
    """HMAC-SHA256 hex atas query string (skema Binance)."""
    return hmac.new(secret.encode(), query.encode(),
                    hashlib.sha256).hexdigest()


def _fmt(angka: float) -> str:
    return f"{angka:.8f}".rstrip("0").rstrip(".") or "0"


def bulatkan_ke_step(nilai: float, step: float) -> float:
    """Bulatkan ke bawah ke kelipatan step (qty/harga exchange)."""
    if step <= 0:
        return nilai
    return math.floor(nilai / step + 1e-9) * step


# -- pemetaan order (murni, mudah diuji) -----------------------------------

def params_entry(simbol: str, arah: str, qty: float,
                 trigger: float) -> dict:
    return {"symbol": simbol,
            "side": "BUY" if arah == "LONG" else "SELL",
            "type": "STOP_MARKET",
            "quantity": _fmt(qty),
            "stopPrice": _fmt(trigger),
            "workingType": "CONTRACT_PRICE",
            "newOrderRespType": "RESULT"}


def params_sl(simbol: str, arah: str, qty: float, stop: float) -> dict:
    return {"symbol": simbol,
            "side": "SELL" if arah == "LONG" else "BUY",
            "type": "STOP_MARKET",
            "quantity": _fmt(qty),
            "stopPrice": _fmt(stop),
            "reduceOnly": "true",
            "workingType": "CONTRACT_PRICE",
            "newOrderRespType": "RESULT"}


def params_tp(simbol: str, arah: str, qty: float, target: float) -> dict:
    return {"symbol": simbol,
            "side": "SELL" if arah == "LONG" else "BUY",
            "type": "TAKE_PROFIT_MARKET",
            "quantity": _fmt(qty),
            "stopPrice": _fmt(target),
            "reduceOnly": "true",
            "workingType": "CONTRACT_PRICE",
            "newOrderRespType": "RESULT"}


class KlienTestnet:
    """REST bertandatangan ke Binance Futures Testnet saja."""

    def __init__(self, api_key: str, api_secret: str,
                 http=None, jurnal=None):
        if not api_key or not api_secret:
            raise TestnetError(PESAN_TANPA_KUNCI)
        self._key = api_key
        self._secret = api_secret
        self._http = http or requests
        self.jurnal = jurnal
        self._filter_cache: dict[str, dict] = {}

    @classmethod
    def dari_env(cls, jurnal=None) -> "KlienTestnet":
        return cls(env("BINANCE_TESTNET_API_KEY"),
                   env("BINANCE_TESTNET_API_SECRET"), jurnal=jurnal)

    # -- transport ---------------------------------------------------------
    def _request(self, method: str, path: str, params: dict | None = None,
                 signed: bool = True):
        params = dict(params or {})
        if signed:
            params["recvWindow"] = 5000
            params["timestamp"] = int(time.time() * 1000)
            query = urlencode(params)
            params["signature"] = tandatangan(self._secret, query)
        headers = {"X-MBX-APIKEY": self._key}
        url = TESTNET_BASE + path
        try:
            if method == "GET":
                r = self._http.get(url, params=params, headers=headers,
                                   timeout=15)
            elif method == "POST":
                r = self._http.post(url, params=params, headers=headers,
                                    timeout=15)
            elif method == "DELETE":
                r = self._http.delete(url, params=params, headers=headers,
                                      timeout=15)
            else:  # pragma: no cover
                raise ValueError(method)
        except TestnetError:
            raise
        except Exception as e:
            raise TestnetError(f"jaringan testnet gagal ({path}): {e}")
        if r.status_code == 429:
            raise TestnetError(
                "rate limit Binance Testnet (429) — berhenti", kode=429)
        try:
            data = r.json()
        except Exception:
            data = None
        if r.status_code >= 400 or (isinstance(data, dict)
                                    and data.get("code") not in (None, 200)):
            kode = data.get("code") if isinstance(data, dict) else None
            pesan = data.get("msg") if isinstance(data, dict) else r.text
            raise TestnetError(
                f"Binance Testnet menolak {method} {path}: "
                f"kode={kode} pesan={pesan}", kode=kode)
        return data

    def _catat_order(self, aksi: str, hasil) -> None:
        if self.jurnal and isinstance(hasil, dict):
            self.jurnal.catat(
                "order_testnet", int(time.time() * 1000), aksi=aksi,
                order_id=hasil.get("orderId"), simbol=hasil.get("symbol"),
                side=hasil.get("side"), tipe=hasil.get("type"),
                status=hasil.get("status"),
                qty=hasil.get("origQty"), qty_terisi=hasil.get("executedQty"),
                harga_rata=hasil.get("avgPrice"),
                stop_price=hasil.get("stopPrice"))

    # -- akun / posisi ------------------------------------------------------
    def akun(self) -> dict:
        return self._request("GET", "/fapi/v2/account")

    def saldo_usdt(self) -> float:
        akun = self.akun()
        for aset in akun.get("assets", []):
            if aset.get("asset") == "USDT":
                return float(aset.get("walletBalance", 0))
        return float(akun.get("totalWalletBalance", 0))

    def posisi(self, simbol: str) -> dict | None:
        """Posisi terbuka simbol ini, atau None bila flat."""
        data = self._request("GET", "/fapi/v2/positionRisk",
                             {"symbol": simbol})
        for p in data or []:
            if abs(float(p.get("positionAmt", 0))) > 0:
                return p
        return None

    def atur_leverage(self, simbol: str, leverage: int) -> dict:
        hasil = self._request("POST", "/fapi/v1/leverage",
                              {"symbol": simbol, "leverage": leverage})
        if self.jurnal:
            self.jurnal.catat("leverage_testnet",
                              int(time.time() * 1000), simbol=simbol,
                              leverage=hasil.get("leverage"))
        return hasil

    def filter_simbol(self, simbol: str) -> dict:
        """tickSize/stepSize/minNotional dari exchangeInfo (di-cache)."""
        if simbol in self._filter_cache:
            return self._filter_cache[simbol]
        data = self._request("GET", "/fapi/v1/exchangeInfo", signed=False)
        hasil = {"tick_size": 0.0, "step_size": 0.0, "min_notional": 0.0}
        for s in data.get("symbols", []):
            if s.get("symbol") != simbol:
                continue
            for f in s.get("filters", []):
                if f.get("filterType") == "PRICE_FILTER":
                    hasil["tick_size"] = float(f["tickSize"])
                elif f.get("filterType") == "LOT_SIZE":
                    hasil["step_size"] = float(f["stepSize"])
                elif f.get("filterType") == "MIN_NOTIONAL":
                    hasil["min_notional"] = float(f["notional"])
        self._filter_cache[simbol] = hasil
        return hasil

    # -- order --------------------------------------------------------------
    def pasang_order(self, params: dict) -> dict:
        hasil = self._request("POST", "/fapi/v1/order", params)
        self._catat_order("pasang", hasil)
        return hasil

    def batalkan_order(self, simbol: str, order_id) -> dict:
        hasil = self._request("DELETE", "/fapi/v1/order",
                              {"symbol": simbol, "orderId": order_id})
        self._catat_order("batal", hasil)
        return hasil

    def order_terbuka(self, simbol: str) -> list[dict]:
        return self._request("GET", "/fapi/v1/openOrders",
                             {"symbol": simbol}) or []

    def status_order(self, simbol: str, order_id) -> dict:
        return self._request("GET", "/fapi/v1/order",
                             {"symbol": simbol, "orderId": order_id})

    def pnl_realisasi(self, simbol: str, sejak_ms: int) -> float:
        """PnL terealisasi - komisi dari userTrades sejak waktu entry."""
        trades = self._request("GET", "/fapi/v1/userTrades",
                               {"symbol": simbol, "startTime": sejak_ms,
                                "limit": 100}) or []
        return sum(float(t.get("realizedPnl", 0))
                   - float(t.get("commission", 0)) for t in trades)


@dataclass
class OrderTestnet:
    sinyal: Sinyal
    qty: float
    order_id: object = None       # None = belum dipasang (tunggu L1)
    umur_candle: int = 0
    terkonfirmasi: bool = True


@dataclass
class MesinTestnet:
    """Antarmuka sama dengan MesinPaper, eksekusi ke testnet sungguhan.

    Ekuitas untuk sizing = modal_awal config + PnL terealisasi sesi ini
    (saldo faucet testnet biasanya jauh lebih besar dari modal nyata;
    memakai saldo penuh akan membuat ukuran tidak realistis). Saldo
    testnet sungguhan tetap dijurnal tiap rekonsiliasi.
    """

    cfg: Config
    klien: KlienTestnet
    jurnal: object = None
    ekuitas: float = 0.0
    order: OrderTestnet | None = None
    posisi: Posisi | None = None
    trades: list[TradeSelesai] = field(default_factory=list)
    _sl_order_id: object = None
    _tp_order_id: object = None
    _ts_entry_ms: int = 0

    def __post_init__(self):
        if not self.ekuitas:
            self.ekuitas = self.cfg.modal_awal

    @property
    def simbol(self) -> str:
        return self.cfg.simbol

    def _catat(self, jenis: str, ts: int, **data) -> None:
        if self.jurnal:
            self.jurnal.catat(jenis, ts, **data)

    # -- pemasangan order ---------------------------------------------------
    def _qty_dibulatkan(self, qty: float, harga: float) -> float:
        f = self.klien.filter_simbol(self.simbol)
        qty = bulatkan_ke_step(qty, f["step_size"])
        if qty <= 0 or (f["min_notional"]
                        and qty * harga < f["min_notional"]):
            raise TestnetError(
                f"qty {qty} x harga {harga:.2f} di bawah notional minimum "
                f"testnet ${f['min_notional']:.2f} untuk {self.simbol} "
                "(below_min_notional testnet) — naikkan modal_awal/risiko "
                "di config untuk mode testnet")
        return qty

    def _harga_dibulatkan(self, harga: float) -> float:
        f = self.klien.filter_simbol(self.simbol)
        return bulatkan_ke_step(harga, f["tick_size"]) or harga

    def _pasang_entry(self, order: OrderTestnet) -> None:
        s = order.sinyal
        order.qty = self._qty_dibulatkan(order.qty, s.harga_trigger)
        hasil = self.klien.pasang_order(params_entry(
            self.simbol, s.arah, order.qty,
            self._harga_dibulatkan(s.harga_trigger)))
        order.order_id = hasil.get("orderId")

    def pasang_order(self, sinyal: Sinyal, qty: float) -> None:
        order = OrderTestnet(
            sinyal=sinyal, qty=qty,
            terkonfirmasi=not sinyal.butuh_konfirmasi)
        if order.terkonfirmasi:
            self._pasang_entry(order)  # error -> Pelari mencatat penolakan
        self.order = order

    def batalkan_order(self) -> str | None:
        if self.order is None:
            return None
        if self.order.order_id is not None:
            try:
                self.klien.batalkan_order(self.simbol, self.order.order_id)
            except TestnetError as e:
                self._catat("error_testnet", int(time.time() * 1000),
                            pesan=str(e), kode=e.kode)
        self.order = None
        return "order entry testnet dibatalkan"

    def _batalkan_sl_tp(self) -> None:
        for oid in (self._sl_order_id, self._tp_order_id):
            if oid is not None:
                try:
                    self.klien.batalkan_order(self.simbol, oid)
                except TestnetError:
                    pass  # mungkin sudah terisi/kedaluwarsa di exchange
        self._sl_order_id = self._tp_order_id = None

    def _pasang_sl(self) -> None:
        p = self.posisi
        hasil = self.klien.pasang_order(params_sl(
            self.simbol, p.arah, p.qty, self._harga_dibulatkan(p.stop)))
        self._sl_order_id = hasil.get("orderId")

    def _pasang_tp(self) -> None:
        p = self.posisi
        if p.target_tp is None:
            return
        hasil = self.klien.pasang_order(params_tp(
            self.simbol, p.arah, p.qty,
            self._harga_dibulatkan(p.target_tp)))
        self._tp_order_id = hasil.get("orderId")

    # -- pemrosesan candle ----------------------------------------------------
    def proses_candle(self, candle: Candle, atr: float) -> list[dict]:
        """Rekonsiliasi exchange, lalu kelola order/posisi lokal.

        Error API melempar TestnetError; Pelari mencatatnya dan tidak
        mencari sinyal baru siklus itu.
        """
        kejadian: list[dict] = []
        posisi_ex = self.klien.posisi(self.simbol)

        if self.posisi is not None and posisi_ex is None:
            kejadian.append(self._exit_terdeteksi(candle))
        elif self.posisi is None and posisi_ex is not None:
            kejadian += self._entry_terdeteksi(candle, posisi_ex)
        elif self.order is not None and posisi_ex is None:
            kejadian += self._proses_order(candle)

        if self.posisi is not None and posisi_ex is not None:
            kejadian += self._trailing(candle, atr)
        return kejadian

    def _entry_terdeteksi(self, candle: Candle,
                          posisi_ex: dict) -> list[dict]:
        amt = float(posisi_ex["positionAmt"])
        arah = "LONG" if amt > 0 else "SHORT"
        harga = float(posisi_ex["entryPrice"])
        qty = abs(amt)
        if self.order is not None and self.order.sinyal.arah == arah:
            s = self.order.sinyal
            stop, risiko = s.stop_awal, abs(harga - s.stop_awal)
            self.order = None
        else:
            # Posisi yang tidak dikenal (mis. bot restart): adopsi apa
            # adanya, stop dari SL terbuka bila ada, selain itu 1,5x ATR
            # tidak diketahui -> pakai jarak 1% harga dan jurnalkan.
            stop = None
            for o in self.klien.order_terbuka(self.simbol):
                if o.get("type") == "STOP_MARKET" and o.get("reduceOnly"):
                    stop = float(o["stopPrice"])
                    self._sl_order_id = o.get("orderId")
            if stop is None:
                stop = harga * (0.99 if arah == "LONG" else 1.01)
            risiko = abs(harga - stop)
            self._catat("posisi_adopsi_testnet", candle.ts, arah=arah,
                        harga=harga, qty=qty, stop=stop,
                        catatan="posisi di exchange tanpa order lokal")
        target_tp = None
        if self.cfg.tp_manual.aktif and risiko > 0:
            jarak = self.cfg.tp_manual.r_multiple * risiko
            target_tp = harga + jarak if arah == "LONG" else harga - jarak
        self.posisi = Posisi(
            arah=arah, qty=qty, harga_entry=harga, stop=stop,
            risiko_awal=risiko, ts_entry=candle.ts, fee_entry=0.0,
            ekstrem_menguntungkan=harga, target_tp=target_tp)
        self._ts_entry_ms = candle.ts
        if self._sl_order_id is None:
            self._pasang_sl()
        self._pasang_tp()
        return [{"jenis": "entry", "ts": candle.ts, "arah": arah,
                 "harga": harga, "qty": qty, "stop": stop,
                 "target_tp": target_tp, "venue": "binance_testnet"}]

    def _exit_terdeteksi(self, candle: Candle) -> dict:
        p = self.posisi
        alasan = "exit_exchange"
        for oid, nama in ((self._sl_order_id, "stop_loss"),
                          (self._tp_order_id, "take_profit_manual")):
            if oid is None:
                continue
            try:
                st = self.klien.status_order(self.simbol, oid)
                if st.get("status") == "FILLED":
                    alasan = ("trailing_stop" if nama == "stop_loss"
                              and p.trailing_aktif else nama)
            except TestnetError:
                pass
        self._batalkan_sl_tp()
        try:
            pnl = self.klien.pnl_realisasi(self.simbol, self._ts_entry_ms)
        except TestnetError:
            pnl = 0.0
        self.ekuitas += pnl
        r = pnl / (p.risiko_awal * p.qty) if p.risiko_awal > 0 else 0.0
        self.trades.append(TradeSelesai(
            arah=p.arah, ts_entry=p.ts_entry, ts_exit=candle.ts,
            harga_entry=p.harga_entry, harga_exit=candle.close,
            qty=p.qty, pnl_bersih=pnl, r_multiple=r, alasan_exit=alasan))
        self.posisi = None
        return {"jenis": "exit", "ts": candle.ts, "arah": p.arah,
                "harga": candle.close, "pnl_bersih": pnl,
                "r_multiple": r, "alasan": alasan,
                "ekuitas": self.ekuitas, "venue": "binance_testnet"}

    def _proses_order(self, candle: Candle) -> list[dict]:
        order, s = self.order, self.order.sinyal
        order.umur_candle += 1
        if not order.terkonfirmasi:
            if candle.close > s.penolakan_high:
                order.terkonfirmasi = True
                order.umur_candle = 0
                s.harga_trigger = max(s.penolakan_high, candle.high) + \
                    self.cfg.entry.buffer_atr * s.atr
                if self.cfg.sl_manual.aktif:
                    s.stop_awal = s.harga_trigger - \
                        self.cfg.sl_manual.pengali_atr * s.atr
                self._pasang_entry(order)
                return [{"jenis": "konfirmasi_long", "ts": candle.ts,
                         "trigger_baru": s.harga_trigger,
                         "order_id": order.order_id}]
            if candle.close < s.penolakan_low:
                self.order = None
                return [{"jenis": "order_batal", "ts": candle.ts,
                         "alasan": "konfirmasi LONG gagal"}]
            if order.umur_candle > self.cfg.entry.kedaluwarsa_candle:
                self.order = None
                return [{"jenis": "order_batal", "ts": candle.ts,
                         "alasan": "konfirmasi LONG kedaluwarsa"}]
            return []

        if (s.arah == "SHORT" and candle.close > s.penolakan_high) or \
                (s.arah == "LONG" and candle.close < s.penolakan_low):
            self.batalkan_order()
            return [{"jenis": "order_batal", "ts": candle.ts,
                     "alasan": "invalidasi: close menembus ekstrem "
                               "penolakan"}]
        if order.umur_candle > self.cfg.entry.kedaluwarsa_candle:
            self.batalkan_order()
            return [{"jenis": "order_batal", "ts": candle.ts,
                     "alasan": "order kedaluwarsa"}]
        return []

    def _trailing(self, candle: Candle, atr: float) -> list[dict]:
        p = self.posisi
        if p.arah == "LONG":
            p.ekstrem_menguntungkan = max(p.ekstrem_menguntungkan,
                                          candle.high)
        else:
            p.ekstrem_menguntungkan = min(p.ekstrem_menguntungkan,
                                          candle.low)
        if p.risiko_awal <= 0 or atr <= 0:
            return []
        profit_r = abs(p.ekstrem_menguntungkan - p.harga_entry) \
            / p.risiko_awal
        if profit_r < self.cfg.stop.trailing_aktivasi_r:
            return []
        jarak = self.cfg.stop.trailing_jarak_atr * atr
        kandidat = (p.ekstrem_menguntungkan - jarak if p.arah == "LONG"
                    else p.ekstrem_menguntungkan + jarak)
        bergerak = kandidat > p.stop if p.arah == "LONG" \
            else kandidat < p.stop
        if not bergerak:
            return []
        lama, p.stop = p.stop, kandidat
        p.trailing_aktif = True
        if self._sl_order_id is not None:
            try:
                self.klien.batalkan_order(self.simbol, self._sl_order_id)
            except TestnetError:
                pass
            self._sl_order_id = None
        self._pasang_sl()
        return [{"jenis": "trailing_geser", "ts": candle.ts,
                 "stop_lama": lama, "stop_baru": p.stop,
                 "order_id_sl": self._sl_order_id}]

    def tutup_di_akhir(self, candle: Candle) -> dict | None:
        # Testnet: posisi dibiarkan di exchange (bukan akhir data).
        return None
