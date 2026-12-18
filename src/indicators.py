"""Indikator dasar: candle, EMA, ATR Wilder, swing fraktal.

Semua fungsi murni (tanpa I/O) agar mudah di-unit-test. Deret indikator
sejajar indeks dengan deret candle; nilai masa pemanasan (warmup) = None.
"""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class Candle:
    """Satu candle OHLCV. ts = waktu buka, milidetik UTC."""

    ts: int
    open: float
    high: float
    low: float
    close: float
    volume: float = 0.0

    @property
    def ts_tutup(self) -> int:
        """Perkiraan waktu tutup tidak diketahui dari candle saja."""
        return self.ts


def ema_series(nilai: list[float], periode: int) -> list[float | None]:
    """EMA dengan seed SMA pada `periode` nilai pertama."""
    hasil: list[float | None] = [None] * len(nilai)
    if periode <= 0 or len(nilai) < periode:
        return hasil
    k = 2.0 / (periode + 1)
    ema = sum(nilai[:periode]) / periode
    hasil[periode - 1] = ema
    for i in range(periode, len(nilai)):
        ema = nilai[i] * k + ema * (1 - k)
        hasil[i] = ema
    return hasil


def atr_series(candles: list[Candle], periode: int = 14) -> list[float | None]:
    """ATR Wilder. True range candle pertama = high-low."""
    hasil: list[float | None] = [None] * len(candles)
    if periode <= 0 or len(candles) < periode:
        return hasil
    tr: list[float] = []
    for i, c in enumerate(candles):
        if i == 0:
            tr.append(c.high - c.low)
        else:
            prev_close = candles[i - 1].close
            tr.append(max(c.high - c.low,
                          abs(c.high - prev_close),
                          abs(c.low - prev_close)))
    atr = sum(tr[:periode]) / periode
    hasil[periode - 1] = atr
    for i in range(periode, len(candles)):
        atr = (atr * (periode - 1) + tr[i]) / periode
        hasil[i] = atr
    return hasil


def swing_high(candles: list[Candle]) -> float | None:
    """High fraktal 5 candle tertinggi yang terkonfirmasi, atau None.

    Fraktal: high tengah lebih tinggi dari 2 candle di tiap sisi.
    Hanya memakai candle yang sudah tertutup (tanpa lookahead).
    """
    terbaik: float | None = None
    for i in range(2, len(candles) - 2):
        h = candles[i].high
        if (h > candles[i - 1].high and h > candles[i - 2].high
                and h > candles[i + 1].high and h > candles[i + 2].high):
            terbaik = h if terbaik is None else max(terbaik, h)
    return terbaik


def swing_low(candles: list[Candle]) -> float | None:
    """Low fraktal 5 candle terendah yang terkonfirmasi, atau None."""
    terbaik: float | None = None
    for i in range(2, len(candles) - 2):
        low = candles[i].low
        if (low < candles[i - 1].low and low < candles[i - 2].low
                and low < candles[i + 1].low and low < candles[i + 2].low):
            terbaik = low if terbaik is None else min(terbaik, low)
    return terbaik


def hitung_lintasan(closes: list[float], ema: list[float | None],
                    transisi: int = 8) -> int:
    """Berapa kali close melintasi EMA dalam `transisi` transisi terakhir."""
    pasangan = [(c, e) for c, e in zip(closes, ema) if e is not None]
    if len(pasangan) < 2:
        return 0
    pasangan = pasangan[-(transisi + 1):]
    lintasan = 0
    for (c1, e1), (c2, e2) in zip(pasangan, pasangan[1:]):
        if (c1 - e1) * (c2 - e2) < 0:
            lintasan += 1
    return lintasan
