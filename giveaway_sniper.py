#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Ловля раздач в комментариях Telegram-каналов.
Тип А — просто успеть написать, тип Б — AI-ответ на вопрос, тип В — точный факт.

Локальный запуск: python giveaway_sniper.py
В GitHub Actions: секреты API_ID, API_HASH, TELEGRAM_SESSION, GEMINI_API_KEY.
"""

import asyncio
import json
import os
import random
import re
import sqlite3
import time
import urllib.parse
import urllib.request
from datetime import datetime, timedelta, timezone
from pathlib import Path

from telethon import TelegramClient, errors, events, utils
from telethon.sessions import StringSession
from telethon.tl.functions.account import UpdateNotifySettingsRequest
from telethon.tl.functions.channels import JoinChannelRequest, LeaveChannelRequest
from telethon.tl.functions.contacts import SearchRequest
from telethon.tl.functions.users import GetFullUserRequest
from telethon.tl.functions.messages import (
    GetDiscussionMessageRequest,
    RequestSimpleWebViewRequest,
    RequestWebViewRequest,
)
from telethon.tl.types import (
    Channel,
    InputNotifyPeer,
    InputPeerNotifySettings,
    PeerChannel,
    User,
)

try:
    from google import genai
    from google.genai import types as genai_types
except ImportError:
    genai = None
    genai_types = None

try:
    from telethon.tl.functions.payments import GetUserStarGiftsRequest
except ImportError:
    GetUserStarGiftsRequest = None

try:
    from playwright.async_api import async_playwright
except ImportError:
    async_playwright = None

# ========================= НАСТРОЙКИ =========================

# Значения берутся из переменных окружения (GitHub Secrets / Termux),
# а если их нет — используются заглушки ниже.
API_ID = int(os.getenv("API_ID", "0") or "0")
API_HASH = os.getenv("API_HASH", "PUT_YOUR_API_HASH_HERE").strip()
GEMINI_API_KEY = os.getenv("GEMINI_API_KEY", "PUT_YOUR_GEMINI_API_KEY_HERE").strip()
TELEGRAM_SESSION = os.getenv("TELEGRAM_SESSION", "").strip()
TGSTAT_API_TOKEN = os.getenv("TGSTAT_API_TOKEN", "").strip()
REPORT_BOT_TOKEN = os.getenv("REPORT_BOT_TOKEN", "").strip()
REPORT_BOT_ALLOWED_USER = int(os.getenv("REPORT_BOT_ALLOWED_USER", "8823175136") or "0")
TGSTAT_COUNTRY = os.getenv("TGSTAT_COUNTRY", "ru").strip() or "ru"
TGSTAT_DISCOVERY_ON_START = os.getenv("TGSTAT_DISCOVERY_ON_START", "1") not in ("0", "false", "False")
DISCOVERY_MAX_ADD = int(os.getenv("DISCOVERY_MAX_ADD", "25"))

AI_MODEL = os.getenv("AI_MODEL", "gemini-2.5-flash")
AI_TIMEOUT = float(os.getenv("AI_TIMEOUT", "15"))
AI_MAX_CONCURRENT = int(os.getenv("AI_MAX_CONCURRENT", "4"))
MAX_AI_CHARS = 350

SESSION_NAME = os.getenv("SESSION_NAME", "giveaway_sniper")
BASE_DIR = Path(__file__).resolve().parent
CHANNELS_FILE = BASE_DIR / "channels.txt"
CASE_BOTS_FILE = BASE_DIR / "case_bots.txt"
CASE_STATE_FILE = BASE_DIR / "case_state.json"
CASE_STATUS_FILE = BASE_DIR / "cases_status.json"
CASES_REPORT_FILE = BASE_DIR / "cases_report.txt"
UNSUBSCRIBE_FILE = BASE_DIR / "unsubscribe.txt"
BLOCKED_FILE = BASE_DIR / "blocked_channels.txt"
DB_FILE = BASE_DIR / "seen.db"

RELOAD_INTERVAL = 60
AUTO_JOIN_CHANNELS = True
AUTO_JOIN_DISCUSSION = True
ARCHIVE_JOINED_CHANNELS = os.getenv("ARCHIVE_JOINED_CHANNELS", "1") not in ("0", "false", "False")
MUTE_JOINED_CHANNELS = os.getenv("MUTE_JOINED_CHANNELS", "1") not in ("0", "false", "False")
CLEANUP_INACTIVE_CHANNELS = os.getenv("CLEANUP_INACTIVE_CHANNELS", "1") not in ("0", "false", "False")
CLEANUP_JUNK_CHANNELS = os.getenv("CLEANUP_JUNK_CHANNELS", "1") not in ("0", "false", "False")
CHANNEL_MAX_INACTIVE_DAYS = int(os.getenv("CHANNEL_MAX_INACTIVE_DAYS", "30"))
LOG_ALL_POSTS = os.getenv("LOG_ALL_POSTS", "0") in ("1", "true", "True")

# Поиск именно каналов тиктокеров/инфлюенсеров (например WEST, missed).
# Мусорные каналы вроде «Подарки подписчикам» отсеиваются фильтром.
TGSTAT_QUERIES = [
    "тиктокер",
    "тиктокеры",
    "тиктокерша",
    "тикток",
    "tiktok",
    "tiktoker",
    "тиктокер раздача",
    "тиктокер подарки",
    "тиктокеры раздают",
    "тикток раздача подарков",
    "миссед",
    "missed",
    "west",
]
TELEGRAM_SEARCH_QUERIES = [
    "тиктокер",
    "тиктокеры",
    "тиктокерша",
    "тикток",
    "tiktok",
    "tiktoker",
    "тиктокер раздача",
    "тиктокер подарки",
    "тиктокеры раздают",
    "тикток раздача подарков",
    "tiktok giveaway",
    "tiktok подарки",
    "миссед",
    "missed",
    "west",
]

TIKTOKER_MARKER_RE = re.compile(
    r"(tiktok|тикток|тик\s*ток|токер|миссед|мисед|місед|missed|"
    r"(?<![a-z])west(?![a-z])|(?<![а-яё])вест(?![а-яё]))",
    re.IGNORECASE,
)
JUNK_TITLE_RE = re.compile(
    r"(подарки\s+подписчикам|раздач|розыгрыш|бесплатн|скидк|товар|магазин|"
    r"подборк|промокод|кейс|казино|ставк|реклам|заработ|инвестиц|обмен|"
    r"куплю|продам|wildberries|ozon|маркет)",
    re.IGNORECASE,
)


def is_tiktoker_relevant(title, username="", about="", query=""):
    title_low = (title or "").lower()
    if JUNK_TITLE_RE.search(title_low):
        return False
    blob = f"{title or ''} {username or ''} {about or ''}".lower()
    if TIKTOKER_MARKER_RE.search(blob):
        return True
    # Общие запросы про тиктокеров: результат может быть каналом с ником
    # без слова tiktok в названии. Заголовок-мусор уже отсеян выше.
    qlow = (query or "").lower()
    return any(word in qlow for word in ("тикток", "tiktok", "токер"))

TYPE_A_MIN_DELAY = 0.6
TYPE_A_MAX_DELAY = 1.8
TYPE_A_COMMENTS = [
    "Можно мне пожалуйста!",
    "Успел!",
    "Я тут, можно мне?",
    "Мне пожалуйста",
]

# Ежедневные бесплатные кейсы в ботах
CASES_ENABLED = os.getenv("CASES_ENABLED", "1") not in ("0", "false", "False")
CASES_START_HOUR = int(os.getenv("CASES_START_HOUR", "6"))   # по Москве
CASES_LOOP_INTERVAL = int(os.getenv("CASES_LOOP_INTERVAL", "3600"))
CASES_WAIT_AFTER_START = float(os.getenv("CASES_WAIT_AFTER_START", "3"))
CASES_WAIT_AFTER_CLICK = float(os.getenv("CASES_WAIT_AFTER_CLICK", "2.5"))
CASES_MAX_CLICKS = int(os.getenv("CASES_MAX_CLICKS", "3"))
MOSCOW_TZ = timezone(timedelta(hours=3))
PLAYWRIGHT_ENABLED = os.getenv("PLAYWRIGHT_ENABLED", "1") not in ("0", "false", "False")
WEBAPP_MAX_CLICKS = int(os.getenv("WEBAPP_MAX_CLICKS", "3"))
WEBAPP_WAIT_AFTER_CLICK = float(os.getenv("WEBAPP_WAIT_AFTER_CLICK", "2.5"))

CASE_FREE_BUTTON_RE = re.compile(
    r"(бесплат\w*|free|ежеднев\w*|daily|открыть\s+кейс|open\s+case|"
    r"забрать|получить\s+кейс|открыть\s+бесплат|free\s+case|кейс\s+бесплат|"
    r"подписаться|подпишись|вступить|вступи|проверить|проверк|участвовать|"
    r"join|subscribe|check|participate)",
    re.IGNORECASE,
)
CASE_BLOCK_BUTTON_RE = re.compile(
    r"(купить|buy|пополн|депозит|deposit|оплат|pay|stars|звезд|ton|gram|"
    r"ставк|bet|приглас|invite|реферал|referral|отправ|друз|подел|share)",
    re.IGNORECASE,
)
CASE_INVITE_RE = re.compile(
    r"(пригласи|пригласить|отправь\s+друзьям|отправить\s+друзьям|"
    r"поделиться\s+с\s+друг|приведи\s+друз|invite\s+friend|referral|реферал)",
    re.IGNORECASE,
)
CASE_RESULT_RE = re.compile(
    r"(выпал\w*|выиграл\w*|вам достал\w*|ваш приз|твой приз|"
    r"поздравля\w*|получил\w*|получен[оаы]?\b|"
    r"you (?:won|got|received)|congrat\w*|minted|t\.me/nft/)",
    re.IGNORECASE,
)

# ========================= ФИЛЬТР =========================

TRIGGER_RE = re.compile(
    r"(?<!\w)(?:"
    r"перв(?:ому|ым|ыми|ые|ых|ый|ая|ое|ую|ой|ого)"
    r"|кто\s+перв\w*"
    r"|напиш\w*"
    r"|выбер\w*"
    r"|закин\w*"
    r"|подар\w*"
    r"|звезд\w*"
    r"|мишк\w*"
    r"|нфт\w*"
    r"|nft\w*"
    r"|star\w*"
    r"|gift\w*"
    r")(?!\w)",
    re.IGNORECASE,
)

STOP_RE = re.compile(
    r"(?<!\w)(?:"
    r"реклам\w*"
    r"|партнер\w*"
    r"|бот(?:а|у|ом|е|ы|ов|ам|ами|ах)?"
    r"|реферал\w*"
    r"|заплат\w*"
    r"|оплат\w*"
    r"|платн\w*"
    r"|промокод\w*"
    r"|казино"
    r"|ставк\w*"
    r")(?!\w)",
    re.IGNORECASE,
)

PROFILE_FACT_RE = re.compile(
    r"(?:"
    r"сколько\s+(?:у\s+(?:меня|тебя|автора|него|нее)\s+)?"
    r"(?:подар\w*|звезд\w*|уров\w*|лет|друз\w*|подписчик\w*)"
    r"|какой\s+(?:у\s+(?:меня|тебя|автора|него|нее)\s+)?"
    r"(?:уровень|уровня|возраст|номер|цвет)"
    r"|какое\s+(?:число|цифр\w*)\s+(?:(?:я|автор|он|она)\s+)?загад\w*"
    r"|загад\w*\s+(?:число|цифр\w*)"
    r"|угад\w*\s+(?:число|цифр\w*)"
    r"|(?:подар\w*|звезд\w*|уров\w*)\s+(?:в|на)\s+профил\w*"
    r"|(?:что|сколько|какой|какая|какое|какие)\s+[^.!?\n]{0,30}профил\w*"
    r"|профил\w*[^.!?\n]{0,25}(?:подар\w*|уров\w*|звезд\w*)"
    r")",
    re.IGNORECASE,
)

CREATIVE_RE = re.compile(
    r"(?:"
    r"расскаж\w*"
    r"|рассказ\w*"
    r"|истори\w*"
    r"|стих\w*"
    r"|сочин\w*"
    r"|придум\w*"
    r"|опиш\w*"
    r"|объясн\w*"
    r"|подел\w*"
    r"|выбер\w*"
    r"|вопрос\w*"
    r"|ответь\w*\s+на\s+вопрос"
    r"|почему\s+(?:именно\s+)?(?:тебе|тебя|ты|вам|вас|вы)"
    r"|почему\s+именно"
    r"|как\s+(?:ты\s+|вы\s+|буд\w*|планиру\w*|собира\w*)?"
    r"[^.!?\n]{0,35}(?:праздн\w*|встреч\w*|отмет\w*|нов\w+\s+год|нг)"
    r"|что\s+(?:бы\s+ты|ты|вы)\s+[^.!?\n]{0,30}"
    r"(?:сдела\w*|взял\w*|выбрал\w*|сказал\w*|подарил\w*|пожела\w*)"
    r"|за\s+что\s+(?:ты|вы|тебя|вас)"
    r"|тво[йяе]\w*\s+(?:любим\w*|планы|истори\w*|мнение|ассоциац\w*)"
    r"|напиш\w*\s+(?:стих\w*|истори\w*|рассказ\w*|сочин\w*|пожела\w*|ответ\w*)"
    r"|как\s+буд\w*\s+(?:праздн\w*|встреч\w*|отмеч\w*)"
    r")",
    re.IGNORECASE,
)

A_REQUEST_RE = re.compile(
    r"(?:"
    r"перв(?:ому|ым|ыми|ые|ых|ый|ая|ое|ую|ой|ого)"
    r"|кто\s+перв\w*"
    r"|успей\w*"
    r"|быстр\w*"
    r"|закин\w*"
    r"|(?:напиш\w*|остав\w*|пиш\w*)[^.!?\n]{0,30}коммент\w*"
    r")",
    re.IGNORECASE,
)

QUESTION_WORD_RE = re.compile(
    r"(?<!\w)(?:как|почему|зачем|что|чем|кто|где|когда|"
    r"какой|какая|какое|какие|сколько|твой|твоя|твое|твои)(?!\w)",
    re.IGNORECASE,
)

GIFT_WORD_RE = re.compile(
    r"(?:подар\w*|мишк\w*|нфт\w*|nft\w*|gift\w*)",
    re.IGNORECASE,
)

# ========================= AI SYSTEM PROMPT =========================

AI_SYSTEM_PROMPT = """Ты обычный человек из Telegram, который быстро пишет комментарий с телефона под постом с раздачей. Твоя задача — ответить на задание из поста так, будто это пишет живой человек, а не нейросеть.

Правила:
1. Пиши просто, разговорно, без пафоса, без канцелярита и без ИИ-клише. Как будто печатаешь быстро с телефона.
2. Запрещены слова и обороты: «безусловно», «поистине», «волшебство», «волшебный», «уютный вечер в кругу близких», «незабываемый», «незабываемо», «важно отметить», «в заключение», «не могу не отметить», «атмосферный», «восхитительный», «потрясающий», «магический», «идеальный».
3. Длина ответа: 1–2 коротких предложения. Если просят стих — ровно 4 простые строчки.
4. Не используй длинное тире (—) и кавычки-ёлочки («»). Смайликов максимум один, а лучше вообще без них.
5. Если просят стих — сделай простой, чуть неровный, жизненный и с юмором, как будто человек придумал его за 15 секунд.
6. Если спрашивают, как будешь праздновать Новый год или что-то личное, отвечай от первого лица максимально приземлённо. Например: «да дома с семьей посижу, салаты поем да в телефон позалипаю, без лишнего пафоса».
7. Не выдумывай точные факты и числа о профиле автора: количество подарков, уровень, загаданное число. Если факт неизвестен, не называй случайное число.
8. Пиши на языке поста: на русском — по-русски, на другом языке — на нём.
9. Верни только текст комментария. Без пояснений, без кавычек вокруг ответа, без подписи и без markdown."""

# ========================= СОСТОЯНИЕ =========================

client = None
ai_client = None
ai_semaphore = None
channels_by_peer = {}
channel_titles = {}
known_identifiers = set()
discussion_cache = {}
joined_discussions = set()
background_tasks = set()
case_bot_entities = {}
case_bots_registered = set()
case_notified_messages = set()
case_baselines = {}
case_bots_muted = set()

# ========================= БАЗА / ЛОГИ =========================

db = sqlite3.connect(DB_FILE, check_same_thread=False)
db.execute("PRAGMA journal_mode=WAL")
db.execute(
    """
    CREATE TABLE IF NOT EXISTS seen_posts (
        chat_id INTEGER NOT NULL,
        msg_id INTEGER NOT NULL,
        processed_at INTEGER NOT NULL,
        PRIMARY KEY (chat_id, msg_id)
    )
    """
)
db.commit()


def log(message):
    print(f"[{datetime.now():%H:%M:%S}] {message}", flush=True)


def is_seen(chat_id, msg_id):
    cur = db.execute(
        "SELECT 1 FROM seen_posts WHERE chat_id = ? AND msg_id = ?",
        (chat_id, msg_id),
    )
    return cur.fetchone() is not None


def mark_seen(chat_id, msg_id):
    db.execute(
        "INSERT OR IGNORE INTO seen_posts (chat_id, msg_id, processed_at) "
        "VALUES (?, ?, ?)",
        (chat_id, msg_id, int(time.time())),
    )
    db.commit()


def normalize_text(text):
    text = (text or "").lower().replace("ё", "е")
    return re.sub(r"\s+", " ", text).strip()


def make_snippet(text, limit=90):
    clean = re.sub(r"\s+", " ", text or "").strip()
    if not clean:
        return "(без текста)"
    return clean[:limit] + ("…" if len(clean) > limit else "")


def post_lag_seconds(message):
    date = getattr(message, "date", None)
    if date is None:
        return 0.0
    try:
        return max(0.0, time.time() - date.timestamp())
    except Exception:
        return 0.0


def plural_ru(n, forms=("подарок", "подарка", "подарков")):
    n = abs(int(n))
    if n % 10 == 1 and n % 100 != 11:
        return forms[0]
    if 2 <= n % 10 <= 4 and not 12 <= n % 100 <= 14:
        return forms[1]
    return forms[2]


# ========================= AI =========================

def sanitize_ai_text(text):
    text = (text or "").strip()
    text = re.sub(r"^```[a-zA-Z]*\s*|\s*```$", "", text).strip()
    text = re.sub(
        r"^(?:комментарий|ответ|текст)\s*[:\-]\s*",
        "",
        text,
        flags=re.IGNORECASE,
    )
    text = text.strip().strip("\"'")
    for ch in ("«", "»", "“", "”", "„"):
        text = text.replace(ch, "")
    text = text.replace(" — ", ", ").replace("—", "-").replace("–", "-")

    lines = [re.sub(r"[ \t]+", " ", line).strip() for line in text.splitlines()]
    text = "\n".join(line for line in lines if line).strip()

    if len(text) > MAX_AI_CHARS:
        cut = text[:MAX_AI_CHARS]
        idx = max(cut.rfind("\n"), cut.rfind("."), cut.rfind("!"), cut.rfind("?"))
        if idx >= 60:
            text = cut[: idx + 1].rstrip()
        else:
            text = cut.rstrip()

    return text


async def generate_ai_reply(post_text):
    if ai_client is None or ai_semaphore is None or genai_types is None:
        return None

    contents = (
        "Текст поста с раздачей:\n"
        f"{post_text[:1800]}\n\n"
        "Напиши один короткий комментарий-ответ на задание из поста. "
        "Верни только текст комментария."
    )

    async with ai_semaphore:
        try:
            response = await asyncio.wait_for(
                ai_client.aio.models.generate_content(
                    model=AI_MODEL,
                    contents=contents,
                    config=genai_types.GenerateContentConfig(
                        system_instruction=AI_SYSTEM_PROMPT,
                        temperature=0.9,
                        max_output_tokens=170,
                    ),
                ),
                timeout=AI_TIMEOUT,
            )
            try:
                raw = response.text or ""
            except Exception:
                raw = ""
            return sanitize_ai_text(raw) or None
        except asyncio.TimeoutError:
            log(f"⚠️ AI не ответил за {AI_TIMEOUT:.0f} сек")
            return None
        except Exception as e:
            log(f"⚠️ Ошибка AI: {type(e).__name__}: {e}")
            return None


# ========================= КЛАССИФИКАТОР =========================

def classify_post(norm):
    """Возвращает тип задания: А, Б или В."""
    if PROFILE_FACT_RE.search(norm):
        return "В"
    if CREATIVE_RE.search(norm):
        return "Б"
    if A_REQUEST_RE.search(norm):
        return "А"
    if "?" in norm and QUESTION_WORD_RE.search(norm):
        return "Б"
    return "А"


# ========================= ФАЙЛ КАНАЛОВ =========================

def ensure_channels_file():
    if not CHANNELS_FILE.exists():
        CHANNELS_FILE.write_text(
            "# Каналы для мониторинга: по одному в строке — @username или ID (-100...)\n"
            "# Примеры:\n"
            "# @some_channel\n"
            "# -1001234567890\n",
            encoding="utf-8",
        )


def normalize_identifier(raw):
    s = (raw or "").split("#", 1)[0].strip().strip("\"'")
    if not s:
        return None

    if s.startswith(("https://t.me/", "http://t.me/", "t.me/")):
        s = s.split("t.me/", 1)[1].split("?", 1)[0].strip("/")
        if not s or s.startswith("+") or s.startswith("joinchat"):
            return None
        s = "@" + s

    if s.startswith("@"):
        return s if len(s) >= 2 else None

    if s.lstrip("-").isdigit():
        return str(int(s))

    if re.fullmatch(r"[A-Za-z][A-Za-z0-9_]{3,}", s):
        return "@" + s

    return None


def read_channel_identifiers():
    ensure_channels_file()
    result = []
    seen = set()
    for line in CHANNELS_FILE.read_text(encoding="utf-8").splitlines():
        ident = normalize_identifier(line)
        if ident and ident.casefold() not in seen:
            seen.add(ident.casefold())
            result.append(ident)
    return result


def append_channel(ident):
    ensure_channels_file()
    existing = CHANNELS_FILE.read_text(encoding="utf-8")
    with CHANNELS_FILE.open("a", encoding="utf-8") as f:
        if existing and not existing.endswith("\n"):
            f.write("\n")
        f.write(ident + "\n")


# ========================= КАНАЛЫ =========================

async def resolve_identifier(client_, ident):
    for attempt in range(2):
        try:
            if ident.startswith("@"):
                return await client_.get_entity(ident)
            return await client_.get_entity(int(ident))
        except errors.FloodWaitError as e:
            wait = int(e.seconds) + 1
            log(f"⏳ FloodWait при поиске {ident}: жду {wait} сек")
            await asyncio.sleep(wait)
            if attempt == 1:
                raise


async def archive_dialog(client_, entity, title):
    if not ARCHIVE_JOINED_CHANNELS:
        return
    try:
        await client_.edit_folder(entity, 1)
        log(f"📦 Канал в архиве: {title}")
    except errors.FloodWaitError as e:
        wait = int(e.seconds) + 1
        log(f"⏳ FloodWait при архивировании {title}: жду {wait} сек")
        await asyncio.sleep(wait)
        try:
            await client_.edit_folder(entity, 1)
            log(f"📦 Канал в архиве: {title}")
        except Exception:
            pass
    except Exception as e:
        log(f"⚠️ Не удалось архивировать {title}: {type(e).__name__}: {e}")


async def mute_dialog(client_, entity, title):
    if not MUTE_JOINED_CHANNELS:
        return
    try:
        peer = await client_.get_input_entity(entity)
        await client_(
            UpdateNotifySettingsRequest(
                peer=InputNotifyPeer(peer),
                settings=InputPeerNotifySettings(
                    show_previews=False,
                    mute_until=datetime.now(timezone.utc) + timedelta(days=3650),
                ),
            )
        )
        log(f"🔕 Уведомления выключены: {title}")
    except errors.FloodWaitError as e:
        wait = int(e.seconds) + 1
        log(f"⏳ FloodWait при отключении уведомлений {title}: жду {wait} сек")
        await asyncio.sleep(wait)
    except Exception as e:
        log(f"⚠️ Не удалось выключить уведомления {title}: {type(e).__name__}: {e}")


def remove_channel_identifiers(identifiers):
    keys = {x.casefold() for x in identifiers if x}
    if not keys or not CHANNELS_FILE.exists():
        return
    lines = CHANNELS_FILE.read_text(encoding="utf-8").splitlines()
    kept = []
    for line in lines:
        ident = normalize_identifier(line)
        if ident and ident.casefold() in keys:
            continue
        kept.append(line)
    CHANNELS_FILE.write_text("\n".join(kept) + "\n", encoding="utf-8")


async def get_channel_activity(client_, entity, label):
    """Возвращает (True/False/None, дата последнего поста). None — не удалось проверить."""
    try:
        msgs = await client_.get_messages(entity, limit=1)
    except errors.FloodWaitError as e:
        wait = int(e.seconds) + 1
        log(f"⏳ FloodWait при проверке активности {label}: жду {wait} сек")
        await asyncio.sleep(wait)
        return None, None
    except Exception as e:
        log(f"⚠️ Не удалось проверить активность {label}: {type(e).__name__}: {e}")
        return None, None

    if not msgs:
        return False, None
    last_date = getattr(msgs[0], "date", None)
    if last_date is None:
        return False, None
    try:
        if last_date.tzinfo is None:
            last_date = last_date.replace(tzinfo=timezone.utc)
        age_days = (datetime.now(timezone.utc) - last_date).total_seconds() / 86400
    except Exception:
        return None, None
    return age_days <= CHANNEL_MAX_INACTIVE_DAYS, last_date


async def is_channel_active_for_join(client_, entity, label):
    active, last_date = await get_channel_activity(client_, entity, label)
    if active is True:
        return True
    if active is False:
        when = last_date.strftime("%Y-%m-%d") if last_date else "нет постов"
        log(f"⏭ Неактивный канал {label}: последний пост {when}")
    else:
        log(f"⚠️ Активность {label} не проверена — не подписываюсь")
    return False


async def leave_channel(client_, entity, label):
    try:
        await client_(LeaveChannelRequest(entity))
        log(f"🚪 Отписался от неактивного канала: {label}")
    except errors.FloodWaitError as e:
        wait = int(e.seconds) + 1
        log(f"⏳ FloodWait при отписке от {label}: жду {wait} сек")
        await asyncio.sleep(wait)
    except errors.RPCError as e:
        if "USER_NOT_PARTICIPANT" not in str(e).upper():
            log(f"⚠️ Не удалось отписаться от {label}: {type(e).__name__}: {e}")
    except Exception as e:
        log(f"⚠️ Не удалось отписаться от {label}: {type(e).__name__}: {e}")


async def process_unsubscribe_list(client_):
    if not UNSUBSCRIBE_FILE.exists():
        return
    idents = []
    for line in UNSUBSCRIBE_FILE.read_text(encoding="utf-8").splitlines():
        ident = normalize_identifier(line)
        if ident:
            idents.append(ident)
    if not idents:
        return
    log(f"🧹 Отписываюсь от {len(idents)} каналов из unsubscribe.txt")
    done = []
    for ident in idents:
        try:
            entity = await resolve_identifier(client_, ident)
        except Exception as e:
            log(f"⚠️ Не найден при отписке {ident}: {type(e).__name__}: {e}")
            done.append(ident)
            continue
        if isinstance(entity, Channel) and getattr(entity, "broadcast", False):
            if not getattr(entity, "left", False):
                await leave_channel(client_, entity, ident)
            else:
                log(f"ℹ️ Уже не подписан: {ident}")
        done.append(ident)
        await asyncio.sleep(0.3)
    remove_channel_identifiers(done)
    add_blocked_identifiers(done)
    UNSUBSCRIBE_FILE.write_text("# Очищено после выполнения\n", encoding="utf-8")
    log(f"🧹 Отписка выполнена: {len(done)}")


async def cleanup_junk_subscriptions(client_):
    if not CLEANUP_JUNK_CHANNELS:
        return
    try:
        dialogs = await client_.get_dialogs()
    except Exception as e:
        log(f"⚠️ Не удалось получить диалоги для чистки: {type(e).__name__}: {e}")
        return
    removed = []
    for dialog in dialogs:
        entity = getattr(dialog, "entity", None)
        if not isinstance(entity, Channel) or not getattr(entity, "broadcast", False):
            continue
        title = getattr(entity, "title", None) or ""
        username = getattr(entity, "username", None) or ""
        if JUNK_TITLE_RE.search(title.lower()) and not is_tiktoker_relevant(title, username):
            label = f"{title} (@{username})" if username else f"{title} ({entity.id})"
            log(f"🧹 Мусорный канал, отписываюсь: {label}")
            if not getattr(entity, "left", False):
                await leave_channel(client_, entity, label)
            removed.append("@" + username if username else str(entity.id))
            await asyncio.sleep(0.5)
    if removed:
        remove_channel_identifiers(removed)


async def ensure_joined(client_, entity, force=False):
    if not AUTO_JOIN_CHANNELS:
        return
    if not force and not getattr(entity, "left", False):
        return

    title = getattr(entity, "title", None) or str(getattr(entity, "id", "?"))
    try:
        await client_(JoinChannelRequest(entity))
        log(f"🔗 Вступил в канал: {title}")
    except errors.UserAlreadyParticipantError:
        pass
    except errors.FloodWaitError as e:
        wait = int(e.seconds) + 1
        log(f"⏳ FloodWait при вступлении в {title}: жду {wait} сек")
        await asyncio.sleep(wait)
    except errors.RPCError as e:
        log(f"⚠️ Не удалось вступить в {title}: {type(e).__name__}: {e}")
        return


async def register_entity(client_, entity, force_join=False):
    peer_id = utils.get_peer_id(entity)
    if peer_id in channels_by_peer:
        return False

    title = getattr(entity, "title", None) or str(peer_id)
    username = getattr(entity, "username", None)
    display = f"{title} (@{username})" if username else title

    await ensure_joined(client_, entity, force=force_join)
    await archive_dialog(client_, entity, title)
    await mute_dialog(client_, entity, title)

    channels_by_peer[peer_id] = entity
    channel_titles[peer_id] = display
    client_.add_event_handler(on_new_post, events.NewMessage(chats=entity))
    log(f"📡 Наблюдаю: {display}")
    return True


async def load_channels(client_):
    added = 0
    for ident in read_channel_identifiers():
        key = ident.casefold()
        if key in known_identifiers:
            continue
        known_identifiers.add(key)
        if key in read_blocked_identifiers():
            log(f"🚫 {ident} в blocked_channels.txt — пропускаю")
            remove_channel_identifiers([ident])
            continue

        try:
            entity = await resolve_identifier(client_, ident)
        except errors.FloodWaitError as e:
            known_identifiers.discard(key)
            log(f"⏳ FloodWait при загрузке {ident}: {e.seconds} сек")
            continue
        except Exception as e:
            log(f"⚠️ Не удалось найти {ident}: {type(e).__name__}: {e}")
            continue

        if not isinstance(entity, Channel) or not getattr(entity, "broadcast", False):
            log(f"⚠️ {ident} — не broadcast-канал, пропускаю")
            continue

        if CLEANUP_INACTIVE_CHANNELS:
            active, last_date = await get_channel_activity(client_, entity, ident)
            if active is False:
                when = last_date.strftime("%Y-%m-%d") if last_date else "нет постов"
                log(f"🧹 Убираю неактивный канал {ident}: последний пост {when}")
                await leave_channel(client_, entity, ident)
                remove_channel_identifiers([ident])
                continue

        if await register_entity(client_, entity):
            added += 1
    return added


async def reload_channels_loop(client_):
    while True:
        await asyncio.sleep(RELOAD_INTERVAL)
        try:
            added = await load_channels(client_)
            if added:
                log(f"🔄 channels.txt перечитан, новых каналов: {added}")
        except asyncio.CancelledError:
            raise
        except Exception as e:
            log(f"❌ Ошибка перечитывания channels.txt: {type(e).__name__}: {e}")


# ========================= ПОИСК КАНАЛОВ =========================

def _tgstat_search_sync(query, limit=50):
    params = {
        "token": TGSTAT_API_TOKEN,
        "q": query,
        "search_by_description": 1,
        "peer_type": "channel",
        "language": "russian",
        "country": TGSTAT_COUNTRY,
        "limit": limit,
    }
    url = "https://api.tgstat.ru/channels/search?" + urllib.parse.urlencode(params)
    req = urllib.request.Request(url, headers={"User-Agent": "giveaway-sniper/1.0"})
    with urllib.request.urlopen(req, timeout=25) as resp:
        data = json.loads(resp.read().decode("utf-8", "replace"))
    if data.get("status") != "ok":
        raise RuntimeError(str(data.get("error") or data))
    return (data.get("response") or {}).get("items") or []


async def discover_tgstat_channels(client_, limit):
    added = 0
    for query in TGSTAT_QUERIES:
        if added >= limit:
            break
        try:
            items = await asyncio.to_thread(_tgstat_search_sync, query, 50)
        except Exception as e:
            msg = str(e)
            log(f"⚠️ TGStat «{query}»: {type(e).__name__}: {msg}")
            if "no_active_subscription" in msg or "invalid_token" in msg:
                break
            continue

        for item in items:
            if added >= limit:
                break
            username = str(item.get("username") or "").lstrip("@").strip()
            if not username:
                continue
            ident = "@" + username
            key = ident.casefold()
            if key in known_identifiers or key in read_blocked_identifiers():
                continue
            title = item.get("title") or username
            about = item.get("about") or ""
            if not is_tiktoker_relevant(title, username, about, query):
                known_identifiers.add(key)
                continue
            known_identifiers.add(key)
            try:
                entity = await resolve_identifier(client_, ident)
            except Exception as e:
                log(f"⚠️ TGStat: не удалось получить {ident}: {type(e).__name__}: {e}")
                continue
            if not isinstance(entity, Channel) or not getattr(entity, "broadcast", False):
                continue
            if getattr(entity, "megagroup", False) or getattr(entity, "scam", False) or getattr(entity, "fake", False):
                continue
            if not await is_channel_active_for_join(client_, entity, f"@{username}"):
                continue
            if await register_entity(client_, entity, force_join=True):
                append_channel(ident)
                added += 1
                log(f"🔎 TGStat: добавлен {ident} — {title}")
    return added


async def discover_telegram_channels(client_, limit):
    added = 0
    for query in TELEGRAM_SEARCH_QUERIES:
        if added >= limit:
            break
        try:
            res = await client_(SearchRequest(q=query, limit=30))
        except errors.FloodWaitError as e:
            wait = int(e.seconds) + 1
            log(f"⏳ FloodWait при поиске «{query}»: жду {wait} сек")
            await asyncio.sleep(wait)
            continue
        except Exception as e:
            log(f"⚠️ Telegram-поиск «{query}»: {type(e).__name__}: {e}")
            continue

        for chat in (getattr(res, "chats", None) or []):
            if added >= limit:
                break
            if not isinstance(chat, Channel) or not getattr(chat, "broadcast", False):
                continue
            if getattr(chat, "megagroup", False) or getattr(chat, "scam", False) or getattr(chat, "fake", False):
                continue
            username = getattr(chat, "username", None)
            if not username:
                continue
            ident = "@" + username
            key = ident.casefold()
            if key in known_identifiers or key in read_blocked_identifiers():
                continue
            known_identifiers.add(key)
            title = getattr(chat, "title", None) or username
            if not is_tiktoker_relevant(title, username, query=query):
                continue
            if not await is_channel_active_for_join(client_, chat, f"@{username}"):
                continue
            if await register_entity(client_, chat, force_join=True):
                append_channel(ident)
                added += 1
                log(f"🔎 Telegram-поиск: добавлен {ident} — {title}")
    return added


async def discover_new_channels(client_):
    added = 0
    if TGSTAT_API_TOKEN:
        added = await discover_tgstat_channels(client_, DISCOVERY_MAX_ADD)
        if added:
            log(f"🔎 TGStat: добавлено каналов: {added}")
    else:
        log("⚠️ TGSTAT_API_TOKEN не задан — ищу через Telegram SearchRequest")

    if added < DISCOVERY_MAX_ADD:
        rest = DISCOVERY_MAX_ADD - added
        found = await discover_telegram_channels(client_, rest)
        added += found
        if found:
            log(f"🔎 Telegram-поиск: добавлено каналов: {found}")

    if not added:
        log("🔎 Поиск каналов: новых не найдено")
    return added


# ========================= ФАКТЫ / УВЕДОМЛЕНИЯ =========================

def build_post_link(channel, message):
    username = getattr(channel, "username", None)
    if username:
        return f"https://t.me/{username}/{message.id}"
    cid = getattr(channel, "id", None)
    if cid:
        return f"https://t.me/c/{cid}/{message.id}"
    return "(ссылка недоступна)"


async def try_get_profile_gift_count(client_, channel, message):
    """Пробует узнать число подарков в профиле через GetUserStarGiftsRequest."""
    if GetUserStarGiftsRequest is None:
        return None

    target = None
    try:
        from_id = getattr(message, "from_id", None)
        if from_id is not None:
            entity = await client_.get_entity(from_id)
            if isinstance(entity, User):
                target = entity
    except Exception:
        target = None

    if target is None:
        target = channel

    try:
        result = await client_(
            GetUserStarGiftsRequest(user_id=target, offset="", limit=100)
        )
    except Exception as e:
        log(f"⚠️ GetUserStarGiftsRequest не сработал: {type(e).__name__}: {e}")
        return None

    count = getattr(result, "count", None)
    if isinstance(count, int):
        return count

    gifts = getattr(result, "gifts", None)
    if gifts is None:
        gifts = getattr(result, "star_gifts", None)
    if gifts is not None:
        try:
            return len(gifts)
        except Exception:
            return None
    return None


async def notify_saved(client_, channel, message, title, reason, text):
    link = build_post_link(channel, message)
    body = (
        "❓ Нужен точный ответ (тип В)\n"
        f"Канал: {title}\n"
        f"Ссылка на пост: {link}\n"
        f"Причина: {reason}\n"
        f"Текст поста: {make_snippet(text, 350)}"
    )

    for attempt in range(2):
        try:
            await client_.send_message("me", body, link_preview=False)
            return True, link
        except errors.FloodWaitError as e:
            wait = int(e.seconds) + 1
            log(f"⏳ FloodWait при уведомлении в Избранное: жду {wait} сек")
            await asyncio.sleep(wait)
            if attempt == 1:
                break
        except Exception as e:
            log(f"⚠️ Не удалось отправить уведомление в Избранное: {type(e).__name__}: {e}")
            break

    return False, link


# ========================= БЕСПЛАТНЫЕ КЕЙСЫ В БОТАХ =========================

def moscow_day():
    return datetime.now(MOSCOW_TZ).date().isoformat()


def read_blocked_identifiers():
    if not BLOCKED_FILE.exists():
        return set()
    result = set()
    for line in BLOCKED_FILE.read_text(encoding="utf-8").splitlines():
        ident = normalize_identifier(line)
        if ident:
            result.add(ident.casefold())
    return result


def add_blocked_identifiers(identifiers):
    existing = set()
    if BLOCKED_FILE.exists():
        existing = {l.strip() for l in BLOCKED_FILE.read_text(encoding="utf-8").splitlines() if l.strip()}
    lines = [l for l in existing]
    for ident in identifiers:
        norm = normalize_identifier(ident)
        if norm and norm.casefold() not in {x.casefold() for x in existing if not x.startswith("#")}:
            lines.append(norm)
    try:
        BLOCKED_FILE.write_text(
            "# Каналы, на которые больше нельзя подписываться\n"
            + "\n".join(l for l in lines if not l.startswith("#")) + "\n",
            encoding="utf-8",
        )
    except Exception as e:
        log(f"⚠️ Не удалось обновить blocked_channels.txt: {type(e).__name__}: {e}")


def read_case_bots():
    if not CASE_BOTS_FILE.exists():
        return []
    result = []
    seen = set()
    for line in CASE_BOTS_FILE.read_text(encoding="utf-8").splitlines():
        s = line.split("#", 1)[0].strip().lstrip("@")
        if not s:
            continue
        key = s.casefold()
        if key not in seen:
            seen.add(key)
            result.append(s)
    return result


def load_case_state():
    try:
        if not CASE_STATE_FILE.exists():
            return {}
        data = json.loads(CASE_STATE_FILE.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def save_case_state(state):
    try:
        CASE_STATE_FILE.write_text(
            json.dumps(state, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
    except Exception as e:
        log(f"⚠️ [Кейсы] не удалось сохранить состояние: {type(e).__name__}: {e}")


def load_case_status():
    try:
        if not CASE_STATUS_FILE.exists():
            return {}
        data = json.loads(CASE_STATUS_FILE.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def save_case_status(data):
    try:
        CASE_STATUS_FILE.write_text(
            json.dumps(data, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
    except Exception as e:
        log(f"⚠️ [Кейсы] не удалось сохранить статусы: {type(e).__name__}: {e}")


def set_case_status(username, status, detail=""):
    data = load_case_status()
    data[username] = {
        "time": datetime.now(MOSCOW_TZ).strftime("%Y-%m-%d %H:%M:%S"),
        "status": str(status)[:100],
        "detail": str(detail or "")[:900],
    }
    save_case_status(data)


def short_drop_text(text, limit=140):
    raw = text or ""
    lines = [re.sub(r"\s+", " ", line).strip() for line in raw.splitlines() if line.strip()]
    key = re.compile(
        r"(выпал|выиграл|получил|получен|поздравл|ваш приз|твой приз|nft|нфт|подар|gift|won|received|minted)",
        re.IGNORECASE,
    )
    candidates = [line for line in lines if key.search(line) and len(line) <= 220]
    result = candidates[0] if candidates else (lines[0] if lines else "(без текста)")
    result = re.sub(r"\s+", " ", result).strip()
    return result[:limit] + ("…" if len(result) > limit else "")


def append_case_report(username, text):
    stamp = datetime.now(MOSCOW_TZ).strftime("%Y-%m-%d %H:%M")
    existing = ""
    if CASES_REPORT_FILE.exists():
        existing = CASES_REPORT_FILE.read_text(encoding="utf-8").strip()
    if not existing or existing == "Пока ничего не выпадало.":
        existing = "🎁 ОТЧЁТ ПО КЕЙСАМ"
    entry = f"[{stamp}] @{username}: {short_drop_text(text)}"
    content = existing.rstrip() + "\n\n" + entry
    try:
        CASES_REPORT_FILE.write_text(content + "\n", encoding="utf-8")
    except Exception as e:
        log(f"⚠️ [Кейсы] не удалось записать отчёт: {type(e).__name__}: {e}")


async def send_report_to_bot(text):
    if not REPORT_BOT_TOKEN or not REPORT_BOT_ALLOWED_USER:
        log("⚠️ [Отчёт] REPORT_BOT_TOKEN или REPORT_BOT_ALLOWED_USER не заданы")
        return False
    try:
        await asyncio.to_thread(
            _bot_send_chunks_sync,
            REPORT_BOT_TOKEN,
            REPORT_BOT_ALLOWED_USER,
            text,
        )
        return True
    except Exception as e:
        log(f"⚠️ [Отчёт] не удалось отправить в бота: {type(e).__name__}: {e}")
        return False


async def notify_case_result(client_, username, text, message_id=None):
    key = (username.casefold(), message_id)
    if message_id is not None and key in case_notified_messages:
        return
    if message_id is not None:
        case_notified_messages.add(key)
    short = short_drop_text(text)
    append_case_report(username, short)
    body = f"🎁 @{username}: {short}"
    if await send_report_to_bot(body):
        log(f"📩 [Кейсы] @{username}: результат отправлен в отчёт-бота")


async def sync_case_report_from_saved(client_):
    try:
        msgs = await client_.get_messages("me", limit=300)
    except Exception as e:
        log(f"⚠️ [Кейсы] не удалось прочитать Избранное: {type(e).__name__}: {e}")
        return
    entries = []
    for msg in msgs or []:
        text = msg.message or ""
        if not text.startswith("🎁 @"):
            continue
        date = getattr(msg, "date", None)
        stamp = date.astimezone(MOSCOW_TZ).strftime("%Y-%m-%d %H:%M") if date else ""
        short_line = text.replace("🎁 ", "", 1).strip()
        entries.append((stamp, short_line))
    entries.sort(key=lambda x: x[0])
    if entries:
        content = "🎁 ОТЧЁТ ПО КЕЙСАМ\n\n" + "\n".join(
            f"[{stamp}] {short_line}" for stamp, short_line in entries
        )
    else:
        content = "Пока ничего не выпадало."
    try:
        CASES_REPORT_FILE.write_text(content + "\n", encoding="utf-8")
    except Exception as e:
        log(f"⚠️ [Кейсы] не удалось сохранить отчёт: {type(e).__name__}: {e}")
    log(f"📊 [Кейсы] отчёт синхронизирован из Избранного: записей {len(entries)}")


def build_cases_report_text():
    text = ""
    if CASES_REPORT_FILE.exists():
        text = CASES_REPORT_FILE.read_text(encoding="utf-8").strip()
    if not text or text == "Пока ничего не выпадало.":
        text = "🎁 Отчёт по кейсам\n\nПока ничего не выпадало."
    return text


def build_channels_report_text():
    lines = ["📡 Отслеживаемые каналы:"]
    idents = read_channel_identifiers()
    if idents:
        lines.extend(idents)
    else:
        lines.append("(пусто)")
    return "\n".join(lines)


def build_status_report_text():
    state = load_case_state()
    dates = [d for d in state.values() if isinstance(d, str)]
    last = max(dates) if dates else "нет"
    return (
        "🤖 giveaway-sniper работает\n"
        f"Каналов в списке: {len(read_channel_identifiers())}\n"
        f"Ботов с кейсами: {len(read_case_bots())}\n"
        f"Последний запуск кейсов: {last} (МСК)"
    )


def build_bots_report_text():
    statuses = load_case_status()
    lines = ["📋 Статусы ботов:"]
    for username in read_case_bots():
        info = statuses.get(username)
        if not info:
            lines.append(f"@{username}: ещё не запускался")
        else:
            lines.append(f"@{username}: {info.get('status', '?')} — {info.get('detail', '')[:250]}")
    return "\n".join(lines)


def _bot_api_sync(method, token, params=None, timeout=35):
    url = f"https://api.telegram.org/bot{token}/{method}"
    data = urllib.parse.urlencode(params or {}).encode()
    req = urllib.request.Request(
        url,
        data=data,
        headers={"User-Agent": "giveaway-sniper/1.0"},
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.loads(resp.read().decode("utf-8", "replace"))


def _bot_send_chunks_sync(token, chat_id, text):
    text = text or "(пусто)"
    chunks = [text[i:i + 3900] for i in range(0, len(text), 3900)] or ["(пусто)"]
    for chunk in chunks:
        _bot_api_sync(
            "sendMessage",
            token,
            {
                "chat_id": chat_id,
                "text": chunk,
                "disable_web_page_preview": "true",
            },
            timeout=25,
        )


async def report_bot_loop(client_):
    if not REPORT_BOT_TOKEN:
        return
    log("🤖 Отчёт-бот запущен")
    offset = 0
    while True:
        try:
            res = await asyncio.to_thread(
                _bot_api_sync,
                "getUpdates",
                REPORT_BOT_TOKEN,
                {"timeout": 25, "offset": offset, "allowed_updates": json.dumps(["message"])},
                35,
            )
            if not res.get("ok"):
                log(f"⚠️ [Отчёт-бот] getUpdates: {res.get('description')}")
                await asyncio.sleep(5)
                continue
            for update in res.get("result") or []:
                offset = max(offset, int(update.get("update_id", 0)) + 1)
                msg = update.get("message") or {}
                chat = msg.get("chat") or {}
                user = msg.get("from") or {}
                uid = user.get("id")
                if REPORT_BOT_ALLOWED_USER and uid != REPORT_BOT_ALLOWED_USER:
                    continue
                chat_id = chat.get("id")
                if not chat_id:
                    continue
                text = (msg.get("text") or "").strip().lower()
                if text.startswith("/channels"):
                    answer = build_channels_report_text()
                elif text.startswith("/status"):
                    answer = build_status_report_text()
                elif text.startswith("/bots"):
                    answer = build_bots_report_text()
                else:
                    answer = build_cases_report_text()
                await asyncio.to_thread(_bot_send_chunks_sync, REPORT_BOT_TOKEN, chat_id, answer)
        except asyncio.CancelledError:
            raise
        except Exception as e:
            log(f"⚠️ [Отчёт-бот] {type(e).__name__}: {e}")
            await asyncio.sleep(3)


async def on_case_bot_message(event):
    try:
        if event.out:
            return
        msg = event.message
        text = msg.message or ""
        if not text or not CASE_RESULT_RE.search(text):
            return
        username = None
        for peer_id, (uname, ent) in case_bot_entities.items():
            if peer_id == event.chat_id:
                username = uname
                break
        if username is None:
            chat = getattr(event, "chat", None)
            username = getattr(chat, "username", None) or str(event.chat_id)
        await notify_case_result(client, username, text, msg.id)
    except Exception as e:
        log(f"⚠️ [Кейсы] ошибка обработчика сообщения бота: {type(e).__name__}: {e}")


async def ensure_case_bot_handler(client_, username, entity):
    peer_id = utils.get_peer_id(entity)
    case_bot_entities[peer_id] = (username, entity)
    if peer_id in case_bots_registered:
        return
    case_bots_registered.add(peer_id)
    client_.add_event_handler(on_case_bot_message, events.NewMessage(chats=entity))


def message_has_webapp(msg):
    for row in (getattr(msg, "buttons", None) or []):
        for btn in row:
            raw = getattr(btn, "button", None)
            cls = type(raw).__name__.lower() if raw is not None else ""
            if "webapp" in cls or "webview" in cls:
                return True
    return False


def iter_callback_buttons(msg):
    for row in (getattr(msg, "buttons", None) or []):
        for btn in row:
            text = getattr(btn, "text", None) or ""
            if not text:
                continue
            # Нажимаем только callback-кнопки, а не URL/WebApp
            if getattr(btn, "data", None) is None:
                continue
            yield text


async def scan_case_messages(client_, username, entity):
    try:
        msgs = await client_.get_messages(entity, limit=8)
    except Exception:
        return
    baseline = case_baselines.get(username, 0)
    for msg in msgs or []:
        if (msg.id or 0) <= baseline:
            continue
        text = msg.message or ""
        if text and CASE_RESULT_RE.search(text):
            await notify_case_result(client_, username, text, msg.id)


def extract_url_buttons(msg):
    out = []
    for row in (getattr(msg, "buttons", None) or []):
        for btn in row:
            raw = getattr(btn, "button", None)
            url = getattr(raw, "url", None) or getattr(btn, "url", None)
            text = getattr(btn, "text", None) or getattr(raw, "text", None) or ""
            if url:
                out.append((url, text))
    return out


async def notify_invite_once(username, detail=""):
    key = (username.casefold(), "invite")
    if key in case_notified_messages:
        return
    case_notified_messages.add(key)
    set_case_status(username, "invite_required", detail or "нужно пригласить друга/отправить друзьям")
    await send_report_to_bot(
        f"⚠️ @{username}: нужно пригласить друга/отправить друзьям — сделай вручную"
    )


async def handle_bot_conditions(client_, username, entity):
    invited = False
    for _ in range(2):
        try:
            msgs = await client_.get_messages(entity, limit=8)
        except Exception:
            break
        acted = False
        for msg in reversed(msgs or []):
            text = msg.message or ""
            if CASE_INVITE_RE.search(text):
                invited = True
            for url, btn_text in extract_url_buttons(msg):
                context = f"{text} {btn_text}".lower()
                if not re.search(r"(подпис|вступ|канал|чат|услови|join|subscribe|провер)", context):
                    continue
                m = re.search(r"(?:t\.me|telegram\.me)/([A-Za-z0-9_]+)", url)
                if not m:
                    continue
                target_name = m.group(1)
                if target_name.lower() in ("joinchat", username.lower()):
                    continue
                try:
                    target = await resolve_identifier(client_, "@" + target_name)
                except Exception as e:
                    log(f"⚠️ [Кейсы] @{username}: условие-канал @{target_name} не найден: {type(e).__name__}: {e}")
                    continue
                if not isinstance(target, Channel) or not getattr(target, "broadcast", False):
                    continue
                if getattr(target, "left", True):
                    await ensure_joined(client_, target, force=True)
                    log(f"✅ [Кейсы] @{username}: выполнил условие — подписка на @{target_name}")
                await mute_dialog(client_, target, f"@{target_name}")
                await archive_dialog(client_, target, f"@{target_name}")
                acted = True
            for btn_text in iter_callback_buttons(msg):
                low = btn_text.lower()
                if CASE_INVITE_RE.search(low) or CASE_BLOCK_BUTTON_RE.search(low):
                    continue
                if re.search(
                    r"(проверить|проверк|я\s+подписался|подписался|готово|продолжить|участвовать|check|continue)",
                    low,
                ):
                    try:
                        await msg.click(text=btn_text)
                        log(f"✅ [Кейсы] @{username}: нажал условие «{btn_text}»")
                        acted = True
                    except Exception as e:
                        log(f"⚠️ [Кейсы] @{username}: условие «{btn_text}» не нажалось: {type(e).__name__}: {e}")
        if invited:
            return "invite"
        if not acted:
            break
        await asyncio.sleep(1.5)
    return "invite" if invited else "ok"


async def click_case_buttons(client_, username, entity):
    clicked = 0
    for _ in range(CASES_MAX_CLICKS):
        await scan_case_messages(client_, username, entity)
        try:
            msgs = await client_.get_messages(entity, limit=8)
        except Exception:
            break
        target_msg = None
        target_text = None
        for msg in (msgs or []):
            for btn_text in iter_callback_buttons(msg):
                low = btn_text.lower()
                if CASE_BLOCK_BUTTON_RE.search(low):
                    continue
                if CASE_FREE_BUTTON_RE.search(low):
                    target_msg = msg
                    target_text = btn_text
                    break
            if target_msg is not None:
                break
        if target_msg is None:
            if any(message_has_webapp(m) for m in (msgs or [])):
                log(f"📱 [Кейсы] @{username}: есть WebApp-кнопка, пробую открыть через Playwright")
            break
        try:
            await target_msg.click(text=target_text)
            clicked += 1
            log(f"🎰 [Кейсы] @{username}: нажал «{target_text}»")
        except errors.FloodWaitError as e:
            wait = int(e.seconds) + 1
            log(f"⏳ [Кейсы] FloodWait при клике: жду {wait} сек")
            await asyncio.sleep(wait)
            break
        except Exception as e:
            log(f"⚠️ [Кейсы] @{username}: кнопка «{target_text}» не нажалась: {type(e).__name__}: {e}")
            break
        await asyncio.sleep(CASES_WAIT_AFTER_CLICK)
    await scan_case_messages(client_, username, entity)
    return clicked


def extract_webapp_buttons(msg):
    out = []
    for row in (getattr(msg, "buttons", None) or []):
        for btn in row:
            raw = getattr(btn, "button", None)
            cls = type(raw).__name__.lower() if raw is not None else ""
            url = getattr(raw, "url", None) or getattr(btn, "url", None)
            if url and ("webview" in cls or "webapp" in cls):
                out.append((url, "simple" in cls))
    return out


async def find_webapp_button(client_, entity, username):
    try:
        msgs = await client_.get_messages(entity, limit=10)
    except Exception:
        msgs = []
    for msg in msgs or []:
        buttons = extract_webapp_buttons(msg)
        if buttons:
            url, is_simple = buttons[0]
            return url, ("simple" if is_simple else "inline")
    # Кнопка меню бота / главный Mini App
    try:
        full = await client_(GetFullUserRequest(entity))
        full_user = getattr(full, "full_user", None)
        bot_info = getattr(full_user, "bot_info", None) if full_user else None
        menu_button = getattr(bot_info, "menu_button", None) if bot_info else None
        url = getattr(menu_button, "url", None) if menu_button else None
        if url:
            return url, "menu"
    except Exception as e:
        log(f"⚠️ [Кейсы] @{username}: не удалось получить menu button: {type(e).__name__}: {e}")
    if getattr(entity, "bot_has_main_app", False):
        return f"https://t.me/{username}", "main"
    return None


async def get_visible_button_texts(page):
    js = r'''
    () => {
      const els = Array.from(document.querySelectorAll('button, a, [role="button"], [onclick], [class*="btn"], [class*="button"]'));
      const out = [];
      for (const el of els) {
        const style = window.getComputedStyle(el);
        if (style.display === 'none' || style.visibility === 'hidden' || el.disabled) continue;
        const r = el.getBoundingClientRect();
        if (r.width < 5 || r.height < 5) continue;
        const t = (el.innerText || el.textContent || el.getAttribute('aria-label') || '').trim().replace(/\s+/g, ' ');
        if (t && t.length <= 80 && !out.includes(t)) out.push(t);
        if (out.length >= 40) break;
      }
      return out;
    }
    '''
    try:
        return await page.evaluate(js)
    except Exception:
        return []


async def click_webapp_free_button(page):
    js = r'''
    () => {
      const free = /(бесплат|free|ежеднев|daily|открыть|open|кейс|case|забрать|получить|claim)/i;
      const block = /(купить|buy|пополн|депозит|deposit|оплат|pay|stars|звезд|ton|gram|ставк|bet|приглас|invite|реферал|referral)/i;
      const els = Array.from(document.querySelectorAll('button, a, [role="button"], [onclick], [class*="btn"], [class*="button"]'));
      for (const el of els) {
        const style = window.getComputedStyle(el);
        if (style.display === 'none' || style.visibility === 'hidden' || el.disabled) continue;
        const r = el.getBoundingClientRect();
        if (r.width < 5 || r.height < 5) continue;
        const t = (el.innerText || el.textContent || el.getAttribute('aria-label') || '').trim();
        if (!t || t.length > 80) continue;
        if (block.test(t)) continue;
        if (!free.test(t)) continue;
        el.click();
        return t;
      }
      return '';
    }
    '''
    try:
        clicked_text = await page.evaluate(js)
    except Exception:
        return None
    if clicked_text:
        log(f"🖱 [Кейсы WebApp]: нажал «{clicked_text[:60]}»")
        return clicked_text
    return None


async def notify_webapp_result(client_, username, text, screenshot_path):
    key = (username.casefold(), f"webapp-{moscow_day()}")
    if key in case_notified_messages:
        return
    case_notified_messages.add(key)
    short = short_drop_text(text)
    append_case_report(username, short)
    body = f"🎁 @{username}: {short}"
    if await send_report_to_bot(body):
        log(f"📩 [Кейсы WebApp] @{username}: результат отправлен в отчёт-бота")
    try:
        os.remove(screenshot_path)
    except Exception:
        pass


async def open_case_in_webapp(client_, username, bot_entity, button_url, mode):
    if not PLAYWRIGHT_ENABLED or async_playwright is None:
        log(f"⚠️ [Кейсы WebApp] @{username}: Playwright не установлен — пропускаю")
        set_case_status(username, "playwright_missing", "Playwright не установлен")
        return
    set_case_status(username, "webapp_request", f"mode={mode}, url={button_url[:160]}")
    try:
        if mode == "simple":
            res = await client_(
                RequestSimpleWebViewRequest(bot=bot_entity, platform="android", url=button_url)
            )
        else:
            kwargs = {
                "peer": bot_entity,
                "bot": bot_entity,
                "platform": "android",
                "url": button_url,
            }
            if mode in ("menu", "main"):
                kwargs["from_bot_menu"] = True
            res = await client_(RequestWebViewRequest(**kwargs))
        web_url = getattr(res, "url", None)
    except errors.FloodWaitError as e:
        wait = int(e.seconds) + 1
        log(f"⏳ [Кейсы WebApp] FloodWait при requestWebView: жду {wait} сек")
        set_case_status(username, "webapp_floodwait", f"FloodWait {wait} сек")
        await asyncio.sleep(wait)
        return
    except Exception as e:
        log(f"⚠️ [Кейсы WebApp] @{username}: requestWebView не сработал: {type(e).__name__}: {e}")
        set_case_status(username, "webapp_request_error", f"{type(e).__name__}: {e}")
        return
    if not web_url:
        log(f"⚠️ [Кейсы WebApp] @{username}: пустой URL мини-аппа")
        set_case_status(username, "webapp_empty_url", "requestWebView вернул пустой URL")
        return

    log(f"🌐 [Кейсы WebApp] @{username}: открываю мини-апп через Playwright")
    screenshot_path = str(BASE_DIR / f"case_{username}.png")
    try:
        async with async_playwright() as p:
            browser = await p.chromium.launch(
                headless=True,
                args=["--no-sandbox", "--disable-dev-shm-usage"],
            )
            context = await browser.new_context(
                viewport={"width": 390, "height": 844},
                locale="ru-RU",
                user_agent=(
                    "Mozilla/5.0 (Linux; Android 14; Pixel 8) "
                    "AppleWebKit/537.36 (KHTML, like Gecko) "
                    "Chrome/131.0.0.0 Mobile Safari/537.36"
                ),
            )
            page = await context.new_page()
            await page.goto(web_url, wait_until="domcontentloaded", timeout=45000)
            await page.wait_for_timeout(3000)

            visible_buttons = await get_visible_button_texts(page)
            clicked_texts = []
            for _ in range(WEBAPP_MAX_CLICKS):
                clicked_text = await click_webapp_free_button(page)
                if clicked_text and clicked_text not in clicked_texts:
                    clicked_texts.append(clicked_text)
                    await page.wait_for_timeout(int(WEBAPP_WAIT_AFTER_CLICK * 1000))
                else:
                    break
            await page.wait_for_timeout(2500)
            try:
                page_text = await page.inner_text("body")
            except Exception:
                page_text = ""
            await page.screenshot(path=screenshot_path, full_page=False)
            await browser.close()

        buttons_preview = " | ".join(visible_buttons[:20])
        if CASE_RESULT_RE.search(page_text or ""):
            set_case_status(
                username,
                "webapp_result",
                f"нажал: {clicked_texts}; кнопки: {buttons_preview}; текст: {(page_text or '')[:250]}",
            )
            await notify_webapp_result(client_, username, page_text, screenshot_path)
        else:
            if CASE_INVITE_RE.search(page_text or ""):
                log(f"🌐 [Кейсы WebApp] @{username}: требуется пригласить друга — вручную")
                await notify_invite_once(
                    username,
                    f"кнопки: {buttons_preview}; текст: {(page_text or '')[:250]}",
                )
            else:
                log(f"🌐 [Кейсы WebApp] @{username}: мини-апп открыт, бесплатная кнопка не найдена")
                set_case_status(
                    username,
                    "webapp_no_free_button",
                    f"кнопки на странице: {buttons_preview}; текст: {(page_text or '')[:250]}",
                )
            try:
                os.remove(screenshot_path)
            except Exception:
                pass
    except Exception as e:
        log(f"⚠️ [Кейсы WebApp] @{username}: ошибка Playwright: {type(e).__name__}: {e}")
        set_case_status(username, "webapp_playwright_error", f"{type(e).__name__}: {e}")
        try:
            os.remove(screenshot_path)
        except Exception:
            pass


async def mute_case_bots_from_dialogs(client_):
    bots = {b.casefold() for b in read_case_bots()}
    if not bots:
        return
    try:
        dialogs = await client_.get_dialogs()
    except Exception as e:
        log(f"⚠️ [Кейсы] не удалось прочитать диалоги для mute: {type(e).__name__}: {e}")
        return
    muted = 0
    for dialog in dialogs:
        entity = getattr(dialog, "entity", None)
        if not isinstance(entity, User) or not getattr(entity, "bot", False):
            continue
        username = (getattr(entity, "username", None) or "")
        peer_id = utils.get_peer_id(entity)
        if username.casefold() not in bots or peer_id in case_bots_muted:
            continue
        await mute_dialog(client_, entity, f"@{username}")
        case_bots_muted.add(peer_id)
        muted += 1
    if muted:
        log(f"🔕 [Кейсы] выключены уведомления у ботов: {muted}")


async def run_daily_cases(client_):
    if not CASES_ENABLED:
        return
    bots = read_case_bots()
    if not bots:
        log("⚠️ [Кейсы] case_bots.txt пуст — нечего открывать")
        return
    now = datetime.now(MOSCOW_TZ)
    if now.hour < CASES_START_HOUR:
        log(f"⏰ [Кейсы] жду {CASES_START_HOUR}:00 по Москве")
        return
    day = now.date().isoformat()
    state = load_case_state()
    ran = 0
    for username in bots:
        if state.get(username) == day:
            continue
        try:
            entity = await resolve_identifier(client_, "@" + username)
        except Exception as e:
            log(f"⚠️ [Кейсы] @{username}: не найден ({type(e).__name__}: {e})")
            set_case_status(username, "not_found", f"{type(e).__name__}: {e}")
            state[username] = day
            save_case_state(state)
            continue
        if not isinstance(entity, User) or not getattr(entity, "bot", False):
            log(f"⚠️ [Кейсы] @{username}: это не бот, пропускаю")
            set_case_status(username, "not_bot", "цель не является ботом")
            state[username] = day
            save_case_state(state)
            continue
        if getattr(entity, "scam", False) or getattr(entity, "fake", False):
            log(f"⚠️ [Кейсы] @{username}: помечен как scam/fake, пропускаю")
            set_case_status(username, "scam_fake", "бот помечен как scam/fake")
            state[username] = day
            save_case_state(state)
            continue

        await ensure_case_bot_handler(client_, username, entity)
        await mute_dialog(client_, entity, f"@{username}")
        baseline = 0
        try:
            hist = await client_.get_messages(entity, limit=1)
            if hist:
                baseline = hist[0].id or 0
        except Exception:
            baseline = 0
        case_baselines[username] = baseline
        set_case_status(username, "sending_start", "отправляю /start")
        try:
            await client_.send_message(entity, "/start")
        except errors.FloodWaitError as e:
            wait = int(e.seconds) + 1
            log(f"⏳ [Кейсы] FloodWait при /start @{username}: жду {wait} сек")
            set_case_status(username, "floodwait", f"FloodWait {wait} сек на /start")
            await asyncio.sleep(wait)
            continue
        except Exception as e:
            log(f"⚠️ [Кейсы] @{username}: не удалось отправить /start: {type(e).__name__}: {e}")
            set_case_status(username, "start_error", f"{type(e).__name__}: {e}")
            state[username] = day
            save_case_state(state)
            continue

        await asyncio.sleep(CASES_WAIT_AFTER_START)
        condition = await handle_bot_conditions(client_, username, entity)
        if condition == "invite":
            await notify_invite_once(username, "бот просит пригласить друга/отправить друзьям")
        clicked = await click_case_buttons(client_, username, entity)
        if clicked > 0:
            set_case_status(username, "callback_clicked", f"нажато callback-кнопок: {clicked}")
        else:
            webapp = await find_webapp_button(client_, entity, username)
            if webapp:
                webapp_url, mode = webapp
                await open_case_in_webapp(
                    client_, username, entity, webapp_url, mode
                )
            else:
                set_case_status(
                    username,
                    "no_webapp_button",
                    "callback-кнопок нет; WebApp-кнопка в сообщениях и меню бота не найдены",
                )
                log(f"⚠️ [Кейсы] @{username}: WebApp-кнопка/меню не найдены")
        state[username] = day
        save_case_state(state)
        ran += 1
        log(f"🎰 [Кейсы] @{username}: обработан, нажато кнопок: {clicked}")
        await asyncio.sleep(random.uniform(1.5, 3.0))

    if ran:
        log(f"🎰 [Кейсы] за сегодня обработано ботов: {ran}")


async def cases_loop(client_):
    if not CASES_ENABLED:
        return
    while True:
        try:
            await run_daily_cases(client_)
        except asyncio.CancelledError:
            raise
        except Exception as e:
            log(f"❌ [Кейсы] ошибка: {type(e).__name__}: {e}")
        await asyncio.sleep(CASES_LOOP_INTERVAL)


# ========================= КОММЕНТАРИИ =========================

async def resolve_discussion(client_, channel, message):
    replies = getattr(message, "replies", None)
    cid = getattr(replies, "channel_id", None) if replies is not None else None
    if not cid:
        return None

    cached = discussion_cache.get(cid)
    if cached is not None:
        return cached

    entity = None
    try:
        entity = await client_.get_entity(PeerChannel(cid))
    except errors.FloodWaitError as e:
        wait = int(e.seconds) + 1
        log(f"⏳ FloodWait при получении чата комментариев: жду {wait} сек")
        await asyncio.sleep(wait)
        return None
    except Exception:
        entity = None

    if entity is None:
        try:
            res = await client_(
                GetDiscussionMessageRequest(peer=channel, msg_id=message.id)
            )
            chats = getattr(res, "chats", None) or []
            for chat in chats:
                if getattr(chat, "id", None) == cid:
                    entity = chat
                    break
            if entity is None and chats:
                entity = chats[0]
        except errors.FloodWaitError as e:
            wait = int(e.seconds) + 1
            log(f"⏳ FloodWait при получении чата комментариев: жду {wait} сек")
            await asyncio.sleep(wait)
            return None
        except Exception:
            entity = None

    if entity is not None:
        discussion_cache[cid] = entity
    return entity


def get_paid_stars(*entities):
    for entity in entities:
        if entity is None:
            continue
        stars = getattr(entity, "send_paid_messages_stars", None)
        if stars:
            return stars
    return None


async def try_join_discussion(client_, discussion, title):
    cid = getattr(discussion, "id", None)
    if cid is not None and cid in joined_discussions:
        return True

    if getattr(discussion, "join_request", False) and getattr(discussion, "left", False):
        log(f"⏭ Не вступить в чат комментариев {title}: вступление по заявке")
        return False

    label = getattr(discussion, "title", None) or str(cid)
    try:
        await client_(JoinChannelRequest(discussion))
        if cid is not None:
            joined_discussions.add(cid)
        log(f"🔗 Вступил в чат комментариев: {label}")
        return True
    except errors.UserAlreadyParticipantError:
        if cid is not None:
            joined_discussions.add(cid)
        return True
    except errors.FloodWaitError as e:
        wait = int(e.seconds) + 1
        log(f"⏳ FloodWait при вступлении в чат комментариев: жду {wait} сек")
        await asyncio.sleep(wait)
        return False
    except errors.RPCError as e:
        log(f"⚠️ Не удалось вступить в чат комментариев {label}: {type(e).__name__}: {e}")
        return False


async def prepare_comment_target(client_, channel, message, title):
    replies = getattr(message, "replies", None)
    if replies is None or not getattr(replies, "channel_id", None):
        return None, "нет комментариев"
    if not getattr(replies, "comments", True):
        return None, "комментарии отключены"

    discussion = await resolve_discussion(client_, channel, message)
    if discussion is None:
        return None, "чат комментариев недоступен"

    paid = get_paid_stars(channel, discussion)
    if paid:
        return None, "платные комменты"

    did = getattr(discussion, "id", None)
    if getattr(discussion, "left", False) and did not in joined_discussions:
        joined = await try_join_discussion(client_, discussion, title)
        if not joined:
            return None, "не удалось вступить в чат комментариев"

    return discussion, None


async def send_comment(client_, channel, message, discussion, comment, title):
    for attempt in range(2):
        try:
            sent = await client_.send_message(
                channel,
                comment,
                comment_to=message.id,
            )
            return sent, None
        except errors.FloodWaitError as e:
            wait = int(e.seconds) + 1
            log(f"⏳ FloodWait {e.seconds} сек — сплю {wait} сек ({title})")
            await asyncio.sleep(wait)
            if attempt == 0:
                continue
            return None, "FloodWait"
        except errors.ChatWriteForbiddenError:
            if attempt == 0 and AUTO_JOIN_DISCUSSION and discussion is not None:
                joined = await try_join_discussion(client_, discussion, title)
                if joined:
                    continue
            return None, "нельзя писать в чат комментариев"
        except errors.MsgIdInvalidError:
            return None, "пост удалён (MsgIdInvalid)"
        except errors.RPCError as e:
            err = str(e).upper()
            if "PAYMENT" in err or "STARS" in err or "PAID" in err:
                return None, "платные комменты"
            if "CHAT_WRITE_FORBIDDEN" in err or "CHAT_ADMIN_REQUIRED" in err:
                return None, "нельзя писать в чат комментариев"
            if "MSG_ID_INVALID" in err:
                return None, "пост удалён (MsgIdInvalid)"
            return None, f"ошибка {type(e).__name__}: {e}"
        except Exception as e:
            return None, f"ошибка {type(e).__name__}: {e}"

    return None, "не удалось отправить"


# ========================= ОБРАБОТКА ПОСТА =========================

async def handle_post(event):
    try:
        await _handle_post(event)
    except asyncio.CancelledError:
        raise
    except Exception as e:
        log(f"❌ Ошибка обработки поста: {type(e).__name__}: {e}")


async def _handle_post(event):
    message = event.message
    chat_id = event.chat_id

    if not getattr(message, "post", False):
        return

    channel = channels_by_peer.get(chat_id)
    if channel is None:
        return

    title = channel_titles.get(chat_id, str(chat_id))
    text = message.message or ""
    snippet = make_snippet(text)

    if is_seen(chat_id, message.id):
        return
    mark_seen(chat_id, message.id)

    if not text.strip():
        if LOG_ALL_POSTS:
            log(f"⏭ [—] {title} | пропуск: нет текста | {snippet}")
        return

    norm = normalize_text(text)

    stop_match = STOP_RE.search(norm)
    if stop_match:
        if LOG_ALL_POSTS:
            log(
                f"⏭ [—] {title} | пропуск: стоп-слово "
                f"«{stop_match.group(0)}» | {snippet}"
            )
        return

    if not TRIGGER_RE.search(norm):
        if LOG_ALL_POSTS:
            log(f"⏭ [—] {title} | пропуск: нет триггера | {snippet}")
        return

    task_type = classify_post(norm)
    comment = None

    # Тип В: нельзя выдумывать факт
    if task_type == "В":
        if GIFT_WORD_RE.search(norm):
            count = await try_get_profile_gift_count(client, channel, message)
            if count is not None:
                comment = f"У меня в профиле {count} {plural_ru(count)}"
            else:
                reason = (
                    "GetUserStarGiftsRequest недоступен в текущей версии Telethon "
                    "или не дал точного количества подарков"
                )
                ok, link = await notify_saved(
                    client, channel, message, title, reason, text
                )
                lag = post_lag_seconds(message)
                if ok:
                    log(
                        f"📩 [Тип В] {title} | уведомление в Избранное | "
                        f"ссылка: {link} | от поста: {lag:.2f} сек | {snippet}"
                    )
                else:
                    log(f"❌ [Тип В] {title} | не удалось уведомить в Избранном | {snippet}")
                return
        else:
            reason = "точный факт из профиля нельзя проверить автоматически"
            ok, link = await notify_saved(
                client, channel, message, title, reason, text
            )
            lag = post_lag_seconds(message)
            if ok:
                log(
                    f"📩 [Тип В] {title} | уведомление в Избранное | "
                    f"ссылка: {link} | от поста: {lag:.2f} сек | {snippet}"
                )
            else:
                log(f"❌ [Тип В] {title} | не удалось уведомить в Избранном | {snippet}")
            return

    ai_task = None
    if task_type == "Б":
        ai_task = asyncio.create_task(generate_ai_reply(text))

    try:
        discussion, reason = await prepare_comment_target(
            client, channel, message, title
        )
        if discussion is None:
            if ai_task is not None:
                ai_task.cancel()
            log(f"⏭ [Тип {task_type}] {title} | пропуск: {reason} | {snippet}")
            return

        if task_type == "А":
            await asyncio.sleep(random.uniform(TYPE_A_MIN_DELAY, TYPE_A_MAX_DELAY))
            comment = random.choice(TYPE_A_COMMENTS)
        elif task_type == "Б":
            comment = await ai_task
            ai_task = None
            if not comment:
                log(f"⏭ [Тип Б] {title} | пропуск: AI не дал ответ | {snippet}")
                return

        if not comment:
            log(f"⏭ [Тип {task_type}] {title} | пропуск: пустой ответ | {snippet}")
            return

        sent, err = await send_comment(
            client, channel, message, discussion, comment, title
        )
        lag = post_lag_seconds(message)

        if sent is not None:
            log(
                f"✅ [Тип {task_type}] {title} | комментарий: {comment} | "
                f"от поста до отправки: {lag:.2f} сек"
            )
        else:
            log(f"⏭ [Тип {task_type}] {title} | пропуск: {err} | {snippet}")
    finally:
        if ai_task is not None and not ai_task.done():
            ai_task.cancel()


def on_new_post(event):
    """Синхронный обработчик: сразу создаёт задачу, чтобы не блокировать другие посты."""
    message = event.message
    if not getattr(message, "post", False):
        return
    if event.chat_id not in channels_by_peer:
        return

    task = asyncio.create_task(handle_post(event))
    background_tasks.add(task)
    task.add_done_callback(background_tasks.discard)


# ========================= ЗАПУСК =========================

async def main():
    global client, ai_client, ai_semaphore

    if API_ID == 0 or not API_HASH or "PUT_YOUR" in API_HASH:
        log(
            "❌ Не заданы API_ID/API_HASH. Укажите их в переменных окружения "
            "или в начале скрипта."
        )
        return 2

    if not re.fullmatch(r"[0-9a-fA-F]{32}", API_HASH):
        log(
            "❌ API_HASH должен быть 32-символьной hex-строкой. "
            f"Сейчас длина {len(API_HASH)} символов — проверьте значение."
        )
        return 2

    if not TELEGRAM_SESSION and os.getenv("GITHUB_ACTIONS"):
        log(
            "❌ В GitHub Actions не задан секрет TELEGRAM_SESSION. "
            "Нужна строка StringSession от уже авторизованного аккаунта."
        )
        return 2

    ensure_channels_file()

    if genai is not None and GEMINI_API_KEY and "PUT_YOUR" not in GEMINI_API_KEY:
        try:
            ai_client = genai.Client(api_key=GEMINI_API_KEY)
            ai_semaphore = asyncio.Semaphore(AI_MAX_CONCURRENT)
            log(f"🤖 AI подключён: {AI_MODEL}")
        except Exception as e:
            log(f"⚠️ Не удалось инициализировать Gemini: {type(e).__name__}: {e}")
            ai_client = None
            ai_semaphore = None
    else:
        log(
            "⚠️ GEMINI_API_KEY не указан или google-genai не установлен — "
            "посты типа Б будут пропускаться."
        )

    session = StringSession(TELEGRAM_SESSION) if TELEGRAM_SESSION else str(BASE_DIR / SESSION_NAME)
    client = TelegramClient(
        session,
        API_ID,
        API_HASH,
        flood_sleep_threshold=0,
        auto_reconnect=True,
    )

    try:
        await client.start()
    except Exception as e:
        log(f"❌ Не удалось авторизоваться: {type(e).__name__}: {e}")
        return 2

    me = await client.get_me()
    log(
        f"✅ Авторизация: {getattr(me, 'first_name', '')} "
        f"(@{getattr(me, 'username', None) or 'без_username'})"
    )
    log(f"📄 Файл каналов: {CHANNELS_FILE}")

    await process_unsubscribe_list(client)
    await cleanup_junk_subscriptions(client)
    await mute_case_bots_from_dialogs(client)

    loaded = await load_channels(client)
    log(f"📡 Загружено каналов из файла: {loaded}")

    await sync_case_report_from_saved(client)

    if TGSTAT_DISCOVERY_ON_START:
        await discover_new_channels(client)

    if not channels_by_peer:
        log(
            "⚠️ Нет каналов для мониторинга. Добавьте @username или ID в channels.txt — "
            "я перечитаю файл автоматически."
        )

    reload_task = asyncio.create_task(reload_channels_loop(client))
    cases_task = asyncio.create_task(cases_loop(client))
    report_task = asyncio.create_task(report_bot_loop(client))
    try:
        await client.run_until_disconnected()
    finally:
        reload_task.cancel()
        cases_task.cancel()
        report_task.cancel()
        for task in (reload_task, cases_task, report_task):
            try:
                await task
            except asyncio.CancelledError:
                pass

        for task in list(background_tasks):
            task.cancel()
        if background_tasks:
            await asyncio.gather(*list(background_tasks), return_exceptions=True)

        await client.disconnect()
        db.close()

    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(asyncio.run(main()))
    except KeyboardInterrupt:
        print("\nОстановлено пользователем.")
