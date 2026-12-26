import asyncio
import html
import logging
import os
import random
import secrets
import sqlite3
import time
from datetime import datetime, timedelta, timezone
from urllib.parse import quote

import aiohttp
import aiosqlite
from aiogram import Bot, Dispatcher, F, Router
from aiogram.client.default import DefaultBotProperties
from aiogram.enums import ParseMode
from aiogram.exceptions import TelegramBadRequest, TelegramForbiddenError
from aiogram.filters import Command, CommandObject, CommandStart
from aiogram.methods import GetMyStarBalance
from aiogram.types import (
    BotCommand,
    BotCommandScopeChat,
    CallbackQuery,
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    KeyboardButton,
    LabeledPrice,
    LinkPreviewOptions,
    Message,
    PreCheckoutQuery,
    ReplyKeyboardMarkup,
)
from dotenv import load_dotenv

load_dotenv()

BOT_TOKEN = os.getenv("BOT_TOKEN", "")
ADMIN_ID = int(os.getenv("ADMIN_ID", "0"))
DB_PATH = os.getenv("DB_PATH", "secretme.db")

REF_BONUS_HOURS = 1        # базовый бонус за друга
TG_PREMIUM_REF_HOURS = 2   # бонус за друга, если у пригласившего Telegram Premium
MILESTONE_FRIENDS = 10     # каждые N друзей
MILESTONE_BONUS_HOURS = 12 # бонус за каждую веху
REP_CLEAN_PRICE = 50       # звёзд за обнуление дизлайков
PREMIUM_MONTH_STARS = 1000 # цена месяца Premium-подписи в звёздах
CAPTCHA_REPEATS = 10       # одинаковых сообщений подряд -> капча
STALE_SECONDS = 600        # сколько секунд заявка в очереди считается живой
PREMIUM_TIERS = [
    {"payload": "premium_1d",   "days": 1,   "price": 50,   "label": "1 день"},
    {"payload": "premium_7d",   "days": 7,   "price": 200,  "label": "1 неделя"},
    {"payload": "premium_30d",  "days": 30,  "price": 500,  "label": "1 месяц"},
    {"payload": "premium_365d", "days": 365, "price": 1500, "label": "1 год"},
]
TIER_MAP = {t["payload"]: t for t in PREMIUM_TIERS}

ROULETTE_PRICE = 140       # ⭐️ цена спина Премиум-рулетки
ROULETTE_DROPS = [         # 🎲 (дней, вес) — веса из ТЗ (сумма 101, random.choices нормирует)
    (1, 53), (3, 25), (5, 11), (7, 6), (14, 3.5), (30, 2.5),
]
BRINGBACK_PRICE = 25       # 💫 цена «Вернуть собеседника»
BRINGBACK_LOCK_MIN = 3     # 🔒 минуты, в которые возвращённый не может выйти
CUSTOM_EMOJI_SETS = ("RestrictedEmoji", "NewsEmoji")  # 🎨 наборы кастомных эмодзи

COMMANDS = [
    BotCommand(command="find", description="🔍 Найти собеседника"),
    BotCommand(command="cancel", description="❌ Отменить поиск"),
    BotCommand(command="next", description="⏭ Следующий собеседник"),
    BotCommand(command="end", description="🏁 Завершить диалог"),
    BotCommand(command="gift", description="🎁 Отправить подарок"),
    BotCommand(command="profile", description="👤 Профиль"),
    BotCommand(command="premium", description="👑 Premium"),
    BotCommand(command="ref", description="🎁 Пригласить друзей"),
    BotCommand(command="rules", description="📌 Правила"),
    BotCommand(command="help", description="❓ Как это работает"),
    BotCommand(command="stop", description="🛑 Сброс всех чатов и поисков"),
]

ADMIN_COMMANDS = [
    BotCommand(command="admin", description="🛡 Админ-панель"),
    BotCommand(command="user", description="🪪 Карточка пользователя"),
    BotCommand(command="ban", description="⛔️ Забанить"),
    BotCommand(command="unban", description="✅ Разбанить"),
    BotCommand(command="mute", description="🔇 Мут"),
    BotCommand(command="unmute", description="🔊 Снять мут"),
    BotCommand(command="prem", description="👑 Выдать Premium"),
    BotCommand(command="unprem", description="❌ Снять Premium"),
    BotCommand(command="wipe", description="🧹 Обнулить репутацию"),
    BotCommand(command="dialog", description="🗂 Диалог по номеру"),
    BotCommand(command="logs", description="📜 Логи событий"),
]

if not BOT_TOKEN:
    raise SystemExit("BOT_TOKEN не задан!")

logging.basicConfig(level=logging.INFO, format="%(asctime)s | %(levelname)s | %(name)s | %(message)s")
log = logging.getLogger("chatur")

router = Router()
dp = Dispatcher()
dp.include_router(router)

BOT_USERNAME = ""

# ---------------------------------------------------------------- Языки

LANGS = ("ru", "en")

S = {
    "ru": {
        "find": "🔍 Найти собеседника",
        "gender_search": "🎯 Пол и возраст",
        "profile_btn": "👤 Профиль",
        "cancel_search": "❌ Отменить поиск",
        "end_chat": "❌ Завершить чат",
        "next_partner": "⏭ Следующий собеседник",
        "gift_btn": "🎁 Отправить подарок",
        "choose_gender": "🎲 Выбери свой пол:",
        "gender_saved_ask_age": "Пол сохранён: {g} ✅\n\n🎂 Теперь напиши свой возраст одним числом (например: 18):",
        "gender_updated": "Пол обновлён: {g} ✅",
        "ask_age": "🎂 Напиши свой возраст одним числом (например: 18):",
        "age_invalid": "🤔 Напиши возраст одним числом от 10 до 99, например: 18",
        "age_stop": "⛔️ Сначала заверши настройку: напиши свой возраст числом.",
        "profile_saved": "🎉 <b>Профиль сохранён!</b>\n\n👤 Пол: {g}\n🎂 Возраст: {a}",
        "profile_saved_ref": "\n\n🎁 Твой пригласивший получил +{h} ч Premium!",
        "ref_invalid": "🤷 Приглашение недействительно.",
        "ref_self": "🙂 Нельзя пригласить самого себя 😉",
        "ref_ok": "🎁 Приглашение засчитано!\n\nЗаверши регистрацию (пол и возраст) — и твой пригласивший получит бонус Premium ⏳",
        "ref_already": "ℹ️ Тебя уже кто-то приглашал ранее.",
        "need_premium_gs": "🔒 Поиск по полу и возрасту доступен только с Premium ⭐️",
        "panel_start": "🚀 Начать поиск",
        "auto_on_btn": "🤖 Автопоиск: ✅ Включён",
        "auto_off_btn": "🤖 Автопоиск: ⛔️ Выключен",
        "queued": "⏳ <b>Ты в очереди поиска</b> 🕐\n\n🔍 Ищем для тебя свободного собеседника — как только кто-то появится, я сразу соединю вас.\n\n👑 <i>Хочешь находить людей первым?</i> С Premium — приоритетный поиск и 🤖 автопоиск.\n\n❌ Отменить — кнопкой ниже 👇",
        "searching": "⏳ <b>Приоритетный поиск</b> 👑\n\n⏱ Ты первый в очереди — как только появится собеседник по твоим фильтрам, я сразу соединю вас.\n\n❌ Отменить — кнопкой ниже 👇",
        "card": "🎉 <b>Собеседник найден!</b> 🎊\n\n━━━━━━━━━━━━━━━━━━\n👤 Пол: {g}\n🎂 Возраст: {a}\n👍 Лайки: {l}   👎 Дизлайки: {d}\n{p}━━━━━━━━━━━━━━━━━━\n🎭 Встреча анонимная — поздоровайся 👋",
        "card_premium": "👑 Статус: <b>Premium ✨</b>\n",
        "card_upsell": "👑 Пол и возраст открываются с Premium — /premium\n",
        "chat_started": "💬 <b>Чат начался!</b> Пиши — собеседник получит твои сообщения.",
        "chat_ended": "🚪 Чат завершён. Оцени собеседника (он не увидит оценку):",
        "partner_left": "🚪 Собеседник покинул чат. Оцени его (анонимно):",
        "auto_search": "🤖 <b>Автопоиск:</b> собеседник вышел — сразу ищем нового… 🔄",
        "dialog_ended": "🏁 Диалог завершён. Жми «🔍 Найти собеседника» для нового поиска 👇",
        "rate_like": "Голос учтён 👍",
        "rate_dislike": "Голос учтён 👎",
        "rate_already": "Ты уже оценивал этого собеседника",
        "rate_self": "Себя оценивать нельзя 🙃",
        "report_sent": "Жалоба отправлена 🕊",
        "cancel_ok": "✅ Поиск отменён 👌",
        "not_in_chat": "Ты и так не в чате 🙂",
        "partner_gone": "🚪 Собеседник уже покинул чат.",
        "bad_forward": "😐 Такой тип сообщения переслать нельзя.",
        "already_chatting": "🙌 Ты уже в анонимном чате!",
        "already_searching": "⏳ Я уже ищу собеседника, подожди… 🍀",
        "banned": "⛔️ <b>Ты заблокирован за нарушение правил.</b>\n\n📌 Правила: /rules\nПо вопросам разбана — напиши создателю бота.",
        "muted": "🔇 <b>Мут</b> — писать в диалоге нельзя ещё {m} мин.",
        "captcha_prompt": "🤖 <b>Подозрительная активность</b>\n\nТы отправил один и тот же текст много раз подряд. Пройди быструю проверку, чтобы продолжить общение 👇",
        "captcha_again": "🤖 Сначала пройди проверку 👇",
        "captcha_done": "✅ Проверка пройдена! Продолжай общение 👋",
        "gift_only_chat": "🎁 Подарки отправляются только собеседнику — сначала найди диалог: /find",
        "gift_menu": "🎁 <b>Отправить подарок собеседнику</b> 🎀\n\nВыбери подарок ниже — оплатишь звёздами ⭐️, а собеседник получит его анонимно 💫",
        "bb_locked": "🔒 Нельзя покинуть диалог ещё <b>{s} сек</b> — собеседник вернул тебя на 3 минуты 💫",
        "bb_started": "💫 <b>Собеседник возвращён в диалог!</b>\n\n💬 Пиши — вы снова вместе.\n🔒 Первые 3 минуты он не сможет выйти.",
        "bb_notice": "💫 <b>Тебя вернули в диалог с собеседником!</b>\n\n⚡️ Соединение восстановлено автоматически.\n🔒 Первые 3 минуты выход недоступен.",
        "bb_busy": "😕 Собеседник сейчас недоступен (в другом диалоге).\n💰 Оплата возвращена звёздами.",
        "bb_self_busy": "😕 Ты уже в диалоге или в поиске — освободись и попробуй снова.\n💰 Оплата возвращена звёздами.",
        "ref_bonus_notify": "🎉 По твоей ссылке зарегистрировался новый друг!\n⏳ Premium продлён на +{h} ч (до {until})\n🔗 Ссылка для друзей: {link}",
    },
    "en": {
        "find": "🔍 Find a partner",
        "gender_search": "🎯 Gender & age",
        "profile_btn": "👤 Profile",
        "cancel_search": "❌ Cancel search",
        "end_chat": "❌ End chat",
        "next_partner": "⏭ Next partner",
        "gift_btn": "🎁 Send a gift",
        "choose_gender": "🎲 Choose your gender:",
        "gender_saved_ask_age": "Gender saved: {g} ✅\n\n🎂 Now type your age as a single number (e.g. 18):",
        "gender_updated": "Gender updated: {g} ✅",
        "ask_age": "🎂 Type your age as a single number (e.g. 18):",
        "age_invalid": "🤔 Type your age as a single number from 10 to 99, e.g.: 18",
        "age_stop": "⛔️ Finish setup first: type your age as a number.",
        "profile_saved": "🎉 <b>Profile saved!</b>\n\n👤 Gender: {g}\n🎂 Age: {a}",
        "profile_saved_ref": "\n\n🎁 Your inviter got +{h}h of Premium!",
        "ref_invalid": "🤷 Invalid invite.",
        "ref_self": "🙂 You can't invite yourself 😉",
        "ref_ok": "🎁 Invite accepted!\n\nFinish registration (gender & age) — your inviter will get a Premium bonus ⏳",
        "ref_already": "ℹ️ You've already been invited by someone.",
        "need_premium_gs": "🔒 Gender & age search requires Premium ⭐️",
        "panel_start": "🚀 Start search",
        "auto_on_btn": "🤖 Auto-search: ✅ On",
        "auto_off_btn": "🤖 Auto-search: ⛔️ Off",
        "queued": "⏳ <b>You're in the search queue</b> 🕐\n\n🔍 Looking for a free partner for you — as soon as someone appears, I'll connect you.\n\n👑 <i>Want to find people first?</i> Premium gives you priority search and 🤖 auto-search.\n\n❌ Cancel — button below 👇",
        "searching": "⏳ <b>Priority search</b> 👑\n\n⏱ You're first in the queue — as soon as someone matching your filters appears, I'll connect you.\n\n❌ Cancel — button below 👇",
        "card": "🎉 <b>Partner found!</b> 🎊\n\n━━━━━━━━━━━━━━━━━━\n👤 Gender: {g}\n🎂 Age: {a}\n👍 Likes: {l}   👎 Dislikes: {d}\n{p}━━━━━━━━━━━━━━━━━━\n🎭 Anonymous meetup — say hi 👋",
        "card_premium": "👑 Status: <b>Premium ✨</b>\n",
        "card_upsell": "👑 Gender & age are visible with Premium — /premium\n",
        "chat_started": "💬 <b>Chat started!</b> Just type — your messages go to your partner.",
        "chat_ended": "🚪 Chat ended. Rate your partner (they won't see it):",
        "partner_left": "🚪 Your partner left the chat. Rate them (anonymously):",
        "auto_search": "🤖 <b>Auto-search:</b> your partner left — looking for a new one… 🔄",
        "dialog_ended": "🏁 Dialogue ended. Tap «🔍 Find a partner» to search again 👇",
        "rate_like": "Vote counted 👍",
        "rate_dislike": "Vote counted 👎",
        "rate_already": "You already rated this partner",
        "rate_self": "You can't rate yourself 🙃",
        "report_sent": "Report sent 🕊",
        "cancel_ok": "✅ Search cancelled 👌",
        "not_in_chat": "You're not in a chat 🙂",
        "partner_gone": "🚪 Your partner already left the chat.",
        "bad_forward": "😐 Can't forward this type of message.",
        "already_chatting": "🙌 You're already in an anonymous chat!",
        "already_searching": "⏳ Already searching, hold on… 🍀",
        "banned": "⛔️ <b>You've been banned for breaking the rules.</b>\n\n📌 Rules: /rules",
        "muted": "🔇 <b>Muted</b> — you can't write in the dialogue for {m} more min.",
        "captcha_prompt": "🤖 <b>Suspicious activity</b>\n\nYou sent the same text many times in a row. Pass a quick check to continue 👇",
        "captcha_again": "🤖 Pass the check first 👇",
        "captcha_done": "✅ Check passed! Keep chatting 👋",
        "gift_only_chat": "🎁 Gifts are for your dialogue partner only — find a chat first: /find",
        "gift_menu": "🎁 <b>Send a gift to your partner</b> 🎀\n\nPick a gift below — you pay with stars ⭐️, they receive it anonymously 💫",
        "bb_locked": "🔒 You can't leave this chat for another <b>{s} sec</b> — your partner brought you back 💫",
        "bb_started": "💫 <b>Your partner is back in the chat!</b>\n\n💬 Just type — you're together again.\n🔒 They can't leave for the first 3 minutes.",
        "bb_notice": "💫 <b>You've been brought back to the chat!</b>\n\n⚡️ Reconnected automatically.\n🔒 Leaving is locked for the first 3 minutes.",
        "bb_busy": "😕 Your partner is unavailable right now (in another chat).\n💰 Payment refunded in stars.",
        "bb_self_busy": "😕 You're already in a chat or search — free up first and try again.\n💰 Payment refunded in stars.",
        "ref_bonus_notify": "🎉 A new friend signed up via your link!\n⏳ +{h}h Premium (until {until})\n🔗 Invite link: {link}",
    },
}

BTN_FIND_SET = {S["ru"]["find"], S["en"]["find"]}
BTN_GS_SET = {S["ru"]["gender_search"], S["en"]["gender_search"]}
BTN_PROFILE_SET = {S["ru"]["profile_btn"], S["en"]["profile_btn"]}
BTN_CANCEL_SET = {S["ru"]["cancel_search"], S["en"]["cancel_search"]}
BTN_END_SET = {S["ru"]["end_chat"], S["en"]["end_chat"]}
BTN_NEXT_SET = {S["ru"]["next_partner"], S["en"]["next_partner"]}
BTN_GIFT_SET = {S["ru"]["gift_btn"], S["en"]["gift_btn"]}

GENDER_LABELS = {
    "ru": {"m": "👨 Мужской", "f": "👩 Женский"},
    "en": {"m": "👨 Male", "f": "👩 Female"},
}

LANG_LABELS = {
    "ru": "🇷🇺 Русский",
    "en": "🇬🇧 English",
}

GENDER_FILTER_LABELS = {
    "ru": {"all": "🌐 Все", "m": "🧔 Парни", "f": "👸 Девушки"},
    "en": {"all": "🌐 All", "m": "🧔 Men", "f": "👸 Women"},
}

AGE_GROUPS = ("all", "u18", "18_25", "25p")

AGE_FILTER_LABELS = {
    "ru": {"all": "♾ Любой", "u18": "🧒 До 18", "18_25": "🔥 18–25", "25p": "🏆 25+"},
    "en": {"all": "♾ Any", "u18": "🧒 Under 18", "18_25": "🔥 18–25", "25p": "🏆 25+"},
}


def T(lang: str, key: str, **kw) -> str:
    s = S.get(lang, S["ru"])
    return s[key].format(**kw) if kw else s[key]


def gender_label(lang: str, g: str | None) -> str:
    return GENDER_LABELS.get(lang, GENDER_LABELS["ru"]).get(g, "—")


# ---------------------------------------------------------------- Кастомные эмодзи

EMOJI_IDS: dict[str, str] = {}  # 😀 -> custom_emoji_id (заполняется на старте)


async def load_custom_emoji(bot: Bot) -> None:
    """🎨 Загружаем кастомные эмодзи из наборов Telegram — бот шлёт их без Telegram Premium."""
    for name in CUSTOM_EMOJI_SETS:
        try:
            st = await bot.get_sticker_set(name)
            n = 0
            for s in st.stickers:
                if s.custom_emoji_id and s.emoji:
                    EMOJI_IDS.setdefault(s.emoji, s.custom_emoji_id)
                    n += 1
            log.info("🎨 Кастомные эмодзи «%s»: загружено %d", name, n)
        except Exception as e:
            log.warning("🎨 Набор «%s» недоступен (%s) — используем обычные смайлы",
                        name, type(e).__name__)


def fx(text: str) -> str:
    """✨ Заменяем обычные смайлы на кастомные (Restricted/News emoji) в текстах сообщений.

    Кнопки fx не проходят — Telegram не поддерживает кастомные эмодзи в кнопках."""
    if not EMOJI_IDS:
        return text
    for emoji, cid in sorted(EMOJI_IDS.items(), key=lambda kv: -len(kv[0])):
        if emoji in text:
            text = text.replace(emoji, f'<tg-emoji emoji-id="{cid}">{emoji}</tg-emoji>')
    return text


def age_group(age: int | None) -> str:
    """Возрастная группа пользователя: u18 / 18_25 / 25p."""
    if age is None:
        return "all"
    if age < 18:
        return "u18"
    if age <= 25:
        return "18_25"
    return "25p"


def _parse_dt(s: str | None) -> datetime | None:
    try:
        return datetime.fromisoformat(s)
    except (TypeError, ValueError):
        return None


def human_delta(until: str | None) -> str:
    """Осталось до момента: '2 дн 5 ч' / '3 ч 20 мин' / '45 мин'. Пусто, если время прошло."""
    dt = _parse_dt(until)
    if dt is None:
        return ""
    d = dt - datetime.now(timezone.utc)
    sec = d.total_seconds()
    if sec <= 0:
        return ""
    days, rest = d.days, d.seconds
    hours, mins = rest // 3600, rest % 3600 // 60
    if days:
        return f"{days} дн {hours} ч"
    if hours:
        return f"{hours} ч {mins} мин"
    return f"{mins} мин"


# ---------------------------------------------------------------- БД

SQL_SCHEMA = """
CREATE TABLE IF NOT EXISTS users (
    user_id       INTEGER PRIMARY KEY,
    token         TEXT UNIQUE NOT NULL,
    full_name     TEXT NOT NULL DEFAULT '',
    username      TEXT NOT NULL DEFAULT '',
    partner_id    INTEGER,
    searching     INTEGER NOT NULL DEFAULT 0,
    lang          TEXT,
    gender        TEXT,
    age           INTEGER,
    reg_step      INTEGER NOT NULL DEFAULT 0,
    want_gender   TEXT NOT NULL DEFAULT 'all',
    want_age      TEXT NOT NULL DEFAULT 'all',
    premium       INTEGER NOT NULL DEFAULT 0,
    premium_until TEXT,
    hide_badge    INTEGER NOT NULL DEFAULT 0,
    auto_search   INTEGER NOT NULL DEFAULT 1,
    search_at     REAL,
    dialog_id     INTEGER,
    msgs          INTEGER NOT NULL DEFAULT 0,
    captcha       INTEGER NOT NULL DEFAULT 0,
    last_text     TEXT,
    repeat_count  INTEGER NOT NULL DEFAULT 0,
    banned        INTEGER NOT NULL DEFAULT 0,
    muted_until   TEXT,
    tg_premium    INTEGER NOT NULL DEFAULT 0,
    likes         INTEGER NOT NULL DEFAULT 0,
    dislikes      INTEGER NOT NULL DEFAULT 0,
    referrer_id   INTEGER,
    ref_count     INTEGER NOT NULL DEFAULT 0,
    created_at    TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS dialogs (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    user1_id   INTEGER NOT NULL,
    user2_id   INTEGER NOT NULL,
    started_at TEXT NOT NULL,
    ended_at   TEXT,
    ended_by   INTEGER
);
CREATE TABLE IF NOT EXISTS reports (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    dialog_id   INTEGER,
    reporter_id INTEGER NOT NULL,
    reported_id INTEGER NOT NULL,
    created_at  TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS bot_logs (
    id      INTEGER PRIMARY KEY AUTOINCREMENT,
    ts      TEXT NOT NULL,
    user_id INTEGER,
    event   TEXT NOT NULL,
    details TEXT NOT NULL DEFAULT ''
);
CREATE TABLE IF NOT EXISTS payments (
    id      INTEGER PRIMARY KEY AUTOINCREMENT,
    ts      TEXT NOT NULL,
    user_id INTEGER NOT NULL,
    kind    TEXT NOT NULL,
    payload TEXT NOT NULL DEFAULT '',
    stars   INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS ratings (
    rater_id INTEGER NOT NULL, rated_id INTEGER NOT NULL, value TEXT NOT NULL,
    created_at TEXT NOT NULL, PRIMARY KEY (rater_id, rated_id));
"""


def now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def row2dict(row) -> dict:
    return {k: row[k] for k in row.keys()}


async def init_db() -> None:
    async with aiosqlite.connect(DB_PATH) as db:
        await db.executescript(SQL_SCHEMA)
        cur = await db.execute("PRAGMA table_info(users)")
        cols = {row[1] for row in await cur.fetchall()}
        for col, definition in [
            ("lang", "TEXT"), ("gender", "TEXT"), ("age", "INTEGER"),
            ("reg_step", "INTEGER NOT NULL DEFAULT 0"),
            ("want_gender", "TEXT NOT NULL DEFAULT 'all'"),
            ("want_age", "TEXT NOT NULL DEFAULT 'all'"),
            ("premium", "INTEGER NOT NULL DEFAULT 0"), ("premium_until", "TEXT"),
            ("hide_badge", "INTEGER NOT NULL DEFAULT 0"),
            ("auto_search", "INTEGER NOT NULL DEFAULT 1"),
            ("search_at", "REAL"),
            ("dialog_id", "INTEGER"),
            ("msgs", "INTEGER NOT NULL DEFAULT 0"),
            ("captcha", "INTEGER NOT NULL DEFAULT 0"),
            ("lock_until", "TEXT"),
            ("last_text", "TEXT"),
            ("repeat_count", "INTEGER NOT NULL DEFAULT 0"),
            ("banned", "INTEGER NOT NULL DEFAULT 0"),
            ("muted_until", "TEXT"),
            ("tg_premium", "INTEGER NOT NULL DEFAULT 0"),
            ("likes", "INTEGER NOT NULL DEFAULT 0"), ("dislikes", "INTEGER NOT NULL DEFAULT 0"),
            ("referrer_id", "INTEGER"), ("ref_count", "INTEGER NOT NULL DEFAULT 0"),
        ]:
            if col not in cols:
                await db.execute(f"ALTER TABLE users ADD COLUMN {col} {definition}")
        await db.commit()


async def db_fetch(query: str, params=()) -> dict | None:
    async with aiosqlite.connect(DB_PATH) as db:
        db.row_factory = aiosqlite.Row
        cur = await db.execute(query, params)
        row = await cur.fetchone()
        return row2dict(row) if row else None


async def db_fetch_all(query: str, params=()) -> list[dict]:
    async with aiosqlite.connect(DB_PATH) as db:
        db.row_factory = aiosqlite.Row
        cur = await db.execute(query, params)
        return [row2dict(r) for r in await cur.fetchall()]


async def db_exec(query: str, params=()) -> int | None:
    async with aiosqlite.connect(DB_PATH) as db:
        cur = await db.execute(query, params)
        await db.commit()
        return cur.lastrowid


async def log_event(user_id: int | None, event: str, details: str = "") -> None:
    """📜 Журнал событий для админ-панели."""
    await db_exec(
        "INSERT INTO bot_logs (ts, user_id, event, details) VALUES (?, ?, ?, ?)",
        (now_iso(), user_id, event, details),
    )


async def get_user(user_id: int) -> dict | None:
    return await db_fetch("SELECT * FROM users WHERE user_id = ?", (user_id,))


async def get_user_by_token(token: str) -> dict | None:
    return await db_fetch("SELECT * FROM users WHERE token = ?", (token,))


async def ensure_user(tg_user) -> dict:
    full_name = tg_user.full_name or ""
    username = tg_user.username or ""
    tg_prem = int(bool(getattr(tg_user, "is_premium", False)))
    is_new = False
    async with aiosqlite.connect(DB_PATH) as db:
        db.row_factory = aiosqlite.Row
        cur = await db.execute("SELECT * FROM users WHERE user_id = ?", (tg_user.id,))
        row = await cur.fetchone()
        if row is not None:
            if (row["full_name"] != full_name or row["username"] != username
                    or (row["tg_premium"] or 0) != tg_prem):
                await db.execute(
                    "UPDATE users SET full_name = ?, username = ?, tg_premium = ? WHERE user_id = ?",
                    (full_name, username, tg_prem, tg_user.id),
                )
                await db.commit()
                cur = await db.execute("SELECT * FROM users WHERE user_id = ?", (tg_user.id,))
                row = await cur.fetchone()
            return row2dict(row)
        while True:
            token = secrets.token_hex(5)
            try:
                await db.execute(
                    "INSERT INTO users (user_id, token, full_name, username, tg_premium, created_at) "
                    "VALUES (?, ?, ?, ?, ?, ?)",
                    (tg_user.id, token, full_name, username, tg_prem, now_iso()),
                )
                await db.commit()
                is_new = True
                break
            except sqlite3.IntegrityError:
                continue
        cur = await db.execute("SELECT * FROM users WHERE user_id = ?", (tg_user.id,))
        result = row2dict(await cur.fetchone())
    if is_new:
        await log_event(tg_user.id, "👤 Новый пользователь",
                        f"{full_name}" + (f" @{username}" if username else ""))
    return result


async def find_partner(user: dict, mode: str = "all", age_mode: str = "all") -> dict | None:
    """Ищет пару. Совместимость в обе стороны: мои фильтры пола/возраста ↔ его пол/возраст,
    его фильтры ↔ мой пол/возраст. Если пары нет — встаю в очередь (searching=1).
    Premium-участники очереди имеют приоритет (ORDER BY premium DESC).
    Каждая удачная пара получает свой номер диалога (dialogs.id)."""
    my_group = age_group(user["age"])
    async with aiosqlite.connect(DB_PATH) as db:
        db.row_factory = aiosqlite.Row
        await db.execute("BEGIN IMMEDIATE")
        cur = await db.execute(
            """SELECT * FROM users
               WHERE searching = 1 AND user_id != :me
                 AND search_at IS NOT NULL AND search_at > :fresh
                 AND gender IS NOT NULL AND age IS NOT NULL
                 AND (:gmode = 'all' OR gender = :gmode)
                 AND (want_gender = 'all' OR want_gender = :my_gender)
                 AND (:amode = 'all'
                      OR (:amode = 'u18' AND age < 18)
                      OR (:amode = '18_25' AND age >= 18 AND age <= 25)
                      OR (:amode = '25p' AND age > 25))
                 AND (want_age IS NULL OR want_age = 'all' OR want_age = :my_group)
               ORDER BY premium DESC, search_at ASC
               LIMIT 1""",
            {
                "me": user["user_id"], "gmode": mode, "amode": age_mode,
                "my_gender": user["gender"], "my_group": my_group,
                "fresh": time.time() - STALE_SECONDS,
            },
        )
        row = await cur.fetchone()
        if row is None:
            # свободных нет — встаём в очередь поиска
            await db.execute(
                "UPDATE users SET searching = 1, search_at = ? WHERE user_id = ?",
                (time.time(), user["user_id"]),
            )
            await db.commit()
            return None
        partner = row2dict(row)
        # номер диалога — один на обоих
        cur = await db.execute(
            "INSERT INTO dialogs (user1_id, user2_id, started_at) VALUES (?, ?, ?)",
            (user["user_id"], partner["user_id"], now_iso()),
        )
        dialog_id = cur.lastrowid
        # оба выходят из очереди и получают ссылку друг на друга
        await db.execute(
            "UPDATE users SET searching = 0, partner_id = ?, dialog_id = ? WHERE user_id = ?",
            (partner["user_id"], dialog_id, user["user_id"]),
        )
        await db.execute(
            "UPDATE users SET searching = 0, partner_id = ?, dialog_id = ? WHERE user_id = ?",
            (user["user_id"], dialog_id, partner["user_id"]),
        )
        await db.commit()
        return partner


async def _set(user_id: int, **fields) -> None:
    cols = ", ".join(f"{k} = ?" for k in fields)
    await db_exec(f"UPDATE users SET {cols} WHERE user_id = ?", (*fields.values(), user_id))


async def extend_premium(user_id: int, days: float | None = None, hours: float | None = None) -> str:
    row = await db_fetch("SELECT premium_until FROM users WHERE user_id = ?", (user_id,))
    now = datetime.now(timezone.utc)
    current = None
    if row and row["premium_until"]:
        try:
            current = datetime.fromisoformat(row["premium_until"])
        except ValueError:
            current = None
    base = current if current and current > now else now
    delta = timedelta(days=days) if days is not None else timedelta(hours=hours)
    new_until = (base + delta).isoformat(timespec="seconds")
    await _set(user_id, premium=1, premium_until=new_until)
    return new_until


async def add_rating(rater_id: int, rated_id: int, value: str) -> None:
    await db_exec(
        "INSERT OR IGNORE INTO ratings (rater_id, rated_id, value, created_at) VALUES (?, ?, ?, ?)",
        (rater_id, rated_id, value, now_iso()),
    )
    col = "likes" if value == "like" else "dislikes"
    await db_exec(f"UPDATE users SET {col} = {col} + 1 WHERE user_id = ?", (rated_id,))


async def has_rated(rater_id: int, rated_id: int) -> bool:
    return await db_fetch(
        "SELECT 1 FROM ratings WHERE rater_id = ? AND rated_id = ?", (rater_id, rated_id)
    ) is not None


async def chats_count(user_id: int) -> int:
    r = await db_fetch(
        "SELECT COUNT(*) AS c FROM dialogs WHERE user1_id = ? OR user2_id = ?",
        (user_id, user_id),
    )
    return (r["c"] if r else 0) or 0


async def note_repeat(user: dict, text: str) -> bool:
    """🤖 Учёт одинаковых текстов подряд. True — пора показать капчу."""
    cnt = (user.get("repeat_count") or 0) + 1 if (user.get("last_text") or "") == text else 1
    await _set(user["user_id"], last_text=text[:200], repeat_count=cnt)
    return cnt >= CAPTCHA_REPEATS


def _onboard_like(text: str) -> bool:
    """Тексты настройки профиля (М / Д / возраст) не считаем спам-повторами."""
    t = text.strip().lower()
    return t in {"м", "д", "мужской", "женский", "парень", "девушка", "male", "female"} or t.isdigit()


# ---------------------------------------------------------------- Помощники

def esc(s: str | None) -> str:
    return html.escape(s or "")


def ref_link(user: dict) -> str:
    return f"https://t.me/{BOT_USERNAME}?start=ref{user['token']}"


def is_premium(user: dict) -> bool:
    if not (user or {}).get("premium"):
        return False
    try:
        return datetime.fromisoformat(user.get("premium_until") or "") > datetime.now(timezone.utc)
    except (TypeError, ValueError):
        return False


def is_banned(user: dict) -> bool:
    return bool((user or {}).get("banned"))


def mute_minutes_left(user: dict) -> int:
    mu = (user or {}).get("muted_until")
    dt = _parse_dt(mu)
    if dt is None:
        return 0
    d = dt - datetime.now(timezone.utc)
    return int(d.total_seconds() // 60) + 1 if d.total_seconds() > 0 else 0


def ref_bonus_hours(ref: dict) -> int:
    """⚡️ У пригласившего Telegram Premium — бонус x2."""
    return TG_PREMIUM_REF_HOURS if (ref or {}).get("tg_premium") else REF_BONUS_HOURS


def auto_on(user: dict) -> bool:
    """Включён ли автопоиск (по умолчанию — включён)."""
    v = (user or {}).get("auto_search")
    return True if v is None else bool(v)


def queue_stale(user: dict) -> bool:
    """Заявка в очереди протухла?"""
    sat = user.get("search_at")
    return not sat or (time.time() - sat) > STALE_SECONDS


def profile_ok(user: dict) -> bool:
    return user["reg_step"] == 0 and user["gender"] is not None and user["age"] is not None


def ulang(user: dict | None) -> str:
    return (user or {}).get("lang") or "ru"


def is_creator(user_id: int) -> bool:
    return bool(ADMIN_ID) and user_id == ADMIN_ID


async def raw_api(method: str, payload: dict | None = None) -> dict:
    """Прямой вызов Bot API (для методов, которых нет в установленной версии aiogram)."""
    async with aiohttp.ClientSession() as s:
        async with s.post(f"https://api.telegram.org/bot{BOT_TOKEN}/{method}",
                          json=payload or {}) as resp:
            return await resp.json(content_type=None)


# ---------------------------------------------------------------- Клавиатуры

def main_menu_kb() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[
        [
            InlineKeyboardButton(text="⭐️ Премиум", callback_data="premium"),
            InlineKeyboardButton(text="🎁 Пригласить друзей", callback_data="referral"),
        ],
        [
            InlineKeyboardButton(text="📌 Правила", callback_data="rules"),
            InlineKeyboardButton(text="❓ Как это работает", callback_data="help"),
        ],
    ])


def lang_kb() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[
        [
            InlineKeyboardButton(text="🇷🇺 Русский", callback_data="lang:ru"),
            InlineKeyboardButton(text="🇬🇧 English", callback_data="lang:en"),
        ],
    ])


def gender_kb(lang: str = "ru") -> InlineKeyboardMarkup:
    en = lang == "en"
    return InlineKeyboardMarkup(inline_keyboard=[
        [
            InlineKeyboardButton(text="👨 Мужской" if not en else "👨 Male", callback_data="reg:m"),
            InlineKeyboardButton(text="👩 Женский" if not en else "👩 Female", callback_data="reg:f"),
        ],
    ])


def filter_panel(user: dict) -> tuple[str, InlineKeyboardMarkup]:
    """🎯 Плашка «Поиск по полу и возрасту»: фильтры пола, возраста и автопоиска."""
    lang = ulang(user)
    en = lang == "en"
    g = user.get("want_gender") or "all"
    a = user.get("want_age") or "all"
    gl = GENDER_FILTER_LABELS[lang]
    al = AGE_FILTER_LABELS[lang]

    title = "🎯 <b>Поиск по полу и возрасту</b>" if not en else "🎯 <b>Search by gender and age</b>"
    l_g = "👤 Пол" if not en else "👤 Gender"
    l_a = "📅 Возраст" if not en else "📅 Age"
    l_auto = "🤖 Автопоиск" if not en else "🤖 Auto-search"
    if en:
        auto_state = "<b>✅ on</b>" if auto_on(user) else "<b>⛔️ off</b>"
    else:
        auto_state = "<b>✅ вкл</b>" if auto_on(user) else "<b>⛔️ выкл</b>"
    hint = (
        "✅ Отмечай фильтры — они сохранятся для будущих поисков 💾\n\n🚀 Готов? Жми кнопку ниже!"
        if not en else
        "✅ Pick your filters — they'll be saved for future searches 💾\n\n🚀 Ready? Hit the button below!"
    )
    text = (
        f"{title}\n\n"
        f"{l_g}: <b>{gl[g]}</b>\n"
        f"{l_a}: <b>{al[a]}</b>\n"
        f"{l_auto}: {auto_state}\n\n"
        f"{hint}"
    )

    def opt(labels: dict, selected: str, prefix: str) -> list[InlineKeyboardButton]:
        return [
            InlineKeyboardButton(text=(("✅ " if k == selected else "") + v), callback_data=f"{prefix}{k}")
            for k, v in labels.items()
        ]

    kb = InlineKeyboardMarkup(inline_keyboard=[
        opt(gl, g, "fpg:"),
        opt(al, a, "fpa:"),
        [InlineKeyboardButton(
            text=T(lang, "auto_on_btn") if auto_on(user) else T(lang, "auto_off_btn"),
            callback_data="fpa:auto")],
        [InlineKeyboardButton(text=T(lang, "panel_start"), callback_data="fp:go")],
    ])
    return text, kb


def rate_kb(rated_id: int, dialog_id: int | None = None) -> InlineKeyboardMarkup:
    suffix = f":{dialog_id}" if dialog_id else ""
    return InlineKeyboardMarkup(inline_keyboard=[
        [
            InlineKeyboardButton(text="👍", callback_data=f"rl:{rated_id}{suffix}"),
            InlineKeyboardButton(text="👎", callback_data=f"rd:{rated_id}{suffix}"),
            InlineKeyboardButton(text="🚫 Жалоба", callback_data=f"repu:{rated_id}{suffix}"),
        ],
        [InlineKeyboardButton(
            text=f"💫 Вернуть собеседника — ⭐️{BRINGBACK_PRICE}",
            callback_data=f"bringback:{rated_id}{suffix}",
        )],
    ])


def captcha_kb() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="✅ Я не робот", callback_data="captcha_ok")],
    ])


async def profile_view(user: dict) -> tuple[str, InlineKeyboardMarkup]:
    """🆔 Профиль: ID, дата регистрации, анкета, статистика, Premium и значок."""
    lang = ulang(user)
    en = lang == "en"
    prem = is_premium(user)
    chats = await chats_count(user["user_id"])
    msgs = user.get("msgs") or 0

    # 📅 дата первого входа в бота
    reg_date = "—"
    created = user.get("created_at") or ""
    if created:
        try:
            reg_date = datetime.fromisoformat(created).strftime("%d.%m.%Y")
        except ValueError:
            reg_date = created[:10]

    # 👑 Premium-строка по макету
    prem_line = ""
    if prem:
        until = (user["premium_until"] or "")[:10]
        try:
            until = datetime.fromisoformat(user["premium_until"]).strftime("%d.%m.%Y")
        except ValueError:
            pass
        left = human_delta(user["premium_until"])
        badge = "🙈 <b>скрыт</b>" if user.get("hide_badge") else "👁 <b>виден</b>"
        if en:
            badge = "🙈 <b>hidden</b>" if user.get("hide_badge") else "👁 <b>visible</b>"
            prem_line = (
                f"👑 Premium: active until <b>{until}</b>"
                + (f" · ⏳ left <b>{left}</b>" if left else "") + "\n"
                + f"🙈 Premium badge: {badge}"
            )
        else:
            prem_line = (
                f"👑 Premium: активен до <b>{until}</b>"
                + (f" · ⏳ осталось <b>{left}</b>" if left else "") + "\n"
                + f"🙈 Значок Premium: {badge}"
            )
    else:
        prem_line = "👑 Premium: <b>нет</b> ⭐️ — подключить: /premium"

    if en:
        text = (
            "🆔 <b>Profile</b>\n"
            f"ID: <b>{user['user_id']}</b>\n"
            f"📅 Registered: <b>{reg_date}</b>\n"
            "\n❔ <b>Card</b>\n"
            f"👤 Gender: {gender_label(lang, user['gender'])}\n"
            f"🎂 Age: <b>{user['age'] if user['age'] else '—'}</b>\n"
            f"🌐 Language: {LANG_LABELS.get(user['lang'] or 'ru', user['lang'] or '—')}\n"
            f"👍 Likes: <b>{user['likes']}</b>   👎 Dislikes: <b>{user['dislikes']}</b>\n"
            f"💬 Chats: <b>{chats}</b> · ✉️ Messages: <b>{msgs}</b>\n"
            f"👥 Friends invited: <b>{user['ref_count']}</b>\n\n"
            f"{prem_line}"
        )
        clean_btn = f"🧹 Reset dislikes — ⭐️{REP_CLEAN_PRICE}"
        edit_g, edit_a = "✏️ Change gender", "🎂 Change age"
        hide_btn, show_btn = "🙈 Hide Premium badge", "👑 Show Premium badge"
        l_ref, l_menu = "🎁 Invite friends", "⬅️ Menu"
    else:
        text = (
            "🆔 <b>Профиль</b>\n"
            f"ID: <b>{user['user_id']}</b>\n"
            f"📅 Регистрация: <b>{reg_date}</b>\n"
            "\n❔ <b>Анкета</b>\n"
            f"👤 Пол: {gender_label(lang, user['gender'])}\n"
            f"🎂 Возраст: <b>{user['age'] if user['age'] else '—'}</b>\n"
            f"🌐 Язык: {LANG_LABELS.get(user['lang'] or 'ru', user['lang'] or '—')}\n"
            f"👍 Лайки: <b>{user['likes']}</b>   👎 Дизлайки: <b>{user['dislikes']}</b>\n"
            f"💬 Чатов: <b>{chats}</b> · ✉️ Сообщений: <b>{msgs}</b>\n"
            f"👥 Приглашено друзей: <b>{user['ref_count']}</b>\n\n"
            f"{prem_line}"
        )
        clean_btn = f"🧹 Обнулить дизлайки — ⭐️{REP_CLEAN_PRICE}"
        edit_g, edit_a = "✏️ Сменить пол", "🎂 Сменить возраст"
        hide_btn, show_btn = "🙈 Скрыть значок Premium", "👑 Показать значок Premium"
        l_ref, l_menu = "🎁 Пригласить друзей", "⬅️ Меню"

    rows = [[
        InlineKeyboardButton(text=edit_g, callback_data="edit_gender"),
        InlineKeyboardButton(text=edit_a, callback_data="edit_age"),
    ]]
    if prem:
        rows.append([InlineKeyboardButton(
            text=show_btn if user.get("hide_badge") else hide_btn,
            callback_data="toggle_badge",
        )])
    rows.append([InlineKeyboardButton(text=clean_btn, callback_data="clean_rep")])
    rows.append([InlineKeyboardButton(text="📌 Правила", callback_data="rules")])
    rows.append([InlineKeyboardButton(text=l_ref, callback_data="referral")])
    rows.append([InlineKeyboardButton(text=l_menu, callback_data="main_menu")])
    return fx(text), InlineKeyboardMarkup(inline_keyboard=rows)


def premium_kb() -> InlineKeyboardMarkup:
    rows = [[InlineKeyboardButton(
        text=f"⭐️ {t['label']} — {t['price']}", callback_data=f"buy:{t['payload']}",
    )] for t in PREMIUM_TIERS]
    rows.append([InlineKeyboardButton(
        text=f"🎲 Премиум-рулетка — ⭐️{ROULETTE_PRICE}", callback_data="roulette",
    )])
    rows.append([InlineKeyboardButton(text="⬅️ Меню", callback_data="main_menu")])
    return InlineKeyboardMarkup(inline_keyboard=rows)


def referral_kb(link: str) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(
            text="📤 Поделиться ссылкой",
            url=f"https://t.me/share/url?url={link}&text={quote('🎭 Залетай в Чатур — бесплатный анонимный чат! 🕶')}",
        )],
        [InlineKeyboardButton(text="⬅️ Меню", callback_data="main_menu")],
    ])


def main_reply_kb(lang: str = "ru") -> ReplyKeyboardMarkup:
    return ReplyKeyboardMarkup(
        keyboard=[
            [KeyboardButton(text=T(lang, "find"))],
            [KeyboardButton(text=T(lang, "gender_search")), KeyboardButton(text=T(lang, "profile_btn"))],
        ],
        resize_keyboard=True,
        input_field_placeholder="💬",
    )


def searching_reply_kb(lang: str = "ru") -> ReplyKeyboardMarkup:
    return ReplyKeyboardMarkup(keyboard=[[KeyboardButton(text=T(lang, "cancel_search"))]], resize_keyboard=True)


def in_chat_reply_kb(lang: str = "ru") -> ReplyKeyboardMarkup:
    return ReplyKeyboardMarkup(
        keyboard=[
            [KeyboardButton(text=T(lang, "next_partner")), KeyboardButton(text=T(lang, "end_chat"))],
            [KeyboardButton(text=T(lang, "gift_btn"))],
        ],
        resize_keyboard=True,
    )


def premium_view(user: dict) -> tuple[str, InlineKeyboardMarkup]:
    en = ulang(user) == "en"
    auto_flag = "✅" if auto_on(user) else "⛔️"
    ref_h = ref_bonus_hours(user)
    if en:
        badge_flag = "🙈 hidden" if user.get("hide_badge") else "👁 visible"
        if is_premium(user):
            text = (
                "👑 <b>PREMIUM ACTIVE</b> ✨\n\n"
                f"📅 Valid until: <b>{(user['premium_until'] or '')[:10]}</b>\n\n"
                "🎯 Gender & age filters — available\n"
                "⏱ Queue priority — on\n"
                f"🤖 Auto-search — {auto_flag}\n"
                "👑 Badge — " + badge_flag + "\n"
                f"🎁 +{ref_h}h per invited friend (/ref)\n"
                f"🎲 Roulette: ⭐️{ROULETTE_PRICE} for a chance at 1–30 days\n\n"
                "🤖 is toggled in «🎯 Gender & age», 👑 badge in «👤 Profile»\n\n"
                "👇 Pick a plan to extend:"
            )
        else:
            text = (
                "👑 <b>PREMIUM</b> ✨\n\n"
                "🎯 Gender & age search\n"
                "🧒 under 18 · 🔥 18–25 · 🏆 25+\n"
                "⏱ Priority in the search queue\n"
                "🤖 Auto-search right after a chat\n"
                "👑 Badge on your card (hideable 🙈)\n"
                f"🎁 +{ref_h}h per invited friend (/ref)\n"
                f"🎲 Roulette: ⭐️{ROULETTE_PRICE} for a chance at 1–30 days\n\n"
                "👇 Pick a plan:"
            )
    else:
        badge_flag = "🙈 скрыт" if user.get("hide_badge") else "👁 виден"
        if is_premium(user):
            text = (
                "👑 <b>PREMIUM АКТИВЕН</b> ✨\n\n"
                f"📅 Действует до: <b>{(user['premium_until'] or '')[:10]}</b>\n\n"
                "🎯 Фильтры пола и возраста — доступны\n"
                "⏱ Приоритет в очереди — включён\n"
                f"🤖 Автопоиск — {auto_flag}\n"
                f"👑 Значок — {badge_flag}\n"
                f"🎁 +{ref_h} ч за друга (/ref)\n"
                f"🎲 Рулетка: за ⭐️{ROULETTE_PRICE} — шанс на 1–30 дней\n\n"
                "🤖 переключается в «🎯 Пол и возраст», 👑 — в «👤 Профиль»\n\n"
                "👇 Продлить тариф:"
            )
        else:
            text = (
                "👑 <b>PREMIUM</b> ✨\n\n"
                "🎯 Поиск по полу и возрасту\n"
                "🧒 до 18 · 🔥 18–25 · 🏆 25+\n"
                "⏱ Приоритет в очереди поиска\n"
                "🤖 Автопоиск сразу после диалога\n"
                "👑 Значок на карточке (можно скрыть 🙈)\n"
                f"🎁 +{ref_h} ч за каждого друга (/ref)\n"
                f"🎲 Рулетка: за ⭐️{ROULETTE_PRICE} — шанс на 1–30 дней\n\n"
                "👇 Выбери тариф:"
            )
    return fx(text), premium_kb()


def card_text(partner: dict, lang: str, viewer: dict | None = None) -> str:
    """🎉 Карточка собеседника. viewer=None — детали видны (совместимость/админ),
    иначе пол и возраст открывает только Premium смотрящего."""
    show_badge = is_premium(partner) and not partner.get("hide_badge")
    if viewer is not None and not is_premium(viewer):
        # 🔒 непремиум не видит пол и возраст собеседника
        hidden = "🔒 <i>скрыто</i>" if lang != "en" else "🔒 <i>hidden</i>"
        return T(lang, "card",
                 g=hidden, a=hidden,
                 l=partner["likes"], d=partner["dislikes"],
                 p=T(lang, "card_upsell"))
    return T(lang, "card",
             g=gender_label(lang, partner["gender"]),
             a=partner["age"],
             l=partner["likes"], d=partner["dislikes"],
             p=T(lang, "card_premium") if show_badge else "")


def referral_text(user: dict) -> str:
    h = ref_bonus_hours(user)
    cnt = user.get("ref_count") or 0
    next_milestone = MILESTONE_FRIENDS - (cnt % MILESTONE_FRIENDS)
    if user.get("tg_premium"):
        bonus_line = f"⚡️ У тебя Telegram Premium → <b>x2 бонус</b>: +{h} ч за каждого друга"
    else:
        bonus_line = f"👑 Базовый бонус: +{h} ч за каждого друга\n⚡️ С Telegram Premium в Telegram — <b>x2</b> (+{TG_PREMIUM_REF_HOURS} ч)"
    return (
        "🎁 <b>Приглашай друзей — получай Premium!</b> 🍀\n\n"
        f"{bonus_line}\n"
        f"🏅 Каждый {MILESTONE_FRIENDS}-й друг — бонус +{MILESTONE_BONUS_HOURS} ч Premium\n\n"
        "За друга считается тот, кто зайдёт по твоей ссылке и пройдёт регистрацию (пол + возраст).\n\n"
        f"🔗 Твоя ссылка:\n{ref_link(user)}\n\n"
        f"👥 Приглашено: <b>{cnt}</b> · до следующего бонуса: <b>{next_milestone}</b>"
    )


# ---------------------------------------------------------------- Онбординг

WELCOME_TEXT = (
    "🎭 <b>Привет! Это Чатур — Chatur</b> 🕶\n\n"
    "🆓 <b>Бесплатный анонимный чат-рулетка</b> с поиском собеседника по полу и возрасту:\n\n"
    "🔍 Находи людей по полу 🧔/👸 и возрасту 🧒 до 18 / 🔥 18–25 / 🏆 25+\n"
    "🎲 Случайные диалоги один на один — без имён и регистрации\n"
    "👑 Premium: приоритетный поиск, автопоиск и фильтры\n"
    "🎁 Анонимный подарок собеседнику прямо в диалоге 🎀\n"
    f"⏳ Зови друзей — +{REF_BONUS_HOURS} ч Premium за каждого (⚡️ с TG Premium — x2)\n\n"
    "🌐 Выбери язык / Choose language:"
)

RULES_TEXT = (
    "📌 <b>Правила общения в анонимном чате:</b>\n\n"
    "1. Любые упоминания психоактивных веществ (наркотиков)\n\n"
    "2. Детская порнография («ЦП»)\n\n"
    "3. Мошенничество (Scam)\n\n"
    "4. Любая реклама, спам\n\n"
    "5. Продажи чего либо (например — продажа интимных фотографий, видео)\n\n"
    "6. Любые действия, нарушающие правила Telegram\n\n"
    "❌ За нарушение правил — блокировка аккаунта"
)


async def continue_onboarding(bot: Bot, chat_id: int, user: dict) -> None:
    if user["lang"] is None:
        await _set(user["user_id"], reg_step=1)
        await bot.send_message(chat_id, fx(WELCOME_TEXT), reply_markup=lang_kb())
    elif user["gender"] is None:
        await _set(user["user_id"], reg_step=2)
        await bot.send_message(chat_id, T(user["lang"], "choose_gender"), reply_markup=gender_kb(user["lang"]))
    elif user["age"] is None:
        await _set(user["user_id"], reg_step=3)
        await bot.send_message(chat_id, T(user["lang"], "ask_age"))


# ---------------------------------------------------------------- Рулетка

async def queue_search(bot: Bot, chat_id: int, user: dict, mode: str, age_mode: str = "all") -> None:
    lang = ulang(user)
    premium = is_premium(user)
    partner = await find_partner(user, mode, age_mode)

    if partner is None:
        # свободных нет — все стоят в очереди, у Premium приоритет
        await bot.send_message(
            chat_id,
            T(lang, "searching" if premium else "queued"),
            reply_markup=searching_reply_kb(lang),
        )
        return

    await log_event(user["user_id"], "💬 Новый диалог", f"id{user['user_id']} ↔ id{partner['user_id']}")
    plang = ulang(partner)
    await bot.send_message(chat_id, card_text(partner, lang, viewer=user))
    await bot.send_message(chat_id, fx(T(lang, "chat_started")), reply_markup=in_chat_reply_kb(lang))
    try:
        await bot.send_message(partner["user_id"], card_text(user, plang, viewer=partner))
        await bot.send_message(partner["user_id"], fx(T(plang, "chat_started")),
                               reply_markup=in_chat_reply_kb(plang))
    except TelegramForbiddenError:
        await _set(user["user_id"], partner_id=None)
        await _set(partner["user_id"], partner_id=None)
        await bot.send_message(chat_id, T(lang, "partner_gone"), reply_markup=main_reply_kb(lang))


def roll_roulette() -> int:
    """🎲 Спин Премиум-рулетки: 1/3/5/7/14/30 дней по весам из ТЗ."""
    days = [d for d, _ in ROULETTE_DROPS]
    weights = [w for _, w in ROULETTE_DROPS]
    return random.choices(days, weights=weights, k=1)[0]


def bb_lock_seconds(user: dict) -> int:
    """🔒 Сколько секунд осталось в локе возврата (0 — лока нет)."""
    raw = user.get("lock_until") or ""
    if not raw:
        return 0
    try:
        until = datetime.fromisoformat(raw)
    except ValueError:
        return 0
    return max(0, int((until - datetime.now(timezone.utc)).total_seconds()))


async def bringback_chat(bot: Bot, uid: int, pid: int, lang_uid: str | None = None) -> None:
    """💫 Восстанавливаем диалог: оба снова собеседники, у pid лок на 3 минуты."""
    did = await db_exec(
        "INSERT INTO dialogs (user1_id, user2_id, started_at) VALUES (?, ?, ?)",
        (uid, pid, now_iso()),
    )
    lock = (datetime.now(timezone.utc)
            + timedelta(minutes=BRINGBACK_LOCK_MIN)).isoformat(timespec="seconds")
    await _set(uid, partner_id=pid, dialog_id=did, searching=0)
    await _set(pid, partner_id=uid, dialog_id=did, searching=0, lock_until=lock)
    u, p = await get_user(uid), await get_user(pid)
    lu, lp = ulang(u), ulang(p)
    try:
        await bot.send_message(uid, fx(T(lu, "bb_started")), reply_markup=in_chat_reply_kb(lu))
    except TelegramForbiddenError:
        pass
    try:
        await bot.send_message(pid, fx(T(lp, "bb_notice")), reply_markup=in_chat_reply_kb(lp))
    except TelegramForbiddenError:
        pass
    await log_event(uid, "💫 Возврат собеседника",
                    f"id{uid} вернул id{pid} · диалог #{did} · лок {BRINGBACK_LOCK_MIN} мин")


async def end_random_chat(bot: Bot, leaver_id: int, stayer_id: int) -> None:
    """leaver — кто завершил, stayer — кто остался. Оба оценивают друг друга тихо."""
    leaver = await get_user(leaver_id)
    stayer = await get_user(stayer_id)
    dialog_id = (leaver or {}).get("dialog_id")

    # закрываем диалог в журнале
    if dialog_id:
        await db_exec(
            "UPDATE dialogs SET ended_at = ?, ended_by = ? WHERE id = ?",
            (now_iso(), leaver_id, dialog_id),
        )
        await log_event(leaver_id, "💬 Диалог завершён",
                        f"#{dialog_id} · завершил id{leaver_id}, остался id{stayer_id}")
    await _set(leaver_id, partner_id=None)
    await _set(stayer_id, partner_id=None)
    ll, sl = ulang(leaver), ulang(stayer)

    try:
        await bot.send_message(leaver_id, T(ll, "chat_ended"), reply_markup=rate_kb(stayer_id, dialog_id))
        await bot.send_message(leaver_id, "⬇️", reply_markup=main_reply_kb(ll))
    except TelegramForbiddenError:
        pass

    try:
        await bot.send_message(stayer_id, T(sl, "partner_left"), reply_markup=rate_kb(leaver_id, dialog_id))
        if stayer and is_premium(stayer) and auto_on(stayer):
            # 🤖 автопоиск: собеседника скипнули — сразу ищем нового
            await bot.send_message(stayer_id, T(sl, "auto_search"))
            await queue_search(bot, stayer_id, stayer,
                               stayer.get("want_gender") or "all",
                               stayer.get("want_age") or "all")
        else:
            await bot.send_message(stayer_id, T(sl, "dialog_ended"), reply_markup=main_reply_kb(sl))
    except TelegramForbiddenError:
        pass


async def relay_random_message(message: Message, sender: dict) -> None:
    partner = await get_user(sender["partner_id"])
    lang = ulang(sender)
    if partner is None or partner["partner_id"] != sender["user_id"]:
        await _set(sender["user_id"], partner_id=None)
        await message.answer(T(lang, "partner_gone"), reply_markup=main_reply_kb(lang))
        return
    try:
        await message.bot.copy_message(partner["user_id"], sender["user_id"], message.message_id)
        await db_exec("UPDATE users SET msgs = msgs + 1 WHERE user_id = ?", (sender["user_id"],))
    except TelegramForbiddenError:
        await _set(sender["user_id"], partner_id=None)
        await _set(partner["user_id"], partner_id=None)
        await message.answer(T(lang, "partner_gone"), reply_markup=main_reply_kb(lang))
    except TelegramBadRequest:
        await message.answer(T(lang, "bad_forward"))


# ---------------------------------------------------------------- Watcher истечения Premium

async def premium_expiry_watcher(bot: Bot) -> None:
    """Раз в минуту проверяет Premium-подписки: истёкшие выключает и уведомляет."""
    log.info("Watcher истечения Premium запущен ⏰")
    while True:
        try:
            rows = await db_fetch_all("SELECT user_id, lang, premium_until, premium FROM users WHERE premium = 1")
            for r in rows:
                if not is_premium(r):
                    await _set(r["user_id"], premium=0)
                    await log_event(r["user_id"], "👑 Premium истёк")
                    try:
                        await bot.send_message(
                            r["user_id"],
                            "😢 <b>Premium закончился</b>\n\n"
                            "🎯 Фильтры пола/возраста, ⏱ приоритет и 🤖 автопоиск больше не активны.\n"
                            "Продлить: /premium 👑",
                        )
                    except Exception:
                        pass
        except Exception:
            log.exception("premium_expiry_watcher error")
        await asyncio.sleep(60)


# ---------------------------------------------------------------- Команды

@router.message(CommandStart())
async def cmd_start(message: Message, command: CommandObject) -> None:
    user = await ensure_user(message.from_user)
    payload = (command.args or "").strip()

    if payload.startswith("ref"):
        ref_token = payload[3:]
        referrer = await get_user_by_token(ref_token)
        lang = ulang(user)
        if referrer is None:
            await message.answer(T(lang, "ref_invalid"))
        elif referrer["user_id"] == user["user_id"]:
            await message.answer(T(lang, "ref_self"))
        elif user["referrer_id"] is None:
            await _set(user["user_id"], referrer_id=referrer["user_id"])
            await message.answer(T(lang, "ref_ok"))
        else:
            await message.answer(T(lang, "ref_already"))
        payload = ""

    if payload:
        # старые ссылки на анонимные сообщения больше не поддерживаются
        await message.answer(
            "⚠️ Анонимные сообщения по ссылке отключены.\n"
            "🎲 Зато работает рулетка — жми «🔍 Найти собеседника» или /find!"
        )
        payload = ""

    if not profile_ok(user) or user["lang"] is None:
        await continue_onboarding(message.bot, message.chat.id, user)
        return

    await message.answer(
        f"🎭 <b>С возвращением, {esc(user['full_name'])}!</b> 👋\n\n"
        "🕶 <i>Чатур — бесплатный анонимный чат с поиском по полу и возрасту.</i>\n\n"
        "👇 Жми кнопку и найди собеседника!",
        reply_markup=main_menu_kb(),
    )
    await message.answer("🎮 Управление кнопками ниже 👇", reply_markup=main_reply_kb(user["lang"]))


@router.message(Command("ref"))
async def cmd_ref(message: Message) -> None:
    user = await ensure_user(message.from_user)
    await message.answer(referral_text(user), reply_markup=referral_kb(ref_link(user)),
                         link_preview_options=LinkPreviewOptions(is_disabled=True))


@router.message(Command("profile"))
async def cmd_profile(message: Message) -> None:
    user = await ensure_user(message.from_user)
    text, kb = await profile_view(user)
    await message.answer(text, reply_markup=kb)


@router.message(Command("premium"))
async def cmd_premium(message: Message) -> None:
    user = await ensure_user(message.from_user)
    text, kb = premium_view(user)
    await message.answer(text, reply_markup=kb)


@router.message(Command("rules"))
async def cmd_rules(message: Message) -> None:
    await message.answer(RULES_TEXT)


@router.message(Command("help"))
async def cmd_help(message: Message) -> None:
    await message.answer(HELP_TEXT)


@router.message(Command("stop"))
async def cmd_stop(message: Message) -> None:
    user = await ensure_user(message.from_user)
    lang = ulang(user)
    if user["partner_id"]:
        await end_random_chat(message.bot, user["user_id"], user["partner_id"])
    elif user["searching"]:
        await _set(user["user_id"], searching=0)
        await message.answer(T(lang, "cancel_ok"), reply_markup=main_reply_kb(lang))
    else:
        await message.answer("🤷 Ты сейчас ни с кем не переписываешься.", reply_markup=main_reply_kb(lang))


async def send_gift_menu(bot: Bot, chat_id: int, user: dict) -> None:
    """🎁 Меню подарков: каталог Telegram Gifts со стикерами + Premium-подпись."""
    lang = ulang(user)
    text = T(lang, "gift_menu")
    try:
        res = await raw_api("getAvailableGifts")
        gifts = sorted((res.get("result") or {}).get("gifts") or [],
                       key=lambda g: g.get("star_count") or 0)[:5]
    except Exception:
        log.exception("getAvailableGifts failed")
        gifts = []
        text += "\n\n⚠️ Каталог подарков недоступен — можно отправить Premium 👇" \
            if lang == "ru" else "\n\n⚠️ Gift catalog unavailable — you can still send Premium 👇"
    prem_price = 3 * PREMIUM_MONTH_STARS
    kb = InlineKeyboardMarkup(inline_keyboard=[[
        InlineKeyboardButton(
            text=f"👑 Telegram Premium 3 мес — {prem_price}⭐️" if lang == "ru"
            else f"👑 Telegram Premium 3 mo — {prem_price}⭐️",
            callback_data=f"giftprem:{user['partner_id']}:{prem_price}",
        )
    ]])
    await bot.send_message(chat_id, text, reply_markup=kb)
    # 🖼 Каталог: каждое сообщение — стикер подарка (его настоящая иконка) + кнопка «Подарить»
    for g in gifts:
        kb = InlineKeyboardMarkup(inline_keyboard=[[
            InlineKeyboardButton(
                text=f"{'👑' if g.get('is_premium') else '🎁'} Подарить — {g.get('star_count')}⭐️"
                if lang == "ru" else
                f"{'👑' if g.get('is_premium') else '🎁'} Gift — {g.get('star_count')}⭐️",
                callback_data=f"giftpay:{g['id']}:{g.get('star_count')}:{user['partner_id']}",
            )
        ]])
        try:
            await bot.send_sticker(chat_id, sticker=g["sticker"]["file_id"], reply_markup=kb)
        except Exception:
            log.exception("gift catalog sticker failed")


@router.message(Command("gift"))
@router.message(F.text.in_(BTN_GIFT_SET))
async def btn_gift(message: Message) -> None:
    user = await ensure_user(message.from_user)
    lang = ulang(user)
    if is_banned(user):
        await message.answer(T(lang, "banned"))
        return
    if not user["partner_id"]:
        await message.answer(T(lang, "gift_only_chat"), reply_markup=main_reply_kb(lang))
        return
    await send_gift_menu(message.bot, message.chat.id, user)


@router.message(Command("dialog"))
async def cmd_dialog(message: Message, command: CommandObject) -> None:
    """🗂 Админ-команда: информация о диалоге по его номеру."""
    if not is_creator(message.from_user.id):
        return
    raw = (command.args or "").strip()
    if not raw.isdigit():
        await message.answer("🗂 Формат: /dialog <номер диалога>\nНапример: /dialog 5")
        return
    d = await db_fetch("SELECT * FROM dialogs WHERE id = ?", (int(raw),))
    if d is None:
        await message.answer(f"🙈 Диалог #{raw} не найден.")
        return
    u1 = await get_user(d["user1_id"])
    u2 = await get_user(d["user2_id"])
    reps = await db_fetch_all("SELECT * FROM reports WHERE dialog_id = ? ORDER BY id", (d["id"],))

    def line(u: dict | None, uid: int) -> str:
        if u is None:
            return f"👤 id <code>{uid}</code> — (пользователь не найден)"
        uname = f" @{u['username']}" if u.get("username") else ""
        prem = "👑 Premium" if is_premium(u) else "без Premium"
        return (
            f"👤 id <code>{uid}</code> — {esc(u['full_name'])}{uname}\n"
            f"     {gender_label('ru', u['gender'])} · возраст {u['age'] if u['age'] else '—'} · "
            f"👍 {u['likes']} 👎 {u['dislikes']} · {prem}"
        )

    rep_block = ""
    if reps:
        rep_lines = "\n".join(
            f"   • id <code>{r['reporter_id']}</code> на id <code>{r['reported_id']}</code>"
            f" ({r['created_at'][:16].replace('T', ' ')})"
            for r in reps
        )
        rep_block = f"\n🚨 Жалоб: <b>{len(reps)}</b>\n{rep_lines}"
    await message.answer(
        f"🗂 <b>Диалог #{d['id']}</b>\n\n"
        f"{line(u1, d['user1_id'])}\n\n"
        f"{line(u2, d['user2_id'])}\n\n"
        f"🕐 Начался: {d['started_at'][:16].replace('T', ' ')}\n"
        f"🏁 Завершён: {d['ended_at'][:16].replace('T', ' ') if d['ended_at'] else '— ещё идёт'}\n"
        f"🚪 Завершил: id <code>{d['ended_by'] if d['ended_by'] else '—'}</code>"
        f"{rep_block}"
    )


HELP_TEXT = (
    "❓ <b>Как это работает</b> 🎭\n\n"
    "🎭 Анонимная чат-рулетка: жми «🔍 Найти собеседника» — соединю со случайным человеком 1 на 1.\n"
    "👁 Видно только пол, возраст и рейтинг собеседника — личные данные скрыты.\n"
    "⏳ Если свободных собеседников нет — ты в очереди, бот соединит автоматически.\n\n"
    "👑 <b>Premium</b> — 🎯 поиск по полу и возрасту, приоритет в очереди и 🤖 автопоиск: /premium\n"
    "🎁 <b>Подарок собеседнику</b> — кнопка «🎁 Отправить подарок» в диалоге: /gift\n\n"
    "⚡️ <b>Главные команды:</b>\n"
    "/find — 🔍 найти собеседника · /next — ⏭ следующий · /end — 🏁 завершить\n"
    "/cancel — ❌ отменить поиск · /profile — 👤 профиль · /rules — 📌 правила"
)

# ---------------------------------------------------------------- Оплата

@router.pre_checkout_query()
async def pre_checkout_handler(pre: PreCheckoutQuery) -> None:
    await pre.answer(ok=True)


async def raw_deliver_premium(user_id: int, months: int, stars: int) -> bool:
    try:
        r = await raw_api("giftPremiumSubscription",
                          {"user_id": user_id, "month_count": months, "star_count": stars})
        return bool(r.get("ok"))
    except Exception:
        log.exception("giftPremiumSubscription failed")
        return False


async def raw_send_gift(gift_id: str, user_id: int) -> bool:
    try:
        r = await raw_api("sendGift", {"gift_id": gift_id, "user_id": user_id})
        return bool(r.get("ok"))
    except Exception:
        log.exception("sendGift failed")
        return False


async def refund_stars(charge_id: str | None, user_id: int) -> bool:
    if not charge_id:
        return False
    try:
        r = await raw_api("refundStarPayment",
                          {"user_id": user_id, "telegram_payment_charge_id": charge_id})
        return bool(r.get("ok"))
    except Exception:
        log.exception("refundStarPayment failed")
        return False


@router.message(F.successful_payment)
async def on_successful_payment(message: Message) -> None:
    sp = message.successful_payment
    payload = sp.invoice_payload
    uid = message.from_user.id

    # 📜 учёт всех платежей
    if payload == "clear_dislikes":
        kind = "clean_rep"
    elif payload.startswith("giftsendprem:"):
        kind = "gift_premium"
    elif payload.startswith("giftsend:"):
        kind = "gift"
    elif payload in TIER_MAP:
        kind = "premium"
    elif payload.startswith("roulette:"):
        kind = "roulette"
    elif payload.startswith("bringback:"):
        kind = "bringback"
    else:
        kind = "other"
    await db_exec(
        "INSERT INTO payments (ts, user_id, kind, payload, stars) VALUES (?, ?, ?, ?, ?)",
        (now_iso(), uid, kind, payload[:80], sp.total_amount),
    )
    await log_event(uid, f"⭐️ Оплата ({kind})", f"{sp.total_amount}⭐️ · {payload[:50]}")

    # 1) 🧹 чистка репутации
    if payload == "clear_dislikes":
        await _set(uid, dislikes=0)
        user = await get_user(uid)
        await message.answer(
            "🧹 <b>Готово!</b> Дизлайки обнулены ✨\n\n"
            "Репутация с чистого листа — удачи в поиске 🍀",
            reply_markup=main_reply_kb(ulang(user)),
        )
        return

    # 1.5) 🎲 Премиум-рулетка: случайное количество дней Premium
    if payload.startswith("roulette:"):
        days = roll_roulette()
        until = await extend_premium(uid, days=days)
        word = "день" if days == 1 else "дня" if days in (2, 3, 4) else "дней"
        await message.answer(
            "🎲 <b>Премиум-рулетка</b> ✨\n\n"
            f"🍀 Выпало: <b>{days} {word} Premium</b>!\n"
            f"📅 Действует до: <b>{until[:10]}</b>\n\n"
            "🎯 Фильтры пола и возраста, ⏱ приоритет и 🤖 автопоиск уже работают 👇\n"
            "Крутить ещё — /premium 🎲",
            reply_markup=main_reply_kb("ru"),
        )
        await log_event(uid, "🎲 Рулетка", f"выпало {days} дн · до {until[:10]}")
        return

    # 1.6) 💫 возврат собеседника в диалог
    if payload.startswith("bringback:"):
        try:
            parts = payload.split(":")
            payer, pid = int(parts[1]), int(parts[2])
        except (IndexError, ValueError):
            return
        if payer != uid or pid == uid:
            return
        me, partner = await get_user(uid), await get_user(pid)
        lang = ulang(me)
        if partner is None or is_banned(partner) or partner["partner_id"]:
            refunded = await refund_stars(sp.telegram_payment_charge_id, uid)
            await message.answer(T(lang, "bb_busy")
                                 + ("" if refunded else "\n⚠️ Свяжись с создателем бота для возврата."))
            await log_event(uid, "💫 Возврат не удался",
                            f"id{pid} недоступен · возврат: {'да' if refunded else 'НЕТ'}")
            return
        if me is None or me["partner_id"] or me["searching"]:
            refunded = await refund_stars(sp.telegram_payment_charge_id, uid)
            await message.answer(T(lang, "bb_self_busy")
                                 + ("" if refunded else "\n⚠️ Свяжись с создателем бота для возврата."))
            await log_event(uid, "💫 Возврат не удался",
                            f"id{uid} занят · возврат: {'да' if refunded else 'НЕТ'}")
            return
        await bringback_chat(message.bot, uid, pid)
        return

    # 2) 👑 подаренная Premium-подпись
    if payload.startswith("giftsendprem:"):
        try:
            parts = payload.split(":")
            pid, months, stars = int(parts[1]), int(parts[2]), int(parts[3])
        except (IndexError, ValueError):
            return
        if await raw_deliver_premium(pid, months, stars):
            try:
                await message.bot.send_message(
                    pid, f"👑 <b>Анонимный собеседник подарил тебе Telegram Premium на {months} мес!</b> 🎉")
            except Exception:
                pass
            await message.answer("✅ <b>Готово!</b> Premium доставлен собеседнику 👑")
            await log_event(pid, "👑 Подарен Premium", f"{months} мес от id{uid}")
        else:
            refunded = await refund_stars(sp.telegram_payment_charge_id, uid)
            await message.answer(
                "😕 Не удалось отправить Premium собеседнику.\n"
                + ("💰 Оплата возвращена звёздами." if refunded else "⚠️ Свяжись с создателем бота для возврата.")
            )
            await log_event(uid, "⚠️ Подарок Premium не удался",
                            f"{months} мес для id{pid} · возврат: {'да' if refunded else 'НЕТ'}")
        return

    # 4) 🎁 подарок из каталога Telegram Gifts
    if payload.startswith("giftsend:"):
        try:
            parts = payload.split(":")
            gid, pid = parts[1], int(parts[2])
        except (IndexError, ValueError):
            return
        if await raw_send_gift(gid, pid):
            try:
                await message.bot.send_message(pid, "🎁 <b>Анонимный собеседник отправил тебе подарок!</b>\nПроверь свои подарки в профиле Telegram 🎉")
            except Exception:
                pass
            await message.answer("✅ <b>Готово!</b> Подарок отправлен собеседнику 🎁")
            await log_event(pid, "🎁 Подарен Gift", f"от id{uid}")
        else:
            refunded = await refund_stars(sp.telegram_payment_charge_id, uid)
            await message.answer(
                "😕 Не удалось отправить подарок собеседнику.\n"
                + ("💰 Оплата возвращена звёздами." if refunded else "⚠️ Свяжись с создателем бота для возврата.")
            )
            await log_event(uid, "⚠️ Подарок Gift не удался", f"для id{pid} · возврат: {'да' if refunded else 'НЕТ'}")
        return

    # 5) 👑 Premium бота
    tier = TIER_MAP.get(payload)
    if tier is None:
        return
    until = await extend_premium(uid, days=tier["days"])
    await message.answer(
        "👑 <b>PREMIUM АКТИВИРОВАН!</b> ✨\n\n"
        f"📦 Тариф: <b>{tier['label']}</b>\n"
        f"📅 Действует до: <b>{until[:10]}</b>\n\n"
        "🎯 Фильтры пола и возраста, ⏱ приоритет и 🤖 автопоиск уже работают 👇\n"
        "🤖 переключается в «🎯 Пол и возраст», 👑 значок — в «👤 Профиль»",
        reply_markup=main_reply_kb("ru"),
    )


# ---------------------------------------------------------------- Inline-кнопки

@router.callback_query(F.data == "main_menu")
async def cb_main_menu(cq: CallbackQuery) -> None:
    user = await ensure_user(cq.from_user)
    await cq.message.answer("🏠 <b>Главное меню</b> 🎭", reply_markup=main_menu_kb())
    await cq.message.answer("👇", reply_markup=main_reply_kb(ulang(user)))
    await cq.answer()


@router.callback_query(F.data == "premium")
async def cb_premium(cq: CallbackQuery) -> None:
    user = await ensure_user(cq.from_user)
    text, kb = premium_view(user)
    await cq.message.answer(text, reply_markup=kb)
    await cq.answer()


@router.callback_query(F.data.startswith("buy:"))
async def cb_buy(cq: CallbackQuery) -> None:
    tier = TIER_MAP.get(cq.data.split(":", 1)[1])
    if tier is None:
        await cq.answer("Ошибка", show_alert=True)
        return
    try:
        await cq.message.answer_invoice(
            title="⭐️ Premium",
            description=f"Premium — {tier['label']}: поиск по полу и возрасту, приоритет, автопоиск 👑",
            payload=tier["payload"], currency="XTR",
            prices=[LabeledPrice(label=f"Premium {tier['label']}", amount=tier["price"])],
            provider_token="",
        )
        await cq.answer()
    except TelegramBadRequest:
        await cq.answer("Не удалось создать счёт. Попробуй позже.", show_alert=True)


@router.callback_query(F.data == "roulette")
async def cb_roulette(cq: CallbackQuery) -> None:
    """🎲 Премиум-рулетка: ⭐️140 за случайное количество дней Premium."""
    try:
        await cq.message.answer_invoice(
            title="🎲 Премиум-рулетка",
            description="Один спин — случайное количество дней Premium: 1, 3, 5, 7, 14 или 30!",
            payload=f"roulette:{cq.from_user.id}", currency="XTR",
            prices=[LabeledPrice(label="Спин рулетки", amount=ROULETTE_PRICE)],
            provider_token="",
        )
        await cq.answer()
    except TelegramBadRequest:
        await cq.answer("Не удалось создать счёт. Попробуй позже.", show_alert=True)


@router.callback_query(F.data.startswith("bringback:"))
async def cb_bringback(cq: CallbackQuery) -> None:
    """💫 Возврат собеседника: ⭐️25 — автопереподключение + лок 3 минуты."""
    parts = cq.data.split(":")
    try:
        pid = int(parts[1])
        dlg = int(parts[2]) if len(parts) > 2 and parts[2].isdigit() else 0
    except (IndexError, ValueError):
        await cq.answer("Ошибка", show_alert=True)
        return
    if pid == cq.from_user.id:
        await cq.answer("Ошибка", show_alert=True)
        return
    try:
        await cq.message.answer_invoice(
            title="💫 Вернуть собеседника",
            description="Вернись в диалог с любым собеседником — даже если он покинул чат. "
                        "⚡️ Соединим автоматически. "
                        "🔒 Собеседник не сможет покинуть диалог первые 3 минуты.",
            payload=f"bringback:{cq.from_user.id}:{pid}:{dlg}", currency="XTR",
            prices=[LabeledPrice(label="Возврат собеседника", amount=BRINGBACK_PRICE)],
            provider_token="",
        )
        await cq.answer()
    except TelegramBadRequest:
        await cq.answer("Не удалось создать счёт. Попробуй позже.", show_alert=True)


@router.callback_query(F.data == "clean_rep")
async def cb_clean_rep(cq: CallbackQuery) -> None:
    """🧹 Обнуление дизлайков за звёзды."""
    user = await ensure_user(cq.from_user)
    if (user.get("dislikes") or 0) == 0:
        await cq.answer("✨ Твоя репутация уже чистая — дизлайков нет!", show_alert=True)
        return
    try:
        await cq.message.answer_invoice(
            title="🧹 Чистка репутации",
            description=f"Обнуление дизлайков ({user['dislikes']}) — репутация с чистого листа",
            payload="clear_dislikes", currency="XTR",
            prices=[LabeledPrice(label="Обнулить дизлайки", amount=REP_CLEAN_PRICE)],
            provider_token="",
        )
        await cq.answer()
    except TelegramBadRequest:
        await cq.answer("Не удалось создать счёт. Попробуй позже.", show_alert=True)


@router.callback_query(F.data == "rules")
async def cb_rules(cq: CallbackQuery) -> None:
    await cq.message.answer(RULES_TEXT)
    await cq.answer()


@router.callback_query(F.data == "referral")
async def cb_referral(cq: CallbackQuery) -> None:
    user = await ensure_user(cq.from_user)
    await cq.message.answer(referral_text(user), reply_markup=referral_kb(ref_link(user)),
                            link_preview_options=LinkPreviewOptions(is_disabled=True))
    await cq.answer()


@router.callback_query(F.data == "edit_gender")
async def cb_edit_gender(cq: CallbackQuery) -> None:
    user = await ensure_user(cq.from_user)
    lang = ulang(user)
    await cq.message.answer(T(lang, "choose_gender"), reply_markup=gender_kb(lang))
    await cq.answer()


@router.callback_query(F.data == "edit_age")
async def cb_edit_age(cq: CallbackQuery) -> None:
    user = await ensure_user(cq.from_user)
    await _set(user["user_id"], reg_step=3)
    await cq.message.answer(T(ulang(user), "ask_age"))
    await cq.answer()


@router.callback_query(F.data == "toggle_badge")
async def cb_toggle_badge(cq: CallbackQuery) -> None:
    """🙈 Скрыть / показать значок Premium (только для premium)."""
    user = await ensure_user(cq.from_user)
    if not is_premium(user):
        await cq.answer("🔒 Только для Premium ⭐️", show_alert=True)
        return
    new_value = 0 if user.get("hide_badge") else 1
    await _set(user["user_id"], hide_badge=new_value)
    user = await get_user(user["user_id"]) or user
    text, kb = await profile_view(user)
    try:
        await cq.bot.edit_message_text(text, chat_id=cq.message.chat.id,
                                       message_id=cq.message.message_id, reply_markup=kb)
    except TelegramBadRequest:
        await cq.message.answer(text, reply_markup=kb)
    await cq.answer("Готово ✅")


@router.callback_query(F.data == "help")
async def cb_help(cq: CallbackQuery) -> None:
    await cq.message.answer(HELP_TEXT)
    await cq.answer()


# --- капча ---

@router.callback_query(F.data == "captcha_ok")
async def cb_captcha_ok(cq: CallbackQuery) -> None:
    user = await ensure_user(cq.from_user)
    if not user.get("captcha"):
        await cq.answer("Проверка уже пройдена ✅")
        return
    await _set(user["user_id"], captcha=0, last_text=None, repeat_count=0)
    await cq.answer(T(ulang(user), "captcha_done"), show_alert=True)
    await log_event(user["user_id"], "🤖 Капча пройдена")
    if ADMIN_ID:
        try:
            await cq.bot.send_message(ADMIN_ID, f"🤖 id {user['user_id']} прошёл капчу ✅")
        except Exception:
            pass


# --- онбординг: язык, пол ---

@router.callback_query(F.data.startswith("lang:"))
async def cb_lang(cq: CallbackQuery) -> None:
    l = cq.data.split(":", 1)[1]
    if l not in LANGS:
        await cq.answer("Ошибка", show_alert=True)
        return
    user = await ensure_user(cq.from_user)
    await _set(user["user_id"], lang=l, reg_step=2)
    await cq.message.answer(T(l, "choose_gender"), reply_markup=gender_kb(l))
    await cq.answer()


@router.callback_query(F.data.startswith("reg:"))
async def cb_reg_gender(cq: CallbackQuery) -> None:
    g = cq.data.split(":", 1)[1]
    if g not in ("m", "f"):
        await cq.answer("Ошибка", show_alert=True)
        return
    user = await ensure_user(cq.from_user)
    lang = ulang(user)
    await _set(user["user_id"], gender=g)
    if user["reg_step"] == 2:
        await _set(user["user_id"], reg_step=3)
        await cq.message.answer(T(lang, "gender_saved_ask_age", g=gender_label(lang, g)))
    else:
        await cq.message.answer(T(lang, "gender_updated", g=gender_label(lang, g)))
    await cq.answer()


# --- 🎯 плашка «Поиск по полу и возрасту» ---

@router.callback_query(F.data.startswith("fpg:"))
async def cb_filter_gender(cq: CallbackQuery) -> None:
    mode = cq.data.split(":", 1)[1]
    user = await ensure_user(cq.from_user)
    if not is_premium(user):
        await cq.answer(T(ulang(user), "need_premium_gs"), show_alert=True)
        return
    if mode not in ("all", "m", "f"):
        await cq.answer("Ошибка", show_alert=True)
        return
    await _set(user["user_id"], want_gender=mode)
    user = await get_user(user["user_id"]) or user
    text, kb = filter_panel(user)
    try:
        await cq.bot.edit_message_text(text, chat_id=cq.message.chat.id,
                                       message_id=cq.message.message_id, reply_markup=kb)
    except TelegramBadRequest:
        await cq.message.answer(text, reply_markup=kb)
    await cq.answer()


@router.callback_query(F.data.startswith("fpa:"))
async def cb_filter_age(cq: CallbackQuery) -> None:
    mode = cq.data.split(":", 1)[1]
    user = await ensure_user(cq.from_user)
    if not is_premium(user):
        await cq.answer(T(ulang(user), "need_premium_gs"), show_alert=True)
        return
    if mode == "auto":
        # 🤖 вкл/выкл автопоиска
        await _set(user["user_id"], auto_search=0 if auto_on(user) else 1)
    elif mode in AGE_GROUPS:
        await _set(user["user_id"], want_age=mode)
    else:
        await cq.answer("Ошибка", show_alert=True)
        return
    user = await get_user(user["user_id"]) or user
    text, kb = filter_panel(user)
    try:
        await cq.bot.edit_message_text(text, chat_id=cq.message.chat.id,
                                       message_id=cq.message.message_id, reply_markup=kb)
    except TelegramBadRequest:
        await cq.message.answer(text, reply_markup=kb)
    await cq.answer()


@router.callback_query(F.data == "fp:go")
async def cb_filter_go(cq: CallbackQuery) -> None:
    user = await ensure_user(cq.from_user)
    lang = ulang(user)
    if cq.message is None:
        await cq.answer()
        return
    if is_banned(user):
        await cq.answer(T(lang, "banned"), show_alert=True)
        return
    if not is_premium(user):
        await cq.answer(T(lang, "need_premium_gs"), show_alert=True)
        return
    if user["partner_id"]:
        await cq.answer(T(lang, "already_chatting"), show_alert=True)
        return
    if user["searching"] and not queue_stale(user):
        await cq.answer(T(lang, "already_searching"), show_alert=True)
        return
    try:
        await cq.message.delete()
    except Exception:
        pass
    await cq.answer("🚀")
    await queue_search(cq.bot, cq.message.chat.id, user,
                       user.get("want_gender") or "all",
                       user.get("want_age") or "all")


# --- подарки: оплата-колбеки ---

@router.callback_query(F.data.startswith("giftpay:"))
async def cb_giftpay(cq: CallbackQuery) -> None:
    """Инвойс за подарок из каталога Telegram Gifts."""
    parts = cq.data.split(":")
    if len(parts) != 4:
        await cq.answer("Ошибка", show_alert=True)
        return
    gift_id, stars, pid = parts[1], int(parts[2]), int(parts[3])
    user = await ensure_user(cq.from_user)
    if user["partner_id"] != pid:
        await cq.answer("🚪 Собеседник уже ушёл из диалога", show_alert=True)
        return
    try:
        await cq.message.answer_invoice(
            title="🎁 Подарок собеседнику",
            description=f"Анонимный подарок из каталога Telegram ({stars}⭐️) для твоего собеседника",
            payload=f"giftsend:{gift_id}:{pid}", currency="XTR",
            prices=[LabeledPrice(label=f"Подарок {stars}⭐️", amount=stars)],
            provider_token="",
        )
        await cq.answer()
    except TelegramBadRequest:
        await cq.answer("Не удалось создать счёт. Попробуй позже.", show_alert=True)


@router.callback_query(F.data.startswith("giftprem:"))
async def cb_giftprem(cq: CallbackQuery) -> None:
    """Инвойс за Telegram Premium для собеседника."""
    parts = cq.data.split(":")
    pid, price = int(parts[1]), int(parts[2])
    months = 3
    user = await ensure_user(cq.from_user)
    if user["partner_id"] != pid:
        await cq.answer("🚪 Собеседник уже ушёл из диалога", show_alert=True)
        return
    try:
        await cq.message.answer_invoice(
            title="👑 Telegram Premium",
            description=f"Telegram Premium на {months} мес для твоего собеседника — анонимно 🎁",
            payload=f"giftsendprem:{pid}:{months}:{price}", currency="XTR",
            prices=[LabeledPrice(label=f"Premium {months} мес", amount=price)],
            provider_token="",
        )
        await cq.answer()
    except TelegramBadRequest:
        await cq.answer("Не удалось создать счёт. Попробуй позже.", show_alert=True)


# --- оценка и жалоба после диалога ---

@router.callback_query(F.data.startswith("rl:"))
async def cb_rate_like(cq: CallbackQuery) -> None:
    await handle_rate(cq, "like")


@router.callback_query(F.data.startswith("rd:"))
async def cb_rate_dislike(cq: CallbackQuery) -> None:
    await handle_rate(cq, "dislike")


async def handle_rate(cq: CallbackQuery, value: str) -> None:
    parts = cq.data.split(":")
    try:
        rated_id = int(parts[1])
    except (ValueError, IndexError):
        await cq.answer("Ошибка", show_alert=True)
        return
    rater = await ensure_user(cq.from_user)
    lang = ulang(rater)
    if rated_id == rater["user_id"]:
        await cq.answer(T(lang, "rate_self"), show_alert=True)
        return
    if await has_rated(rater["user_id"], rated_id):
        await cq.answer(T(lang, "rate_already"), show_alert=True)
        return
    await add_rating(rater["user_id"], rated_id, value)
    # оценку НЕ видно другому пользователю — уведомления нет
    await cq.answer(T(lang, "rate_like" if value == "like" else "rate_dislike"), show_alert=True)


@router.callback_query(F.data.startswith("repu:"))
async def cb_report_roulette(cq: CallbackQuery) -> None:
    parts = cq.data.split(":")
    try:
        reported_id = int(parts[1])
    except (ValueError, IndexError):
        await cq.answer("Ошибка", show_alert=True)
        return
    dialog_id = int(parts[2]) if len(parts) > 2 and parts[2].isdigit() else None
    reporter = await ensure_user(cq.from_user)
    lang = ulang(reporter)
    await db_exec(
        "INSERT INTO reports (dialog_id, reporter_id, reported_id, created_at) VALUES (?, ?, ?, ?)",
        (dialog_id, reporter["user_id"], reported_id, now_iso()),
    )
    await log_event(reporter["user_id"], "🚨 Жалоба",
                    f"диалог #{dialog_id or '—'} · на id{reported_id}")
    if ADMIN_ID:
        try:
            await cq.bot.send_message(
                ADMIN_ID,
                f"🚨 <b>Жалоба из рулетки</b> · 🗂 Диалог #{dialog_id if dialog_id else '—'}\n"
                f"Жалуется: id {reporter['user_id']} ({esc(reporter['full_name'])})\n"
                f"На пользователя: id {reported_id}\n"
                f"Смотреть: /dialog {dialog_id if dialog_id else ''}",
            )
        except Exception:
            log.exception("Жалоба из рулетки не отправилась")
    await cq.answer(T(lang, "report_sent"), show_alert=True)


# ---------------------------------------------------------------- Админ-панель создателя

async def admin_panel_text(bot: Bot) -> str:
    today = now_iso()[:10]
    d24 = (datetime.now(timezone.utc) - timedelta(hours=24)).isoformat(timespec="seconds")
    total = (await db_fetch("SELECT COUNT(*) c FROM users"))["c"]
    today_new = (await db_fetch("SELECT COUNT(*) c FROM users WHERE created_at >= ?", (today,)))["c"]
    dialogs = (await db_fetch("SELECT COUNT(*) c FROM dialogs"))["c"]
    dialogs_24 = (await db_fetch("SELECT COUNT(*) c FROM dialogs WHERE started_at >= ?", (d24,)))["c"]
    reports = (await db_fetch("SELECT COUNT(*) c FROM reports"))["c"]
    banned = (await db_fetch("SELECT COUNT(*) c FROM users WHERE banned = 1"))["c"]
    prem_rows = await db_fetch_all("SELECT premium_until FROM users WHERE premium = 1")
    prem_active = sum(1 for r in prem_rows if is_premium({"premium": 1, "premium_until": r["premium_until"]}))
    pay = await db_fetch("SELECT COALESCE(SUM(stars),0) s, COUNT(*) c FROM payments")
    balance_txt = "—"
    try:
        sa = await bot(GetMyStarBalance())
        balance_txt = str(sa.amount)
    except Exception:
        pass
    logs = await db_fetch_all("SELECT * FROM bot_logs ORDER BY id DESC LIMIT 12")
    log_lines = "\n".join(
        f"  {r['ts'][11:16]} {r['event']}" + (f" — {esc(r['details'])}" if r["details"] else "")
        for r in logs
    ) or "  — пока пусто —"
    return (
        "🛡 <b>АДМИН-ПАНЕЛЬ ЧАТУРА</b>\n\n"
        f"👥 Пользователей: <b>{total}</b> (+{today_new} сегодня)\n"
        f"💬 Диалогов: <b>{dialogs}</b> (за 24 ч: {dialogs_24})\n"
        f"🚨 Жалоб: <b>{reports}</b>\n"
        f"👑 Premium активен у: <b>{prem_active}</b>\n"
        f"⛔️ В бане: <b>{banned}</b>\n"
        f"⭐️ Принято звёзд: <b>{pay['s']}</b> ({pay['c']} платежей) · на балансе бота: {balance_txt}⭐️\n\n"
        "📜 <b>Последние события:</b>\n"
        f"{log_lines}\n\n"
        "🛠 <b>Команды:</b>\n"
        "/user &lt;id&gt; — карточка пользователя\n"
        "/ban &lt;id&gt; [причина] · /unban &lt;id&gt;\n"
        "/mute &lt;id&gt; &lt;минуты&gt; [причина] · /unmute &lt;id&gt;\n"
        "/prem &lt;id&gt; &lt;дни&gt; · /unprem &lt;id&gt;\n"
        "/wipe &lt;id&gt; — обнулить репутацию\n"
        "/dialog &lt;№&gt; — диалог по номеру\n"
        "/logs [N] — последние события"
    )


@router.message(Command("admin"))
async def cmd_admin(message: Message) -> None:
    if not is_creator(message.from_user.id):
        return
    text = await admin_panel_text(message.bot)
    kb = InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="🔄 Обновить", callback_data="admin_panel")],
    ])
    await message.answer(text, reply_markup=kb)


@router.callback_query(F.data == "admin_panel")
async def cb_admin_panel(cq: CallbackQuery) -> None:
    if not is_creator(cq.from_user.id):
        await cq.answer("⛔️", show_alert=True)
        return
    try:
        await cq.bot.edit_message_text(
            await admin_panel_text(cq.bot), chat_id=cq.message.chat.id,
            message_id=cq.message.message_id, reply_markup=InlineKeyboardMarkup(
                inline_keyboard=[[InlineKeyboardButton(text="🔄 Обновить", callback_data="admin_panel")]]))
    except TelegramBadRequest:
        await cq.message.answer(await admin_panel_text(cq.bot))
    await cq.answer()


def _admin_args(args: str) -> list[str]:
    return (args or "").split()


@router.message(Command("user"))
async def a_user(message: Message, command: CommandObject) -> None:
    if not is_creator(message.from_user.id):
        return
    args = _admin_args(command.args)
    if not args or not args[0].lstrip("#").isdigit():
        await message.answer("🪪 Формат: /user <id>")
        return
    uid = int(args[0].lstrip("#"))
    u = await get_user(uid)
    if u is None:
        await message.answer(f"🙈 Пользователь id {uid} не найден.")
        return
    chats = await chats_count(uid)
    muted = mute_minutes_left(u)
    prem_left = human_delta(u["premium_until"]) if is_premium(u) else ""
    await message.answer(
        f"🪪 <b>Пользователь id {uid}</b>\n"
        f"👤 {esc(u['full_name'])} @{u['username'] or '—'}\n"
        f"🌐 {u['lang'] or '—'} · {gender_label('ru', u['gender'])} · возраст {u['age'] if u['age'] else '—'}\n"
        f"⚡️ TG Premium: {'да' if u.get('tg_premium') else 'нет'}\n"
        f"👑 Bot Premium: {'активен (до ' + (u['premium_until'] or '')[:10] + (f', осталось {prem_left})' if prem_left else ')') if is_premium(u) else 'нет'}\n"
        f"👍 {u['likes']} · 👎 {u['dislikes']} · 💬 чатов {chats} · ✉️ сообщений {u.get('msgs') or 0}\n"
        f"👥 пригласил: {u['ref_count']} · приглашён от: {u['referrer_id'] or '—'}\n"
        f"⛔️ бан: {'да' if u.get('banned') else 'нет'} · 🔇 мут: {f'ещё {muted} мин' if muted else 'нет'}\n"
        f"🤖 капча: {'ждёт' if u.get('captcha') else 'не требуется'} · повторы: {u.get('repeat_count') or 0}\n"
        f"🗓 регистрация: {(u['created_at'] or '')[:10]}"
    )


@router.message(Command("ban"))
async def a_ban(message: Message, command: CommandObject) -> None:
    if not is_creator(message.from_user.id):
        return
    args = _admin_args(command.args)
    if not args or not args[0].lstrip("#").isdigit():
        await message.answer("⛔️ Формат: /ban <id> [причина]")
        return
    uid = int(args[0].lstrip("#"))
    reason = esc(" ".join(args[1:])) or "нарушение правил"
    u = await get_user(uid)
    if u is None:
        await message.answer(f"🙈 Пользователь id {uid} не найден.")
        return
    if u["partner_id"]:
        await end_random_chat(message.bot, uid, u["partner_id"])
    await _set(uid, banned=1, searching=0, captcha=0)
    await log_event(uid, "⛔️ Бан", f"причина: {reason} (создатель)")
    try:
        await message.bot.send_message(uid, T(ulang(u), "banned"))
    except Exception:
        pass
    await message.answer(f"🚫 id {uid} забанен. Причина: {reason}")


@router.message(Command("unban"))
async def a_unban(message: Message, command: CommandObject) -> None:
    if not is_creator(message.from_user.id):
        return
    args = _admin_args(command.args)
    if not args or not args[0].lstrip("#").isdigit():
        await message.answer("✅ Формат: /unban <id>")
        return
    uid = int(args[0].lstrip("#"))
    await _set(uid, banned=0)
    await log_event(uid, "✅ Разбан", "создатель")
    try:
        u = await get_user(uid)
        if u:
            await message.bot.send_message(uid, "✅ Тебя разбанили! Добро пожаловать обратно 🎭")
    except Exception:
        pass
    await message.answer(f"✅ id {uid} разбанен.")


@router.message(Command("mute"))
async def a_mute(message: Message, command: CommandObject) -> None:
    if not is_creator(message.from_user.id):
        return
    args = _admin_args(command.args)
    if len(args) < 2 or not args[0].lstrip("#").isdigit() or not args[1].isdigit():
        await message.answer("🔇 Формат: /mute <id> <минуты> [причина]")
        return
    uid = int(args[0].lstrip("#"))
    minutes = max(1, int(args[1]))
    reason = esc(" ".join(args[2:])) or "нарушение правил"
    u = await get_user(uid)
    if u is None:
        await message.answer(f"🙈 Пользователь id {uid} не найден.")
        return
    if u["partner_id"]:
        await end_random_chat(message.bot, uid, u["partner_id"])
    until = (datetime.now(timezone.utc) + timedelta(minutes=minutes)).isoformat(timespec="seconds")
    await _set(uid, muted_until=until, searching=0)
    await log_event(uid, "🔇 Мут", f"{minutes} мин · причина: {reason}")
    try:
        await message.bot.send_message(uid, f"🔇 Тебе выдан мут на {minutes} мин за нарушение правил.")
    except Exception:
        pass
    await message.answer(f"🔇 id {uid} в муте на {minutes} мин (до {until[:16].replace('T', ' ')}).")


@router.message(Command("unmute"))
async def a_unmute(message: Message, command: CommandObject) -> None:
    if not is_creator(message.from_user.id):
        return
    args = _admin_args(command.args)
    if not args or not args[0].lstrip("#").isdigit():
        await message.answer("🔊 Формат: /unmute <id>")
        return
    uid = int(args[0].lstrip("#"))
    await _set(uid, muted_until=None)
    await log_event(uid, "🔊 Мут снят", "создатель")
    await message.answer(f"🔊 id {uid}: мут снят.")


@router.message(Command("prem"))
async def a_prem(message: Message, command: CommandObject) -> None:
    if not is_creator(message.from_user.id):
        return
    args = _admin_args(command.args)
    if len(args) < 2 or not args[0].lstrip("#").isdigit() or not args[1].isdigit():
        await message.answer("👑 Формат: /prem <id> <дни>")
        return
    uid = int(args[0].lstrip("#"))
    days = max(1, int(args[1]))
    u = await get_user(uid)
    if u is None:
        await message.answer(f"🙈 Пользователь id {uid} не найден.")
        return
    until = await extend_premium(uid, days=days)
    await log_event(uid, "👑 Выдан Premium", f"{days} дн (создатель) · до {until[:10]}")
    try:
        await message.bot.send_message(
            uid, f"👑 <b>Создатель бота выдал тебе Premium на {days} дн!</b> ✨\n📅 До: {until[:10]}")
    except Exception:
        pass
    await message.answer(f"👑 id {uid}: Premium на {days} дн (до {until[:10]}).")


@router.message(Command("unprem"))
async def a_unprem(message: Message, command: CommandObject) -> None:
    if not is_creator(message.from_user.id):
        return
    args = _admin_args(command.args)
    if not args or not args[0].lstrip("#").isdigit():
        await message.answer("❌ Формат: /unprem <id>")
        return
    uid = int(args[0].lstrip("#"))
    await _set(uid, premium=0, premium_until=None)
    await log_event(uid, "❌ Premium снят", "создатель")
    try:
        u = await get_user(uid)
        if u:
            await message.bot.send_message(uid, "❌ Твой Premium был снят создателем бота.")
    except Exception:
        pass
    await message.answer(f"❌ id {uid}: Premium снят.")


@router.message(Command("wipe"))
async def a_wipe(message: Message, command: CommandObject) -> None:
    """🧹 Обнулить репутацию: лайки, дизлайки и сами оценки."""
    if not is_creator(message.from_user.id):
        return
    args = _admin_args(command.args)
    if not args or not args[0].lstrip("#").isdigit():
        await message.answer("🧹 Формат: /wipe <id>")
        return
    uid = int(args[0].lstrip("#"))
    if not await get_user(uid):
        await message.answer(f"🙈 Пользователь id {uid} не найден.")
        return
    await db_exec("DELETE FROM ratings WHERE rated_id = ?", (uid,))
    await _set(uid, likes=0, dislikes=0)
    await log_event(uid, "🧹 Репутация обнулена", "создатель")
    try:
        u = await get_user(uid)
        if u:
            await message.bot.send_message(uid, "🧹 Твоя репутация была обнулена создателем бота.")
    except Exception:
        pass
    await message.answer(f"🧹 id {uid}: репутация обнулена (лайки, дизлайки, оценки).")


@router.message(Command("logs"))
async def a_logs(message: Message, command: CommandObject) -> None:
    if not is_creator(message.from_user.id):
        return
    args = _admin_args(command.args)
    n = min(50, int(args[0])) if args and args[0].isdigit() else 20
    rows = await db_fetch_all("SELECT * FROM bot_logs ORDER BY id DESC LIMIT ?", (n,))
    lines = "\n".join(
        f"{r['ts'][11:16]} {r['event']}" + (f" — {esc(r['details'])}" if r["details"] else "")
        for r in rows
    ) or "— журнал пуст —"
    await message.answer(f"📜 <b>Последние события ({len(rows)}):</b>\n\n{lines}")


# ---------------------------------------------------------------- Нижние кнопки и слеш-команды

async def _search_guard(message: Message, user: dict) -> str | None:
    """Проверки перед поиском: бан, мут. Возвращает текст ошибки или None."""
    lang = ulang(user)
    if is_banned(user):
        return T(lang, "banned")
    mm = mute_minutes_left(user)
    if mm:
        return T(lang, "muted", m=mm)
    return None


@router.message(Command("find"))
@router.message(F.text.in_(BTN_FIND_SET))
async def btn_find(message: Message) -> None:
    user = await ensure_user(message.from_user)
    lang = ulang(user)
    err = await _search_guard(message, user)
    if err:
        await message.answer(err)
        return
    if not profile_ok(user) or user["lang"] is None:
        await continue_onboarding(message.bot, message.chat.id, user)
        return
    if user["partner_id"]:
        await message.answer(T(lang, "already_chatting"), reply_markup=in_chat_reply_kb(lang))
        return
    if user["searching"] and not queue_stale(user):
        await message.answer(T(lang, "already_searching"), reply_markup=searching_reply_kb(lang))
        return
    if is_premium(user):
        mode = user.get("want_gender") or "all"
        age_mode = user.get("want_age") or "all"
    else:
        mode, age_mode = "all", "all"
    await queue_search(message.bot, message.chat.id, user, mode, age_mode)


@router.message(Command("next"))
@router.message(F.text.in_(BTN_NEXT_SET))
async def btn_next(message: Message) -> None:
    """⏭ Скипнуть собеседника и сразу искать нового."""
    user = await ensure_user(message.from_user)
    lang = ulang(user)
    err = await _search_guard(message, user)
    if err:
        await message.answer(err)
        return
    if not user["partner_id"]:
        await message.answer(T(lang, "not_in_chat"), reply_markup=main_reply_kb(lang))
        return
    lock = bb_lock_seconds(user)
    if lock:
        await message.answer(T(lang, "bb_locked", s=lock))
        return
    await end_random_chat(message.bot, user["user_id"], user["partner_id"])
    if is_premium(user):
        mode = user.get("want_gender") or "all"
        age_mode = user.get("want_age") or "all"
    else:
        mode, age_mode = "all", "all"
    await queue_search(message.bot, message.chat.id, user, mode, age_mode)


@router.message(F.text.in_(BTN_GS_SET))
async def btn_gender_search(message: Message) -> None:
    user = await ensure_user(message.from_user)
    lang = ulang(user)
    if not profile_ok(user) or user["lang"] is None:
        await continue_onboarding(message.bot, message.chat.id, user)
        return
    if not is_premium(user):
        text, kb = premium_view(user)
        await message.answer(T(lang, "need_premium_gs") + "\n\n" + text, reply_markup=kb)
        return
    if user["partner_id"]:
        await message.answer(T(lang, "already_chatting"), reply_markup=in_chat_reply_kb(lang))
        return
    if user["searching"] and not queue_stale(user):
        await message.answer(T(lang, "already_searching"), reply_markup=searching_reply_kb(lang))
        return
    text, kb = filter_panel(user)
    await message.answer(text, reply_markup=kb)


@router.message(F.text.in_(BTN_PROFILE_SET))
async def btn_profile(message: Message) -> None:
    user = await ensure_user(message.from_user)
    text, kb = await profile_view(user)
    await message.answer(text, reply_markup=kb)


@router.message(Command("cancel"))
@router.message(F.text.in_(BTN_CANCEL_SET))
async def btn_cancel_search(message: Message) -> None:
    user = await ensure_user(message.from_user)
    lang = ulang(user)
    await _set(user["user_id"], searching=0)
    await message.answer(T(lang, "cancel_ok"), reply_markup=main_reply_kb(lang))


@router.message(Command("end"))
@router.message(F.text.in_(BTN_END_SET))
async def btn_end_chat(message: Message) -> None:
    user = await ensure_user(message.from_user)
    lang = ulang(user)
    if not user["partner_id"]:
        await message.answer(T(lang, "not_in_chat"), reply_markup=main_reply_kb(lang))
        return
    lock = bb_lock_seconds(user)
    if lock:
        await message.answer(T(lang, "bb_locked", s=lock))
        return
    await end_random_chat(message.bot, user["user_id"], user["partner_id"])


# ---------------------------------------------------------------- Маршрутизатор

@router.message(F.chat.type == "private")
async def on_private_message(message: Message) -> None:
    user = await ensure_user(message.from_user)
    lang = ulang(user)

    # ⛔️ бан
    if is_banned(user):
        await message.answer(T(lang, "banned"))
        return

    # онбординг: ждём язык / возраст
    if user["reg_step"] == 1:
        await message.answer("🌐 Выбери язык / Choose language:", reply_markup=lang_kb())
        return
    if user["reg_step"] == 3:
        raw = (message.text or "").strip()
        if raw.startswith("/"):
            await message.answer(T(lang, "age_stop"))
            return
        if not raw.isdigit() or not (10 <= int(raw) <= 99):
            await message.answer(T(lang, "age_invalid"))
            return
        was_new = user["age"] is None
        await _set(user["user_id"], age=int(raw), reg_step=0)
        await message.answer(
            T(lang, "profile_saved", g=gender_label(lang, user["gender"]), a=int(raw))
            + (T(lang, "profile_saved_ref", h=REF_BONUS_HOURS) if was_new and user["referrer_id"] else ""),
            reply_markup=main_menu_kb(),
        )
        await message.answer("👇", reply_markup=main_reply_kb(lang))
        if was_new and user["referrer_id"]:
            ref = await get_user(user["referrer_id"])
            if ref:
                # ⚡️ x2 за друга с Telegram Premium + 🏅 бонус за каждые 10 друзей
                h = ref_bonus_hours(ref)
                until = await extend_premium(ref["user_id"], hours=h)
                new_cnt = (await get_user(ref["user_id"])).get("ref_count", 0) + 1
                await db_exec("UPDATE users SET ref_count = ref_count + 1 WHERE user_id = ?", (ref["user_id"],))
                notify = T(ulang(ref), "ref_bonus_notify", h=h,
                           until=until[:16].replace("T", " "), link=ref_link(ref))
                if new_cnt % MILESTONE_FRIENDS == 0:
                    m_until = await extend_premium(ref["user_id"], hours=MILESTONE_BONUS_HOURS)
                    notify += (
                        f"\n\n🏅 <b>Юбилей: {new_cnt}-й друг!</b> "
                        f"Бонус +{MILESTONE_BONUS_HOURS} ч Premium (до {m_until[:16].replace('T', ' ')})"
                    )
                await log_event(ref["user_id"], "🎁 Реферал",
                                f"друг id{user['user_id']} · +{h} ч" + (" · 🏅 веха!" if new_cnt % MILESTONE_FRIENDS == 0 else ""))
                try:
                    await message.bot.send_message(ref["user_id"], notify)
                except TelegramForbiddenError:
                    pass
        return

    if user["partner_id"]:
        text = (message.text or "").strip()
        # 🤖 антибот: капча после 10 одинаковых сообщений подряд
        if user.get("captcha"):
            await message.answer(T(lang, "captcha_again"), reply_markup=captcha_kb())
            return
        if text and not _onboard_like(text) and await note_repeat(user, text):
            await _set(user["user_id"], captcha=1)
            await message.answer(T(lang, "captcha_prompt"), reply_markup=captcha_kb())
            await log_event(user["user_id"], "🤖 Капча",
                            f"одинаковый текст x{CAPTCHA_REPEATS} · диалог с id{user['partner_id']}")
            if ADMIN_ID:
                try:
                    await message.bot.send_message(
                        ADMIN_ID,
                        f"🤖 <b>Капча</b>: id {user['user_id']} отправлял один и тот же текст "
                        f"{CAPTCHA_REPEATS} раз подряд (диалог с id {user['partner_id']})",
                    )
                except Exception:
                    pass
            return
        mm = mute_minutes_left(user)
        if mm:
            await message.answer(T(lang, "muted", m=mm))
            return
        await relay_random_message(message, user)
    elif user["searching"]:
        await message.answer(T(lang, "searching" if is_premium(user) else "queued"),
                             reply_markup=searching_reply_kb(lang))
    elif message.text and message.text.startswith("/"):
        await message.answer("🤖 Нет такой команды. Список: /help")
    else:
        await message.answer(
            "🎲 <b>Найди собеседника!</b>\n\n"
            "Жми «🔍 Найти собеседника» или /find — и я подберу тебе случайного человека 👇",
            reply_markup=main_menu_kb(),
        )


# ---------------------------------------------------------------- Запуск

async def main() -> None:
    global BOT_USERNAME
    await init_db()
    bot = Bot(BOT_TOKEN, default=DefaultBotProperties(parse_mode=ParseMode.HTML))
    me = await bot.me()
    BOT_USERNAME = me.username
    await load_custom_emoji(bot)
    await bot.set_my_commands(COMMANDS)
    if ADMIN_ID:
        # отдельное меню команд для создателя
        await bot.set_my_commands(
            ADMIN_COMMANDS, scope=BotCommandScopeChat(chat_id=ADMIN_ID))
    asyncio.create_task(premium_expiry_watcher(bot))
    log.info("Бот @%s (Чатур — Chatur 🎭) запущен · админ: %s", me.username, ADMIN_ID or "—")
    await dp.start_polling(bot)


if __name__ == "__main__":
    asyncio.run(main())
