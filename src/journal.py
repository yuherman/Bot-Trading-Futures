"""Jurnal JSONL: satu baris JSON per kejadian.

Setiap entri membawa waktu UTC (internal) dan WIB (tampilan).
Jurnal adalah bahan pengujian berikutnya — sinyal ditolak pun dicatat.
"""

from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone
from pathlib import Path

WIB = timezone(timedelta(hours=7))


def format_waktu(ts_ms: int) -> dict:
    dt_utc = datetime.fromtimestamp(ts_ms / 1000, tz=timezone.utc)
    return {
        "ts_utc": dt_utc.strftime("%Y-%m-%dT%H:%M:%SZ"),
        "ts_wib": dt_utc.astimezone(WIB).strftime("%Y-%m-%d %H:%M WIB"),
    }


class Jurnal:
    def __init__(self, path: str):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)

    def catat(self, jenis: str, ts_ms: int, **data) -> dict:
        entri = {"jenis": jenis, **format_waktu(ts_ms), **data}
        with self.path.open("a", encoding="utf-8") as f:
            f.write(json.dumps(entri, ensure_ascii=False, default=str) + "\n")
        return entri
