#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Одноразовый помощник для получения строки TELEGRAM_SESSION.
Запускать на телефоне/компьютере, где можно ввести код из Telegram.

    python make_session.py

Полученную длинную строку сохраните в GitHub Secret TELEGRAM_SESSION.
Никому её не показывайте.
"""

import os

from telethon import TelegramClient
from telethon.sessions import StringSession

API_ID = int(os.getenv("API_ID", "0") or "0")
API_HASH = os.getenv("API_HASH", "PUT_YOUR_API_HASH_HERE").strip()


def main():
    if not API_ID or "PUT_YOUR" in API_HASH or len(API_HASH) != 32:
        print("Укажите корректные API_ID и API_HASH (32 hex-символа).")
        return
    with TelegramClient(StringSession(), API_ID, API_HASH) as client:
        client.start()
        print("\nВаша строка TELEGRAM_SESSION:\n")
        print(client.session.save())
        print("\nСохраните её в секрет TELEGRAM_SESSION и никому не показывайте.")


if __name__ == "__main__":
    main()
