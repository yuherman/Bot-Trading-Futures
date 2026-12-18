"""Simulator paper trading: order stop-market tertunda, posisi, SL/trailing.

Model fill per candle 15m tertutup (konservatif, tanpa lookahead):
- Order terisi bila rentang candle menyentuh harga trigger; harga fill =
  trigger digeser slippage melawan arah. Fee taker dikenakan per sisi.
- Stop-loss dinilai dari rentang candle; bila tersentuh, exit di harga stop
  digeser slippage. Bila dalam satu candle order terisi DAN stop tersentuh,
  dianggap kena stop (asumsi terburuk).
- Trailing dinilai per candle tertutup: setelah profit maksimum mencapai
  aktivasi R, stop mengikuti ekstrem menguntungkan sejauh jarak trail dan
  hanya bergerak mengunci profit (ratchet satu arah).
- TP manual (bila aktif di config/dashboard): target tetap sekian R dari
  harga entry. Posisi ditutup di TP manual ATAU stop/trailing, mana yang
  tersentuh duluan; bila keduanya tersentuh dalam candle yang sama,
  dianggap kena stop (asumsi konservatif).
- Order kedaluwarsa setelah N candle; batal bila close menembus ekstrem
  berlawanan candle penolakan atau pemanggil membatalkannya (filter berubah).
"""

from __future__ import annotations

from dataclasses import dataclass, field

from .config import Config
from .indicators import Candle
from .strategy import Sinyal


@dataclass
class OrderTertunda:
    sinyal: Sinyal
    qty: float
    umur_candle: int = 0
    terkonfirmasi: bool = True   # LONG L1: False sampai konfirmasi datang


@dataclass
class Posisi:
    arah: str
    qty: float
    harga_entry: float
    stop: float
    risiko_awal: float           # jarak stop awal (satuan harga)
    ts_entry: int
    fee_entry: float
    ekstrem_menguntungkan: float  # high tertinggi (LONG) / low terendah (SHORT)
    trailing_aktif: bool = False
    target_tp: float | None = None  # TP manual; None = hanya trailing


@dataclass
class TradeSelesai:
    arah: str
    ts_entry: int
    ts_exit: int
    harga_entry: float
    harga_exit: float
    qty: float
    pnl_bersih: float
    r_multiple: float
    alasan_exit: str


@dataclass
class MesinPaper:
    cfg: Config
    ekuitas: float
    order: OrderTertunda | None = None
    posisi: Posisi | None = None
    trades: list[TradeSelesai] = field(default_factory=list)

    # -- util -------------------------------------------------------------
    def _slippage(self, harga: float, arah_transaksi: str) -> float:
        """Geser harga melawan arah transaksi (beli lebih mahal, jual murah)."""
        s = harga * self.cfg.biaya.slippage_bps / 10000.0
        return harga + s if arah_transaksi == "BELI" else harga - s

    def _fee(self, notional: float) -> float:
        return notional * self.cfg.biaya.fee_taker_bps / 10000.0

    # -- order ------------------------------------------------------------
    def pasang_order(self, sinyal: Sinyal, qty: float) -> None:
        self.order = OrderTertunda(
            sinyal=sinyal, qty=qty,
            terkonfirmasi=not sinyal.butuh_konfirmasi)

    def batalkan_order(self) -> str | None:
        if self.order is None:
            return None
        self.order = None
        return "order tertunda dibatalkan"

    # -- pemrosesan candle -------------------------------------------------
    def proses_candle(self, candle: Candle, atr: float) -> list[dict]:
        """Proses satu candle 15m tertutup; kembalikan daftar kejadian."""
        kejadian: list[dict] = []
        if self.posisi is not None:
            kejadian += self._proses_posisi(candle, atr)
        if self.order is not None and self.posisi is None:
            kejadian += self._proses_order(candle)
            # order baru terisi pada candle ini: cek stop candle yang sama
            if self.posisi is not None:
                kejadian += self._proses_posisi(candle, atr)
        return kejadian

    def _proses_order(self, candle: Candle) -> list[dict]:
        order, s = self.order, self.order.sinyal
        order.umur_candle += 1

        if not order.terkonfirmasi:
            # Konfirmasi L1 LONG: close di atas high candle penolakan.
            if candle.close > s.penolakan_high:
                order.terkonfirmasi = True
                order.umur_candle = 0
                s.harga_trigger = max(s.penolakan_high, candle.high) + \
                    self.cfg.entry.buffer_atr * s.atr
                if self.cfg.sl_manual.aktif:
                    # Jaga jarak stop manual tetap pengali x ATR dari
                    # trigger baru, agar risiko R tidak berubah diam-diam.
                    s.stop_awal = s.harga_trigger - \
                        self.cfg.sl_manual.pengali_atr * s.atr
                return [{"jenis": "konfirmasi_long", "ts": candle.ts,
                         "trigger_baru": s.harga_trigger}]
            if candle.close < s.penolakan_low:
                self.order = None
                return [{"jenis": "order_batal", "ts": candle.ts,
                         "alasan": "konfirmasi LONG gagal, close di bawah "
                                   "low penolakan"}]
            if order.umur_candle > self.cfg.entry.kedaluwarsa_candle:
                self.order = None
                return [{"jenis": "order_batal", "ts": candle.ts,
                         "alasan": "konfirmasi LONG kedaluwarsa"}]
            return []

        # Invalidasi: close menembus ekstrem berlawanan candle penolakan.
        if (s.arah == "SHORT" and candle.close > s.penolakan_high) or \
                (s.arah == "LONG" and candle.close < s.penolakan_low):
            self.order = None
            return [{"jenis": "order_batal", "ts": candle.ts,
                     "alasan": "invalidasi: close menembus ekstrem penolakan"}]

        tersentuh = (candle.low <= s.harga_trigger if s.arah == "SHORT"
                     else candle.high >= s.harga_trigger)
        if tersentuh:
            arah_tx = "JUAL" if s.arah == "SHORT" else "BELI"
            harga = self._slippage(s.harga_trigger, arah_tx)
            fee = self._fee(harga * order.qty)
            self.ekuitas -= fee
            risiko_awal = abs(harga - s.stop_awal)
            target_tp = None
            if self.cfg.tp_manual.aktif and risiko_awal > 0:
                jarak_tp = self.cfg.tp_manual.r_multiple * risiko_awal
                target_tp = harga + jarak_tp if s.arah == "LONG" \
                    else harga - jarak_tp
            self.posisi = Posisi(
                arah=s.arah, qty=order.qty, harga_entry=harga,
                stop=s.stop_awal, risiko_awal=risiko_awal,
                ts_entry=candle.ts, fee_entry=fee,
                ekstrem_menguntungkan=harga, target_tp=target_tp)
            self.order = None
            return [{"jenis": "entry", "ts": candle.ts, "arah": s.arah,
                     "harga": harga, "qty": self.posisi.qty,
                     "stop": s.stop_awal, "fee": fee,
                     "target_tp": target_tp}]

        if order.umur_candle > self.cfg.entry.kedaluwarsa_candle:
            self.order = None
            return [{"jenis": "order_batal", "ts": candle.ts,
                     "alasan": "order kedaluwarsa"}]
        return []

    def _proses_posisi(self, candle: Candle, atr: float) -> list[dict]:
        p = self.posisi
        # Perbarui ekstrem menguntungkan dari rentang candle ini.
        if p.arah == "LONG":
            p.ekstrem_menguntungkan = max(p.ekstrem_menguntungkan, candle.high)
            kena_stop = candle.low <= p.stop
        else:
            p.ekstrem_menguntungkan = min(p.ekstrem_menguntungkan, candle.low)
            kena_stop = candle.high >= p.stop

        if kena_stop:
            return [self._tutup(candle.ts, p.stop,
                                "trailing_stop" if p.trailing_aktif
                                else "stop_loss")]

        if p.target_tp is not None:
            kena_tp = (candle.high >= p.target_tp if p.arah == "LONG"
                       else candle.low <= p.target_tp)
            if kena_tp:
                return [self._tutup(candle.ts, p.target_tp,
                                    "take_profit_manual")]

        # Aktivasi + ratchet trailing, dinilai per candle tertutup.
        if p.risiko_awal > 0 and atr > 0:
            profit_r = abs(p.ekstrem_menguntungkan - p.harga_entry) \
                / p.risiko_awal
            if profit_r >= self.cfg.stop.trailing_aktivasi_r:
                jarak = self.cfg.stop.trailing_jarak_atr * atr
                if p.arah == "LONG":
                    kandidat = p.ekstrem_menguntungkan - jarak
                    if kandidat > p.stop:
                        p.stop = kandidat
                        p.trailing_aktif = True
                else:
                    kandidat = p.ekstrem_menguntungkan + jarak
                    if kandidat < p.stop:
                        p.stop = kandidat
                        p.trailing_aktif = True
        return []

    def _tutup(self, ts: int, harga_stop: float, alasan: str) -> dict:
        p = self.posisi
        arah_tx = "JUAL" if p.arah == "LONG" else "BELI"
        harga = self._slippage(harga_stop, arah_tx)
        fee = self._fee(harga * p.qty)
        arah_sign = 1 if p.arah == "LONG" else -1
        pnl_kotor = arah_sign * (harga - p.harga_entry) * p.qty
        pnl_bersih = pnl_kotor - fee  # fee entry sudah dikurangi saat entry
        self.ekuitas += pnl_kotor - fee
        r = (pnl_bersih - p.fee_entry) / (p.risiko_awal * p.qty) \
            if p.risiko_awal > 0 else 0.0
        trade = TradeSelesai(
            arah=p.arah, ts_entry=p.ts_entry, ts_exit=ts,
            harga_entry=p.harga_entry, harga_exit=harga, qty=p.qty,
            pnl_bersih=pnl_bersih - p.fee_entry, r_multiple=r,
            alasan_exit=alasan)
        self.trades.append(trade)
        self.posisi = None
        return {"jenis": "exit", "ts": ts, "arah": trade.arah,
                "harga": harga, "pnl_bersih": trade.pnl_bersih,
                "r_multiple": r, "alasan": alasan,
                "ekuitas": self.ekuitas}

    def tutup_di_akhir(self, candle: Candle) -> dict | None:
        """Tutup posisi terbuka di close candle terakhir (akhir backtest)."""
        if self.posisi is None:
            return None
        return self._tutup(candle.ts, candle.close, "akhir_data")
