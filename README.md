# giveaway-sniper

Telegram userbot для быстрых комментариев под постами с раздачами.

## Файлы

- `giveaway_sniper.py` — основной скрипт
- `requirements.txt` — зависимости
- `channels.txt` — список каналов
- `.github/workflows/run.yml` — запуск в GitHub Actions

## GitHub Actions

В **Settings → Secrets and variables → Actions** добавьте:

- `API_ID`
- `API_HASH`
- `TELEGRAM_SESSION` — строка `StringSession` от авторизованного аккаунта
- `GEMINI_API_KEY` — по желанию, для постов типа Б

Запуск: **Actions → giveaway-sniper → Run workflow**.

## Termux

```bash
pkg update && pkg upgrade -y
pkg install -y python
pip install --upgrade telethon google-genai
termux-setup-storage
termux-wake-lock
cd ~/storage/downloads
python giveaway_sniper.py
```

## Получение TELEGRAM_SESSION

На авторизованном устройстве:

```python
from telethon import TelegramClient
from telethon.sessions import StringSession

API_ID = 36784848
API_HASH = "ВАШ_ПОЛНЫЙ_API_HASH"

with TelegramClient(StringSession(), API_ID, API_HASH) as client:
    client.start()
    print(client.session.save())
```

Полученную строку сохраните в секрет `TELEGRAM_SESSION`. Никому её не показывайте.

## Ограничения

- GitHub Actions job живёт максимум 6 часов; затем запускается следующий по расписанию. Возможны паузы при перезапуске.
- Приватный репозиторий расходует минуты Actions по тарифу. Публичный репозиторий обычно бесплатен, но логи видны публично; секреты остаются скрытыми.
- `GetUserStarGiftsRequest` в актуальном Telethon отсутствует, поэтому тип В отправляет уведомление в «Избранное».
- Автоматические комментарии могут привести к ограничениям Telegram-аккаунта.
