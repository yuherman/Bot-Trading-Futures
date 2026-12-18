"""Notifikasi Telegram opsional.

Token dan chat id HANYA dari variabel lingkungan TELEGRAM_BOT_TOKEN dan
TELEGRAM_CHAT_ID. Kosong salah satu -> notifikasi mati, bot tetap jalan.
Kegagalan kirim tidak pernah menghentikan bot.
"""

from __future__ import annotations

import requests

from .config import env


def kirim_telegram(pesan: str) -> bool:
    token, chat_id = env("TELEGRAM_BOT_TOKEN"), env("TELEGRAM_CHAT_ID")
    if not token or not chat_id:
        return False
    try:
        r = requests.post(
            f"https://api.telegram.org/bot{token}/sendMessage",
            json={"chat_id": chat_id, "text": pesan}, timeout=10)
        return r.ok
    except Exception:
        return False
