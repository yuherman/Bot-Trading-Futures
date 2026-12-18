"""Statistik performa dari jurnal bot (logs/journal.jsonl).

Trade selesai = entri jurnal jenis "exit" dengan pnl_bersih numerik.
Dibatalkan = entri "order_batal". Timeout = exit beralasan "akhir_data".
Filter tanggal memakai tanggal UTC entri (ts_utc); entri lama yang belum
membawa field simbol/mode dianggap milik simbol/mode config saat ini
(jurnal ditulis bot dengan config itu), entri baru dicatat bot lengkap
dengan simbol+mode.
"""

from __future__ import annotations

from datetime import date


def _tanggal(entri: dict) -> str | None:
    ts = entri.get("ts_utc")
    if isinstance(ts, str) and len(ts) >= 10:
        return ts[:10]
    return None


def _lolos(entri: dict, dari: str, sampai: str, simbol: str, mode: str,
           simbol_bawaan: str, mode_bawaan: str) -> bool:
    tgl = _tanggal(entri)
    if dari and (tgl is None or tgl < dari):
        return False
    if sampai and (tgl is None or tgl > sampai):
        return False
    if simbol and str(entri.get("simbol") or simbol_bawaan).upper() \
            != simbol.upper():
        return False
    if mode and str(entri.get("mode") or mode_bawaan).lower() \
            != mode.lower():
        return False
    return True


def hitung_stats(jurnal: list[dict], dari: str = "", sampai: str = "",
                 simbol: str = "", mode: str = "", exit_: str = "",
                 simbol_bawaan: str = "", mode_bawaan: str = "") -> dict:
    """Agregat performa + deret ekuitas kumulatif + daftar PnL per trade."""
    for nama, nilai in (("dari", dari), ("sampai", sampai)):
        if nilai:
            try:
                date.fromisoformat(nilai)
            except ValueError:
                raise ValueError(
                    f"Filter tanggal '{nama}' harus format YYYY-MM-DD.")

    trades: list[dict] = []
    dibatalkan = 0
    for e in jurnal:
        if not _lolos(e, dari, sampai, simbol, mode,
                      simbol_bawaan, mode_bawaan):
            continue
        jenis = e.get("jenis")
        if jenis == "order_batal":
            if not exit_:
                dibatalkan += 1
        elif jenis == "exit" and isinstance(e.get("pnl_bersih"),
                                            (int, float)) \
                and not isinstance(e.get("pnl_bersih"), bool):
            if exit_ and str(e.get("alasan") or "") != exit_:
                continue
            trades.append(e)

    pnl = [float(t["pnl_bersih"]) for t in trades]
    menang = [p for p in pnl if p > 0]
    kalah = [p for p in pnl if p < 0]
    gross_profit = sum(menang)
    gross_loss = sum(kalah)
    net = sum(pnl)
    profit_factor = (gross_profit / abs(gross_loss)) if gross_loss else None

    # Streak: run menang/kalah berurutan (trade impas memutus run).
    streak_kini = 0
    for p in reversed(pnl):
        tanda = 1 if p > 0 else (-1 if p < 0 else 0)
        if tanda == 0:
            break
        if streak_kini == 0 or (streak_kini > 0) == (tanda > 0):
            streak_kini += tanda
        else:
            break
    streak_maks_menang = streak_maks_kalah = run = 0
    for p in pnl:
        tanda = 1 if p > 0 else (-1 if p < 0 else 0)
        run = run + tanda if tanda and (run == 0 or (run > 0) == (tanda > 0)) else tanda
        streak_maks_menang = max(streak_maks_menang, run)
        streak_maks_kalah = min(streak_maks_kalah, run)

    ekuitas = []
    kumulatif = 0.0
    for t, p in zip(trades, pnl):
        kumulatif += p
        ekuitas.append({"ts_wib": t.get("ts_wib"), "pnl": p,
                        "kumulatif": round(kumulatif, 8)})

    return {
        "total_trades": len(trades) + dibatalkan,
        "selesai": len(trades),
        "dibatalkan": dibatalkan,
        "timeout": sum(1 for t in trades
                       if t.get("alasan") == "akhir_data"),
        "menang": len(menang),
        "kalah": len(kalah),
        "win_rate_persen": (100.0 * len(menang) / len(trades))
                           if trades else 0.0,
        "net_pnl": net,
        "profit_factor": profit_factor,
        "avg_win": (gross_profit / len(menang)) if menang else 0.0,
        "avg_loss": (gross_loss / len(kalah)) if kalah else 0.0,
        "gross_profit": gross_profit,
        "gross_loss": gross_loss,
        "streak_kini": streak_kini,
        "streak_maks_menang": streak_maks_menang,
        "streak_maks_kalah": streak_maks_kalah,
        "ekuitas_kumulatif": ekuitas,
        "pnl_per_trade": pnl,
        "pesan": ("" if trades or dibatalkan else
                  "Belum ada trade pada filter ini. Jalankan bot "
                  "(dry_run/testnet) dan tunggu trade selesai; "
                  "statistik terisi dari jurnal."),
    }
