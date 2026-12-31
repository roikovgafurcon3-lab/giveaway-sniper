# giveaway-sniper

Telegram userbot для быстрых комментариев под постами с раздачами.

## Файлы

- `giveaway_sniper.py` — основной скрипт
- `make_session.py` — одноразовый помощник для получения `TELEGRAM_SESSION`
- `requirements.txt` — зависимости
- `channels.txt` — список каналов
- `.github/workflows/run.yml` — запуск в GitHub Actions

## GitHub Actions

В **Settings → Secrets and variables → Actions** добавьте:

- `API_ID`
- `API_HASH` — 32 hex-символа
- `TELEGRAM_SESSION` — строка `StringSession` от авторизованного аккаунта
- `GEMINI_API_KEY` — по желанию, для постов типа Б
- `TGSTAT_API_TOKEN` — по желанию, для поиска каналов тиктокеров через API TGStat (нужен тариф API Stat S+); если не задан, поиск идёт через Telegram `contacts.SearchRequest`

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

На авторизованном устройстве скачайте `make_session.py` и выполните:

```bash
API_ID=36784848 API_HASH=ВАШ_ПОЛНЫЙ_API_HASH python make_session.py
```

Либо вручную:

```python
from telethon import TelegramClient
from telethon.sessions import StringSession

with TelegramClient(StringSession(), 36784848, "ВАШ_ПОЛНЫЙ_API_HASH") as client:
    client.start()
    print(client.session.save())
```

Полученную строку сохраните в секрет `TELEGRAM_SESSION`. Никому её не показывайте.

## Ограничения

- GitHub Actions job живёт максимум 6 часов; затем запускается следующий по расписанию. Возможны паузы при перезапуске.
- Приватный репозиторий расходует минуты Actions по тарифу. Публичный репозиторий обычно бесплатен, но логи видны публично; секреты остаются скрытыми.
- `GetUserStarGiftsRequest` в актуальном Telethon отсутствует, поэтому тип В отправляет уведомление в «Избранное».
- Автоматические комментарии могут привести к ограничениям Telegram-аккаунта.

## Бесплатные кейсы в ботах

Список ботов лежит в `case_bots.txt`. Скрипт раз в сутки (после 06:00 МСК) отправляет каждому боту `/start`, нажимает только кнопки со словами «бесплатно / free / ежедневный / открыть кейс», платёжные кнопки игнорирует. Если бот присылает сообщение о выпадении подарка/NFT — оно пересылается в «Избранное». Состояние хранится в `case_state.json`.

Важно: многие боты работают только как Telegram Mini App (WebApp). Telethon не умеет открывать WebApp-окна, поэтому для таких ботов автоматическое открытие кейса может не сработать — скрипт пробует текстовые команды и callback-кнопки.

## Активность каналов и уведомления

- При подписке канал архивируется и уведомления по нему отключаются (`MUTE_JOINED_CHANNELS=1`).
- Каналы без постов дольше `CHANNEL_MAX_INACTIVE_DAYS` дней (по умолчанию 30) не добавляются, а уже добавленные неактивные каналы удаляются из `channels.txt`, и аккаунт отписывается от них.
- Отключается через `CLEANUP_INACTIVE_CHANNELS=0` / `MUTE_JOINED_CHANNELS=0`.

## Отчёт-бот

Добавьте секрет `REPORT_BOT_TOKEN` (токен бота от @BotFather). Бот принимает команды только от владельца:
- `/start` или `/report` — отчёт, что выпало из кейсов;
- `/channels` — список отслеживаемых каналов;
- `/status` — статус.

Отчёт также сохраняется в `cases_report.txt`, а уведомления о дропах — в «Избранное».

## Открытие Mini Apps через Playwright

Скрипт получает URL мини-аппа через MTProto `messages.requestWebView` / `requestSimpleWebView` (используется текущая сессия Telethon, отдельный вход в Telegram Web не нужен), затем открывает URL в headless Chromium через Playwright, ищет кнопки «бесплатно / free / открыть кейс» и нажимает. Если что-то выпало — текст и скриншот отправляются в «Избранное» и попадают в отчёт.

Установка браузера на сервере/в workflow: `python -m playwright install --with-deps chromium`.
