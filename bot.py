import os, random, datetime, logging, asyncio, html, time, threading, psycopg2
from psycopg2 import pool
from decimal import Decimal, getcontext
from aiogram import Bot, Dispatcher, F, BaseMiddleware
from aiogram.types import (
    Message,
    CallbackQuery,
    InlineKeyboardMarkup,
    InlineKeyboardButton,
    ReplyKeyboardMarkup,
    KeyboardButton,
    ReplyKeyboardRemove,
    BotCommand,
    Update,
)
from aiogram.filters import Command
from aiohttp import web

logging.basicConfig(level=logging.INFO)
logging.getLogger("aiohttp").setLevel(logging.WARNING)

BOT_TOKEN = os.environ["BOT_TOKEN"]
WEBHOOK_URL = os.environ.get("WEBHOOK_URL", "").rstrip("/")
WEBHOOK_SECRET = os.environ.get("WEBHOOK_SECRET", "super_secret_token_12345")
PORT = int(os.environ.get("PORT", 8080))
ADMIN_ID = int(os.environ.get("ADMIN_ID", 0))
DAILY_TRANSFER_LIMIT = 10
MAX_TRANSFER_AMOUNT = 50_000_000  # 50 млн за один перевод
CHANNEL_ID = "@extracoinbott"
CHANNEL_URL = "https://t.me/extracoinbott"

bot = Bot(token=BOT_TOKEN)
dp = Dispatcher()

def is_admin(uid: int) -> bool:
    return ADMIN_ID != 0 and uid == ADMIN_ID

# ------------------- база (Часть 1: Подключение, таблицы и константы) -------------------
getcontext().prec = 200

DATABASE_URL = os.environ["DATABASE_URL"].strip()

class PGWrapper:
    def __init__(self, url: str):
        self.url = url
        self.db_pool = None
        self._init_pool()

    def _init_pool(self):
        for attempt in range(5):
            try:
                self.db_pool = pool.ThreadedConnectionPool(1, 20, self.url, connect_timeout=25)
                break
            except Exception as e:
                logging.warning(f"Ожидание пробуждения БД Neon (попытка {attempt + 1}/5): {e}")
                if attempt == 4:
                    raise
                time.sleep(3)

    def execute(self, sql: str, params: tuple = ()):
        pg_sql = sql.replace("?", "%s")
        
        if "INSERT OR REPLACE INTO users" in pg_sql:
            pg_sql = "INSERT INTO users (chat, uid, bal, bday) VALUES (%s, %s, %s, %s) ON CONFLICT (chat, uid) DO UPDATE SET bal = EXCLUDED.bal, bday = EXCLUDED.bday"
        elif "INSERT OR REPLACE INTO transfers" in pg_sql:
            pg_sql = "INSERT INTO transfers (chat, uid, tday, sent, unlimited) VALUES (%s, %s, %s, %s, %s) ON CONFLICT (chat, uid) DO UPDATE SET tday = EXCLUDED.tday, sent = EXCLUDED.sent, unlimited = EXCLUDED.unlimited"
        elif "INSERT OR REPLACE INTO luck" in pg_sql:
            pg_sql = "INSERT INTO luck (chat, uid, mult) VALUES (%s, %s, %s) ON CONFLICT (chat, uid) DO UPDATE SET mult = EXCLUDED.mult"
        elif "INSERT OR REPLACE INTO settings" in pg_sql:
            pg_sql = "INSERT INTO settings (key, val) VALUES (%s, %s) ON CONFLICT (key) DO UPDATE SET val = EXCLUDED.val"

        for attempt in range(3):
            conn = None
            try:
                if not self.db_pool:
                    self._init_pool()
                conn = self.db_pool.getconn()
                conn.autocommit = True
                cur = conn.cursor()
                cur.execute(pg_sql, params)
                self.db_pool.putconn(conn)
                return cur
            except (psycopg2.OperationalError, psycopg2.InterfaceError) as e:
                logging.warning(f"Сбой соединения с БД (попытка {attempt + 1}/3): {e}")
                if conn:
                    try:
                        self.db_pool.putconn(conn, close=True)
                    except Exception:
                        pass
                try:
                    if self.db_pool:
                        self.db_pool.closeall()
                except Exception:
                    pass
                self.db_pool = None
                if attempt == 2:
                    raise
                time.sleep(1.5)
            except Exception:
                if conn:
                    try:
                        self.db_pool.putconn(conn)
                    except Exception:
                        pass
                raise

    def commit(self):
        pass

db = PGWrapper(DATABASE_URL)

db.execute(
    """CREATE TABLE IF NOT EXISTS users(
    chat BIGINT, uid BIGINT, bal NUMERIC, bday TEXT,
    PRIMARY KEY(chat, uid))"""
)
db.execute("ALTER TABLE users ALTER COLUMN bal TYPE NUMERIC USING bal::NUMERIC")

db.execute(
    """CREATE TABLE IF NOT EXISTS transfers(
    chat BIGINT, uid BIGINT, tday TEXT, sent NUMERIC DEFAULT 0, unlimited INTEGER DEFAULT 0,
    PRIMARY KEY(chat, uid))"""
)
db.execute("ALTER TABLE transfers ALTER COLUMN sent TYPE NUMERIC USING sent::NUMERIC")

db.execute(
    """CREATE TABLE IF NOT EXISTS luck(
    chat BIGINT, uid BIGINT, mult REAL DEFAULT 1.0,
    PRIMARY KEY(chat, uid))"""
)
db.execute(
    """CREATE TABLE IF NOT EXISTS settings(
    key TEXT PRIMARY KEY, val TEXT)"""
)
db.execute(
    """CREATE TABLE IF NOT EXISTS chat_members(
    chat BIGINT, uid BIGINT,
    PRIMARY KEY(chat, uid))"""
)
db.execute("DELETE FROM chat_members WHERE chat > 0 AND chat <> uid")

db.execute(
    """CREATE TABLE IF NOT EXISTS bot_chats(
    chat_id BIGINT PRIMARY KEY,
    title TEXT DEFAULT '',
    username TEXT DEFAULT '')"""
)
db.execute(
    """INSERT INTO bot_chats (chat_id)
       SELECT DISTINCT chat FROM chat_members WHERE chat < 0
       ON CONFLICT (chat_id) DO NOTHING"""
)

db.execute(
    """CREATE TABLE IF NOT EXISTS user_names(
    uid BIGINT PRIMARY KEY,
    username TEXT,
    first_name TEXT DEFAULT '')"""
)
db.execute("ALTER TABLE user_names ADD COLUMN IF NOT EXISTS first_name TEXT DEFAULT ''")

db.execute(
    """CREATE TABLE IF NOT EXISTS shop_profile(
    uid BIGINT PRIMARY KEY,
    title TEXT DEFAULT '',
    rank TEXT DEFAULT '',
    extra_limit NUMERIC DEFAULT 0,
    saved_title TEXT DEFAULT '',
    saved_rank TEXT DEFAULT '')"""
)
db.execute("ALTER TABLE shop_profile ADD COLUMN IF NOT EXISTS rank TEXT DEFAULT ''")
db.execute("ALTER TABLE shop_profile ADD COLUMN IF NOT EXISTS saved_title TEXT DEFAULT ''")
db.execute("ALTER TABLE shop_profile ADD COLUMN IF NOT EXISTS saved_rank TEXT DEFAULT ''")
db.execute("ALTER TABLE shop_profile ADD COLUMN IF NOT EXISTS prestige_lvl INTEGER DEFAULT 0")
db.execute("ALTER TABLE shop_profile ADD COLUMN IF NOT EXISTS prestige_pts INTEGER DEFAULT 0")
db.execute("ALTER TABLE shop_profile ADD COLUMN IF NOT EXISTS prestige_luck_lvl INTEGER DEFAULT 0")
db.execute("ALTER TABLE shop_profile ADD COLUMN IF NOT EXISTS prestige_bonus_lvl INTEGER DEFAULT 0")
db.execute("ALTER TABLE shop_profile ADD COLUMN IF NOT EXISTS inv_titles TEXT DEFAULT ''")
db.execute("ALTER TABLE shop_profile ADD COLUMN IF NOT EXISTS inv_ranks TEXT DEFAULT ''")
db.execute("ALTER TABLE shop_profile ADD COLUMN IF NOT EXISTS biz_unlocked INTEGER DEFAULT 0")
db.execute("ALTER TABLE shop_profile ADD COLUMN IF NOT EXISTS biz_money_lvl INTEGER DEFAULT 0")
db.execute("ALTER TABLE shop_profile ADD COLUMN IF NOT EXISTS biz_prestige_lvl INTEGER DEFAULT 0")
db.execute("ALTER TABLE shop_profile ADD COLUMN IF NOT EXISTS biz_last_collect DOUBLE PRECISION DEFAULT 0")

db.execute(
    """CREATE TABLE IF NOT EXISTS referrals(
    uid BIGINT PRIMARY KEY,
    referrer_id BIGINT,
    joined_at DOUBLE PRECISION,
    rewarded INTEGER DEFAULT 0,
    games_played INTEGER DEFAULT 0)"""
)
db.execute("ALTER TABLE referrals ADD COLUMN IF NOT EXISTS games_played INTEGER DEFAULT 0")

db.execute(
    """CREATE TABLE IF NOT EXISTS user_quests(
    uid BIGINT PRIMARY KEY,
    qday TEXT DEFAULT '',
    d_games INTEGER DEFAULT 0,
    d_wins INTEGER DEFAULT 0,
    d_cases INTEGER DEFAULT 0,
    d_claimed TEXT DEFAULT '',
    qweek TEXT DEFAULT '',
    w_games INTEGER DEFAULT 0,
    w_wins INTEGER DEFAULT 0,
    w_cases INTEGER DEFAULT 0,
    w_claimed TEXT DEFAULT '')"""
)

GLOBAL_CHAT = 0
MAX_PLAYER_LUCK = 10.0
LUCK_STEP = 0.2
LUCK_BASE_PRICE = 50_000
PRESTIGE_PRICE = 2 * (10**12)  # Стартовая цена 1-го перерождения: 2 T (далее x2)
REF_BASE_REWARD = 50_000        # Награда за 1-го друга (дальше +50 000 за каждого)
REF_MIN_SECONDS = 900           # 15 минут (900 сек.) с момента входа друга
REF_MIN_GAMES = 3               # Минимум 3 ставки/игры, чтобы друг засчитался

# Константы оффлайн-бизнеса
BIZ_UNLOCK_PTS = 1                       # Открытие за 1 ⭐
BIZ_BASE_INCOME = 500_000_000            # Базовый доход: 500 млн/час
BIZ_MONEY_BASE_PRICE = 50_000_000_000    # Старт денежного улучшения: 50 млрд
BIZ_MONEY_INCOME_STEP = 500_000_000      # +500 млн/час за денежный уровень
BIZ_PRESTIGE_INCOME_STEP = 5_000_000_000 # +5 млрд/час за престиж-уровень
BIZ_MAX_HOURS = 6                        # Максимум 6 часов накопления

# Задания и квесты: (код, название, описание, метрика, цель, базовая_награда)
DAILY_QUESTS = [
    ("d_g10", "Активный игрок", "Сыграть 10 игр", "games", 10, 50_000),
    ("d_w5", "Полоса везения", "Победить 5 раз", "wins", 5, 100_000),
    ("d_c1", "Охотник за лутом", "Открыть 1 кейс", "cases", 1, 150_000),
]

WEEKLY_QUESTS = [
    ("w_g100", "Марафонец", "Сыграть 100 игр", "games", 100, 1_000_000),
    ("w_w50", "Чемпион недели", "Победить 50 раз", "wins", 50, 2_500_000),
    ("w_c10", "Коллекционер", "Открыть 10 кейсов", "cases", 10, 3_000_000),
]

# Цветовая редкость:
# 🟦 Базовый (синий) | 🟩 Редкий (зелёный) | 🟪 Эпический (фиолетовый) | 🟥 Мифический (красный) | 🟨 Золотой (жёлтый)

# Звания (покупаются в магазине -> отображаются в Профиле)
SHOP_RANKS = {
    "vip": ("🟦 💎 VIP", 500_000),                         # Базовый · 500 тыс.
    "magnate": ("🟩 🎩 Магнат", 15_000_000),               # Редкий · 15 млн
    "sheikh": ("🟪 🕌 Шейх", 500_000_000),                 # Эпический · 500 млн
    "owner": ("🟥 👑 Владелец казино", 1_000_000_000_000), # Мифический · 1 T
}

LIMIT_UPGRADE_STEP = 1              # +1 перевод в день за улучшение
LIMIT_UPGRADE_PRICE = 5_000_000     # Стартовая цена 5 млн (дальше x2)

# Обычный кейс (250 000) -> Титулы (отображаются в Топе)
CASE_STD_PRICE = 250_000
CASE_STD_TITLES = [
    ("🟦 🎲 Везунчик", 15),       # Базовый · 15%
    ("🟩 💰 Богач", 10),          # Редкий · 10%
    ("🟪 🔥 Фартовый", 5),        # Эпический · 5%
    ("🟥 👑 Легенда клуба", 1),   # Мифический · 1%
]

# Элитный кейс (50 000 000) -> Титулы (отображаются в Топе)
CASE_ELITE_PRICE = 50_000_000
CASE_ELITE_TITLES = [
    ("🟩 ⚡ Повелитель удачи", 15),      # Редкий · 15%
    ("🟪 🔱 Император", 10),            # Эпический · 10%
    ("🟥 🌌 Миллиардер Галактики", 5),  # Мифический · 5%
    ("🟨 🐉 Бог Казино", 1),            # Золотой · 1%
]

SUFFIXES = [
    (10**33, "Dc"), (10**30, "No"), (10**27, "Oc"), (10**24, "Sp"),
    (10**21, "Sx"), (10**18, "Qi"), (10**15, "Qa"), (10**12, "T"),
]

# ------------------- база (Часть 2: Функции работы с БД — Подблок 1) -------------------
def format_title_html(title: str) -> str:
    if not title:
        return ""
    if title.startswith(("🟨", "🟥")):
        return f"<b><code>{html.escape(title)}</code></b>"
    return f"<b>{html.escape(title)}</b>"

def get_shop_profile(uid: int) -> tuple[str, str, int]:
    r = db.execute("SELECT title, rank, extra_limit FROM shop_profile WHERE uid=?", (uid,)).fetchone()
    return (r[0] or "", r[1] or "", int(r[2] or 0)) if r else ("", "", 0)

def get_saved_cosmetics(uid: int) -> tuple[str, str]:
    r = db.execute("SELECT title, rank, saved_title, saved_rank FROM shop_profile WHERE uid=?", (uid,)).fetchone()
    if not r:
        return "", ""
    s_title = r[2] or r[0] or ""
    s_rank = r[3] or r[1] or ""
    return s_title, s_rank

def get_inventory(uid: int) -> tuple[list[str], list[str]]:
    r = db.execute("SELECT title, rank, saved_title, saved_rank, inv_titles, inv_ranks FROM shop_profile WHERE uid=?", (uid,)).fetchone()
    if not r:
        return [], []
    titles = [x for x in (r[4] or "").split("|") if x]
    ranks = [x for x in (r[5] or "").split("|") if x]
    for old_t in (r[0], r[2]):
        if old_t and old_t not in titles:
            titles.append(old_t)
    for old_r in (r[1], r[3]):
        if old_r and old_r not in ranks:
            ranks.append(old_r)
    return titles, ranks

def get_prestige_info(uid: int) -> tuple[int, int, int, int]:
    r = db.execute(
        "SELECT prestige_lvl, prestige_pts, prestige_luck_lvl, prestige_bonus_lvl FROM shop_profile WHERE uid=?",
        (uid,),
    ).fetchone()
    if not r:
        return 0, 0, 0, 0
    return int(r[0] or 0), int(r[1] or 0), int(r[2] or 0), int(r[3] or 0)

def get_prestige_price(p_lvl: int) -> int:
    return PRESTIGE_PRICE * (2 ** max(0, int(p_lvl)))

def add_prestige(uid: int):
    title, rank, _ = get_shop_profile(uid)
    s_title, s_rank = get_saved_cosmetics(uid)
    p_lvl, p_pts, p_luck, p_bonus = get_prestige_info(uid)
    inv_t, inv_r = get_inventory(uid)
    db.execute(
        "INSERT INTO shop_profile (uid, title, rank, extra_limit, saved_title, saved_rank, prestige_lvl, prestige_pts, prestige_luck_lvl, prestige_bonus_lvl, inv_titles, inv_ranks) "
        "VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s) "
        "ON CONFLICT (uid) DO UPDATE SET extra_limit = 0, prestige_lvl = EXCLUDED.prestige_lvl, prestige_pts = EXCLUDED.prestige_pts, inv_titles = EXCLUDED.inv_titles, inv_ranks = EXCLUDED.inv_ranks",
        (uid, title, rank, "0", s_title, s_rank, p_lvl + 1, p_pts + 1, p_luck, p_bonus, "|".join(inv_t), "|".join(inv_r)),
    )

def spend_prestige_pts(uid: int, cost: int, add_luck: int = 0, add_bonus: int = 0):
    title, rank, extra = get_shop_profile(uid)
    s_title, s_rank = get_saved_cosmetics(uid)
    p_lvl, p_pts, p_luck, p_bonus = get_prestige_info(uid)
    db.execute(
        "INSERT INTO shop_profile (uid, title, rank, extra_limit, saved_title, saved_rank, prestige_lvl, prestige_pts, prestige_luck_lvl, prestige_bonus_lvl) "
        "VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s) "
        "ON CONFLICT (uid) DO UPDATE SET prestige_pts = EXCLUDED.prestige_pts, prestige_luck_lvl = EXCLUDED.prestige_luck_lvl, prestige_bonus_lvl = EXCLUDED.prestige_bonus_lvl",
        (uid, title, rank, str(extra), s_title, s_rank, p_lvl, max(0, p_pts - cost), p_luck + add_luck, p_bonus + add_bonus),
    )

def set_user_title(uid: int, title: str, save_to_wardrobe: bool = True):
    _, rank, extra = get_shop_profile(uid)
    s_title, s_rank = get_saved_cosmetics(uid)
    inv_t, inv_r = get_inventory(uid)
    if save_to_wardrobe and title:
        s_title = title
        if title not in inv_t:
            inv_t.append(title)
    db.execute(
        "INSERT INTO shop_profile (uid, title, rank, extra_limit, saved_title, saved_rank, inv_titles, inv_ranks) "
        "VALUES (%s, %s, %s, %s, %s, %s, %s, %s) "
        "ON CONFLICT (uid) DO UPDATE SET title = EXCLUDED.title, saved_title = EXCLUDED.saved_title, inv_titles = EXCLUDED.inv_titles",
        (uid, title, rank, str(extra), s_title, s_rank, "|".join(inv_t), "|".join(inv_r)),
    )

def set_user_rank(uid: int, rank: str, save_to_wardrobe: bool = True):
    title, _, extra = get_shop_profile(uid)
    s_title, s_rank = get_saved_cosmetics(uid)
    inv_t, inv_r = get_inventory(uid)
    if save_to_wardrobe and rank:
        s_rank = rank
        if rank not in inv_r:
            inv_r.append(rank)
    db.execute(
        "INSERT INTO shop_profile (uid, title, rank, extra_limit, saved_title, saved_rank, inv_titles, inv_ranks) "
        "VALUES (%s, %s, %s, %s, %s, %s, %s, %s) "
        "ON CONFLICT (uid) DO UPDATE SET rank = EXCLUDED.rank, saved_rank = EXCLUDED.saved_rank, inv_ranks = EXCLUDED.inv_ranks",
        (uid, title, rank, str(extra), s_title, s_rank, "|".join(inv_t), "|".join(inv_r)),
    )

def add_user_extra_limit(uid: int, add_lim: int):
    title, rank, extra = get_shop_profile(uid)
    s_title, s_rank = get_saved_cosmetics(uid)
    db.execute(
        "INSERT INTO shop_profile (uid, title, rank, extra_limit, saved_title, saved_rank) VALUES (%s, %s, %s, %s, %s, %s) "
        "ON CONFLICT (uid) DO UPDATE SET extra_limit = EXCLUDED.extra_limit",
        (uid, title, rank, str(extra + int(add_lim)), s_title, s_rank),
    )

def get_limit_upgrade_price(extra_lim: int) -> int:
    level = max(0, int(extra_lim) // LIMIT_UPGRADE_STEP)
    return LIMIT_UPGRADE_PRICE * (2 ** level)

# ------------------- база (Часть 2: Функции работы с БД — Подблок 2) -------------------
def track_chat_user(chat, uid):
    if not chat or chat == GLOBAL_CHAT or not uid:
        return
    if chat > 0 and chat != uid:
        return
    db.execute(
        "INSERT INTO chat_members (chat, uid) VALUES (%s, %s) ON CONFLICT (chat, uid) DO NOTHING",
        (chat, uid),
    )

def track_chat_info(chat_obj):
    if not chat_obj or chat_obj.type == "private":
        return
    title = chat_obj.title or "Без названия"
    uname = chat_obj.username or ""
    db.execute(
        "INSERT INTO bot_chats (chat_id, title, username) VALUES (%s, %s, %s) "
        "ON CONFLICT (chat_id) DO UPDATE SET title = EXCLUDED.title, username = EXCLUDED.username",
        (chat_obj.id, title, uname),
    )

async def get_chat_link_and_title(c_id: int, cached_title: str = "", cached_uname: str = "") -> tuple[str, str | None]:
    title = cached_title or f"Чат {c_id}"
    link = f"https://t.me/{cached_uname}" if cached_uname else None

    try:
        chat_info = await bot.get_chat(c_id)
        if chat_info.title:
            title = chat_info.title
        uname = chat_info.username or ""
        db.execute(
            "UPDATE bot_chats SET title = %s, username = %s WHERE chat_id = %s",
            (title, uname, c_id),
        )
        if uname:
            link = f"https://t.me/{uname}"
        elif chat_info.invite_link:
            link = chat_info.invite_link
        else:
            link = await bot.export_chat_invite_link(c_id)
    except Exception:
        pass

    return title, link

def track_user_info(user):
    if user and not user.is_bot:
        uname = user.username.lower() if user.username else None
        fname = user.first_name or "Игрок"
        db.execute(
            "INSERT INTO user_names (uid, username, first_name) VALUES (%s, %s, %s) "
            "ON CONFLICT (uid) DO UPDATE SET username = COALESCE(EXCLUDED.username, user_names.username), first_name = EXCLUDED.first_name",
            (user.id, uname, fname),
        )

async def resolve_target_uid(chat_id: int, who: str) -> int | None:
    who = who.strip()
    if who.isdigit():
        return int(who)
    uname = who.lstrip("@").lower()
    r = db.execute("SELECT uid FROM user_names WHERE username=?", (uname,)).fetchone()
    if r:
        return int(r[0])
    try:
        member = await bot.get_chat_member(chat_id, f"@{uname}")
        track_user_info(member.user)
        return member.user.id
    except Exception:
        return None

def get_setting(key: str, default: str) -> str:
    r = db.execute("SELECT val FROM settings WHERE key=?", (key,)).fetchone()
    return r[0] if r else default

def set_setting(key: str, val: str):
    db.execute("INSERT OR REPLACE INTO settings VALUES(?,?)", (key, val))

def row(chat, uid):
    track_chat_user(chat, uid)
    r = db.execute("SELECT bal, bday FROM users WHERE chat=? AND uid=?", (GLOBAL_CHAT, uid)).fetchone()
    return (int(r[0]), r[1]) if r else (0, "")

def setbal(chat, uid, v):
    track_chat_user(chat, uid)
    bday = row(GLOBAL_CHAT, uid)[1]
    val_str = str(max(0, int(v)))
    db.execute("INSERT OR REPLACE INTO users VALUES(?,?,?,?)", (GLOBAL_CHAT, uid, val_str, bday))

def get_luck_bonus_pct(mult: float) -> float:
    if mult >= 999.0:
        return 100.0
    if mult <= 1.0:
        return 0.0
    if mult <= 10.0:
        return round(((mult - 1.0) / 9.0) * 4.0, 2)
    return round(min(50.0, 4.0 + ((mult - 10.0) / 90.0) * 46.0), 2)

def fmt_luck(mult: float) -> str:
    pct = get_luck_bonus_pct(mult)
    return f"+{pct:g}%"

def fmt_full_num(n: int) -> str:
    return f"{int(n):,}".replace(",", " ")

def fmt_num(n: int) -> str:
    n = int(n)
    if n < 10**12:
        return f"{n:,}".replace(",", " ")
    if n >= 10**36:
        s = str(n)
        return f"{s[0]}.{s[1:3]}e+{len(s) - 1}"
    for div, suf in SUFFIXES:
        if n >= div:
            val = Decimal(n) / Decimal(div)
            return f"{val:.2f}".rstrip("0").rstrip(".") + f" {suf}"
    return str(n)

def get_luck(chat, uid) -> float:
    r = db.execute("SELECT mult FROM luck WHERE chat=? AND uid=?", (GLOBAL_CHAT, uid)).fetchone()
    return round(float(r[0]), 2) if r else 1.0

def set_luck(chat, uid, mult: float):
    db.execute("INSERT OR REPLACE INTO luck VALUES(?,?,?)", (GLOBAL_CHAT, uid, round(max(1.0, float(mult)), 2)))

def get_luck_upgrade_info(cur_luck: float):
    if cur_luck >= MAX_PLAYER_LUCK:
        return None, None
    level = max(0, round((cur_luck - 1.0) / LUCK_STEP))
    next_luck = round(min(MAX_PLAYER_LUCK, 1.0 + (level + 1) * LUCK_STEP), 1)
    price = int(LUCK_BASE_PRICE * (2.3 ** level))
    return next_luck, price

def get_transfer_info(chat, uid):
    today = datetime.date.today().isoformat()
    r = db.execute("SELECT tday, sent, unlimited FROM transfers WHERE chat=? AND uid=?", (GLOBAL_CHAT, uid)).fetchone()
    if not r:
        return today, 0, 0
    tday, sent, unlimited = r
    sent = int(sent)
    if tday != today:
        sent = 0
        db.execute("INSERT OR REPLACE INTO transfers VALUES(?,?,?,?,?)", (GLOBAL_CHAT, uid, today, "0", unlimited))
    return today, sent, unlimited

def add_transfer_sent(chat, uid, amount):
    today, sent, unlimited = get_transfer_info(GLOBAL_CHAT, uid)
    db.execute("INSERT OR REPLACE INTO transfers VALUES(?,?,?,?,?)", (GLOBAL_CHAT, uid, today, str(sent + int(amount)), unlimited))

def set_unlimited(chat, uid, flag: int):
    today, sent, _ = get_transfer_info(GLOBAL_CHAT, uid)
    db.execute("INSERT OR REPLACE INTO transfers VALUES(?,?,?,?,?)", (GLOBAL_CHAT, uid, today, str(sent), flag))

def reset_daily_sent(chat, uid):
    today, _, unlimited = get_transfer_info(GLOBAL_CHAT, uid)
    db.execute("INSERT OR REPLACE INTO transfers VALUES(?,?,?,?,?)", (GLOBAL_CHAT, uid, today, "0", unlimited))

def claim_bonus(chat, uid):
    today = datetime.date.today().isoformat()
    bal, bday = row(chat, uid)
    if bday == today:
        return None
    luck = get_luck(GLOBAL_CHAT, uid)
    _, _, _, p_bonus_lvl = get_prestige_info(uid)
    min_bonus = min(30_000, int(5_000 + (luck - 1.0) * 2_777))
    extra_bonus = p_bonus_lvl * 2_000_000
    amount = (random.randint(min_bonus // 1000, 50) * 1000) + extra_bonus
    db.execute("INSERT OR REPLACE INTO users VALUES(?,?,?,?)", (GLOBAL_CHAT, uid, str(bal + amount), today))
    return amount

def register_referral(uid: int, referrer_id: int) -> bool:
    if uid == referrer_id:
        return False
    exists_user = db.execute("SELECT 1 FROM users WHERE uid=?", (uid,)).fetchone()
    exists_ref = db.execute("SELECT 1 FROM referrals WHERE uid=?", (uid,)).fetchone()
    if exists_user or exists_ref:
        return False
    db.execute(
        "INSERT INTO referrals (uid, referrer_id, joined_at, rewarded, games_played) VALUES (%s, %s, %s, 0, 0)",
        (uid, referrer_id, time.time()),
    )
    return True

def add_ref_game(uid: int):
    db.execute(
        "UPDATE referrals SET games_played = COALESCE(games_played, 0) + 1 WHERE uid=? AND rewarded=0",
        (uid,),
    )

async def check_and_reward_referral(uid: int):
    r = db.execute(
        "SELECT referrer_id, joined_at, rewarded, COALESCE(games_played, 0) FROM referrals WHERE uid=?",
        (uid,),
    ).fetchone()
    if not r or int(r[2]) == 1:
        return

    referrer_id, joined_at, games_played = int(r[0]), float(r[1]), int(r[3])
    if time.time() - joined_at < REF_MIN_SECONDS or games_played < REF_MIN_GAMES:
        return

    if not await is_subscribed(uid):
        return

    async with get_user_lock(referrer_id):
        check_again = db.execute("SELECT rewarded FROM referrals WHERE uid=?", (uid,)).fetchone()
        if not check_again or int(check_again[0]) == 1:
            return

        db.execute("UPDATE referrals SET rewarded = 1 WHERE uid=?", (uid,))
        cnt = db.execute(
            "SELECT COUNT(*) FROM referrals WHERE referrer_id=? AND rewarded=1",
            (referrer_id,),
        ).fetchone()[0]

        reward = int(cnt) * REF_BASE_REWARD
        cur_bal = row(GLOBAL_CHAT, referrer_id)[0]
        setbal(GLOBAL_CHAT, referrer_id, cur_bal + reward)

    try:
        await bot.send_message(
            referrer_id,
            f"🤝 <b>РЕФЕРАЛ ПОДТВЕРЖДЁН!</b>\n"
            f"<blockquote>"
            f"👤 Твой друг поиграл 15 минут в боте!\n"
            f"👥 Всего активных друзей: <b>{cnt}</b>\n"
            f"💵 Начислен бонус: <b>+{fmt_num(reward)} 💵</b>"
            f"</blockquote>",
            parse_mode="HTML",
        )
    except Exception:
        pass

# ------------------- общие (Часть 1: Клавиатуры, меню и игровые помощники) -------------------
GAMES = {}
USER_LOCKS: dict[int, asyncio.Lock] = {}

def get_user_lock(uid: int) -> asyncio.Lock:
    if len(USER_LOCKS) > 5000:
        free_keys = [k for k, v in USER_LOCKS.items() if not v.locked()]
        for k in free_keys[:2500]:
            USER_LOCKS.pop(k, None)
    if uid not in USER_LOCKS:
        USER_LOCKS[uid] = asyncio.Lock()
    return USER_LOCKS[uid]

def safe_parse_int(raw: str, max_len: int = 35) -> int | None:
    digits = "".join(ch for ch in str(raw) if ch.isdigit())
    if not digits or len(digits) > max_len:
        return None
    return int(digits)

def get_main_kb(uid: int, is_private: bool = True) -> ReplyKeyboardMarkup:
    rows = [
        [KeyboardButton(text="💵 Баланс"), KeyboardButton(text="🎁 Бонус")],
        [KeyboardButton(text="🍀 Удача"), KeyboardButton(text="🛒 Магазин")],
        [KeyboardButton(text="🏢 Бизнес"), KeyboardButton(text="📜 Квесты")],
        [KeyboardButton(text="🎒 Инвентарь"), KeyboardButton(text="🤝 Друзья")],
        [KeyboardButton(text="🏆 Топ"), KeyboardButton(text="📋 Меню")],
        [KeyboardButton(text="🎓 Обучение")],
    ]
    if is_private and is_admin(uid):
        rows.append([KeyboardButton(text="👑 Админ")])
    return ReplyKeyboardMarkup(
        keyboard=rows,
        resize_keyboard=True,
        is_persistent=False,
        selective=False,
    )

MENU = (
    "🎰 <b>ИГРОВОЙ КЛУБ · НАВИГАЦИЯ</b>\n\n"
    "💼 <b>Профиль и экономика</b>\n"
    "<blockquote>"
    "💵 <code>б</code> / <code>баланс</code> — профиль и лимит\n"
    "🎁 <code>бонус</code> — ежедневная награда (до 50 000 💵 + бонус престижа)\n"
    "📜 <code>квесты</code> / <code>/quests</code> — ежедневные и еженедельные задания\n"
    "🏢 <code>бизнес</code> / <code>/business</code> — пассивный оффлайн-доход (сбор каждые 6 ч.)\n"
    "🤝 <code>друзья</code> / <code>реф</code> — пригласить друга (+50 000 💵 за каждого)\n"
    "🍀 <code>удача</code> — прокачка шанса победы (до +4%)\n"
    "🛒 <code>магазин</code> — кейсы, звания, лимит и перерождение\n"
    "🎒 <code>инвентарь</code> — коллекция твоих титулов и званий\n"
    "💸 <code>п [сумма]</code> — перевод игроку ответом (до 50 000 000 💵, 10 раз/день)\n"
    "🏆 <code>топ</code> · 🌍 <code>топ мира</code> — рейтинги богачей\n"
    "🎓 <code>обучение</code> / <code>/tutorial</code> — пройти обучение заново"
    "</blockquote>\n\n"
    "🎮 <b>Мини-игры</b>\n"
    "<blockquote>"
    "💣 <code>мины 1000 5</code> — сапёр (1–20 мин)\n"
    "🃏 <code>джокер 1000</code> — найди джокера\n"
    "🂡 <code>21 1000</code> / <code>бж 1000</code> — карты (до x5)\n"
    "🎲 <code>куб 1000 3</code> — угадай грань 1–6\n"
    "🎡 <code>рул 1000 к</code> — рулетка (<code>к</code> / <code>ч</code> / <code>з</code>)\n"
    "🎰 <code>казино 1000</code> — автоматы (до x5)\n"
    "🚀 <code>краш</code> — общий полёт для всех игроков (до x100)\n"
    "⚔️ <code>дуэль 1000</code> — бой 1 на 1 (кубики) или русская рулетка (2–6)\n"
    "🎟 <code>лотерея 1000</code> / <code>лот 1000</code> — общий розыгрыш в чате"
    "</blockquote>"
)

def cleanup_old_games():
    now = time.time()
    expired = [gid for gid, g in GAMES.items() if now - g.get("created_at", now) > 900]
    for gid in expired:
        GAMES.pop(gid, None)

def new_game(chat, uid, kind, bet, name: str = "Игрок", **extra):
    cleanup_old_games()
    gid = f"{uid}_{random.randint(1000,9999)}"
    luck = get_luck(chat, uid)
    GAMES[gid] = {
        "chat": chat,
        "uid": uid,
        "name": name or "Игрок",
        "kind": kind,
        "bet": bet,
        "luck": luck,
        "created_at": time.time(),
        **extra,
    }
    return gid

def calc_win(bet: int, mult: float, luck: float = 1.0) -> int:
    return int(Decimal(bet) * Decimal(str(mult)))

def get_balance_difficulty(bal: int) -> float:
    if bal < 1_000_000:
        return 1.0
    elif bal < 50_000_000:
        return 0.85
    elif bal < 500_000_000:
        return 0.70
    elif bal < 50_000_000_000:      # До 50 млрд
        return 0.50
    elif bal < 500_000_000_000:     # До 500 млрд
        return 0.35
    elif bal < 2 * (10**12):        # От 500 млрд до 2 T
        return 0.25
    else:                           # От 2 T и выше
        return 0.15

def lucky_roll(chat, uid, base_win: bool) -> bool:
    if is_admin(uid) and get_luck(chat, uid) >= 999.0:
        return True

    bal = row(chat, uid)[0]
    diff = get_balance_difficulty(bal)
    p_lvl, _, p_luck_lvl, _ = get_prestige_info(uid)

    soft_cap = PRESTIGE_PRICE * (2 ** max(0, p_lvl))
    progress = bal / soft_cap
    shop_bonus = min(0.075, p_luck_lvl * 0.015)

    if base_win:
        if is_admin(uid):
            return True

        if progress < 0.70:
            return True

        if bal >= soft_cap:
            hard_tax = max(0.22, 0.28 - shop_bonus)
            if random.random() < hard_tax:
                return False
        elif p_lvl > 0 and bal >= PRESTIGE_PRICE:
            soft_tax = max(0.06, 0.13 - shop_bonus)
            if random.random() < soft_tax:
                return False
        else:
            tax_chance = max(0.0, min(0.20, (1.0 - diff) * 0.22) - shop_bonus)
            if random.random() < tax_chance:
                return False
        return True

    luck = get_luck(chat, uid)
    bonus_pct = get_luck_bonus_pct(luck)

    if progress < 0.50:
        extra_win_chance = 0.25 + (bonus_pct / 100.0) + shop_bonus
    elif progress < 0.70:
        extra_win_chance = 0.15 + (bonus_pct / 100.0) + shop_bonus
    elif progress <= 1.05:
        scale = 0.85 if (p_lvl > 0 and bal >= PRESTIGE_PRICE) else max(0.5, diff + 0.3)
        extra_win_chance = 0.05 + ((bonus_pct / 100.0) * scale) + (shop_bonus * 0.5)
    else:
        if bonus_pct <= 0.0:
            return False
        extra_win_chance = (bonus_pct / 100.0) * 0.45

    return random.random() < extra_win_chance

def win(g, mult):
    amount = calc_win(g["bet"], mult)
    setbal(g["chat"], g["uid"], row(g["chat"], g["uid"])[0] + amount)
    add_quest_progress(g["uid"], wins=1)
    return amount

def win_text(chat, uid, amount: int) -> str:
    return f"+{fmt_num(amount)} 💵!"

def lose(g):
    track_chat_user(g["chat"], g["uid"])

async def check_bet(m: Message, bet: int | None) -> bool:
    if bet is None:
        await m.answer("❌ Слишком большое или некорректное число.")
        return False
    if bet <= 0:
        await m.answer("Ставка > 0.")
        return False
    bal = row(m.chat.id, m.from_user.id)[0]
    if bal < bet:
        await m.answer(
            f"Не хватает 💵. Баланс: <b>{fmt_num(bal)}</b> (напиши <code>бонус</code>).",
            parse_mode="HTML",
        )
        return False
    return True

def spend(m: Message, bet: int) -> bool:
    bal = row(m.chat.id, m.from_user.id)[0]
    if bal < bet:
        return False
    setbal(m.chat.id, m.from_user.id, bal - bet)
    add_ref_game(m.from_user.id)
    add_quest_progress(m.from_user.id, games=1)
    return True

# ------------------- общие (Часть 2.1: Меню, рефералы, баланс и бонус) -------------------
@dp.message(Command("start", "help"))
@dp.message(F.text.lower().in_({"меню", "📋 меню", "помощь", "правила"}))
async def cmd_start(m: Message, is_new_ref: bool = False):
    uid = m.from_user.id
    text = (m.text or "").strip()

    if not is_new_ref and text.startswith("/start "):
        arg = text.split(maxsplit=1)[1].strip()
        if arg.startswith("ref_") and arg[4:].isdigit():
            ref_id = int(arg[4:])
            is_new_ref = register_referral(uid, ref_id)

    if is_new_ref:
        await m.answer(
            "🤝 <b>Ты перешёл по приглашению друга!</b>\n"
            "Поиграй в боте хотя бы <b>15 минут</b> (сделай минимум 3 ставки), чтобы твой друг получил награду.",
            parse_mode="HTML",
        )

    track_chat_user(m.chat.id, uid)
    if m.chat.type == "private":
        kb = get_main_kb(uid, is_private=True)
    else:
        kb = ReplyKeyboardRemove()
    await m.answer(get_setting("menu_text", MENU), reply_markup=kb, parse_mode="HTML")

    if m.chat.type == "private" and not is_tutorial_done(uid):
        await m.answer(TUTORIAL_STEPS[0], reply_markup=tutorial_kb(uid, 0), parse_mode="HTML")

@dp.message(Command("ref"))
@dp.message(F.text.lower().in_({"реф", "друзья", "🤝 друзья", "рефералы"}))
async def cmd_ref(m: Message):
    uid = m.from_user.id
    bot_info = await bot.get_me()
    ref_link = f"https://t.me/{bot_info.username}?start=ref_{uid}"

    done_cnt = db.execute(
        "SELECT COUNT(*) FROM referrals WHERE referrer_id=? AND rewarded=1",
        (uid,),
    ).fetchone()[0]
    wait_cnt = db.execute(
        "SELECT COUNT(*) FROM referrals WHERE referrer_id=? AND rewarded=0",
        (uid,),
    ).fetchone()[0]

    next_reward = (int(done_cnt) + 1) * REF_BASE_REWARD

    await m.answer(
        f"🤝 <b>РЕФЕРАЛЬНАЯ СИСТЕМА</b>\n"
        f"<blockquote>"
        f"👥 Подтверждённых друзей: <b>{done_cnt}</b>\n"
        f"⏳ Ожидают (играют 15 мин.): <b>{wait_cnt}</b>\n"
        f"🎁 Награда за следующего друга: <b>+{fmt_num(next_reward)} 💵</b>\n\n"
        f"🔗 Твоя ссылка для приглашения:\n<code>{ref_link}</code>\n\n"
        f"💡 <i>Друг должен перейти по ссылке в ЛС бота и проявить активность спустя 15 минут. За каждого нового друга награда растёт на +50 000 💵!</i>"
        f"</blockquote>",
        parse_mode="HTML",
    )

@dp.message(Command("balance"))
@dp.message(F.text.lower().in_({"б", "баланс", "💵 баланс"}))
async def cmd_balance(m: Message):
    uid = m.from_user.id
    chat = m.chat.id
    bal = row(chat, uid)[0]
    luck = get_luck(chat, uid)
    _, u_rank, extra_lim = get_shop_profile(uid)
    p_lvl, p_pts, p_luck_lvl, _ = get_prestige_info(uid)
    _, sent, unlimited = get_transfer_info(chat, uid)

    total_lim = DAILY_TRANSFER_LIMIT + extra_lim
    left_lim = "Безлимит ♾" if unlimited else f"{max(0, total_lim - sent)} / {total_lim} переводов"
    rank_line = f"🎖 Звание: {format_title_html(u_rank)}\n" if u_rank else ""
    prestige_line = f"⭐ Перерождение: <b>{p_lvl} ур.</b> (Очков престижа: <b>{p_pts} ⭐</b>)\n" if p_lvl > 0 else ""
    p_luck_str = f" (<b>+{p_luck_lvl * 1.5:g}%</b> от престижа)" if p_luck_lvl > 0 else ""

    kb = InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="💰 Посмотреть полный баланс", callback_data=f"fbal|{uid}")]
    ])

    await m.answer(
        f"💼 <b>ПРОФИЛЬ · {html.escape(m.from_user.first_name or 'Игрок')}</b>\n"
        f"<blockquote>"
        f"{rank_line}"
        f"{prestige_line}"
        f"💵 Баланс: <b>{fmt_num(bal)} 💵</b>\n"
        f"🍀 Удача: <b>{fmt_luck(luck)}</b>{p_luck_str} <b>к шансу победы</b>\n"
        f"💸 Остаток лимита переводов: <b>{left_lim}</b>"
        f"</blockquote>",
        reply_markup=kb,
        parse_mode="HTML",
    )

@dp.callback_query(F.data.startswith("fbal|"))
async def cb_full_balance(c: CallbackQuery):
    uid = int(c.data.split("|")[1])
    if c.from_user.id != uid:
        return await c.answer("Это не твой профиль ❌", show_alert=True)

    bal = row(c.message.chat.id, uid)[0]
    full_str = fmt_full_num(bal)

    if len(full_str) <= 180:
        await c.answer(f"💰 Твой полный баланс:\n{full_str} 💵", show_alert=True)
    else:
        await c.answer()
        await c.message.reply(
            f"💰 <b>Полный баланс ({html.escape(c.from_user.first_name or 'Игрок')}):</b>\n"
            f"<code>{full_str}</code> 💵",
            parse_mode="HTML",
        )

@dp.message(Command("bonus"))
@dp.message(F.text.lower().in_({"бонус", "🎁 бонус"}))
async def cmd_bonus(m: Message):
    uid = m.from_user.id
    async with get_user_lock(uid):
        amount = claim_bonus(m.chat.id, uid)
        if amount is None:
            return await m.answer("⏳ Ты уже забирал ежедневный бонус сегодня! Возвращайся завтра.")
        new_bal = row(m.chat.id, uid)[0]

    await m.answer(
        f"🎁 <b>ЕЖЕДНЕВНЫЙ БОНУС ПОЛУЧЕН!</b>\n"
        f"<blockquote>"
        f"💵 Начислено: <b>+{fmt_num(amount)} 💵</b>\n"
        f"💰 Твой баланс: <b>{fmt_num(new_bal)} 💵</b>"
        f"</blockquote>",
        parse_mode="HTML",
    )

# ------------------- общие (Часть 2.2: Удача и переводы) -------------------
def luck_kb(uid: int, price: int | None) -> InlineKeyboardMarkup | None:
    if price is None:
        return None
    return InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text=f"🍀 Улучшить удачу ({fmt_num(price)} 💵)", callback_data=f"lckup|{uid}")]
    ])

def render_luck_text(chat: int, uid: int) -> tuple[str, InlineKeyboardMarkup | None]:
    bal = row(chat, uid)[0]
    cur_luck = get_luck(chat, uid)
    next_luck, price = get_luck_upgrade_info(cur_luck)
    if next_luck is None:
        text = (
            f"🍀 <b>УДАЧА · МАКСИМУМ</b>\n"
            f"<blockquote>"
            f"✨ Текущий бонус: <b>{fmt_luck(cur_luck)} к шансу победы</b>\n"
            f"🏆 Достигнут максимальный уровень удачи для игрока!"
            f"</blockquote>"
        )
        return text, None

    text = (
        f"🍀 <b>ПРОКАЧКА УДАЧИ</b>\n"
        f"<blockquote>"
        f"✨ Текущая удача: <b>{fmt_luck(cur_luck)} к шансу победы</b>\n"
        f"⬆️ Следующий уровень: <b>{fmt_luck(next_luck)} к шансу победы</b>\n"
        f"🏷 Стоимость улучшения: <b>{fmt_num(price)} 💵</b>\n"
        f"💡 <i>Удача увеличивает вероятность победы в играх!</i>"
        f"</blockquote>\n"
        f"💵 Твой баланс: <b>{fmt_num(bal)} 💵</b>"
    )
    return text, luck_kb(uid, price)

@dp.message(F.text.lower().in_({"удача", "🍀 удача"}))
async def cmd_luck(m: Message):
    text, kb = render_luck_text(m.chat.id, m.from_user.id)
    await m.answer(text, reply_markup=kb, parse_mode="HTML")

@dp.callback_query(F.data.startswith("lckup|"))
async def cb_luck_upgrade(c: CallbackQuery):
    uid = int(c.data.split("|")[1])
    if c.from_user.id != uid:
        return await c.answer("Это не твоё меню ❌", show_alert=True)

    async with get_user_lock(uid):
        chat = c.message.chat.id
        cur_luck = get_luck(chat, uid)
        next_luck, price = get_luck_upgrade_info(cur_luck)
        if next_luck is None:
            return await c.answer("У тебя уже максимальная удача!", show_alert=True)

        bal = row(chat, uid)[0]
        if bal < price:
            return await c.answer(f"Не хватает 💵! Нужно {fmt_num(price)}", show_alert=True)

        setbal(chat, uid, bal - price)
        set_luck(chat, uid, next_luck)
        await c.answer(f"🍀 Удача улучшена до {fmt_luck(next_luck)}!", show_alert=True)

        text, kb = render_luck_text(chat, uid)
        try:
            await c.message.edit_text(text, reply_markup=kb, parse_mode="HTML")
        except Exception:
            pass

@dp.message(F.text.regexp(r"(?i)^п\s*(\d+)$"))
async def cmd_transfer(m: Message):
    if not m.reply_to_message or m.reply_to_message.from_user.is_bot:
        return await m.reply("❌ Чтобы перевести деньги, ответь (Reply) на сообщение игрока: <code>п 1000</code>", parse_mode="HTML")

    sender = m.from_user
    target = m.reply_to_message.from_user
    if sender.id == target.id:
        return await m.reply("❌ Нельзя переводить самому себе.")

    amount = safe_parse_int(m.text, max_len=35)
    if amount is None:
        return await m.reply("❌ Слишком большое число.")
    if amount <= 0:
        return await m.reply("❌ Сумма перевода должна быть больше 0.")

    if not is_admin(sender.id) and amount > MAX_TRANSFER_AMOUNT:
        return await m.reply(
            f"❌ Максимальная сумма одного перевода: <b>{fmt_num(MAX_TRANSFER_AMOUNT)} 💵</b>!",
            parse_mode="HTML",
        )

    first_id, second_id = sorted([sender.id, target.id])
    async with get_user_lock(first_id):
        async with get_user_lock(second_id):
            chat = m.chat.id
            bal = row(chat, sender.id)[0]
            if bal < amount:
                return await m.reply(f"❌ Не хватает 💵. Твой баланс: <b>{fmt_num(bal)} 💵</b>", parse_mode="HTML")

            _, _, extra_lim = get_shop_profile(sender.id)
            _, sent, unlimited = get_transfer_info(chat, sender.id)
            total_lim = DAILY_TRANSFER_LIMIT + extra_lim

            if not unlimited and (sent + 1) > total_lim:
                return await m.reply(
                    f"❌ Превышен дневной лимит переводов ({total_lim} в день)!\n"
                    f"Доступно сегодня: <b>0 переводов</b> (расширить можно в <code>магазин</code>).",
                    parse_mode="HTML",
                )

            setbal(chat, sender.id, bal - amount)
            setbal(chat, target.id, row(chat, target.id)[0] + amount)
            if not unlimited:
                add_transfer_sent(chat, sender.id, 1)

    await m.reply(
        f"💸 <b>ПЕРЕВОД ВЫПОЛНЕН</b>\n"
        f"<blockquote>"
        f"👤 От: <b>{html.escape(sender.first_name or 'Игрок')}</b>\n"
        f"👤 Кому: <b>{html.escape(target.first_name or 'Игрок')}</b>\n"
        f"💵 Сумма: <b>{fmt_num(amount)} 💵</b>"
        f"</blockquote>",
        parse_mode="HTML",
    )

# ------------------- быстрое меню на / -------------------

async def setup_bot_commands():
    commands = [
        BotCommand(command="start", description="📋 Главное меню и список игр"),
        BotCommand(command="balance", description="💵 Проверить баланс, удачу и лимит"),
        BotCommand(command="duel", description="⚔️ Дуэль 1 на 1 или русская рулетка (напр. /duel 1000)"),
        BotCommand(command="lottery", description="🎟 Запустить лотерею чата (напр. /lottery 1000)"),
        BotCommand(command="crash", description="🚀 Запустить общий полёт Краш"),
        BotCommand(command="shop", description="🛒 Магазин кейсов, титулов и перерождения"),
        BotCommand(command="business", description="🏢 Оффлайн-бизнес и пассивный доход"),
        BotCommand(command="quests", description="📜 Ежедневные и еженедельные квесты"),
        BotCommand(command="inv", description="🎒 Инвентарь титулов и званий"),
        BotCommand(command="ref", description="🤝 Пригласить друзей и получить бонус"),
        BotCommand(command="bonus", description="🎁 Забрать ежедневный бонус"),
        BotCommand(command="top", description="🏆 Топ богачей чата"),
        BotCommand(command="tutorial", description="🎓 Пройти обучение"),
        BotCommand(command="help", description="ℹ️ Правила и команды"),
    ]
    await bot.set_my_commands(commands)

# ------------------- ПРОВЕРКА ПОДПИСКИ -------------------
EXACT_TRIGGERS = {
    "б", "баланс", "бонус", "удача", "магазин", "бизнес", "биз", "квесты", "задания",
    "инвентарь", "инв", "топ", "топ мира", "мировой топ", "топ чата", "меню", "помощь", "правила",
    "реф", "друзья", "рефералы", "админ", "лог", "краш",
    "безлимит", "вернутьлимит", "сброслимит", "обучение", "гайд",
    "💵 баланс", "🎁 бонус", "🍀 удача", "🛒 магазин", "🏢 бизнес", "📜 квесты", "🎒 инвентарь",
    "🏆 топ", "📋 меню", "👑 админ", "🌍 топ мира", "🤝 друзья", "🎓 обучение",
}

PREFIX_TRIGGERS = (
    "/", "мины ", "джокер ", "21 ", "блэкджек ", "бж ", "куб ", "рул ",
    "казино ", "ставка ", "ст ", "п ", "выдать ", "забрать ",
    "себе ", "удача ", "безлимит ", "вернутьлимит ", "сброслимит ",
    "дуэль", "лотерея", "лот",
)

# Антиспам для уведомлений о подписке: (chat_id, user_id) -> timestamp
SUB_NOTIFY_COOLDOWN: dict[tuple[int, int], float] = {}
SUB_COOLDOWN_SECONDS = 300    # 5 минут на игрока

# Антиспам для уведомлений об отсутствии админки у бота: chat_id -> timestamp
ADMIN_NOTIFY_COOLDOWN: dict[int, float] = {}
ADMIN_COOLDOWN_SECONDS = 60   # 60 секунд на чат

# Кэш проверок (ускоряет ответы бота в 5-10 раз)
ADMIN_CHAT_CACHE: dict[int, tuple[bool, float]] = {}   # chat_id -> (is_admin, expires_at)
SUB_USER_CACHE: dict[int, tuple[bool, float]] = {}     # uid -> (is_sub, expires_at)
TRACKED_USERS_CACHE: dict[int, float] = {}             # uid -> next_update_ts
TRACKED_CHATS_CACHE: dict[int, float] = {}             # chat_id -> next_update_ts

def is_bot_command(text: str) -> bool:
    if not text:
        return False
    t = text.strip().lower()
    if t in EXACT_TRIGGERS or t.startswith(PREFIX_TRIGGERS):
        return True
    # Проверка слитного перевода вида "п1000"
    if len(t) > 1 and t[0] == "п" and t[1:].lstrip().replace(" ", "").replace(".", "").replace(",", "").isdigit():
        return True
    return False

def sub_kb() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="📢 Подписаться на канал", url=CHANNEL_URL)],
        [InlineKeyboardButton(text="✅ Я подписался", callback_data="check_sub")],
    ])

async def is_subscribed(uid: int) -> bool:
    if is_admin(uid):
        return True
    now = time.time()
    cached = SUB_USER_CACHE.get(uid)
    if cached and now < cached[1]:
        return cached[0]
    try:
        member = await bot.get_chat_member(chat_id=CHANNEL_ID, user_id=uid)
        ok = member.status in ("member", "administrator", "creator")
        SUB_USER_CACHE[uid] = (ok, now + (180 if ok else 15))
        return ok
    except Exception as e:
        logging.warning(f"Ошибка проверки подписки: {e}")
        return True

async def is_bot_chat_admin(chat_id: int) -> bool:
    now = time.time()
    cached = ADMIN_CHAT_CACHE.get(chat_id)
    if cached and now < cached[1]:
        return cached[0]
    try:
        bot_member = await bot.get_chat_member(chat_id=chat_id, user_id=bot.id)
        ok = bot_member.status in ("administrator", "creator")
        ADMIN_CHAT_CACHE[chat_id] = (ok, now + (300 if ok else 30))
        return ok
    except Exception as e:
        logging.warning(f"Ошибка проверки админки бота: {e}")
        return True

@dp.my_chat_member()
async def on_bot_chat_status(event):
    if event.chat.type == "private":
        return
    status = event.new_chat_member.status
    ADMIN_CHAT_CACHE.pop(event.chat.id, None)
    if status in ("member", "administrator"):
        if status == "administrator":
            ADMIN_NOTIFY_COOLDOWN.pop(event.chat.id, None)
        track_chat_info(event.chat)
        if ADMIN_ID != 0:
            title, link = await get_chat_link_and_title(
                event.chat.id, event.chat.title or "", event.chat.username or ""
            )
            safe_title = html.escape(title)
            link_line = (
                f"🔗 Ссылка: <a href='{link}'>Перейти в чат</a>"
                if link
                else "🔒 Ссылка недоступна (у бота нет прав админа)"
            )
            try:
                await bot.send_message(
                    ADMIN_ID,
                    f"➕ <b>БОТА ДОБАВИЛИ В НОВУЮ ГРУППУ!</b>\n"
                    f"<blockquote>"
                    f"💬 Название: <b>{safe_title}</b>\n"
                    f"🆔 ID: <code>{event.chat.id}</code>\n"
                    f"{link_line}"
                    f"</blockquote>",
                    parse_mode="HTML",
                    disable_web_page_preview=True,
                )
            except Exception:
                pass
    elif status in ("left", "kicked"):
        ADMIN_NOTIFY_COOLDOWN.pop(event.chat.id, None)
        db.execute("DELETE FROM bot_chats WHERE chat_id=%s", (event.chat.id,))

class SubMiddleware(BaseMiddleware):
    async def __call__(self, handler, event, data):
        user = getattr(event, "from_user", None)
        if not user or user.is_bot:
            return await handler(event, data)

        now = time.time()
        if now >= TRACKED_USERS_CACHE.get(user.id, 0):
            TRACKED_USERS_CACHE[user.id] = now + 600
            track_user_info(user)

        if isinstance(event, Message) and event.chat.type != "private":
            if now >= TRACKED_CHATS_CACHE.get(event.chat.id, 0):
                TRACKED_CHATS_CACHE[event.chat.id] = now + 600
                track_chat_info(event.chat)

        if isinstance(event, Message) and event.text and event.text.startswith("/start "):
            arg = event.text.split(maxsplit=1)[1].strip()
            if arg.startswith("ref_") and arg[4:].isdigit():
                data["is_new_ref"] = register_referral(user.id, int(arg[4:]))

        if isinstance(event, CallbackQuery) and event.data == "check_sub":
            SUB_USER_CACHE.pop(user.id, None)
            return await handler(event, data)

        if isinstance(event, Message) and event.chat.type != "private":
            if not is_bot_command(event.text):
                return await handler(event, data)

        chat = event.chat if isinstance(event, Message) else (event.message.chat if isinstance(event, CallbackQuery) and event.message else None)
        if chat and chat.type in ("group", "supergroup"):
            if not await is_bot_chat_admin(chat.id):
                err_text = "❌ Я не могу писать без админки! Выдайте мне права администратора."
                if isinstance(event, Message):
                    if now - ADMIN_NOTIFY_COOLDOWN.get(chat.id, 0) >= ADMIN_COOLDOWN_SECONDS:
                        if len(ADMIN_NOTIFY_COOLDOWN) > 5000:
                            expired_adm = [cid for cid, ts in ADMIN_NOTIFY_COOLDOWN.items() if now - ts >= ADMIN_COOLDOWN_SECONDS]
                            for cid in expired_adm:
                                ADMIN_NOTIFY_COOLDOWN.pop(cid, None)
                        ADMIN_NOTIFY_COOLDOWN[chat.id] = now
                        await event.reply(err_text)
                elif isinstance(event, CallbackQuery):
                    await event.answer(err_text, show_alert=True)
                return

        if not await is_subscribed(user.id):
            chat_id = chat.id if chat else user.id
            key = (chat_id, user.id)

            if len(SUB_NOTIFY_COOLDOWN) > 5000:
                expired = [k for k, ts in SUB_NOTIFY_COOLDOWN.items() if now - ts >= SUB_COOLDOWN_SECONDS]
                for k in expired:
                    SUB_NOTIFY_COOLDOWN.pop(k, None)

            mention = html.escape(user.first_name or "Игрок")
            text = (
                f"🔒 <b>ДОСТУП ОГРАНИЧЕН · {mention}</b>\n\n"
                "Чтобы начать играть в бота, подпишись на наш новостной канал, "
                "а затем нажми кнопку <b>«✅ Я подписался»</b>!"
            )

            if isinstance(event, Message):
                if now - SUB_NOTIFY_COOLDOWN.get(key, 0) < SUB_COOLDOWN_SECONDS:
                    return
                SUB_NOTIFY_COOLDOWN[key] = now
                await event.reply(text, reply_markup=sub_kb(), parse_mode="HTML")

            elif isinstance(event, CallbackQuery):
                await event.answer("Сначала подпишись на канал! 📢", show_alert=True)
                if now - SUB_NOTIFY_COOLDOWN.get(key, 0) >= SUB_COOLDOWN_SECONDS:
                    SUB_NOTIFY_COOLDOWN[key] = now
                    await event.message.answer(text, reply_markup=sub_kb(), parse_mode="HTML")
            return

        await check_and_reward_referral(user.id)
        return await handler(event, data)

dp.message.middleware(SubMiddleware())
dp.callback_query.middleware(SubMiddleware())

@dp.callback_query(F.data == "check_sub")
async def cb_check_sub(c: CallbackQuery):
    if await is_subscribed(c.from_user.id):
        chat_id = c.message.chat.id if c.message else c.from_user.id
        SUB_NOTIFY_COOLDOWN.pop((chat_id, c.from_user.id), None)
        await c.answer("Спасибо за подписку! Доступ открыт 🎉", show_alert=True)
        try:
            await c.message.delete()
        except Exception:
            pass
        kb = get_main_kb(c.from_user.id, is_private=(c.message.chat.type == "private")) if c.message.chat.type == "private" else None
        await c.message.answer(get_setting("menu_text", MENU), reply_markup=kb, parse_mode="HTML")
    else:
        await c.answer("❌ Ты ещё не подписался на канал! Подпишись и нажми снова.", show_alert=True)

# ------------------- АДМИН-ПАНЕЛЬ (Часть 1.1) -------------------
ADMIN_WAIT_RULES: set[int] = set()
ECO_STATE: dict[int, dict] = {}
ECO_LAST_WIPED: dict[int, list[int]] = {}

UNIT_MAP = {
    "t": 10**12,
    "qa": 10**15,
    "qi": 10**18,
    "sx": 10**21,
    "sp": 10**24,
    "oc": 10**27,
    "no": 10**30,
    "dc": 10**33,
}

def admin_inline_kb() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[
        [
            InlineKeyboardButton(text="💵 +100K", callback_data="adm|add|100000"),
            InlineKeyboardButton(text="💵 +1M", callback_data="adm|add|1000000"),
            InlineKeyboardButton(text="💵 +100M", callback_data="adm|add|100000000"),
        ],
        [
            InlineKeyboardButton(text="🍀 0%", callback_data="adm|luck|1"),
            InlineKeyboardButton(text="🍀 +50%", callback_data="adm|luck|100"),
            InlineKeyboardButton(text="👑 100% (Всегда)", callback_data="adm|luck|999"),
        ],
        [
            InlineKeyboardButton(text="⚖️ Регулятор экономики", callback_data="adm|eco|0"),
        ],
        [
            InlineKeyboardButton(text="📝 Изменить правила", callback_data="adm|rules|0"),
            InlineKeyboardButton(text="📊 Статистика", callback_data="adm|stat|0"),
        ],
        [
            InlineKeyboardButton(text="💬 Группы бота", callback_data="adm|chats|0"),
        ],
        [
            InlineKeyboardButton(text="🗑 Обнулить свой баланс", callback_data="adm|zero|0"),
        ],
    ])

def render_admin_home(chat_id: int, uid: int) -> str:
    cur_bal = row(chat_id, uid)[0]
    cur_luck = get_luck(chat_id, uid)
    return (
        f"👑 <b>ПАНЕЛЬ СОЗДАТЕЛЯ</b>\n"
        f"<blockquote>"
        f"💵 Твой баланс: <b>{fmt_num(cur_bal)} 💵</b>\n"
        f"🍀 Твоя удача: <b>{fmt_luck(cur_luck)}</b>"
        f"</blockquote>\n"
        f"🛠 <b>Быстрые команды (в ЛС или Reply в чате):</b>\n"
        f"<blockquote>"
        f"💰 <code>себе [сумма]</code> — выдать себе\n"
        f"➕ <code>выдать [@user/ID] [сумма]</code> — начислить игроку\n"
        f"➖ <code>забрать [@user/ID] [сумма]</code> — списать у игрока\n"
        f"🍀 <code>удача [@user/ID] [1–100]</code> — крутить удачу (<code>999</code> себе)\n"
        f"♾ <code>безлимит</code> · <code>вернутьлимит</code> · <code>сброслимит</code>"
        f"</blockquote>"
    )

def parse_human_amount(text: str) -> int | None:
    t = text.strip().lower().replace(" ", "").replace(",", ".")
    if len(t) > 40:
        return None
    for suf, mult in sorted(UNIT_MAP.items(), key=lambda x: -len(x[0])):
        if t.endswith(suf):
            num_part = t[:-len(suf)]
            if len(num_part) > 15:
                return None
            try:
                val = Decimal(num_part) * Decimal(mult)
                return int(val) if val >= 0 else None
            except Exception:
                return None
    if t.isdigit():
        return int(t)
    return None

def eco_panel_kb(uid: int) -> InlineKeyboardMarkup:
    wiped_cnt = len(ECO_LAST_WIPED.get(uid, []))
    rows = [
        [InlineKeyboardButton(text="🔍 Список игроков выше порога", callback_data="eco|scan|0")],
        [InlineKeyboardButton(text="✂️ Забрать / обрезать выше порога", callback_data="eco|wipe|0")],
    ]
    if wiped_cnt > 0:
        rows.append([
            InlineKeyboardButton(
                text=f"🎁 Выдать компенсацию ({wiped_cnt} чел.)",
                callback_data="eco|give_wiped|0",
            )
        ])
    rows.append([InlineKeyboardButton(text="💵 Массово выдать (меньше/равно)", callback_data="eco|give_poor|0")])
    rows.append([InlineKeyboardButton(text="⬅️ Назад в админку", callback_data="eco|back|0")])
    return InlineKeyboardMarkup(inline_keyboard=rows)

def eco_panel_text(uid: int) -> str:
    wiped_cnt = len(ECO_LAST_WIPED.get(uid, []))
    return (
        f"⚖️ <b>РЕГУЛЯТОР ЭКОНОМИКИ</b>\n"
        f"<blockquote>"
        f"🔍 <b>Список игроков</b> — покажет всех, у кого баланс выше порога.\n"
        f"✂️ <b>Забрать / обрезать</b> — спишет деньги выше порога и запомнит ID.\n"
        f"🎁 <b>Компенсация</b> — вернёт сумму затронутым игрокам (в памяти: <b>{wiped_cnt} чел.</b>).\n"
        f"💵 <b>Массово выдать</b> — начислит деньги тем, у кого баланс ≤ порога.\n\n"
        f"💡 <i>Поддерживаются суффиксы: <code>50000</code>, <code>10t</code>, <code>5qa</code>, <code>1qi</code></i>"
        f"</blockquote>"
    )

async def _extract_target_and_arg(m: Message, parts: list[str]) -> tuple[int | None, str | None]:
    if m.reply_to_message and not m.reply_to_message.from_user.is_bot:
        target_uid = m.reply_to_message.from_user.id
        arg = parts[1] if len(parts) >= 2 else None
        return target_uid, arg
    if len(parts) >= 3:
        target_uid = await resolve_target_uid(m.chat.id, parts[1])
        return target_uid, parts[2]
    return None, None

@dp.message(lambda m: m.from_user and is_admin(m.from_user.id) and m.text and m.text.strip().lower().startswith("себе "))
async def cmd_adm_self(m: Message):
    parts = m.text.strip().split(maxsplit=1)
    amount = parse_human_amount(parts[1]) if len(parts) > 1 else None
    if amount is None or amount <= 0:
        return await m.reply("❌ Укажи корректную сумму (например: <code>себе 100000</code> или <code>себе 5t</code>).", parse_mode="HTML")
    uid = m.from_user.id
    async with get_user_lock(uid):
        new_bal = row(m.chat.id, uid)[0] + amount
        setbal(m.chat.id, uid, new_bal)
    await m.reply(f"✅ Выдано себе: <b>+{fmt_num(amount)} 💵</b>\n💰 Баланс: <b>{fmt_num(new_bal)} 💵</b>", parse_mode="HTML")

@dp.message(lambda m: m.from_user and is_admin(m.from_user.id) and m.text and m.text.strip().lower().startswith(("выдать ", "забрать ")))
async def cmd_adm_balance_mod(m: Message):
    parts = m.text.strip().split()
    action = parts[0].lower()
    target_uid, raw_amt = await _extract_target_and_arg(m, parts)
    if not target_uid or not raw_amt:
        return await m.reply(
            f"❌ Формат: <code>{action} @user 1000</code> или ответом (Reply) на сообщение: <code>{action} 1000</code>",
            parse_mode="HTML",
        )
    amount = parse_human_amount(raw_amt)
    if amount is None or amount <= 0:
        return await m.reply("❌ Некорректная сумма.")

    async with get_user_lock(target_uid):
        cur_bal = row(m.chat.id, target_uid)[0]
        if action == "выдать":
            new_bal = cur_bal + amount
            verb = f"Начислено <b>+{fmt_num(amount)} 💵</b>"
        else:
            new_bal = max(0, cur_bal - amount)
            verb = f"Списано <b>-{fmt_num(amount)} 💵</b>"
        setbal(m.chat.id, target_uid, new_bal)

    await m.reply(
        f"✅ Игроку [<code>{target_uid}</code>]: {verb}\n💰 Новый баланс: <b>{fmt_num(new_bal)} 💵</b>",
        parse_mode="HTML",
    )

@dp.message(lambda m: m.from_user and is_admin(m.from_user.id) and m.text and m.text.strip().lower().startswith("удача "))
async def cmd_adm_luck(m: Message):
    parts = m.text.strip().split()
    target_uid, raw_val = await _extract_target_and_arg(m, parts)
    if not target_uid or not raw_val:
        return await m.reply(
            "❌ Формат: <code>удача @user 10</code> или ответом (Reply): <code>удача 10</code> (от 1 до 100, или <b>999</b> для себя)",
            parse_mode="HTML",
        )
    try:
        val = float(raw_val.replace(",", "."))
    except ValueError:
        return await m.reply("❌ Введи число от 1 до 100 (или 999 для себя).")

    if val >= 999.0 and target_uid != m.from_user.id:
        return await m.reply("❌ Режим 100% удачи (999) можно выдать только самому себе!")

    if not (1.0 <= val <= 100.0) and val != 999.0:
        return await m.reply("❌ Значение должно быть от <b>1</b> (0%) до <b>100</b> (+50%), либо <b>999</b> (100% только себе).", parse_mode="HTML")

    set_luck(m.chat.id, target_uid, val)
    await m.reply(
        f"🍀 Игроку [<code>{target_uid}</code>] установлена удача: <b>{fmt_luck(val)}</b> (множитель {val:g})",
        parse_mode="HTML",
    )

@dp.message(lambda m: m.from_user and is_admin(m.from_user.id) and m.text and m.text.strip().lower().startswith(("безлимит", "вернутьлимит", "сброслимит")))
async def cmd_adm_limits(m: Message):
    parts = m.text.strip().split()
    cmd = parts[0].lower()
    if m.reply_to_message and not m.reply_to_message.from_user.is_bot:
        target_uid = m.reply_to_message.from_user.id
    elif len(parts) >= 2:
        target_uid = await resolve_target_uid(m.chat.id, parts[1])
    else:
        target_uid = m.from_user.id

    if not target_uid:
        return await m.reply("❌ Игрок не найден.")

    if cmd == "безлимит":
        set_unlimited(m.chat.id, target_uid, 1)
        res = "♾ Выдан <b>безлимит</b> на переводы"
    elif cmd == "вернутьлимит":
        set_unlimited(m.chat.id, target_uid, 0)
        res = "🔒 Безлимит снят, возвращён стандартный лимит"
    else:
        reset_daily_sent(m.chat.id, target_uid)
        res = "🔄 Дневной счётчик переводов обнулён"

    await m.reply(f"✅ Игроку [<code>{target_uid}</code>]: {res}.", parse_mode="HTML")

# ------------------- АДМИН-ПАНЕЛЬ (Часть 1.2) -------------------
@dp.message(lambda m: m.from_user and m.from_user.id in ADMIN_WAIT_RULES and m.text and not is_bot_command(m.text))
async def cmd_admin_save_rules(m: Message):
    uid = m.from_user.id
    ADMIN_WAIT_RULES.discard(uid)
    txt = m.text.strip()
    if txt.lower() == "отмена":
        return await m.answer("❌ Изменение правил отменено.", reply_markup=admin_inline_kb())
    if txt.lower() == "сброс":
        set_setting("menu_text", MENU)
        return await m.answer("✅ Текст правил и меню сброшен на стандартный!", reply_markup=admin_inline_kb())
    set_setting("menu_text", m.html_text or txt)
    await m.answer("✅ Новый текст правил и меню успешно сохранён!", reply_markup=admin_inline_kb())

@dp.message(Command("admin"))
@dp.message(F.text.lower().in_({"админ", "👑 админ"}))
async def cmd_admin(m: Message):
    if not is_admin(m.from_user.id):
        return
    ADMIN_WAIT_RULES.discard(m.from_user.id)
    ECO_STATE.pop(m.from_user.id, None)
    await m.answer(
        render_admin_home(m.chat.id, m.from_user.id),
        reply_markup=admin_inline_kb(),
        parse_mode="HTML",
    )

@dp.callback_query(F.data.startswith("adm|"))
async def cb_admin(c: CallbackQuery):
    if not is_admin(c.from_user.id):
        return await c.answer("Доступ запрещён ❌", show_alert=True)
    parts = c.data.split("|")
    action, val = parts[1], float(parts[2])
    chat, uid = c.message.chat.id, c.from_user.id

    if action == "home":
        ADMIN_WAIT_RULES.discard(uid)
        await c.answer()
        await c.message.edit_text(
            render_admin_home(chat, uid),
            reply_markup=admin_inline_kb(),
            parse_mode="HTML",
        )
    elif action == "add":
        new_bal = row(chat, uid)[0] + int(val)
        setbal(chat, uid, new_bal)
        await c.answer(f"💵 +{fmt_num(int(val))} начислено!")
        await c.message.edit_text(
            render_admin_home(chat, uid),
            reply_markup=admin_inline_kb(),
            parse_mode="HTML",
        )
    elif action == "luck":
        set_luck(chat, uid, val)
        await c.answer(f"🍀 Установлена удача {fmt_luck(val)}!")
        await c.message.edit_text(
            render_admin_home(chat, uid),
            reply_markup=admin_inline_kb(),
            parse_mode="HTML",
        )
    elif action == "eco":
        await c.answer()
        await c.message.edit_text(
            eco_panel_text(uid),
            reply_markup=eco_panel_kb(uid),
            parse_mode="HTML",
        )
    elif action == "zero":
        setbal(chat, uid, 0)
        await c.answer("🗑 Баланс обнулён")
        await c.message.edit_text(
            render_admin_home(chat, uid),
            reply_markup=admin_inline_kb(),
            parse_mode="HTML",
        )
    elif action == "stat":
        total_users = db.execute("SELECT COUNT(DISTINCT uid) FROM users").fetchone()[0]
        total_money = db.execute("SELECT COALESCE(SUM(bal), 0) FROM users WHERE chat = %s", (GLOBAL_CHAT,)).fetchone()[0]
        await c.answer()
        back_kb = InlineKeyboardMarkup(inline_keyboard=[
            [InlineKeyboardButton(text="⬅️ Назад в админку", callback_data="adm|home|0")]
        ])
        await c.message.edit_text(
            f"📊 <b>СТАТИСТИКА ПРОЕКТА</b>\n"
            f"<blockquote>"
            f"👥 Уникальных игроков в базе: <b>{total_users}</b>\n"
            f"💰 Общая денежная масса: <b>{fmt_num(int(total_money))} 💵</b>\n"
            f"🎮 Активных одиночных игр: <b>{len(GAMES)}</b>\n"
            f"🚀 Активных лобби Краша: <b>{len(CRASH_LOBBIES)}</b>"
            f"</blockquote>",
            reply_markup=back_kb,
            parse_mode="HTML",
        )
    elif action == "chats":
        await c.answer("⏳ Собираю ссылки на группы...")
        rows = db.execute(
            "SELECT chat_id, title, username FROM bot_chats ORDER BY title ASC LIMIT 40"
        ).fetchall()

        if not rows:
            back_kb = InlineKeyboardMarkup(inline_keyboard=[
                [InlineKeyboardButton(text="⬅️ Назад в админку", callback_data="adm|home|0")]
            ])
            return await c.message.edit_text(
                "💬 <b>ГРУППЫ БОТА</b>\n<blockquote>Бот пока не добавлен ни в одну группу.</blockquote>",
                reply_markup=back_kb,
                parse_mode="HTML",
            )

        lines = []
        for idx, (c_id, c_title, c_uname) in enumerate(rows, 1):
            title, link = await get_chat_link_and_title(c_id, c_title or "", c_uname or "")
            safe_title = html.escape(title)
            if link:
                lines.append(f"{idx}. <a href='{link}'>{safe_title}</a> [<code>{c_id}</code>]")
            else:
                lines.append(f"{idx}. <b>{safe_title}</b> [<code>{c_id}</code>] — <i>нет прав на ссылку</i>")

        back_kb = InlineKeyboardMarkup(inline_keyboard=[
            [InlineKeyboardButton(text="🔄 Обновить список", callback_data="adm|chats|0")],
            [InlineKeyboardButton(text="⬅️ Назад в админку", callback_data="adm|home|0")],
        ])
        await c.message.edit_text(
            f"💬 <b>ГРУППЫ С БОТОМ (Всего: {len(rows)})</b>\n"
            f"<blockquote>" + "\n".join(lines) + "</blockquote>",
            reply_markup=back_kb,
            parse_mode="HTML",
            disable_web_page_preview=True,
        )
    elif action == "rules":
        ADMIN_WAIT_RULES.add(uid)
        await c.answer()
        back_kb = InlineKeyboardMarkup(inline_keyboard=[
            [InlineKeyboardButton(text="❌ Отмена / Назад", callback_data="adm|home|0")]
        ])
        await c.message.edit_text(
            "📝 <b>РЕДАКТОР ПРАВИЛ И МЕНЮ</b>\n"
            "<blockquote>"
            "Отправь следующим сообщением новый текст для команды <code>/start</code> и <code>меню</code> (поддерживается HTML-разметка).\n\n"
            "• Напиши <code>сброс</code> — вернуть стандартное меню\n"
            "• Напиши <code>отмена</code> — выйти без изменений"
            "</blockquote>",
            reply_markup=back_kb,
            parse_mode="HTML",
        )

# ------------------- АДМИН-ПАНЕЛЬ (Часть 2.1) -------------------
@dp.callback_query(F.data.startswith("eco|"))
async def cb_eco_menu(c: CallbackQuery):
    uid = c.from_user.id
    if not is_admin(uid):
        return await c.answer("Доступ запрещён ❌", show_alert=True)

    _, action, _ = c.data.split("|")
    await c.answer()

    if action == "back":
        ECO_STATE.pop(uid, None)
        return await c.message.edit_text(
            render_admin_home(c.message.chat.id, uid),
            reply_markup=admin_inline_kb(),
            parse_mode="HTML",
        )

    if action == "scan":
        ECO_STATE[uid] = {"step": "scan_threshold"}
        return await c.message.edit_text(
            "🔍 <b>ПРОСМОТР БОГАЧЕЙ</b>\n\n"
            "Введи минимальный порог баланса (например: <code>1qi</code> или <code>500qa</code>).\n"
            "<i>Для отмены напиши <code>отмена</code>.</i>",
            parse_mode="HTML",
        )

    if action == "wipe":
        ECO_STATE[uid] = {"step": "wipe_threshold"}
        return await c.message.edit_text(
            "✂️ <b>МАССОВОЕ СПИСАНИЕ (ШАГ 1/2)</b>\n\n"
            "Введи порог баланса. У всех игроков (кроме тебя), у кого денег <b>строго больше</b> этой суммы, баланс будет изменён.\n"
            "Пример: <code>1qi</code>\n\n"
            "<i>Для отмены напиши <code>отмена</code>.</i>",
            parse_mode="HTML",
        )

    if action == "give_wiped":
        targets = ECO_LAST_WIPED.get(uid, [])
        if not targets:
            return await c.message.edit_text("❌ Список пуст. Сначала выполни списание.", reply_markup=eco_panel_kb(uid), parse_mode="HTML")
        ECO_STATE[uid] = {"step": "give_wiped_amount"}
        return await c.message.edit_text(
            f"🎁 <b>ВЫДАЧА КОМПЕНСАЦИИ ({len(targets)} чел.)</b>\n\n"
            "Введи сумму, которую нужно <b>прибавить</b> каждому игроку из списка последнего списания (например: <code>100t</code> или <code>1qi</code>).\n\n"
            "<i>Для отмены напиши <code>отмена</code>.</i>",
            parse_mode="HTML",
        )

    if action == "give_poor":
        ECO_STATE[uid] = {"step": "poor_threshold"}
        return await c.message.edit_text(
            "💵 <b>МАССОВАЯ ВЫДАЧА (ШАГ 1/2)</b>\n\n"
            "Введи максимальный порог баланса. Деньги получат все, у кого баланс <b>меньше или равен</b> этой сумме.\n"
            "Например, введи <code>0</code>, чтобы выдать тем, у кого по нулям.\n\n"
            "<i>Для отмены напиши <code>отмена</code>.</i>",
            parse_mode="HTML",
        )

@dp.message(lambda m: m.from_user and m.from_user.id in ECO_STATE and m.text and not is_bot_command(m.text))
async def cmd_eco_input(m: Message):
    uid = m.from_user.id
    if not is_admin(uid):
        ECO_STATE.pop(uid, None)
        return

    txt = m.text.strip()
    if txt.lower() == "отмена":
        ECO_STATE.pop(uid, None)
        return await m.answer("❌ Действие отменено.", reply_markup=eco_panel_kb(uid))

    state = ECO_STATE[uid]
    step = state["step"]

    if step == "scan_threshold":
        threshold = parse_human_amount(txt)
        if threshold is None:
            return await m.answer("❌ Неверный формат числа. Попробуй снова (например: <code>1qi</code> или <code>1000000</code>):", parse_mode="HTML")

        rows = db.execute(
            """SELECT u.uid, u.bal, COALESCE(un.first_name, 'Игрок'), un.username
               FROM users u
               LEFT JOIN user_names un ON u.uid = un.uid
               WHERE u.chat = %s AND u.bal > %s AND u.uid <> %s
               ORDER BY u.bal DESC LIMIT 30""",
            (GLOBAL_CHAT, str(threshold), uid),
        ).fetchall()

        total_cnt = db.execute(
            "SELECT COUNT(*) FROM users WHERE chat = %s AND bal > %s AND uid <> %s",
            (GLOBAL_CHAT, str(threshold), uid),
        ).fetchone()[0]

        ECO_STATE.pop(uid, None)
        if total_cnt == 0:
            return await m.answer(
                f"✅ Игроков с балансом выше <b>{fmt_num(threshold)} 💵</b> не найдено.",
                reply_markup=eco_panel_kb(uid),
                parse_mode="HTML",
            )

        lines = []
        for idx, (p_uid, p_bal, fname, uname) in enumerate(rows, 1):
            tag = f" (@{uname})" if uname else ""
            lines.append(f"{idx}. <b>{html.escape(fname)}</b>{tag} [<code>{p_uid}</code>] — <b>{fmt_num(int(p_bal))} 💵</b>")

        more_note = f"\n<i>...и ещё {total_cnt - 30} чел.</i>" if total_cnt > 30 else ""
        return await m.answer(
            f"🔍 <b>ИГРОКИ ВЫШЕ {fmt_num(threshold)} 💵 (Всего: {total_cnt})</b>\n"
            f"<blockquote>" + "\n".join(lines) + more_note + "</blockquote>",
            reply_markup=eco_panel_kb(uid),
            parse_mode="HTML",
        )
    if step == "wipe_threshold":
        threshold = parse_human_amount(txt)
        if threshold is None:
            return await m.answer("❌ Неверный формат числа. Введи порог (например: <code>1qi</code>):", parse_mode="HTML")

        cnt = db.execute(
            "SELECT COUNT(*) FROM users WHERE chat = %s AND bal > %s AND uid <> %s",
            (GLOBAL_CHAT, str(threshold), uid),
        ).fetchone()[0]

        if cnt == 0:
            ECO_STATE.pop(uid, None)
            return await m.answer(
                f"✅ Игроков с балансом выше <b>{fmt_num(threshold)} 💵</b> нет.",
                reply_markup=eco_panel_kb(uid),
                parse_mode="HTML",
            )

        state["threshold"] = threshold
        state["step"] = "wipe_new_bal"
        return await m.answer(
            f"✂️ <b>МАССОВОЕ СПИСАНИЕ (ШАГ 2/2)</b>\n\n"
            f"Найдено игроков выше <b>{fmt_num(threshold)} 💵</b>: <b>{cnt} чел.</b>\n"
            f"Введи <b>новый баланс</b>, который останется у этих игроков:\n"
            f"• Введи <code>0</code> — чтобы забрать <b>всё подчистую</b>.\n"
            f"• Введи <code>1qi</code> (или другую сумму) — чтобы обрезать до этого лимита.",
            parse_mode="HTML",
        )

    if step == "wipe_new_bal":
        new_bal = parse_human_amount(txt)
        if new_bal is None:
            return await m.answer("❌ Неверный формат числа. Введи новый баланс (например: <code>0</code> или <code>500t</code>):", parse_mode="HTML")

        threshold = state["threshold"]
        target_rows = db.execute(
            "SELECT uid FROM users WHERE chat = %s AND bal > %s AND uid <> %s",
            (GLOBAL_CHAT, str(threshold), uid),
        ).fetchall()
        target_uids = [int(r[0]) for r in target_rows]

        if target_uids:
            db.execute(
                "UPDATE users SET bal = %s WHERE chat = %s AND bal > %s AND uid <> %s",
                (str(new_bal), GLOBAL_CHAT, str(threshold), uid),
            )
            ECO_LAST_WIPED[uid] = target_uids

        ECO_STATE.pop(uid, None)
        return await m.answer(
            f"✅ <b>СПИСАНИЕ ВЫПОЛНЕНО!</b>\n"
            f"<blockquote>"
            f"👥 Затронуто игроков: <b>{len(target_uids)}</b> (их ID сохранены для выдачи компенсации)\n"
            f"📉 Порог списания: <b>> {fmt_num(threshold)} 💵</b>\n"
            f"💰 Новый баланс этих игроков: <b>{fmt_num(new_bal)} 💵</b>"
            f"</blockquote>",
            reply_markup=eco_panel_kb(uid),
            parse_mode="HTML",
        )

    if step == "give_wiped_amount":
        add_amount = parse_human_amount(txt)
        if add_amount is None or add_amount <= 0:
            return await m.answer("❌ Введи положительную сумму (например: <code>50t</code> или <code>1qi</code>):", parse_mode="HTML")

        targets = ECO_LAST_WIPED.get(uid, [])
        if targets:
            db.execute(
                "UPDATE users SET bal = bal + %s WHERE chat = %s AND uid = ANY(%s)",
                (str(add_amount), GLOBAL_CHAT, targets),
            )

        ECO_STATE.pop(uid, None)
        return await m.answer(
            f"🎁 <b>КОМПЕНСАЦИЯ НАЧИСЛЕНА!</b>\n"
            f"<blockquote>"
            f"👥 Получили выплату: <b>{len(targets)} чел.</b>\n"
            f"💵 Каждому добавлено: <b>+{fmt_num(add_amount)} 💵</b>"
            f"</blockquote>",
            reply_markup=eco_panel_kb(uid),
            parse_mode="HTML",
        )

    if step == "poor_threshold":
        threshold = parse_human_amount(txt)
        if threshold is None:
            return await m.answer("❌ Неверный формат числа. Введи порог (например: <code>0</code> или <code>1000</code>):", parse_mode="HTML")

        cnt = db.execute(
            "SELECT COUNT(*) FROM users WHERE chat = %s AND bal <= %s AND uid <> %s",
            (GLOBAL_CHAT, str(threshold), uid),
        ).fetchone()[0]

        if cnt == 0:
            ECO_STATE.pop(uid, None)
            return await m.answer(
                f"✅ Игроков с балансом ≤ <b>{fmt_num(threshold)} 💵</b> не найдено.",
                reply_markup=eco_panel_kb(uid),
                parse_mode="HTML",
            )

        state["threshold"] = threshold
        state["step"] = "poor_add_amount"
        return await m.answer(
            f"💵 <b>МАССОВАЯ ВЫДАЧА (ШАГ 2/2)</b>\n\n"
            f"Найдено игроков с балансом ≤ <b>{fmt_num(threshold)} 💵</b>: <b>{cnt} чел.</b>\n"
            f"Введи сумму, которую нужно <b>прибавить</b> каждому из них:",
            parse_mode="HTML",
        )

    if step == "poor_add_amount":
        add_amount = parse_human_amount(txt)
        if add_amount is None or add_amount <= 0:
            return await m.answer("❌ Введи положительную сумму:", parse_mode="HTML")

        threshold = state["threshold"]
        cnt = db.execute(
            "SELECT COUNT(*) FROM users WHERE chat = %s AND bal <= %s AND uid <> %s",
            (GLOBAL_CHAT, str(threshold), uid),
        ).fetchone()[0]

        if cnt > 0:
            db.execute(
                "UPDATE users SET bal = bal + %s WHERE chat = %s AND bal <= %s AND uid <> %s",
                (str(add_amount), GLOBAL_CHAT, str(threshold), uid),
            )

        ECO_STATE.pop(uid, None)
        return await m.answer(
            f"✅ <b>МАССОВАЯ ВЫДАЧА ВЫПОЛНЕНА!</b>\n"
            f"<blockquote>"
            f"👥 Получили выплату: <b>{cnt} чел.</b> (чей баланс был ≤ {fmt_num(threshold)} 💵)\n"
            f"💵 Каждому добавлено: <b>+{fmt_num(add_amount)} 💵</b>"
            f"</blockquote>",
            reply_markup=eco_panel_kb(uid),
            parse_mode="HTML",
        )

# ------------------- ОФФЛАЙН-БИЗНЕС -------------------
def get_biz_info(uid: int) -> tuple[bool, int, int, float]:
    r = db.execute(
        "SELECT biz_unlocked, biz_money_lvl, biz_prestige_lvl, biz_last_collect FROM shop_profile WHERE uid=?",
        (uid,),
    ).fetchone()
    if not r:
        return False, 0, 0, 0.0
    return bool(r[0]), int(r[1] or 0), int(r[2] or 0), float(r[3] or 0.0)

def get_biz_income_per_hour(money_lvl: int, prestige_lvl: int) -> int:
    return BIZ_BASE_INCOME + (money_lvl * BIZ_MONEY_INCOME_STEP) + (prestige_lvl * BIZ_PRESTIGE_INCOME_STEP)

def get_biz_money_price(money_lvl: int) -> int:
    return BIZ_MONEY_BASE_PRICE * (2 ** max(0, money_lvl))

def get_biz_prestige_price(prestige_lvl: int) -> int:
    return 1 + (max(0, prestige_lvl) // 5)

def calc_biz_accumulated(uid: int) -> tuple[int, int, int]:
    unlocked, m_lvl, p_lvl, last_ts = get_biz_info(uid)
    if not unlocked or last_ts <= 0:
        return 0, 0, BIZ_MAX_HOURS * 3600
    max_sec = BIZ_MAX_HOURS * 3600
    elapsed = max(0, int(time.time() - last_ts))
    effective_sec = min(elapsed, max_sec)
    hourly = get_biz_income_per_hour(m_lvl, p_lvl)
    earned = (hourly * effective_sec) // 3600
    return int(earned), effective_sec, max_sec

def fmt_duration(seconds: int) -> str:
    h = seconds // 3600
    m = (seconds % 3600) // 60
    if h > 0:
        return f"{h} ч. {m} мин."
    return f"{m} мин."

def render_biz_menu(chat: int, uid: int) -> tuple[str, InlineKeyboardMarkup]:
    unlocked, m_lvl, p_lvl, _ = get_biz_info(uid)
    bal = row(chat, uid)[0]
    _, p_pts, _, _ = get_prestige_info(uid)

    if not unlocked:
        text = (
            f"🏢 <b>ОФФЛАЙН-БИЗНЕС · ОТКРЫТИЕ</b>\n"
            f"<blockquote>"
            f"💼 Бизнес приносит пассивный доход даже когда ты не в сети!\n"
            f"⏳ Склад копит прибыль до <b>{BIZ_MAX_HOURS} часов</b> подряд.\n"
            f"💵 Стартовый доход: <b>{fmt_num(BIZ_BASE_INCOME)} 💵 / час</b>\n\n"
            f"🏷 Цена открытия: <b>{BIZ_UNLOCK_PTS} ⭐</b> (очко престижа)\n"
            f"⭐ Твои очки престижа: <b>{p_pts} ⭐</b>"
            f"</blockquote>"
        )
        kb = InlineKeyboardMarkup(inline_keyboard=[
            [InlineKeyboardButton(text=f"🔓 Открыть бизнес ({BIZ_UNLOCK_PTS} ⭐)", callback_data=f"biz|unlock|{uid}")]
        ])
        return text, kb

    earned, elapsed_sec, max_sec = calc_biz_accumulated(uid)
    hourly = get_biz_income_per_hour(m_lvl, p_lvl)
    max_bank = hourly * BIZ_MAX_HOURS
    m_price = get_biz_money_price(m_lvl)
    p_price = get_biz_prestige_price(p_lvl)

    status_line = (
        f"✅ <b>Склад заполнен! ({BIZ_MAX_HOURS}/{BIZ_MAX_HOURS} ч.)</b>"
        if elapsed_sec >= max_sec
        else f"⏳ Накоплено за: <b>{fmt_duration(elapsed_sec)}</b> из {BIZ_MAX_HOURS} ч."
    )

    text = (
        f"🏢 <b>ТВОЙ ОФФЛАЙН-БИЗНЕС</b>\n"
        f"<blockquote>"
        f"📈 Доход в час: <b>{fmt_num(hourly)} 💵</b>\n"
        f"📦 Вместимость склада (6 ч.): <b>{fmt_num(max_bank)} 💵</b>\n"
        f"{status_line}\n"
        f"💰 Готово к сбору: <b>{fmt_num(earned)} 💵</b>\n\n"
        f"🛠 <b>Уровни улучшений (не сбрасываются!):</b>\n"
        f"• 💵 Денежный уровень: <b>{m_lvl}</b> (+{fmt_num(BIZ_MONEY_INCOME_STEP)}/ч за ур.)\n"
        f"• ⭐ Престиж-уровень: <b>{p_lvl}</b> (+{fmt_num(BIZ_PRESTIGE_INCOME_STEP)}/ч за ур.)"
        f"</blockquote>\n"
        f"💵 Баланс: <b>{fmt_num(bal)} 💵</b> · ⭐ Престиж: <b>{p_pts} ⭐</b>"
    )

    kb = InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text=f"💰 Собрать прибыль ({fmt_num(earned)} 💵)", callback_data=f"biz|collect|{uid}")],
        [InlineKeyboardButton(text=f"⬆️ Улучшить доход ({fmt_num(m_price)} 💵)", callback_data=f"biz|up_money|{uid}")],
        [InlineKeyboardButton(text=f"⭐ Престиж-апгрейд ({p_price} ⭐)", callback_data=f"biz|up_prest|{uid}")],
    ])
    return text, kb

@dp.message(Command("business", "бизнес"))
@dp.message(F.text.lower().in_({"бизнес", "биз", "🏢 бизнес"}))
async def cmd_business(m: Message):
    text, kb = render_biz_menu(m.chat.id, m.from_user.id)
    await m.answer(text, reply_markup=kb, parse_mode="HTML")

@dp.callback_query(F.data.startswith("biz|"))
async def cb_business(c: CallbackQuery):
    _, action, owner_str = c.data.split("|")
    uid = int(owner_str)
    if c.from_user.id != uid:
        return await c.answer("Это не твой бизнес ❌", show_alert=True)

    async with get_user_lock(uid):
        chat = c.message.chat.id
        unlocked, m_lvl, p_lvl, _ = get_biz_info(uid)
        bal = row(chat, uid)[0]
        _, p_pts, _, _ = get_prestige_info(uid)

        if action == "unlock":
            if unlocked:
                return await c.answer("Бизнес уже открыт!", show_alert=True)
            if p_pts < BIZ_UNLOCK_PTS:
                return await c.answer(
                    f"Не хватает очков престижа! Нужно {BIZ_UNLOCK_PTS} ⭐ (сделай 1-е перерождение в Магазине).",
                    show_alert=True,
                )
            spend_prestige_pts(uid, BIZ_UNLOCK_PTS)
            db.execute(
                "UPDATE shop_profile SET biz_unlocked = 1, biz_last_collect = %s WHERE uid = %s",
                (time.time(), uid),
            )
            await c.answer("🎉 Бизнес открыт! Пассивный доход запущен!", show_alert=True)

        elif action == "collect":
            if not unlocked:
                return await c.answer("Сначала открой бизнес!", show_alert=True)
            earned, _, _ = calc_biz_accumulated(uid)
            if earned <= 0:
                return await c.answer("⏳ Пока нечего собирать, подожди пару минут!", show_alert=True)
            setbal(chat, uid, bal + earned)
            db.execute("UPDATE shop_profile SET biz_last_collect = %s WHERE uid = %s", (time.time(), uid))
            await c.answer(f"💰 Собрано +{fmt_num(earned)} 💵! Таймер 6 часов обновлён.", show_alert=True)

        elif action == "up_money":
            if not unlocked:
                return await c.answer("Сначала открой бизнес!", show_alert=True)
            price = get_biz_money_price(m_lvl)
            if bal < price:
                return await c.answer(f"Не хватает 💵! Нужно {fmt_num(price)}", show_alert=True)

            earned, _, _ = calc_biz_accumulated(uid)
            setbal(chat, uid, (bal - price) + earned)
            db.execute(
                "UPDATE shop_profile SET biz_money_lvl = %s, biz_last_collect = %s WHERE uid = %s",
                (m_lvl + 1, time.time(), uid),
            )
            extra_note = f" (и собрано {fmt_num(earned)} 💵)" if earned > 0 else ""
            await c.answer(f"⬆️ Доход бизнеса увеличен на +500 млн/час{extra_note}!", show_alert=True)

        elif action == "up_prest":
            if not unlocked:
                return await c.answer("Сначала открой бизнес!", show_alert=True)
            price = get_biz_prestige_price(p_lvl)
            if p_pts < price:
                return await c.answer(f"Не хватает очков престижа! Нужно {price} ⭐", show_alert=True)

            earned, _, _ = calc_biz_accumulated(uid)
            if earned > 0:
                setbal(chat, uid, bal + earned)
            spend_prestige_pts(uid, price)
            db.execute(
                "UPDATE shop_profile SET biz_prestige_lvl = %s, biz_last_collect = %s WHERE uid = %s",
                (p_lvl + 1, time.time(), uid),
            )
            extra_note = f" (и собрано {fmt_num(earned)} 💵)" if earned > 0 else ""
            await c.answer(f"⭐ Престиж-улучшение куплено! Доход +5 млрд/час{extra_note}!", show_alert=True)

        text, kb = render_biz_menu(chat, uid)
        try:
            await c.message.edit_text(text, reply_markup=kb, parse_mode="HTML")
        except Exception:
            pass

# ------------------- КВЕСТЫ (ЕЖЕДНЕВНЫЕ И ЕЖЕНЕДЕЛЬНЫЕ) -------------------
db.execute(
    """CREATE TABLE IF NOT EXISTS user_quests(
    uid BIGINT PRIMARY KEY,
    qday TEXT DEFAULT '',
    d_games INTEGER DEFAULT 0,
    d_wins INTEGER DEFAULT 0,
    d_cases INTEGER DEFAULT 0,
    d_claimed TEXT DEFAULT '',
    qweek TEXT DEFAULT '',
    w_games INTEGER DEFAULT 0,
    w_wins INTEGER DEFAULT 0,
    w_cases INTEGER DEFAULT 0,
    w_claimed TEXT DEFAULT '')"""
)

# Формат: (код, название, описание, метрика, цель, базовая_награда)
DAILY_QUESTS = [
    ("d_g10", "Активный игрок", "Сыграть 10 игр", "games", 10, 50_000),
    ("d_w5", "Полоса везения", "Победить 5 раз", "wins", 5, 100_000),
    ("d_c1", "Охотник за лутом", "Открыть 1 кейс", "cases", 1, 150_000),
]

WEEKLY_QUESTS = [
    ("w_g100", "Марафонец", "Сыграть 100 игр", "games", 100, 1_000_000),
    ("w_w50", "Чемпион недели", "Победить 50 раз", "wins", 50, 2_500_000),
    ("w_c10", "Коллекционер", "Открыть 10 кейсов", "cases", 10, 3_000_000),
]

def _cur_day_str() -> str:
    return datetime.date.today().isoformat()

def _cur_week_str() -> str:
    iso = datetime.date.today().isocalendar()
    return f"{iso[0]}-W{iso[1]:02d}"

def get_quest_row(uid: int) -> dict:
    today = _cur_day_str()
    week = _cur_week_str()
    r = db.execute(
        "SELECT qday, d_games, d_wins, d_cases, d_claimed, qweek, w_games, w_wins, w_cases, w_claimed "
        "FROM user_quests WHERE uid=?",
        (uid,),
    ).fetchone()

    if not r:
        db.execute(
            "INSERT INTO user_quests (uid, qday, d_games, d_wins, d_cases, d_claimed, qweek, w_games, w_wins, w_cases, w_claimed) "
            "VALUES (%s, %s, 0, 0, 0, '', %s, 0, 0, 0, '')",
            (uid, today, week),
        )
        return {
            "d_games": 0, "d_wins": 0, "d_cases": 0, "d_claimed": set(),
            "w_games": 0, "w_wins": 0, "w_cases": 0, "w_claimed": set(),
        }

    qday, d_g, d_w, d_c, d_cl, qweek, w_g, w_w, w_c, w_cl = r
    need_update = False

    if qday != today:
        d_g, d_w, d_c, d_cl = 0, 0, 0, ""
        need_update = True
    if qweek != week:
        w_g, w_w, w_c, w_cl = 0, 0, 0, ""
        need_update = True

    if need_update:
        db.execute(
            "UPDATE user_quests SET qday=%s, d_games=%s, d_wins=%s, d_cases=%s, d_claimed=%s, "
            "qweek=%s, w_games=%s, w_wins=%s, w_cases=%s, w_claimed=%s WHERE uid=%s",
            (today, d_g, d_w, d_c, d_cl, week, w_g, w_w, w_c, w_cl, uid),
        )

    return {
        "d_games": int(d_g or 0),
        "d_wins": int(d_w or 0),
        "d_cases": int(d_c or 0),
        "d_claimed": {x for x in (d_cl or "").split(",") if x},
        "w_games": int(w_g or 0),
        "w_wins": int(w_w or 0),
        "w_cases": int(w_c or 0),
        "w_claimed": {x for x in (w_cl or "").split(",") if x},
    }

def add_quest_progress(uid: int, games: int = 0, wins: int = 0, cases: int = 0):
    if not uid or (games == 0 and wins == 0 and cases == 0):
        return
    get_quest_row(uid)
    db.execute(
        "UPDATE user_quests SET "
        "d_games = d_games + %s, d_wins = d_wins + %s, d_cases = d_cases + %s, "
        "w_games = w_games + %s, w_wins = w_wins + %s, w_cases = w_cases + %s "
        "WHERE uid = %s",
        (games, wins, cases, games, wins, cases, uid),
    )

def win(g, mult):
    amount = calc_win(g["bet"], mult)
    setbal(g["chat"], g["uid"], row(g["chat"], g["uid"])[0] + amount)
    add_quest_progress(g["uid"], wins=1)
    return amount

def spend(m: Message, bet: int) -> bool:
    bal = row(m.chat.id, m.from_user.id)[0]
    if bal < bet:
        return False
    setbal(m.chat.id, m.from_user.id, bal - bet)
    add_ref_game(m.from_user.id)
    add_quest_progress(m.from_user.id, games=1)
    return True

def render_quests_menu(uid: int) -> tuple[str, InlineKeyboardMarkup]:
    q = get_quest_row(uid)
    p_lvl, _, _, _ = get_prestige_info(uid)
    mult = 1 + max(0, p_lvl)

    daily_lines = []
    kb_rows = []

    for code, title, desc, metric, target, base_rew in DAILY_QUESTS:
        cur = q[f"d_{metric}"]
        reward = base_rew * mult
        claimed = code in q["d_claimed"]
        if claimed:
            status = "✅ Получено"
        elif cur >= target:
            status = f"🎁 Готово! (<b>+{fmt_num(reward)} 💵</b>)"
            kb_rows.append([InlineKeyboardButton(text=f"🎁 Забрать: {title} (+{fmt_num(reward)} 💵)", callback_data=f"qst|{code}|{uid}")])
        else:
            status = f"⏳ <b>{cur} / {target}</b> · Награда: <b>{fmt_num(reward)} 💵</b>"
        daily_lines.append(f"• <b>{title}</b> ({desc}) — {status}")

    weekly_lines = []
    for code, title, desc, metric, target, base_rew in WEEKLY_QUESTS:
        cur = q[f"w_{metric}"]
        reward = base_rew * mult
        claimed = code in q["w_claimed"]
        if claimed:
            status = "✅ Получено"
        elif cur >= target:
            status = f"🎁 Готово! (<b>+{fmt_num(reward)} 💵</b>)"
            kb_rows.append([InlineKeyboardButton(text=f"🎁 Забрать: {title} (+{fmt_num(reward)} 💵)", callback_data=f"qst|{code}|{uid}")])
        else:
            status = f"⏳ <b>{cur} / {target}</b> · Награда: <b>{fmt_num(reward)} 💵</b>"
        weekly_lines.append(f"• <b>{title}</b> ({desc}) — {status}")

    kb_rows.append([InlineKeyboardButton(text="🔄 Обновить прогресс", callback_data=f"qst|refresh|{uid}")])

    text = (
        f"📜 <b>КВЕСТЫ И ЗАДАНИЯ (Множитель престижа: ×{mult})</b>\n\n"
        f"📅 <b>Ежедневные задания (сброс в 00:00):</b>\n"
        f"<blockquote>" + "\n".join(daily_lines) + "</blockquote>\n\n"
        f"🗓 <b>Еженедельные задания (сброс в ПН):</b>\n"
        f"<blockquote>" + "\n".join(weekly_lines) + "</blockquote>"
    )
    return text, InlineKeyboardMarkup(inline_keyboard=kb_rows)

@dp.message(Command("quests", "квесты"))
@dp.message(F.text.lower().in_({"квесты", "задания", "📜 квесты"}))
async def cmd_quests(m: Message):
    text, kb = render_quests_menu(m.from_user.id)
    await m.answer(text, reply_markup=kb, parse_mode="HTML")

@dp.callback_query(F.data.startswith("qst|"))
async def cb_quests(c: CallbackQuery):
    _, code, owner_str = c.data.split("|")
    uid = int(owner_str)
    if c.from_user.id != uid:
        return await c.answer("Это не твои квесты ❌", show_alert=True)

    if code == "refresh":
        text, kb = render_quests_menu(uid)
        try:
            await c.message.edit_text(text, reply_markup=kb, parse_mode="HTML")
        except Exception:
            pass
        return await c.answer("🔄 Прогресс обновлён!")

    async with get_user_lock(uid):
        q = get_quest_row(uid)
        p_lvl, _, _, _ = get_prestige_info(uid)
        mult = 1 + max(0, p_lvl)

        all_quests = [(True, item) for item in DAILY_QUESTS] + [(False, item) for item in WEEKLY_QUESTS]
        found = next(((is_d, item) for is_d, item in all_quests if item[0] == code), None)
        if not found:
            return await c.answer("Квест не найден ❌", show_alert=True)

        is_daily, (q_code, title, _, metric, target, base_rew) = found
        claimed_set = q["d_claimed"] if is_daily else q["w_claimed"]
        cur_val = q[f"d_{metric}"] if is_daily else q[f"w_{metric}"]

        if q_code in claimed_set:
            return await c.answer("Награда за этот квест уже получена ✅", show_alert=True)
        if cur_val < target:
            return await c.answer(f"Квест ещё не выполнен ({cur_val}/{target}) ⏳", show_alert=True)

        reward = base_rew * mult
        claimed_set.add(q_code)
        col_name = "d_claimed" if is_daily else "w_claimed"
        db.execute(
            f"UPDATE user_quests SET {col_name} = %s WHERE uid = %s",
            (",".join(sorted(claimed_set)), uid),
        )

        chat = c.message.chat.id
        setbal(chat, uid, row(chat, uid)[0] + reward)
        await c.answer(f"🎉 Награда за «{title}» получена: +{fmt_num(reward)} 💵!", show_alert=True)

        text, kb = render_quests_menu(uid)
        try:
            await c.message.edit_text(text, reply_markup=kb, parse_mode="HTML")
        except Exception:
            pass

# ------------------- МАГАЗИН (Часть 1: Меню и навигация) -------------------
def shop_main_kb(uid: int) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="📦 Кейсы с титулами (для Топа)", callback_data=f"shp|cases|{uid}")],
        [InlineKeyboardButton(text="🎖 Звания (для Профиля)", callback_data=f"shp|ranks|{uid}")],
        [InlineKeyboardButton(text="💸 Лимит переводов", callback_data=f"shp|limit|{uid}")],
        [InlineKeyboardButton(text="⭐ Перерождение (Престиж)", callback_data=f"shp|prestige|{uid}")],
    ])

def shop_main_text(chat: int, uid: int) -> str:
    bal = row(chat, uid)[0]
    title, rank, extra_lim = get_shop_profile(uid)
    p_lvl, p_pts, _, _ = get_prestige_info(uid)
    cur_title = format_title_html(title) if title else "<b>Нет</b>"
    cur_rank = format_title_html(rank) if rank else "<b>Нет</b>"
    cur_limit = DAILY_TRANSFER_LIMIT + extra_lim
    return (
        f"🛒 <b>МАГАЗИН ИГРОВОГО КЛУБА</b>\n"
        f"<blockquote>"
        f"💵 Твой баланс: <b>{fmt_num(bal)} 💵</b>\n"
        f"⭐ Перерождение: <b>{p_lvl} ур.</b> (Очков престижа: <b>{p_pts} ⭐</b>)\n"
        f"🏷 Титул (в топе): {cur_title}\n"
        f"🎖 Звание (в профиле): {cur_rank}\n"
        f"💸 Дневной лимит переводов: <b>{cur_limit} переводов</b>"
        f"</blockquote>\n"
        f"👇 Выбери раздел магазина:"
    )

@dp.message(Command("shop", "магазин"))
@dp.message(F.text.lower().in_({"магазин", "🛒 магазин"}))
async def cmd_shop(m: Message):
    await m.answer(
        shop_main_text(m.chat.id, m.from_user.id),
        reply_markup=shop_main_kb(m.from_user.id),
        parse_mode="HTML",
    )

@dp.callback_query(F.data.startswith("shp|"))
async def cb_shop_nav(c: CallbackQuery):
    _, section, owner_str = c.data.split("|")
    uid = int(owner_str)
    if c.from_user.id != uid:
        return await c.answer("Это не твоё меню магазина ❌", show_alert=True)

    chat = c.message.chat.id
    bal = row(chat, uid)[0]

    if section == "main":
        await c.message.edit_text(shop_main_text(chat, uid), reply_markup=shop_main_kb(uid), parse_mode="HTML")

    elif section == "cases":
        cur_title, _, _ = get_shop_profile(uid)
        saved_title, _ = get_saved_cosmetics(uid)
        rows_kb = [
            [InlineKeyboardButton(text=f"📦 Обычный кейс ({fmt_num(CASE_STD_PRICE)} 💵)", callback_data=f"shpb|case_std|{uid}")],
            [InlineKeyboardButton(text=f"🌌 Элитный кейс ({fmt_num(CASE_ELITE_PRICE)} 💵)", callback_data=f"shpb|case_elite|{uid}")],
        ]
        if cur_title:
            rows_kb.append([InlineKeyboardButton(text="🗑 Снять текущий титул", callback_data=f"shpb|unequip_title|{uid}")])
        elif saved_title:
            rows_kb.append([InlineKeyboardButton(text=f"✅ Надеть {saved_title}", callback_data=f"shpb|equip_title|{uid}")])
        rows_kb.append([InlineKeyboardButton(text="⬅️ Назад", callback_data=f"shp|main|{uid}")])
        kb = InlineKeyboardMarkup(inline_keyboard=rows_kb)

        text = (
            f"📦 <b>МАГАЗИН · КЕЙСЫ С ТИТУЛАМИ</b>\n"
            f"<blockquote>"
            f"🎨 <i>Редкость: 🟦 Базовый · 🟩 Редкий · 🟪 Эпический · 🟥 Мифический · 🟨 Золотой</i>\n"
            f"🏆 <i>Выбитый титул отображается рядом с именем в Топе!</i>\n\n"
            f"📦 <b>Обычный кейс</b> — {fmt_num(CASE_STD_PRICE)} 💵\n"
            f"• 🟦 🎲 Везунчик (15%)\n"
            f"• 🟩 💰 Богач (10%)\n"
            f"• 🟪 🔥 Фартовый (5%)\n"
            f"• 🟥 <code>👑 Легенда клуба</code> (1%)\n"
            f"• 💵 От 50 000 до 875 000 💵 (69%)\n\n"
            f"🌌 <b>Элитный кейс</b> — {fmt_num(CASE_ELITE_PRICE)} 💵\n"
            f"• 🟩 ⚡ Повелитель удачи (15%)\n"
            f"• 🟪 🔱 Император (10%)\n"
            f"• 🟥 <code>🌌 Миллиардер Галактики</code> (5%)\n"
            f"• 🟨 <code>🐉 Бог Казино</code> (1%)\n"
            f"• 💵 От 10 000 000 до 175 000 000 💵 (69%)"
            f"</blockquote>\n"
            f"💵 Баланс: <b>{fmt_num(bal)} 💵</b>"
        )
        await c.message.edit_text(text, reply_markup=kb, parse_mode="HTML")

    elif section == "ranks":
        _, cur_rank, _ = get_shop_profile(uid)
        _, saved_rank = get_saved_cosmetics(uid)
        rows_kb = []
        lines = []
        for code, (label, price) in SHOP_RANKS.items():
            lines.append(f"• {format_title_html(label)} — {fmt_num(price)} 💵")
            rows_kb.append([InlineKeyboardButton(text=f"Купить {label}", callback_data=f"shpb|rank_{code}|{uid}")])
        if cur_rank:
            rows_kb.append([InlineKeyboardButton(text="🗑 Снять текущее звание", callback_data=f"shpb|unequip_rank|{uid}")])
        elif saved_rank:
            rows_kb.append([InlineKeyboardButton(text=f"✅ Надеть {saved_rank}", callback_data=f"shpb|equip_rank|{uid}")])
        rows_kb.append([InlineKeyboardButton(text="⬅️ Назад", callback_data=f"shp|main|{uid}")])
        text = (
            f"🎖 <b>МАГАЗИН · ЗВАНИЯ</b>\n"
            f"<blockquote>"
            + "\n".join(lines)
            + f"\n\n<i>Купленное звание отображается в твоём профиле (по команде б)!</i>"
            f"</blockquote>\n"
            f"💵 Баланс: <b>{fmt_num(bal)} 💵</b>"
        )
        await c.message.edit_text(text, reply_markup=InlineKeyboardMarkup(inline_keyboard=rows_kb), parse_mode="HTML")

    elif section == "limit":
        _, _, extra = get_shop_profile(uid)
        cur_lim = DAILY_TRANSFER_LIMIT + extra
        price = get_limit_upgrade_price(extra)
        level = max(0, int(extra) // LIMIT_UPGRADE_STEP)
        kb = InlineKeyboardMarkup(inline_keyboard=[
            [InlineKeyboardButton(text=f"➕ Расширить +{LIMIT_UPGRADE_STEP} перевод ({fmt_num(price)} 💵)", callback_data=f"shpb|lim|{uid}")],
            [InlineKeyboardButton(text="⬅️ Назад", callback_data=f"shp|main|{uid}")],
        ])
        text = (
            f"💸 <b>МАГАЗИН · ЛИМИТ ПЕРЕВОДОВ</b>\n"
            f"<blockquote>"
            f"📊 Текущий лимит: <b>{cur_lim} переводов / день</b>\n"
            f"🔢 Куплено улучшений: <b>{level}</b>\n"
            f"⬆️ Следующее улучшение: <b>+{LIMIT_UPGRADE_STEP} перевод</b> навсегда\n"
            f"🏷 Цена улучшения: <b>{fmt_num(price)} 💵</b> <i>(цена ×2 после каждой покупки)</i>"
            f"</blockquote>\n"
            f"💵 Баланс: <b>{fmt_num(bal)} 💵</b>"
        )
        await c.message.edit_text(text, reply_markup=kb, parse_mode="HTML")

    elif section == "prestige":
        p_lvl, p_pts, p_luck, p_bonus = get_prestige_info(uid)
        cur_price = get_prestige_price(p_lvl)
        next_cap = fmt_num(PRESTIGE_PRICE * (2 ** (p_lvl + 1)))
        rows_kb = [
            [InlineKeyboardButton(text=f"🔄 Переродиться ({fmt_num(cur_price)} 💵)", callback_data=f"shpb|rebirth|{uid}")],
        ]
        if p_luck < 5:
            rows_kb.append([InlineKeyboardButton(text=f"🍀 Удача перерождения ({p_luck}/5) · 1 ⭐", callback_data=f"shpb|p_luck|{uid}")])
        rows_kb.append([InlineKeyboardButton(text=f"🎁 +2M к бонусу ({p_bonus} ур.) · 1 ⭐", callback_data=f"shpb|p_bonus|{uid}")])
        rows_kb.append([InlineKeyboardButton(text="🌟 Титул «Повелитель Вселенной» · 2 ⭐", callback_data=f"shpb|p_title|{uid}")])
        rows_kb.append([InlineKeyboardButton(text="💠 Звание «Бессмертный» · 3 ⭐", callback_data=f"shpb|p_rank|{uid}")])
        rows_kb.append([InlineKeyboardButton(text="⬅️ Назад", callback_data=f"shp|main|{uid}")])

        text = (
            f"⭐ <b>ПЕРЕРОЖДЕНИЕ И МАГАЗИН ПРЕСТИЖА</b>\n"
            f"<blockquote>"
            f"🔄 Уровень перерождения: <b>{p_lvl}</b> (потолок поднимется до <b>{next_cap} 💵</b>)\n"
            f"⭐ Доступно очков престижа: <b>{p_pts} ⭐</b>\n\n"
            f"<i>При перерождении сбрасываются <b>баланс</b>, <b>обычная удача</b> (до 0%) и <b>купленный лимит переводов</b> (до 10/день). "
            f"Титулы, звания и бонусы за ⭐ остаются навсегда!</i>"
            f"</blockquote>\n"
            f"💵 Твой баланс: <b>{fmt_num(bal)} 💵</b>"
        )
        await c.message.edit_text(text, reply_markup=InlineKeyboardMarkup(inline_keyboard=rows_kb), parse_mode="HTML")

    await c.answer()

# ------------------- ТОП -------------------
def top_kb(mode: str) -> InlineKeyboardMarkup:
    if mode == "chat":
        btn = InlineKeyboardButton(text="🌍 Показать топ мира", callback_data="top|world")
    else:
        btn = InlineKeyboardButton(text="🏆 Показать топ чата", callback_data="top|chat")
    return InlineKeyboardMarkup(inline_keyboard=[[btn]])

async def build_top_text(chat_id: int, mode: str) -> str:
    medals = ["🥇", "🥈", "🥉", "4️⃣", "5️⃣", "6️⃣", "7️⃣", "8️⃣", "9️⃣", "🔟"]
    if mode == "world":
        title = "🌍 <b>ТОП МИРА · ВСЕ ЧАТЫ БОТА</b>"
        r = db.execute(
            "SELECT uid, bal FROM users WHERE chat=? ORDER BY bal DESC LIMIT 10",
            (GLOBAL_CHAT,),
        ).fetchall()
    else:
        title = "🏆 <b>ТОП БОГАЧЕЙ ЧАТА</b>"
        r = db.execute(
            """SELECT u.uid, u.bal FROM users u
               JOIN chat_members cm ON u.uid = cm.uid
               WHERE u.chat=? AND cm.chat=?
               ORDER BY u.bal DESC LIMIT 10""",
            (GLOBAL_CHAT, chat_id),
        ).fetchall()

    if not r:
        return f"{title}\n<blockquote>Пока пусто. Сделай первую ставку!</blockquote>"

    rows_txt = []
    for i, (uid, bal) in enumerate(r):
        r_name = db.execute("SELECT first_name FROM user_names WHERE uid=?", (uid,)).fetchone()
        name = (r_name[0] if r_name and r_name[0] else None) or "Игрок"

        if name == "Игрок":
            try:
                if mode == "chat":
                    u_obj = (await bot.get_chat_member(chat_id, uid)).user
                else:
                    u_obj = await bot.get_chat(uid)
                if u_obj and u_obj.first_name:
                    name = u_obj.first_name
                    track_user_info(u_obj)
            except Exception:
                pass

        u_title, _, _ = get_shop_profile(uid)
        p_lvl, _, _, _ = get_prestige_info(uid)
        p_badge = f" <b>[⭐{p_lvl}]</b>" if p_lvl > 0 else ""
        badge = f" [{format_title_html(u_title)}]" if u_title else ""
        rows_txt.append(f"{medals[i]} {html.escape(name)}{p_badge}{badge} — <b>{fmt_num(bal)} 💵</b>")

    return f"{title}\n<blockquote>" + "\n".join(rows_txt) + "</blockquote>"

@dp.message(Command("top", "топ"))
@dp.message(F.text.lower().in_({"топ", "🏆 топ", "топ чата"}))
async def cmd_top(m: Message):
    track_chat_user(m.chat.id, m.from_user.id)
    text = await build_top_text(m.chat.id, "chat")
    await m.answer(text, reply_markup=top_kb("chat"), parse_mode="HTML")

@dp.message(F.text.lower().in_({"топ мира", "мировой топ", "🌍 топ мира"}))
async def cmd_top_world(m: Message):
    track_chat_user(m.chat.id, m.from_user.id)
    text = await build_top_text(m.chat.id, "world")
    await m.answer(text, reply_markup=top_kb("world"), parse_mode="HTML")

@dp.callback_query(F.data.startswith("top|"))
async def cb_top_switch(c: CallbackQuery):
    mode = c.data.split("|")[1]
    text = await build_top_text(c.message.chat.id, mode)
    try:
        await c.message.edit_text(text, reply_markup=top_kb(mode), parse_mode="HTML")
    except Exception:
        pass
    await c.answer()

# ------------------- МАГАЗИН (Часть 2.1: Перерождение и косметика) -------------------
@dp.callback_query(F.data.startswith("shpb|"))
async def cb_shop_buy(c: CallbackQuery):
    _, item, owner_str = c.data.split("|")
    uid = int(owner_str)
    if c.from_user.id != uid:
        return await c.answer("Это не твоё меню ❌", show_alert=True)

    async with get_user_lock(uid):
        chat = c.message.chat.id
        bal = row(chat, uid)[0]
        inv_t, inv_r = get_inventory(uid)

        # Перерождение и покупки за очки престижа
        if item == "rebirth":
            in_single = any(g["uid"] == uid for g in GAMES.values())
            in_crash = any(uid in l["players"] for l in CRASH_LOBBIES.values())
            in_duel = any(uid in d["players"] and d.get("state") != "ended" for d in DUELS.values())
            in_lottery = any(uid in l["players"] and not l.get("ended") for l in CHAT_LOTTERIES.values())

            if in_single or in_crash or in_duel or in_lottery:
                return await c.answer(
                    "❌ Сначала заверши все активные игры, дуэли, лотереи и дождись конца раунда в Краше!",
                    show_alert=True,
                )

            p_lvl, _, _, _ = get_prestige_info(uid)
            cur_price = get_prestige_price(p_lvl)
            if bal < cur_price:
                return await c.answer(f"Для {p_lvl + 1}-го перерождения нужно {fmt_num(cur_price)} 💵!", show_alert=True)
            setbal(chat, uid, 0)
            set_luck(chat, uid, 1.0)
            add_prestige(uid)
            new_lvl, _, _, _ = get_prestige_info(uid)
            await c.answer(
                f"⭐ Поздравляем! Перерождение {new_lvl} уровня!\n"
                f"Получено +1 ⭐ (Баланс, удача и лимит переводов сброшены, инвентарь сохранён)",
                show_alert=True,
            )
            return await c.message.edit_text(shop_main_text(chat, uid), reply_markup=shop_main_kb(uid), parse_mode="HTML")

        if item == "p_luck":
            _, p_pts, p_luck, _ = get_prestige_info(uid)
            if p_luck >= 5:
                return await c.answer("Достигнут максимальный уровень (5/5)!", show_alert=True)
            if p_pts < 1:
                return await c.answer("Не хватает очков престижа (нужно 1 ⭐)!", show_alert=True)
            spend_prestige_pts(uid, 1, add_luck=1)
            await c.answer("🍀 Несгораемая удача перерождения улучшена (+1.5%)!", show_alert=True)
            return await c.message.edit_text(shop_main_text(chat, uid), reply_markup=shop_main_kb(uid), parse_mode="HTML")

        if item == "p_bonus":
            _, p_pts, _, _ = get_prestige_info(uid)
            if p_pts < 1:
                return await c.answer("Не хватает очков престижа (нужно 1 ⭐)!", show_alert=True)
            spend_prestige_pts(uid, 1, add_bonus=1)
            await c.answer("🎁 Ежедневный бонус навсегда увеличен на +2 000 000 💵!", show_alert=True)
            return await c.message.edit_text(shop_main_text(chat, uid), reply_markup=shop_main_kb(uid), parse_mode="HTML")

        if item == "p_title":
            if "🟨 🌟 Повелитель Вселенной" in inv_t:
                return await c.answer("Этот титул уже есть в твоём инвентаре!", show_alert=True)
            _, p_pts, _, _ = get_prestige_info(uid)
            if p_pts < 2:
                return await c.answer("Не хватает очков престижа (нужно 2 ⭐)!", show_alert=True)
            spend_prestige_pts(uid, 2)
            set_user_title(uid, "🟨 🌟 Повелитель Вселенной", save_to_wardrobe=True)
            await c.answer("🌟 Эксклюзивный титул добавлен в инвентарь и установлен в Топе!", show_alert=True)
            return await c.message.edit_text(shop_main_text(chat, uid), reply_markup=shop_main_kb(uid), parse_mode="HTML")

        if item == "p_rank":
            if "🟨 💠 Бессмертный" in inv_r:
                return await c.answer("Это звание уже есть в твоём инвентаре!", show_alert=True)
            _, p_pts, _, _ = get_prestige_info(uid)
            if p_pts < 3:
                return await c.answer("Не хватает очков престижа (нужно 3 ⭐)!", show_alert=True)
            spend_prestige_pts(uid, 3)
            set_user_rank(uid, "🟨 💠 Бессмертный", save_to_wardrobe=True)
            await c.answer("💠 Эксклюзивное звание добавлено в инвентарь и установлено в Профиле!", show_alert=True)
            return await c.message.edit_text(shop_main_text(chat, uid), reply_markup=shop_main_kb(uid), parse_mode="HTML")

        # Снятие / надевание титула (для Топа)
        if item == "unequip_title":
            cur_title, _, _ = get_shop_profile(uid)
            if not cur_title:
                return await c.answer("У тебя и так не установлен титул!", show_alert=True)
            set_user_title(uid, "", save_to_wardrobe=False)
            await c.answer("🗑 Титул снят! Надеть его обратно можно в Инвентаре.", show_alert=True)
            return await c.message.edit_text(shop_main_text(chat, uid), reply_markup=shop_main_kb(uid), parse_mode="HTML")

        if item == "equip_title":
            saved_title, _ = get_saved_cosmetics(uid)
            if not saved_title:
                return await c.answer("У тебя нет сохранённого титула!", show_alert=True)
            set_user_title(uid, saved_title, save_to_wardrobe=True)
            await c.answer(f"✅ Титул «{saved_title}» снова надет!", show_alert=True)
            return await c.message.edit_text(shop_main_text(chat, uid), reply_markup=shop_main_kb(uid), parse_mode="HTML")

        # Снятие / надевание звания (для Профиля)
        if item == "unequip_rank":
            _, cur_rank, _ = get_shop_profile(uid)
            if not cur_rank:
                return await c.answer("У тебя и так не установлено звание!", show_alert=True)
            set_user_rank(uid, "", save_to_wardrobe=False)
            await c.answer("🗑 Звание снято! Надеть его обратно можно в Инвентаре.", show_alert=True)
            return await c.message.edit_text(shop_main_text(chat, uid), reply_markup=shop_main_kb(uid), parse_mode="HTML")

        if item == "equip_rank":
            _, saved_rank = get_saved_cosmetics(uid)
            if not saved_rank:
                return await c.answer("У тебя нет сохранённого звания!", show_alert=True)
            set_user_rank(uid, saved_rank, save_to_wardrobe=True)
            await c.answer(f"✅ Звание «{saved_rank}» снова надето!", show_alert=True)
            return await c.message.edit_text(shop_main_text(chat, uid), reply_markup=shop_main_kb(uid), parse_mode="HTML")

        # ------------------- МАГАЗИН (Часть 2.2: Лимит, звания и кейсы) -------------------
        # Покупка расширения лимита (цена ×2 после каждой покупки)
        if item == "lim":
            _, _, extra = get_shop_profile(uid)
            price = get_limit_upgrade_price(extra)
            if bal < price:
                return await c.answer(f"Не хватает 💵! Нужно {fmt_num(price)}", show_alert=True)
            setbal(chat, uid, bal - price)
            add_user_extra_limit(uid, LIMIT_UPGRADE_STEP)
            new_extra = extra + LIMIT_UPGRADE_STEP
            next_price = get_limit_upgrade_price(new_extra)
            level = max(0, int(new_extra) // LIMIT_UPGRADE_STEP)

            kb = InlineKeyboardMarkup(inline_keyboard=[
                [InlineKeyboardButton(text=f"➕ Расширить +{LIMIT_UPGRADE_STEP} перевод ({fmt_num(next_price)} 💵)", callback_data=f"shpb|lim|{uid}")],
                [InlineKeyboardButton(text="⬅️ Назад", callback_data=f"shp|main|{uid}")],
            ])
            text = (
                f"💸 <b>МАГАЗИН · ЛИМИТ ПЕРЕВОДОВ</b>\n"
                f"<blockquote>"
                f"📊 Текущий лимит: <b>{DAILY_TRANSFER_LIMIT + new_extra} переводов / день</b>\n"
                f"🔢 Куплено улучшений: <b>{level}</b>\n"
                f"⬆️ Следующее улучшение: <b>+{LIMIT_UPGRADE_STEP} перевод</b> навсегда\n"
                f"🏷 Цена улучшения: <b>{fmt_num(next_price)} 💵</b> <i>(цена ×2 после каждой покупки)</i>"
                f"</blockquote>\n"
                f"💵 Баланс: <b>{fmt_num(row(chat, uid)[0])} 💵</b>"
            )
            await c.answer(f"✅ Лимит увеличен на +{LIMIT_UPGRADE_STEP} перевод в день!", show_alert=True)
            return await c.message.edit_text(text, reply_markup=kb, parse_mode="HTML")

        # Покупка звания (для Профиля)
        if item.startswith("rank_"):
            code = item.replace("rank_", "")
            label, price = SHOP_RANKS[code]
            if label in inv_r:
                return await c.answer("Это звание уже куплено! Надень его в Инвентаре 🎒", show_alert=True)
            if bal < price:
                return await c.answer(f"Не хватает 💵! Нужно {fmt_num(price)}", show_alert=True)
            setbal(chat, uid, bal - price)
            set_user_rank(uid, label, save_to_wardrobe=True)
            await c.answer(f"🎖 Звание «{label}» куплено, добавлено в Инвентарь и установлено в профиль!", show_alert=True)
            return await c.message.edit_text(shop_main_text(chat, uid), reply_markup=shop_main_kb(uid), parse_mode="HTML")

        # Открытие обычного или элитного кейса -> Титул (для Топа)
        if item in ("case_std", "case_elite"):
            is_elite = item == "case_elite"
            price = CASE_ELITE_PRICE if is_elite else CASE_STD_PRICE
            titles_pool = CASE_ELITE_TITLES if is_elite else CASE_STD_TITLES
            case_header = "🌌 ЭЛИТНОГО КЕЙСА" if is_elite else "📦 ОБЫЧНОГО КЕЙСА"

            if bal < price:
                return await c.answer(f"Не хватает 💵! Нужно {fmt_num(price)}", show_alert=True)

            setbal(chat, uid, bal - price)
            add_quest_progress(uid, cases=1)
            roll = random.randint(1, 100)

            won_title = None
            acc = 0
            for t_label, chance in titles_pool:
                acc += chance
                if roll <= acc:
                    won_title = t_label
                    break

            if won_title:
                if won_title in inv_t:
                    comp = price // 2
                    setbal(chat, uid, row(chat, uid)[0] + comp)
                    prize_text = f"♻️ Титул {format_title_html(won_title)} уже есть в инвентаре!\nКомпенсация: <b>+{fmt_num(comp)} 💵</b>"
                else:
                    set_user_title(uid, won_title, save_to_wardrobe=True)
                    prize_text = f"🎉 НОВЫЙ ТИТУЛ ДЛЯ ТОПА:\n{format_title_html(won_title)} (добавлен в Инвентарь и надет!)"
            else:
                if is_elite:
                    win_coins = random.randint(2, 35) * 5_000_000   # От 10 млн до 175 млн
                else:
                    win_coins = random.randint(2, 35) * 25_000      # От 50 тыс. до 875 тыс.
                setbal(chat, uid, row(chat, uid)[0] + win_coins)
                prize_text = f"💵 <b>+{fmt_num(win_coins)} 💵</b>"

            kb = InlineKeyboardMarkup(inline_keyboard=[
                [InlineKeyboardButton(text="🔄 Открыть ещё раз", callback_data=f"shpb|{item}|{uid}")],
                [InlineKeyboardButton(text="⬅️ В магазин", callback_data=f"shp|main|{uid}")],
            ])
            await c.answer("📦 Кейс открыт!")
            return await c.message.edit_text(
                f"🎉 <b>РЕЗУЛЬТАТ ОТКРЫТИЯ {case_header}</b>\n"
                f"<blockquote>"
                f"{prize_text}\n\n"
                f"💵 Новый баланс: <b>{fmt_num(row(chat, uid)[0])} 💵</b>"
                f"</blockquote>",
                reply_markup=kb,
                parse_mode="HTML",
            )

# ------------------- ИНВЕНТАРЬ -------------------
def inv_main_kb(uid: int) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="🏷 Мои титулы (для Топа)", callback_data=f"inv|titles|{uid}")],
        [InlineKeyboardButton(text="🎖 Мои звания (для Профиля)", callback_data=f"inv|ranks|{uid}")],
    ])

def inv_main_text(uid: int) -> str:
    cur_title, cur_rank, _ = get_shop_profile(uid)
    inv_t, inv_r = get_inventory(uid)
    t_view = format_title_html(cur_title) if cur_title else "<b>Нет</b>"
    r_view = format_title_html(cur_rank) if cur_rank else "<b>Нет</b>"
    return (
        f"🎒 <b>ИНВЕНТАРЬ КОЛЛЕКЦИИ</b>\n"
        f"<blockquote>"
        f"🏷 Активный титул (в топе): {t_view}\n"
        f"🎖 Активное звание (в профиле): {r_view}\n\n"
        f"📦 Всего титулов в коллекции: <b>{len(inv_t)}</b>\n"
        f"🏅 Всего званий в коллекции: <b>{len(inv_r)}</b>"
        f"</blockquote>\n"
        f"👇 Выбери раздел инвентаря:"
    )

@dp.message(Command("inv", "inventory"))
@dp.message(F.text.lower().in_({"инвентарь", "инв", "🎒 инвентарь"}))
async def cmd_inventory(m: Message):
    uid = m.from_user.id
    inv_t, inv_r = get_inventory(uid)
    if not inv_t and not inv_r:
        return await m.answer(
            "🎒 <b>ТВОЙ ИНВЕНТАРЬ ПУСТ</b>\n"
            "<blockquote>У тебя пока нет ни одного титула или звания.\n"
            "Выбей титул в кейсах или купи звание в <code>магазин</code>!</blockquote>",
            parse_mode="HTML",
        )
    await m.answer(inv_main_text(uid), reply_markup=inv_main_kb(uid), parse_mode="HTML")

@dp.callback_query(F.data.startswith("inv|"))
async def cb_inventory(c: CallbackQuery):
    _, action, owner_str = c.data.split("|")
    uid = int(owner_str)
    if c.from_user.id != uid:
        return await c.answer("Это не твой инвентарь ❌", show_alert=True)

    cur_title, cur_rank, _ = get_shop_profile(uid)
    inv_t, inv_r = get_inventory(uid)

    if action == "main":
        await c.message.edit_text(inv_main_text(uid), reply_markup=inv_main_kb(uid), parse_mode="HTML")

    elif action == "titles":
        if not inv_t:
            kb = InlineKeyboardMarkup(inline_keyboard=[
                [InlineKeyboardButton(text="⬅️ Назад", callback_data=f"inv|main|{uid}")]
            ])
            return await c.message.edit_text(
                "🏷 <b>МОИ ТИТУЛЫ</b>\n<blockquote>У тебя пока нет ни одного титула. Открой кейсы в магазине!</blockquote>",
                reply_markup=kb,
                parse_mode="HTML",
            )
        rows_kb = []
        for idx, t_item in enumerate(inv_t):
            mark = "✅ " if t_item == cur_title else "🏷 "
            rows_kb.append([InlineKeyboardButton(text=f"{mark}{t_item}", callback_data=f"inv|sett_{idx}|{uid}")])
        if cur_title:
            rows_kb.append([InlineKeyboardButton(text="🗑 Снять текущий титул", callback_data=f"inv|clrt|{uid}")])
        rows_kb.append([InlineKeyboardButton(text="⬅️ Назад", callback_data=f"inv|main|{uid}")])
        await c.message.edit_text(
            f"🏷 <b>МОИ ТИТУЛЫ (ОТОБРАЖАЮТСЯ В ТОПЕ)</b>\n"
            f"<blockquote>Активный: {format_title_html(cur_title) if cur_title else '<b>Нет</b>'}</blockquote>\n"
            f"👇 Нажми на титул, чтобы надеть:",
            reply_markup=InlineKeyboardMarkup(inline_keyboard=rows_kb),
            parse_mode="HTML",
        )

    elif action == "ranks":
        if not inv_r:
            kb = InlineKeyboardMarkup(inline_keyboard=[
                [InlineKeyboardButton(text="⬅️ Назад", callback_data=f"inv|main|{uid}")]
            ])
            return await c.message.edit_text(
                "🎖 <b>МОИ ЗВАНИЯ</b>\n<blockquote>У тебя пока нет ни одного звания. Купи их в магазине!</blockquote>",
                reply_markup=kb,
                parse_mode="HTML",
            )
        rows_kb = []
        for idx, r_item in enumerate(inv_r):
            mark = "✅ " if r_item == cur_rank else "🎖 "
            rows_kb.append([InlineKeyboardButton(text=f"{mark}{r_item}", callback_data=f"inv|setr_{idx}|{uid}")])
        if cur_rank:
            rows_kb.append([InlineKeyboardButton(text="🗑 Снять текущее звание", callback_data=f"inv|clrr|{uid}")])
        rows_kb.append([InlineKeyboardButton(text="⬅️ Назад", callback_data=f"inv|main|{uid}")])
        await c.message.edit_text(
            f"🎖 <b>МОИ ЗВАНИЯ (ОТОБРАЖАЮТСЯ В ПРОФИЛЕ)</b>\n"
            f"<blockquote>Активное: {format_title_html(cur_rank) if cur_rank else '<b>Нет</b>'}</blockquote>\n"
            f"👇 Нажми на звание, чтобы надеть:",
            reply_markup=InlineKeyboardMarkup(inline_keyboard=rows_kb),
            parse_mode="HTML",
        )

    elif action.startswith("sett_"):
        idx = int(action.split("_")[1])
        if 0 <= idx < len(inv_t):
            chosen = inv_t[idx]
            set_user_title(uid, chosen, save_to_wardrobe=True)
            await c.answer(f"✅ Титул «{chosen}» надет!", show_alert=True)
        await c.message.edit_text(inv_main_text(uid), reply_markup=inv_main_kb(uid), parse_mode="HTML")

    elif action == "clrt":
        set_user_title(uid, "", save_to_wardrobe=False)
        await c.answer("🗑 Титул снят!", show_alert=True)
        await c.message.edit_text(inv_main_text(uid), reply_markup=inv_main_kb(uid), parse_mode="HTML")

    elif action.startswith("setr_"):
        idx = int(action.split("_")[1])
        if 0 <= idx < len(inv_r):
            chosen = inv_r[idx]
            set_user_rank(uid, chosen, save_to_wardrobe=True)
            await c.answer(f"✅ Звание «{chosen}» надето!", show_alert=True)
        await c.message.edit_text(inv_main_text(uid), reply_markup=inv_main_kb(uid), parse_mode="HTML")

    elif action == "clrr":
        set_user_rank(uid, "", save_to_wardrobe=False)
        await c.answer("🗑 Звание снято!", show_alert=True)
        await c.message.edit_text(inv_main_text(uid), reply_markup=inv_main_kb(uid), parse_mode="HTML")

    await c.answer()

# ---------------- МИНЫ ----------------
def get_mine_mult(mines: int, opened: int) -> float:
    if opened <= 0:
        return 1.0
    res = 1.0
    for k in range(opened):
        res *= (25 - k) / max(1, (25 - mines - k))
    return round(res * 0.97, 2)

def mines_kb(gid, g):
    kb = []
    for r in range(5):
        line = []
        for c in range(5):
            i = r * 5 + c
            if i in g["opened"]:
                t = "💣" if g["board"][i] == -1 else "🟩"
            else:
                t = "⬜"
            line.append(InlineKeyboardButton(text=t, callback_data=f"mn|{gid}|{i}"))
        kb.append(line)
    potential = calc_win(g["bet"], g["mult"])
    kb.append([InlineKeyboardButton(text=f"💰 Забрать {fmt_num(potential)} 💵", callback_data=f"mnc|{gid}")])
    return InlineKeyboardMarkup(inline_keyboard=kb)

def render_mines(g: dict) -> str:
    potential = calc_win(g["bet"], g["mult"])
    uname = html.escape(g.get("name", "Игрок"))
    return (
        f"💣 <b>MINES · {uname} · ПОЛЕ 5×5 ({g['mines']} мин)</b>\n"
        f"<blockquote>"
        f"💵 Ставка: <b>{fmt_num(g['bet'])} 💵</b>\n"
        f"💎 Открыто клеток: <b>{len(g['opened'])} / {25 - g['mines']}</b>\n"
        f"📈 Множитель: <code>x{g['mult']:.2f}</code> · Приз: <b>{fmt_num(potential)} 💵</b>"
        f"</blockquote>"
    )

@dp.message(F.text.regexp(r"(?i)^мины\s+(\d+)(?:\s+(\d+))?$"))
async def cmd_mines(m: Message):
    parts = m.text.split()
    bet = safe_parse_int(parts[1])
    mines = safe_parse_int(parts[2], max_len=4) if len(parts) > 2 else 3
    if mines is None or not 1 <= mines <= 20:
        return await m.answer("❌ Количество мин должно быть от <b>1</b> до <b>20</b> (например: <code>мины 1000 5</code>).", parse_mode="HTML")

    async with get_user_lock(m.from_user.id):
        if not await check_bet(m, bet):
            return
        board = [-1] * mines + [0] * (25 - mines)
        random.shuffle(board)
        gid = new_game(m.chat.id, m.from_user.id, "mines", bet,
                       name=m.from_user.first_name or "Игрок",
                       board=board, opened=set(), mult=1.0, mines=mines, locked=False)
        g = GAMES[gid]
        spend(m, bet)

    await m.answer(render_mines(g), reply_markup=mines_kb(gid, g), parse_mode="HTML")

@dp.callback_query(F.data.startswith("mn|"))
async def cb_mines(c: CallbackQuery):
    parts = c.data.split("|")
    gid, idx = parts[1], int(parts[2])
    g = GAMES.get(gid)
    if not g:
        return await c.answer("Игра устарела, начни новую ⏳", show_alert=True)
    if g["uid"] != c.from_user.id:
        return await c.answer("Это не твоя игра ❌", show_alert=True)
    if g.get("locked"):
        return await c.answer("Подожди, ход обрабатывается ⏳")
    if idx in g["opened"]:
        return await c.answer("Эта клетка уже открыта.")

    uname = html.escape(g.get("name", "Игрок"))
    g["locked"] = True
    try:
        if g["board"][idx] == -1 and lucky_roll(g["chat"], g["uid"], False):
            safe_cells = [i for i in range(25) if i not in g["opened"] and g["board"][i] == 0]
            if len(safe_cells) >= 1:
                swap = random.choice(safe_cells)
                g["board"][idx], g["board"][swap] = 0, -1

        g["opened"].add(idx)

        if g["board"][idx] == -1:
            GAMES.pop(gid, None)
            lose(g)
            await c.answer("💣 Ой-ой...")
            try:
                await c.message.edit_text(f"💣 <b>{uname} · Фитиль горит... 3... 2... 1...</b>", parse_mode="HTML")
            except Exception:
                pass
            boom_msg = await c.message.answer("💥")
            await asyncio.sleep(2.0)
            try:
                await boom_msg.delete()
            except Exception:
                pass

            grid = []
            for r in range(5):
                row_str = ""
                for col in range(5):
                    cell = r * 5 + col
                    if cell == idx:
                        row_str += "💥"
                    elif g["board"][cell] == -1:
                        row_str += "💣"
                    elif cell in g["opened"]:
                        row_str += "🟩"
                    else:
                        row_str += "⬜"
                grid.append(row_str)

            return await c.message.edit_text(
                f"💥 <b>MINES · {uname} · ПОДРЫВ НА МИНЕ!</b>\n"
                f"<blockquote>"
                + "\n".join(grid)
                + f"\n\n💣 Мин на поле: <b>{g['mines']}</b>\n"
                f"❌ Ставка <b>{fmt_num(g['bet'])} 💵</b> сгорела."
                f"</blockquote>",
                parse_mode="HTML",
            )

        g["mult"] = get_mine_mult(g["mines"], len(g["opened"]))
        if len(g["opened"]) == 25 - g["mines"]:
            GAMES.pop(gid, None)
            amount = win(g, g["mult"])
            return await c.message.edit_text(
                f"🎉 <b>MINES · {uname} · ВСЕ КЛЕТКИ ЧИСТЫЕ!</b>\n"
                f"<blockquote>"
                f"💣 Мин на поле: <b>{g['mines']}</b> · Множитель: <code>x{g['mult']:.2f}</code>\n"
                f"🏆 Выигрыш: <b>{win_text(g['chat'], g['uid'], amount)}</b>"
                f"</blockquote>",
                parse_mode="HTML",
            )

        await c.message.edit_text(render_mines(g), reply_markup=mines_kb(gid, g), parse_mode="HTML")
        await c.answer()
    finally:
        if gid in GAMES:
            GAMES[gid]["locked"] = False

@dp.callback_query(F.data.startswith("mnc|"))
async def cb_mines_cash(c: CallbackQuery):
    gid = c.data.split("|")[1]
    g = GAMES.get(gid)
    if not g:
        return await c.answer("Игра устарела ⏳", show_alert=True)
    if g["uid"] != c.from_user.id:
        return await c.answer("Это не твоя игра ❌", show_alert=True)
    if g.get("locked"):
        return await c.answer("Подожди, ход обрабатывается ⏳")
    if not g["opened"]:
        return await c.answer("Открой хотя бы одну клетку!", show_alert=True)

    # Удаляем игру ДО начисления денег — защита от двойного клика
    g = GAMES.pop(gid, None)
    if not g:
        return await c.answer("Выигрыш уже забран!", show_alert=True)

    uname = html.escape(g.get("name", "Игрок"))
    amount = win(g, g["mult"])
    await c.message.edit_text(
        f"💰 <b>MINES · {uname} · ВЫИГРЫШ ЗАБРАН!</b>\n"
        f"<blockquote>"
        f"💣 Мин: <b>{g['mines']}</b> · Открыто: <b>{len(g['opened'])}</b>\n"
        f"📈 Финальный множитель: <code>x{g['mult']:.2f}</code>\n"
        f"💵 Забрал: <b>{win_text(g['chat'], g['uid'], amount)}</b>"
        f"</blockquote>",
        parse_mode="HTML",
    )
    await c.answer()

# ---------------- ДЖОКЕР ----------------
MAX_JOKER_LEVEL = 6  # Максимум 6 шагов: x2 -> x4 -> x8 -> x16 -> x32 -> x64

def joker_kb(gid, g):
    row_btns = [
        InlineKeyboardButton(text=f"❓ {r + 1}", callback_data=f"jk|{gid}|{r}")
        for r in range(3)
    ]
    kb = [row_btns]
    if g["level"] > 1:
        potential = calc_win(g["bet"], g["mult"])
        kb.append([InlineKeyboardButton(text=f"💰 Забрать {fmt_num(potential)} 💵", callback_data=f"jkc|{gid}")])
    return InlineKeyboardMarkup(inline_keyboard=kb)

def joker_step_win(chat: int, uid: int, guessed: bool, level: int) -> bool:
    if is_admin(uid) and get_luck(chat, uid) >= 999.0:
        return True

    bal = row(chat, uid)[0]
    p_lvl, _, p_luck_lvl, _ = get_prestige_info(uid)
    soft_cap = PRESTIGE_PRICE * (2 ** max(0, p_lvl))
    progress = bal / soft_cap

    # 1. Если игрок реально угадал карту (шанс 33.3%)
    if guessed:
        if is_admin(uid):
            return True
        if progress >= 0.70 or level >= 3:
            if not lucky_roll(chat, uid, True):
                return False
        return True

    # 2. Если игрок НЕ угадал — минимальный шанс спасения только от купленной удачи и престижа
    luck_bonus = get_luck_bonus_pct(get_luck(chat, uid)) / 100.0
    shop_bonus = min(0.075, p_luck_lvl * 0.015)
    save_chance = (luck_bonus * 0.4) + (shop_bonus * 0.5)

    if level >= 3 or progress >= 0.70:
        save_chance *= 0.3

    return random.random() < save_chance

@dp.message(F.text.regexp(r"(?i)^джокер\s+(\d+)$"))
async def cmd_joker(m: Message):
    bet = safe_parse_int(m.text.split()[1])
    async with get_user_lock(m.from_user.id):
        if not await check_bet(m, bet):
            return
        joker_row = random.randint(0, 2)
        name = m.from_user.first_name or "Игрок"
        gid = new_game(m.chat.id, m.from_user.id, "joker", bet,
                       name=name, level=1, mult=1.0, joker_row=joker_row, locked=False)
        g = GAMES[gid]
        spend(m, bet)

    potential = calc_win(bet, 1.0)
    await m.answer(
        f"🃏 <b>JOKER · {html.escape(name)} · УРОВЕНЬ 1 / {MAX_JOKER_LEVEL}</b>\n"
        f"<blockquote>"
        f"💵 Ставка: <b>{fmt_num(bet)} 💵</b>\n"
        f"📈 Множитель: <code>x1.00</code> · Приз: <b>{fmt_num(potential)} 💵</b>\n"
        f"💡 В 1 из 3 карт спрятан Джокер — угадай её (<code>x2 → x4 → x8 → ... → x64</code>)!"
        f"</blockquote>",
        reply_markup=joker_kb(gid, g),
        parse_mode="HTML",
    )

@dp.callback_query(F.data.startswith("jk|"))
async def cb_joker(c: CallbackQuery):
    parts = c.data.split("|")
    gid, r = parts[1], int(parts[2])
    g = GAMES.get(gid)
    if not g:
        return await c.answer("Игра устарела, начни новую ⏳", show_alert=True)
    if g["uid"] != c.from_user.id:
        return await c.answer("Это не твоя игра ❌", show_alert=True)
    if g.get("locked"):
        return await c.answer("Подожди, ход обрабатывается ⏳")

    name = html.escape(g.get("name", "Игрок"))
    g["locked"] = True
    try:
        guessed = (r == g["joker_row"])
        won_step = joker_step_win(g["chat"], g["uid"], guessed, g["level"])

        if won_step:
            g["joker_row"] = r
        elif guessed:
            other_rows = [i for i in range(3) if i != r]
            g["joker_row"] = random.choice(other_rows)

        if not won_step:
            GAMES.pop(gid, None)
            lose(g)
            await c.answer("💀")
            try:
                await c.message.edit_text("💀")
            except Exception:
                pass
            skull_msg = await c.message.answer("💀")
            await asyncio.sleep(2.0)
            try:
                await skull_msg.delete()
            except Exception:
                pass

            cards_line = []
            for idx_col in range(3):
                mark = "🃏" if idx_col == g["joker_row"] else "💀"
                hit = "⬅️" if idx_col == r else ""
                cards_line.append(f"[{idx_col + 1}: {mark}{hit}]")

            return await c.message.edit_text(
                f"💀 <b>JOKER · {name} · ПОПАЛСЯ ЧЕРЕП (Уровень {g['level']})!</b>\n"
                f"<blockquote>"
                f"Расклад: <b>{'  '.join(cards_line)}</b>\n\n"
                f"❌ Ставка <b>{fmt_num(g['bet'])} 💵</b> сгорела."
                f"</blockquote>",
                parse_mode="HTML",
            )

        g["mult"] *= 2.0

        if g["level"] >= MAX_JOKER_LEVEL:
            GAMES.pop(gid, None)
            amount = win(g, g["mult"])
            await c.answer(f"🔥 МАКСИМУМ x{g['mult']:.0f}!", show_alert=True)
            return await c.message.edit_text(
                f"🏆 <b>JOKER · {name} · ПРОЙДЕНЫ ВСЕ {MAX_JOKER_LEVEL} УРОВНЕЙ!</b>\n"
                f"<blockquote>"
                f"📈 Максимальный множитель: <code>x{g['mult']:.2f}</code>\n"
                f"💵 Забрал: <b>{win_text(g['chat'], g['uid'], amount)}</b>"
                f"</blockquote>",
                parse_mode="HTML",
            )

        g["level"] += 1
        g["joker_row"] = random.randint(0, 2)

        potential = calc_win(g["bet"], g["mult"])
        await c.message.edit_text(
            f"🃏 <b>JOKER · {name} · УРОВЕНЬ {g['level']} / {MAX_JOKER_LEVEL} (ДЖОКЕР НАЙДЕН!)</b>\n"
            f"<blockquote>"
            f"💵 Ставка: <b>{fmt_num(g['bet'])} 💵</b>\n"
            f"📈 Множитель: <code>x{g['mult']:.2f}</code> · Приз: <b>{fmt_num(potential)} 💵</b>\n"
            f"🔄 Карты перемешались! Рискнёшь найти Джокера снова или заберёшь приз?"
            f"</blockquote>",
            reply_markup=joker_kb(gid, g),
            parse_mode="HTML",
        )
        await c.answer(f"✅ Уровень {g['level']}! Множитель x{g['mult']:.2f}")
    finally:
        if gid in GAMES:
            GAMES[gid]["locked"] = False

@dp.callback_query(F.data.startswith("jkc|"))
async def cb_joker_cash(c: CallbackQuery):
    gid = c.data.split("|")[1]
    g = GAMES.get(gid)
    if not g:
        return await c.answer("Игра устарела ⏳", show_alert=True)
    if g["uid"] != c.from_user.id:
        return await c.answer("Это не твоя игра ❌", show_alert=True)
    if g.get("locked"):
        return await c.answer("Подожди, ход обрабатывается ⏳")
    if g["level"] <= 1:
        return await c.answer("Сначала пройди хотя бы 1 уровень!", show_alert=True)

    g = GAMES.pop(gid, None)
    if not g:
        return await c.answer("Выигрыш уже забран!", show_alert=True)

    name = html.escape(g.get("name", "Игрок"))
    amount = win(g, g["mult"])
    await c.message.edit_text(
        f"💰 <b>JOKER · {name} · ВЫИГРЫШ ЗАБРАН!</b>\n"
        f"<blockquote>"
        f"🏆 Пройдено уровней: <b>{g['level'] - 1}</b>\n"
        f"📈 Финальный множитель: <code>x{g['mult']:.2f}</code>\n"
        f"💵 Забрал: <b>{win_text(g['chat'], g['uid'], amount)}</b>"
        f"</blockquote>",
        parse_mode="HTML",
    )
    await c.answer()

# ---------------- КАРТЫ: 21 и БЛЭКДЖЕК ----------------
SUITS = ["♠️", "♥️", "♦️", "♣️"]
RANKS = ["A", "2", "3", "4", "5", "6", "7", "8", "9", "10", "J", "Q", "K"]

def new_deck():
    return [r + s for s in SUITS for r in RANKS]

def card_value(c):
    if c.startswith("A"):
        return 11
    if c[0] in "JQK":
        return 10
    num = ""
    for ch in c:
        if ch.isdigit():
            num += ch
        else:
            break
    return int(num) if num else 10

def total(cards):
    s = sum(card_value(c) for c in cards)
    aces = sum(1 for c in cards if c.startswith("A"))
    while s > 21 and aces:
        s -= 10
        aces -= 1
    return s

def cards_str(cards):
    return "  ".join(f"<code>[{c}]</code>" for c in cards) + f"  ➔  <b>{total(cards)} очков</b>"

def card_kb(gid):
    return InlineKeyboardMarkup(inline_keyboard=[
        [
            InlineKeyboardButton(text="🃏 Ещё", callback_data=f"cd|{gid}"),
            InlineKeyboardButton(text="✋ Хватит", callback_data=f"cs|{gid}"),
        ]
    ])

def format_table(g, reveal_dealer: bool = False) -> str:
    potential = calc_win(g["bet"], 4.0)
    uname = html.escape(g.get("name", "Игрок"))
    dealer_view = (
        cards_str(g["dealer"])
        if reveal_dealer
        else f"<code>[{g['dealer'][0]}]</code>  <code>[❓]</code>  ➔  <b>{card_value(g['dealer'][0])}+ очков</b>"
    )
    return (
        f"🂡 <b>БЛЭКДЖЕК · 21 · {uname}</b>\n"
        f"<blockquote>"
        f"👤 Твои карты:\n{cards_str(g['player'])}\n\n"
        f"🎩 Карты дилера:\n{dealer_view}\n\n"
        f"💵 Ставка: <b>{fmt_num(g['bet'])} 💵</b> · Приз: <b>{fmt_num(potential)} 💵</b> (<code>x4</code>)"
        f"</blockquote>"
    )

def roll_21_outcome(bal: int = 0, p_lvl: int = 0, p_luck_lvl: int = 0, luck_mult: float = 1.0) -> str:
    soft_cap = PRESTIGE_PRICE * (2 ** max(0, p_lvl))
    progress = bal / soft_cap
    shop_bonus = min(0.075, p_luck_lvl * 0.015)
    luck_bonus = get_luck_bonus_pct(luck_mult) / 100.0
    r = random.random()

    if progress < 0.50:
        win_p = 0.45 + shop_bonus + luck_bonus
        draw_p = win_p + 0.12
    elif progress < 0.70:
        win_p = 0.40 + shop_bonus + luck_bonus
        draw_p = win_p + 0.10
    else:
        if bal < 500_000_000_000:
            win_p = 0.35 + shop_bonus + (luck_bonus * 0.6)
            draw_p = win_p + 0.08
        else:
            win_p = 0.35 + shop_bonus + (luck_bonus * 0.4)
            draw_p = win_p + 0.08

    if r < win_p:
        return "win"
    elif r < draw_p:
        return "draw"
    return "lose"

def draw_smart_card(deck: list[str], hand: list[str], want_safe: bool) -> str:
    if not deck:
        deck.extend(new_deck())
        random.shuffle(deck)
    if want_safe:
        safe = [c for c in deck if total(hand + [c]) <= 21]
        if safe:
            strong = [c for c in safe if total(hand + [c]) in (20, 21)]
            if strong and random.random() < 0.12:
                chosen = random.choice(strong)
            else:
                chosen = random.choice(safe)
            deck.remove(chosen)
            return chosen
    return deck.pop()

@dp.message(F.text.regexp(r"(?i)^(21|блэкджек|бж)\s+(\d+)$"))
async def cmd_cards(m: Message):
    bet = safe_parse_int(m.text.split()[1])
    async with get_user_lock(m.from_user.id):
        if not await check_bet(m, bet):
            return
        mode = "bj" if m.text.lower().startswith(("блэкджек", "бж")) else "21"
        bal = row(m.chat.id, m.from_user.id)[0]
        luck_mult = get_luck(m.chat.id, m.from_user.id)
        p_lvl, _, p_luck_lvl, _ = get_prestige_info(m.from_user.id)
        outcome = roll_21_outcome(bal, p_lvl, p_luck_lvl, luck_mult)
        if is_admin(m.from_user.id) and luck_mult >= 999.0:
            outcome = "win"
        deck = new_deck()
        random.shuffle(deck)

        player = [deck.pop(), deck.pop()]
        if total(player) == 21 and outcome == "lose" and random.random() < 0.60:
            deck.append(player.pop())
            random.shuffle(deck)
            non_ten = [c for c in deck if card_value(c) < 10]
            if non_ten:
                c = random.choice(non_ten)
                deck.remove(c)
                player.append(c)

        dealer = [deck.pop()]
        gid = new_game(m.chat.id, m.from_user.id, "cards", bet,
                       name=m.from_user.first_name or "Игрок",
                       deck=deck, player=player, dealer=dealer, mode=mode, outcome=outcome, locked=False)
        g = GAMES[gid]
        spend(m, bet)

    if total(player) == 21:
        amount = win(g, 5.0)
        GAMES.pop(gid, None)
        return await m.answer(
            format_table(g, reveal_dealer=True)
            + f"\n🔥 <b>БЛЭКДЖЕК С РАЗДАЧИ (21)!</b>\n🎉 Забрал <b>{win_text(g['chat'], g['uid'], amount)}</b>",
            parse_mode="HTML",
        )

    await m.answer(format_table(g), reply_markup=card_kb(gid), parse_mode="HTML")

@dp.callback_query(F.data.startswith("cd|"))
async def cb_hit(c: CallbackQuery):
    gid = c.data.split("|")[1]
    g = GAMES.get(gid)
    if not g:
        return await c.answer("Игра устарела, начни новую ⏳", show_alert=True)
    if g["uid"] != c.from_user.id:
        return await c.answer("Это не твоя игра ❌", show_alert=True)
    if g.get("locked"):
        return await c.answer("Подожди, ход обрабатывается ⏳")

    g["locked"] = True
    try:
        want_safe = (g["outcome"] in ("win", "draw") and total(g["player"]) <= 19)
        card = draw_smart_card(g["deck"], g["player"], want_safe)
        g["player"].append(card)
        t = total(g["player"])

        if t > 21:
            GAMES.pop(gid, None)
            lose(g)
            return await c.message.edit_text(
                format_table(g, reveal_dealer=True)
                + f"\n💀 <b>ПЕРЕБОР ({t} > 21)!</b>\n❌ Ставка <b>{fmt_num(g['bet'])} 💵</b> сгорела.",
                parse_mode="HTML",
            )

        if t == 21:
            GAMES.pop(gid, None)
            amount = win(g, 5.0)
            return await c.message.edit_text(
                format_table(g, reveal_dealer=True)
                + f"\n🎯 <b>РОВНО 21!</b>\n🎉 Забрал <b>{win_text(g['chat'], g['uid'], amount)}</b>",
                parse_mode="HTML",
            )

        await c.message.edit_text(format_table(g), reply_markup=card_kb(gid), parse_mode="HTML")
        await c.answer()
    finally:
        if gid in GAMES:
            GAMES[gid]["locked"] = False

@dp.callback_query(F.data.startswith("cs|"))
async def cb_stand(c: CallbackQuery):
    gid = c.data.split("|")[1]
    g = GAMES.get(gid)
    if not g:
        return await c.answer("Игра устарела, начни новую ⏳", show_alert=True)
    if g["uid"] != c.from_user.id:
        return await c.answer("Это не твоя игра ❌", show_alert=True)
    if g.get("locked"):
        return await c.answer("Подожди, ход обрабатывается ⏳")

    g = GAMES.pop(gid, None)
    if not g:
        return await c.answer("Игра уже завершена!", show_alert=True)

    pt = total(g["player"])
    outcome = g["outcome"]

    if outcome == "win":
        while total(g["dealer"]) < 17 and g["deck"]:
            candidates = [x for x in g["deck"] if total(g["dealer"] + [x]) > 21 or total(g["dealer"] + [x]) < pt]
            if candidates:
                chosen = random.choice(candidates)
                g["deck"].remove(chosen)
                g["dealer"].append(chosen)
            else:
                g["dealer"].append(g["deck"].pop())

    elif outcome == "draw" and pt >= 17:
        while total(g["dealer"]) < pt and g["deck"]:
            needed = pt - total(g["dealer"])
            exact = [x for x in g["deck"] if card_value(x) == needed]
            if exact:
                chosen = random.choice(exact)
                g["deck"].remove(chosen)
                g["dealer"].append(chosen)
                break
            under = [x for x in g["deck"] if total(g["dealer"] + [x]) < pt]
            if under:
                chosen = random.choice(under)
                g["deck"].remove(chosen)
                g["dealer"].append(chosen)
            else:
                g["dealer"].append(g["deck"].pop())
                break

    elif outcome == "lose":
        while (total(g["dealer"]) < 17 or total(g["dealer"]) <= pt) and total(g["dealer"]) < 21 and g["deck"]:
            safe_win = [x for x in g["deck"] if pt < total(g["dealer"] + [x]) <= 21]
            if safe_win:
                chosen = random.choice(safe_win)
                g["deck"].remove(chosen)
                g["dealer"].append(chosen)
                break
            safe_any = [x for x in g["deck"] if total(g["dealer"] + [x]) <= 21]
            if safe_any:
                chosen = random.choice(safe_any)
                g["deck"].remove(chosen)
                g["dealer"].append(chosen)
            else:
                g["dealer"].append(g["deck"].pop())
                break
    else:
        while total(g["dealer"]) < 17 and g["deck"]:
            g["dealer"].append(g["deck"].pop())

    pt, dt = total(g["player"]), total(g["dealer"])
    if dt > 21:
        amount = win(g, 4.0)
        res = f"☠️ <b>У дилера перебор ({dt})!</b>\n🎉 Ты победил! Забрал <b>{win_text(g['chat'], g['uid'], amount)}</b>"
    elif pt > dt:
        amount = win(g, 4.0)
        res = f"🏆 <b>Победа ({pt} против {dt})!</b>\n🎉 Забрал <b>{win_text(g['chat'], g['uid'], amount)}</b>"
    elif pt == dt:
        back = g["bet"] // 2
        setbal(g["chat"], g["uid"], row(g["chat"], g["uid"])[0] + back)
        res = f"🤝 <b>Ничья ({pt} = {dt}).</b> Вернул половину ставки (<b>{fmt_num(back)} 💵</b>)."
    else:
        lose(g)
        res = f"💀 <b>Проигрыш ({pt} против {dt}).</b>\n❌ Ставка <b>{fmt_num(g['bet'])} 💵</b> сгорела."

    await c.message.edit_text(format_table(g, reveal_dealer=True) + f"\n{res}", parse_mode="HTML")
    await c.answer()

# ------------------- КУБ -------------------
@dp.message(F.text.regexp(r"(?i)^куб\s+(\d+)\s+(\d+)$"))
async def cmd_cube(m: Message):
    parts = m.text.split()
    bet = safe_parse_int(parts[1])
    n = safe_parse_int(parts[2], max_len=4)
    if n is None or not 1 <= n <= 6:
        return await m.answer("Число от 1 до 6.")

    async with get_user_lock(m.from_user.id):
        if not await check_bet(m, bet):
            return
        spend(m, bet)

    uname = html.escape(m.from_user.first_name or "Игрок")
    dice_msg = await m.answer_dice(emoji="🎲")
    dice = dice_msg.dice.value  # от 1 до 6
    await asyncio.sleep(2.5)

    won = lucky_roll(m.chat.id, m.from_user.id, dice == n)
    if won:
        dice = n

    g = {"bet": bet, "chat": m.chat.id, "uid": m.from_user.id}
    if won:
        amount = win(g, 6.0)
        await m.reply(f"🎲 <b>{uname}</b>: Выпало {dice}! Угадал! Забрал {win_text(g['chat'], g['uid'], amount)}", parse_mode="HTML")
    else:
        lose(g)
        status_msg = await m.reply("❌")
        cross_msg = await m.answer("❌")
        await asyncio.sleep(2.0)
        try:
            await cross_msg.delete()
        except Exception:
            pass
        await status_msg.edit_text(f"🎲 <b>{uname}</b>: Выпало {dice}. Не угадал!\n❌ Ставка {fmt_num(bet)} 💵 сгорела.", parse_mode="HTML")

@dp.message(F.text.regexp(r"(?i)^куб\s+(\d+)\s+(больше|меньше)\s+(\d+)$"))
async def cmd_cube_big(m: Message):
    parts = m.text.split()
    bet = safe_parse_int(parts[1])
    side = parts[2].lower()
    n = safe_parse_int(parts[3], max_len=4)
    if n is None or not 1 <= n <= 6:
        return await m.answer("Число от 1 до 6.")
    if (side == "больше" and n >= 6) or (side == "меньше" and n <= 1):
        return await m.answer("Невозможный диапазон.")

    async with get_user_lock(m.from_user.id):
        if not await check_bet(m, bet):
            return
        spend(m, bet)

    uname = html.escape(m.from_user.first_name or "Игрок")
    dice_msg = await m.answer_dice(emoji="🎲")
    dice = dice_msg.dice.value
    await asyncio.sleep(2.5)

    base_won = (dice > n) if side == "больше" else (dice < n)
    won = lucky_roll(m.chat.id, m.from_user.id, base_won)
    if won and not base_won:
        pool = [i for i in range(1, 7) if (i > n if side == "больше" else i < n)]
        dice = random.choice(pool)

    win_count = (6 - n) if side == "больше" else (n - 1)
    if win_count == 5:
        mult = 1.1  # При "больше 1" или "меньше 6" множитель x1.1
    else:
        mult = round(6.0 / win_count, 2)

    g = {"bet": bet, "chat": m.chat.id, "uid": m.from_user.id}
    if won:
        amount = win(g, mult)
        await m.reply(f"🎲 <b>{uname}</b>: Выпало {dice}! Угадал (x{mult:g})! Забрал {win_text(g['chat'], g['uid'], amount)}", parse_mode="HTML")
    else:
        lose(g)
        status_msg = await m.reply("❌")
        cross_msg = await m.answer("❌")
        await asyncio.sleep(2.0)
        try:
            await cross_msg.delete()
        except Exception:
            pass
        await status_msg.edit_text(f"🎲 <b>{uname}</b>: Выпало {dice}. Не угадал!\n❌ Ставка {fmt_num(bet)} 💵 сгорела.", parse_mode="HTML")

# ---------------- РУЛЕТКА ----------------
@dp.message(F.text.lower() == "лог")
async def cmd_roul_log(m: Message):
    rows = []
    for i in range(1, 11):
        n = random.randint(0, 36)
        if n == 0:
            icon, color_name = "🟢", "Зелёное"
        elif n % 2 == 1:
            icon, color_name = "🔴", "Красное"
        else:
            icon, color_name = "⚫", "Чёрное"
        rows.append(f"{i}. {icon} <b>{n}</b> ({color_name})")

    await m.answer(
        "🎡 <b>ROULETTE · ЛОГ ВЫПАДЕНИЙ</b>\n"
        "<blockquote>" + "\n".join(rows) + "</blockquote>",
        parse_mode="HTML",
    )

@dp.message(F.text.regexp(r"(?i)^рул\s+(\d+)\s+(\S+)$"))
async def cmd_roul(m: Message):
    parts = m.text.split()
    bet = safe_parse_int(parts[1])
    target = parts[2].lower()

    if target in ("к", "кр", "крас"):
        bet_type = "red"
        bet_label = "🔴 Красное"
        mult = 2.0
    elif target in ("ч", "черн"):
        bet_type = "black"
        bet_label = "⚫ Чёрное"
        mult = 2.0
    elif target in ("з", "зел"):
        bet_type = "green"
        bet_label = "🟢 Зелёное (0)"
        mult = 36.0
    else:
        num = safe_parse_int(target, max_len=4) if target.isdigit() else None
        if num is None:
            return await m.answer(
                "Ставь: <code>к</code>, <code>ч</code>, <code>з</code> или число <code>0–36</code>.",
                parse_mode="HTML",
            )
        if not 0 <= num <= 36:
            return await m.answer("Число должно быть от <b>0</b> до <b>36</b>.", parse_mode="HTML")
        bet_type = "num"
        bet_label = f"🎯 Число {num}"
        mult = 36.0

    async with get_user_lock(m.from_user.id):
        if not await check_bet(m, bet):
            return
        spend(m, bet)

    uname = html.escape(m.from_user.first_name or "Игрок")
    landed = random.randint(0, 36)
    if bet_type == "red":
        base_won = landed != 0 and landed % 2 == 1
    elif bet_type == "black":
        base_won = landed != 0 and landed % 2 == 0
    elif bet_type == "green":
        base_won = landed == 0
    else:
        base_won = landed == num

    won = lucky_roll(m.chat.id, m.from_user.id, base_won)
    if won and not base_won:
        if bet_type == "red":
            landed = random.choice([i for i in range(1, 37) if i % 2 == 1])
        elif bet_type == "black":
            landed = random.choice([i for i in range(1, 37) if i % 2 == 0])
        elif bet_type == "green":
            landed = 0
        else:
            landed = num

    if landed == 0:
        color_icon, color_text = "🟢", "Зелёное"
    elif landed % 2 == 1:
        color_icon, color_text = "🔴", "Красное"
    else:
        color_icon, color_text = "⚫", "Чёрное"

    g = {"bet": bet, "chat": m.chat.id, "uid": m.from_user.id}
    if won:
        amount = win(g, mult)
        await m.answer(
            f"🎡 <b>ROULETTE · {uname} · ПОБЕДА!</b>\n"
            f"<blockquote>"
            f"🎯 Ставка: <b>{fmt_num(bet)} 💵</b> на {bet_label}\n"
            f"🎲 Выпало: {color_icon} <b>{landed}</b> ({color_text})\n"
            f"🏆 Забрал: <b>{win_text(g['chat'], g['uid'], amount)}</b>"
            f"</blockquote>",
            parse_mode="HTML",
        )
    else:
        lose(g)
        status_msg = await m.answer("❌")
        cross_msg = await m.answer("❌")
        await asyncio.sleep(2.2)
        try:
            await cross_msg.delete()
        except Exception:
            pass
        await status_msg.edit_text(
            f"🎡 <b>ROULETTE · {uname} · ПРОИГРЫШ</b>\n"
            f"<blockquote>"
            f"🎯 Ставка: <b>{fmt_num(bet)} 💵</b> на {bet_label}\n"
            f"🎲 Выпало: {color_icon} <b>{landed}</b> ({color_text})\n"
            f"❌ Ставка <b>{fmt_num(bet)} 💵</b> сгорела."
            f"</blockquote>",
            parse_mode="HTML",
        )

# ------------------- КАЗИНО (АНИМИРОВАННЫЙ 🎰) -------------------
def casino_mult(val: int, bal: int = 0) -> float:
    if val == 64:
        return 5.0   # 7 7 7 -> x5
    if val in (1, 22, 43):
        return 2.0   # три одинаковых (BAR, ягоды или лимоны) -> x2

    v = val - 1
    c1, c2, c3 = v % 4, (v // 4) % 4, (v // 16) % 4
    # Считаем 2 одинаковых, только если это НЕ семёрки (в Telegram 7 имеет индекс 3) -> x1.1
    if (c1 == c2 and c1 != 3) or (c2 == c3 and c2 != 3) or (c1 == c3 and c1 != 3):
        return 1.1
    return 0.0

@dp.message(F.text.regexp(r"(?i)^казино\s+(\d+)$"))
async def cmd_casino(m: Message):
    bet = safe_parse_int(m.text.split()[1])
    async with get_user_lock(m.from_user.id):
        if not await check_bet(m, bet):
            return
        bal_before = row(m.chat.id, m.from_user.id)[0]
        spend(m, bet)

    uname = html.escape(m.from_user.first_name or "Игрок")
    msg = await m.answer_dice(emoji="🎰")
    val = msg.dice.value  # от 1 до 64
    mult = casino_mult(val, bal_before)

    await asyncio.sleep(2.2)

    is_god = is_admin(m.from_user.id) and get_luck(m.chat.id, m.from_user.id) >= 999.0
    if is_god and mult == 0:
        mult = 5.0

    g = {"bet": bet, "chat": m.chat.id, "uid": m.from_user.id}
    if mult > 0 and (is_god or lucky_roll(m.chat.id, m.from_user.id, True)):
        amount = win(g, mult)
        if val == 64 or is_god:
            label = f"🔥 ДЖЕКПОТ 777 (x{mult:g})!"
        elif val in (1, 22, 43):
            label = f"🎉 Три одинаковых (x{mult:g})!"
        else:
            label = f"✨ Два одинаковых (x{mult:g})!"
        await m.reply(f"🎰 <b>{uname}</b> — {label}\nЗабрал {win_text(g['chat'], g['uid'], amount)}", parse_mode="HTML")
    else:
        lose(g)
        await m.reply(f"💥 <b>{uname}</b> — Символы не сыграли. Ставка сгорела.", parse_mode="HTML")

# ------------------- КРАШ МУЛЬТИПЛЕЕР (🚀) - Часть 1 -------------------
CRASH_LOBBIES: dict[int, dict] = {}  # chat_id -> активный раунд в чате

def gen_crash_point() -> float:
    r = random.random()
    if r < 0.03:
        return 1.00                                      # 3% — мгновенный взрыв на x1.00
    elif r < 0.45:
        return round(random.uniform(1.01, 1.99), 2)      # 42% — от x1.01 до x1.99
    elif r < 0.85:
        return round(random.uniform(2.00, 9.99), 2)      # 40% — от x2.00 до x9.99
    elif r < 0.95:
        return round(random.uniform(10.00, 49.99), 2)    # 10% — от x10.00 до x49.99 (итого 15% до 10x+)
    elif r < 0.98:
        return round(random.uniform(50.00, 99.99), 2)    # 3% — от x50.00 до x99.99 (итого 5% до 50x+)
    else:
        return 100.00                                    # 2% — долетает до максимума x100.00

def crash_lobby_kb(chat_id: int) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[
        [
            InlineKeyboardButton(text="💵 +1 000", callback_data=f"crj|{chat_id}|1000"),
            InlineKeyboardButton(text="💵 +5 000", callback_data=f"crj|{chat_id}|5000"),
            InlineKeyboardButton(text="💵 +25 000", callback_data=f"crj|{chat_id}|25000"),
        ],
        [
            InlineKeyboardButton(text="🔥 Ва-банк (весь баланс)", callback_data=f"crj|{chat_id}|all"),
        ]
    ])

def render_crash_lobby(lobby: dict, sec_left: int) -> str:
    players = lobby["players"]
    if not players:
        p_lines = "<i>Пока никто не поставил...</i>"
    else:
        p_lines = "\n".join(
            f"• {html.escape(p['name'])} — <b>{fmt_num(p['bet'])} 💵</b>"
            for p in players.values()
        )
    return (
        f"🚀 <b>CRASH · НАБОР ИГРОКОВ</b>\n"
        f"<blockquote>"
        f"⏳ До взлёта: <b>{sec_left} сек.</b>\n"
        f"📝 Введи <b>любую сумму</b>: <code>ставка 1500</code>\n"
        f"👇 Или жми кнопки ниже для быстрого входа"
        f"</blockquote>\n"
        f"👥 <b>Участники ({len(players)}):</b>\n{p_lines}"
    )

def render_crash_flight(lobby: dict, mult: float) -> str:
    lines = []
    for p in lobby["players"].values():
        name = html.escape(p["name"])
        if p["cashed_mult"]:
            lines.append(f"✅ {name}: <b>+{fmt_num(p['won_amount'])} 💵</b> (x{p['cashed_mult']:.2f})")
        else:
            cur_win = int(Decimal(p["bet"]) * Decimal(str(mult)))
            lines.append(f"🚀 {name}: {fmt_num(p['bet'])} → <b>{fmt_num(cur_win)} 💵</b>")
    return (
        f"🚀 <b>CRASH · РАКЕТА ЛЕТИТ!</b>\n"
        f"<blockquote>📈 Множитель: <b>x{mult:.2f}</b></blockquote>\n"
        + "\n".join(lines)
    )

def render_crash_end(lobby: dict, crash_at: float, max_reached: bool = False) -> str:
    lines = []
    for p in lobby["players"].values():
        name = html.escape(p["name"])
        if p["cashed_mult"]:
            lines.append(f"✅ {name}: забрал <b>{fmt_num(p['won_amount'])} 💵</b> (x{p['cashed_mult']:.2f})")
        else:
            lines.append(f"💥 {name}: сгорело <b>{fmt_num(p['bet'])} 💵</b>")
    header = "🔥 <b>CRASH · МАКСИМУМ x100.00!</b>" if max_reached else f"💥 <b>CRASH · ВЗРЫВ НА x{crash_at:.2f}!</b>"
    return f"{header}\n<blockquote>" + "\n".join(lines) + "</blockquote>"

@dp.message(lambda m: m.text and m.text.strip().lower().startswith(("ставка ", "ст ")))
async def cmd_crash_join(m: Message):
    try:
        chat_id = m.chat.id
        uid = m.from_user.id
        parts = m.text.strip().split(maxsplit=1)
        if len(parts) < 2:
            return
        bet = safe_parse_int(parts[1])
        if bet is None:
            return await m.reply("❌ Слишком большое или некорректное число.")

        async with get_user_lock(uid):
            lobby = CRASH_LOBBIES.get(chat_id)
            if not lobby:
                return await m.reply("❌ Сейчас нет активного набора в Краш. Напиши <code>краш</code>, чтобы запустить!", parse_mode="HTML")
            if lobby["state"] != "waiting":
                return await m.reply("🚀 Ракета уже летит! Дождись следующего раунда.")
            if uid in lobby["players"]:
                return await m.reply("⚠️ Ты уже в игре! Жди взлёта ракеты.")
            if not await check_bet(m, bet):
                return

            spend(m, bet)
            lobby["players"][uid] = {
                "name": m.from_user.first_name or "Игрок",
                "bet": bet,
                "cashed_mult": None,
                "won_amount": 0,
            }

        await m.reply(f"✅ Ставка <b>{fmt_num(bet)} 💵</b> принята в Краш!", parse_mode="HTML")

        if lobby.get("msg"):
            try:
                await lobby["msg"].edit_text(
                    render_crash_lobby(lobby, lobby.get("sec_left", 15)),
                    reply_markup=crash_lobby_kb(chat_id),
                    parse_mode="HTML",
                )
            except Exception:
                pass
    except Exception as e:
        await m.reply(f"⚠️ Ошибка при ставке: {e}")

# ------------------- КРАШ МУЛЬТИПЛЕЕР (🚀) - Часть 2 -------------------
async def _safe_edit_final(msg, text: str):
    for attempt in range(3):
        try:
            await msg.edit_text(text, parse_mode="HTML")
            return
        except Exception as e:
            err_str = str(e)
            if "RetryAfter" in err_str or "Too Many Requests" in err_str:
                await asyncio.sleep(4)
            else:
                break
    try:
        await msg.answer(text, parse_mode="HTML")
    except Exception:
        pass

async def _run_crash_round(chat_id: int, lobby: dict):
    msg = lobby["msg"]
    try:
        for sec in range(12, 0, -3):
            await asyncio.sleep(3)
            if CRASH_LOBBIES.get(chat_id) is not lobby:
                return
            lobby["sec_left"] = sec
            try:
                await msg.edit_text(render_crash_lobby(lobby, sec), reply_markup=crash_lobby_kb(chat_id), parse_mode="HTML")
            except Exception:
                pass

        await asyncio.sleep(3)
        if CRASH_LOBBIES.get(chat_id) is not lobby:
            return

        if not lobby["players"]:
            lobby["state"] = "ended"
            CRASH_LOBBIES.pop(chat_id, None)
            await _safe_edit_final(msg, "❌ <b>CRASH · Раунд отменён</b> (никто не сделал ставку).")
            return

        lobby["state"] = "flying"
        crash_at = lobby["crash_at"]
        kb = InlineKeyboardMarkup(inline_keyboard=[
            [InlineKeyboardButton(text="💰 Забрать свой выигрыш", callback_data=f"mcrc|{chat_id}")]
        ])

        try:
            await msg.edit_text(render_crash_flight(lobby, 1.00), reply_markup=kb, parse_mode="HTML")
        except Exception:
            pass

        cur = 1.00
        while cur < 100.00:
            await asyncio.sleep(2.6)
            if CRASH_LOBBIES.get(chat_id) is not lobby or lobby["state"] != "flying":
                return

            if all(p["cashed_mult"] is not None for p in lobby["players"].values()):
                lobby["state"] = "ended"
                CRASH_LOBBIES.pop(chat_id, None)
                await _safe_edit_final(
                    msg,
                    render_crash_end(lobby, round(crash_at, 2), max_reached=(crash_at >= 100.0)),
                )
                return

            if cur < 5.00:
                step = 0.35
            elif cur < 20.00:
                step = 1.75
            else:
                step = 7.50

            nxt = round(min(100.00, cur + step), 2)

            if crash_at <= nxt:
                lobby["state"] = "ended"
                CRASH_LOBBIES.pop(chat_id, None)
                real_crash = round(crash_at, 2)
                await _safe_edit_final(msg, render_crash_end(lobby, real_crash))
                return

            cur = nxt
            lobby["cur_mult"] = nxt
            try:
                await msg.edit_text(render_crash_flight(lobby, nxt), reply_markup=kb, parse_mode="HTML")
            except Exception:
                pass

        if lobby["state"] != "flying":
            return

        lobby["state"] = "ended"
        CRASH_LOBBIES.pop(chat_id, None)

        for uid, p in lobby["players"].items():
            if p["cashed_mult"] is None:
                amount = int(Decimal(p["bet"]) * Decimal("100"))
                p["cashed_mult"] = 100.0
                p["won_amount"] = amount
                setbal(chat_id, uid, row(chat_id, uid)[0] + amount)

        await _safe_edit_final(msg, render_crash_end(lobby, 100.0, max_reached=True))
    except Exception as e:
        logging.error(f"Ошибка в фоновом раунде Краша (чат {chat_id}): {e}")
        if lobby.get("state") != "ended":
            lobby["state"] = "ended"
            for uid, p in lobby.get("players", {}).items():
                if p.get("cashed_mult") is None:
                    try:
                        setbal(chat_id, uid, row(chat_id, uid)[0] + p["bet"])
                    except Exception:
                        pass
            await _safe_edit_final(msg, "⚠️ <b>CRASH · Раунд прерван из-за сбоя сети.</b> Неразыгранные ставки возвращены.")
    finally:
        if CRASH_LOBBIES.get(chat_id) is lobby:
            CRASH_LOBBIES.pop(chat_id, None)

@dp.message(F.text.regexp(r"(?i)^(/crash(?:@\w+)?|краш)$"))
async def cmd_crash_multi(m: Message):
    chat_id = m.chat.id
    if chat_id in CRASH_LOBBIES:
        lobby = CRASH_LOBBIES[chat_id]
        if lobby["state"] == "waiting":
            return await m.answer("⏳ Набор уже идёт! Пиши <code>ставка [сумма]</code> или жми кнопки выше.", parse_mode="HTML")
        return await m.answer("🚀 Ракета уже в полёте! Дождись окончания текущего раунда.")

    lobby = {
        "chat": chat_id,
        "state": "waiting",
        "sec_left": 15,
        "players": {},
        "cur_mult": 1.00,
        "crash_at": gen_crash_point(),
        "msg": None,
    }
    CRASH_LOBBIES[chat_id] = lobby

    try:
        msg = await m.answer(render_crash_lobby(lobby, 15), reply_markup=crash_lobby_kb(chat_id), parse_mode="HTML")
        lobby["msg"] = msg
        asyncio.create_task(_run_crash_round(chat_id, lobby))
    except Exception as e:
        CRASH_LOBBIES.pop(chat_id, None)
        logging.error(f"Не удалось запустить Краш в чате {chat_id}: {e}")

@dp.callback_query(F.data.startswith("crj|"))
async def cb_crash_quick_join(c: CallbackQuery):
    _, chat_str, amt_str = c.data.split("|")
    chat_id = int(chat_str)
    uid = c.from_user.id

    async with get_user_lock(uid):
        lobby = CRASH_LOBBIES.get(chat_id)
        if not lobby or lobby["state"] != "waiting":
            return await c.answer("Набор в этот раунд уже закрыт ⏳", show_alert=True)

        if uid in lobby["players"]:
            return await c.answer("Ты уже в игре! Жди взлёта 🚀", show_alert=True)

        bal = row(chat_id, uid)[0]
        bet = bal if amt_str == "all" else int(amt_str)
        if bet <= 0 or bal < bet:
            return await c.answer(f"Не хватает 💵! Твой баланс: {fmt_num(bal)}", show_alert=True)

        lobby["players"][uid] = {
            "name": c.from_user.first_name or "Игрок",
            "bet": bet,
            "cashed_mult": None,
            "won_amount": 0,
        }
        setbal(chat_id, uid, bal - bet)
        add_ref_game(uid)

    await c.answer(f"✅ Ставка {fmt_num(bet)} 💵 принята!")
    try:
        await c.message.edit_text(
            render_crash_lobby(lobby, lobby.get("sec_left", 15)),
            reply_markup=crash_lobby_kb(chat_id),
            parse_mode="HTML",
        )
    except Exception:
        pass

@dp.callback_query(F.data.startswith("mcrc|"))
async def cb_crash_multi_cash(c: CallbackQuery):
    chat_id = int(c.data.split("|")[1])
    uid = c.from_user.id

    async with get_user_lock(uid):
        lobby = CRASH_LOBBIES.get(chat_id)
        if not lobby or lobby["state"] != "flying":
            return await c.answer("Раунд уже завершён 💥", show_alert=True)

        p = lobby["players"].get(uid)
        if not p:
            return await c.answer("Ты не участвуешь в этом раунде ❌", show_alert=True)
        if p["cashed_mult"] is not None:
            return await c.answer(f"Ты уже забрал выигрыш на x{p['cashed_mult']:.2f}!", show_alert=True)

        mult = lobby["cur_mult"]
        amount = int(Decimal(p["bet"]) * Decimal(str(mult)))
        p["cashed_mult"] = mult
        p["won_amount"] = amount

        setbal(chat_id, uid, row(chat_id, uid)[0] + amount)

    await c.answer(f"💰 Забрано {fmt_num(amount)} 💵 (x{mult:.2f})!")

    if lobby["state"] == "flying" and all(pl["cashed_mult"] is not None for pl in lobby["players"].values()):
        lobby["state"] = "ended"
        CRASH_LOBBIES.pop(chat_id, None)
        real_crash = round(lobby["crash_at"], 2)
        await _safe_edit_final(
            lobby["msg"],
            render_crash_end(lobby, real_crash, max_reached=(real_crash >= 100.0)),
        )

# ------------------- ДУЭЛИ (КУБИКИ И РУССКАЯ РУЛЕТКА) - Часть 1 -------------------
DUELS: dict[str, dict] = {}

def cleanup_old_duels():
    now = time.time()
    expired = [did for did, d in DUELS.items() if now - d["created_at"] > 600]
    for did in expired:
        d = DUELS.pop(did, None)
        if d and d["state"] in ("mode_select", "waiting"):
            for uid in d["players"]:
                setbal(d["chat"], uid, row(d["chat"], uid)[0] + d["bet"])

def render_rr_lobby(d: dict) -> str:
    p_lines = "\n".join(f"• {html.escape(name)}" for name in d["players"].values())
    bank = d["bet"] * len(d["players"])
    prize = int(Decimal(bank) * Decimal("0.90"))
    return (
        f"🔫 <b>РУССКАЯ РУЛЕТКА · НАБОР ИГРОКОВ ({len(d['players'])}/6)</b>\n"
        f"<blockquote>"
        f"💵 Вход: <b>{fmt_num(d['bet'])} 💵</b>\n"
        f"🏆 Текущий приз (90%): <b>{fmt_num(prize)} 💵</b>\n"
        f"👥 <b>Участники:</b>\n{p_lines}"
        f"</blockquote>\n"
        f"👇 Жмите «Войти», а создатель может запустить игру от 2 человек!"
    )

def rr_lobby_kb(did: str) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="🔫 Войти в игру", callback_data=f"dl_join|{did}")],
        [
            InlineKeyboardButton(text="🔥 Начать игру", callback_data=f"dl_start|{did}"),
            InlineKeyboardButton(text="❌ Отмена", callback_data=f"dl_can|{did}"),
        ]
    ])

def render_rr_turn(d: dict, last_event: str = "") -> str:
    alive_names = [
        f"👉 <b>{html.escape(d['players'][uid])}</b>" if uid == d["alive"][d["turn_idx"]] else f"• {html.escape(d['players'][uid])}"
        for uid in d["alive"]
    ]
    cur_uid = d["alive"][d["turn_idx"]]
    cur_name = html.escape(d["players"][cur_uid])
    bank = d["bet"] * len(d["players"])
    prize = int(Decimal(bank) * Decimal("0.90"))
    event_block = f"{last_event}\n\n" if last_event else ""
    return (
        f"🔫 <b>РУССКАЯ РУЛЕТКА · ПЕРЕСТРЕЛКА</b>\n"
        f"<blockquote>"
        f"{event_block}"
        f"🏆 Приз победителю (90%): <b>{fmt_num(prize)} 💵</b>\n"
        f"🔄 Барабан: <b>{d['chamber']} / 6</b> камор проверено\n\n"
        f"👥 <b>Выжившие ({len(d['alive'])}):</b>\n" + "\n".join(alive_names) +
        f"</blockquote>\n"
        f"🎯 Очередь игрока: <b>{cur_name}</b> (20 сек. на ход)"
    )

async def _rr_turn_timer(did: str, turn_token: int):
    await asyncio.sleep(20)
    d = DUELS.get(did)
    if not d or d["state"] != "playing" or d.get("turn_token") != turn_token:
        return
    await _process_rr_shot(did, auto=True)

async def _process_rr_shot(did: str, auto: bool = False):
    d = DUELS.get(did)
    if not d or d["state"] != "playing":
        return

    shooter_uid = d["alive"][d["turn_idx"]]
    shooter_name = html.escape(d["players"][shooter_uid])
    d["chamber"] += 1
    prefix = "⏰ Время вышло! Авто-спуск: " if auto else ""

    if d["chamber"] == d["bullet"]:
        d["alive"].pop(d["turn_idx"])
        last_event = f"💥 {prefix}<b>БАХ! {shooter_name} выбывает из игры!</b>"

        if len(d["alive"]) == 1:
            d["state"] = "ended"
            DUELS.pop(did, None)
            win_uid = d["alive"][0]
            win_name = html.escape(d["players"][win_uid])
            prize = int(Decimal(d["bet"] * len(d["players"])) * Decimal("0.90"))
            setbal(d["chat"], win_uid, row(d["chat"], win_uid)[0] + prize)
            return await _safe_edit_final(
                d["msg"],
                f"🏆 <b>РУССКАЯ РУЛЕТКА · ПОБЕДИТЕЛЬ ОПРЕДЕЛЁН!</b>\n"
                f"<blockquote>"
                f"{last_event}\n\n"
                f"👑 Выживший: <b>{win_name}</b>\n"
                f"💰 Выигрыш (90% банка): <b>+{fmt_num(prize)} 💵</b>"
                f"</blockquote>",
            )

        d["chamber"] = 0
        d["bullet"] = random.randint(1, 6)
        if d["turn_idx"] >= len(d["alive"]):
            d["turn_idx"] = 0
        last_event += "\n🔄 <i>Барабан перезаряжен (1 патрон на 6 камор)!</i>"
    else:
        last_event = f"💨 {prefix}<b>Щёлк!</b> {shooter_name} остался жив!"
        d["turn_idx"] = (d["turn_idx"] + 1) % len(d["alive"])

    d["turn_token"] = d.get("turn_token", 0) + 1
    kb = InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="🔫 Нажать на курок", callback_data=f"dl_shot|{did}")]
    ])
    try:
        await d["msg"].edit_text(render_rr_turn(d, last_event), reply_markup=kb, parse_mode="HTML")
    except Exception:
        pass
    asyncio.create_task(_rr_turn_timer(did, d["turn_token"]))

@dp.message(F.text.regexp(r"(?i)^(/duel(?:@\w+)?|дуэль)(?:\s+(\d+))?$"))
async def cmd_duel(m: Message):
    if m.chat.type == "private":
        return await m.answer("❌ Дуэли доступны только в групповых чатах!")

    parts = m.text.split()
    if len(parts) < 2:
        return await m.reply("⚔️ Укажи ставку для дуэли! Пример: <code>дуэль 1000</code> или <code>/duel 1000</code>", parse_mode="HTML")

    cleanup_old_duels()
    bet = safe_parse_int(parts[1])
    uid = m.from_user.id

    async with get_user_lock(uid):
        if not await check_bet(m, bet):
            return
        if any(uid in d["players"] and d["state"] in ("mode_select", "waiting", "playing") for d in DUELS.values()):
            return await m.reply("⚠️ Ты уже участвуешь в другой активной дуэли!")

        spend(m, bet)
        did = f"{uid}_{random.randint(1000, 9999)}"
        name = m.from_user.first_name or "Игрок"
        DUELS[did] = {
            "chat": m.chat.id,
            "creator_id": uid,
            "bet": bet,
            "mode": None,
            "state": "mode_select",
            "players": {uid: name},
            "created_at": time.time(),
            "msg": None,
        }

    kb = InlineKeyboardMarkup(inline_keyboard=[
        [
            InlineKeyboardButton(text="🎲 Кубики (1 на 1)", callback_data=f"dl_mode|{did}|dice"),
            InlineKeyboardButton(text="🔫 Русская рулетка (2–6)", callback_data=f"dl_mode|{did}|rr"),
        ],
        [InlineKeyboardButton(text="❌ Отмена", callback_data=f"dl_can|{did}")],
    ])

    msg = await m.answer(
        f"⚔️ <b>СОЗДАНИЕ ДУЭЛИ · {html.escape(name)}</b>\n"
        f"<blockquote>💵 Ставка: <b>{fmt_num(bet)} 💵</b></blockquote>\n"
        f"👇 Выбери режим игры:",
        reply_markup=kb,
        parse_mode="HTML",
    )
    DUELS[did]["msg"] = msg

# ------------------- ДУЭЛИ (КУБИКИ И РУССКАЯ РУЛЕТКА) - Часть 2 -------------------
@dp.callback_query(F.data.startswith("dl_mode|"))
async def cb_duel_mode(c: CallbackQuery):
    _, did, mode = c.data.split("|")
    d = DUELS.get(did)
    if not d or d["state"] != "mode_select":
        return await c.answer("Дуэль устарела ⏳", show_alert=True)
    if c.from_user.id != d["creator_id"]:
        return await c.answer("Режим выбирает только создатель дуэли ❌", show_alert=True)

    d["mode"] = mode
    d["state"] = "waiting"
    c_name = html.escape(d["players"][d["creator_id"]])
    await c.answer()

    if mode == "dice":
        prize = int(Decimal(d["bet"] * 2) * Decimal("0.90"))
        kb = InlineKeyboardMarkup(inline_keyboard=[
            [InlineKeyboardButton(text=f"🎲 Принять бой ({fmt_num(d['bet'])} 💵)", callback_data=f"dl_join|{did}")],
            [InlineKeyboardButton(text="❌ Отменить дуэль", callback_data=f"dl_can|{did}")],
        ])
        await c.message.edit_text(
            f"🎲 <b>ДУЭЛЬ НА КУБИКАХ (1 НА 1)</b>\n"
            f"<blockquote>"
            f"👤 Инициатор: <b>{c_name}</b>\n"
            f"💵 Ставка: <b>{fmt_num(d['bet'])} 💵</b> (Приз 90%: <b>{fmt_num(prize)} 💵</b>)\n"
            f"💡 Бросаем по кубику — у кого больше, тот забирает банк!"
            f"</blockquote>\n"
            f"👇 Кто примет вызов?",
            reply_markup=kb,
            parse_mode="HTML",
        )
    else:
        await c.message.edit_text(render_rr_lobby(d), reply_markup=rr_lobby_kb(did), parse_mode="HTML")

@dp.callback_query(F.data.startswith("dl_can|"))
async def cb_duel_cancel(c: CallbackQuery):
    did = c.data.split("|")[1]
    d = DUELS.get(did)
    if not d or d["state"] not in ("mode_select", "waiting"):
        return await c.answer("Дуэль уже идёт или завершена ⏳", show_alert=True)
    if c.from_user.id != d["creator_id"]:
        return await c.answer("Отменить может только создатель ❌", show_alert=True)

    d = DUELS.pop(did, None)
    if d:
        for uid in d["players"]:
            setbal(d["chat"], uid, row(d["chat"], uid)[0] + d["bet"])
    await c.message.edit_text("❌ <b>Дуэль отменена создателем.</b> Ставки возвращены.", parse_mode="HTML")
    await c.answer()

@dp.callback_query(F.data.startswith("dl_join|"))
async def cb_duel_join(c: CallbackQuery):
    did = c.data.split("|")[1]
    d = DUELS.get(did)
    if not d or d["state"] != "waiting":
        return await c.answer("Набор в эту дуэль уже закрыт ⏳", show_alert=True)

    uid = c.from_user.id
    if uid in d["players"]:
        return await c.answer("Ты уже в этой дуэли! ❌", show_alert=True)

    async with get_user_lock(uid):
        if d["state"] != "waiting":
            return await c.answer("Набор уже закрыт!", show_alert=True)
        if d["mode"] == "rr" and len(d["players"]) >= 6:
            return await c.answer("Комната уже заполнена (6/6)!", show_alert=True)

        bal = row(d["chat"], uid)[0]
        if bal < d["bet"]:
            return await c.answer(f"Не хватает 💵! Нужно {fmt_num(d['bet'])}", show_alert=True)

        setbal(d["chat"], uid, bal - d["bet"])
        add_ref_game(uid)
        d["players"][uid] = c.from_user.first_name or "Игрок"

        if d["mode"] == "dice":
            d["state"] = "playing"
            DUELS.pop(did, None)
            c_id = d["creator_id"]
            c_name = html.escape(d["players"][c_id])
            o_name = html.escape(d["players"][uid])
            await c.answer("🎲 Бой начался!")

            await c.message.edit_text(
                f"🎲 <b>ДУЭЛЬ НА КУБИКАХ</b>\n👤 <b>{c_name}</b> 🆚 <b>{o_name}</b>\n🎲 Бросаем кубики...",
                parse_mode="HTML",
            )
            d1_msg = await c.message.answer_dice(emoji="🎲")
            await asyncio.sleep(0.5)
            d2_msg = await c.message.answer_dice(emoji="🎲")
            v1, v2 = d1_msg.dice.value, d2_msg.dice.value
            await asyncio.sleep(2.5)

            prize = int(Decimal(d["bet"] * 2) * Decimal("0.90"))
            if v1 > v2:
                setbal(d["chat"], c_id, row(d["chat"], c_id)[0] + prize)
                res = f"🏆 Победил <b>{c_name}</b> и забрал <b>+{fmt_num(prize)} 💵</b> (90% банка)!"
            elif v2 > v1:
                setbal(d["chat"], uid, row(d["chat"], uid)[0] + prize)
                res = f"🏆 Победил <b>{o_name}</b> и забрал <b>+{fmt_num(prize)} 💵</b> (90% банка)!"
            else:
                setbal(d["chat"], c_id, row(d["chat"], c_id)[0] + d["bet"])
                setbal(d["chat"], uid, row(d["chat"], uid)[0] + d["bet"])
                res = "🤝 <b>Ничья!</b> Ставки возвращены обоим."

            return await c.message.edit_text(
                f"🎲 <b>ИТОГИ ДУЭЛИ</b>\n"
                f"<blockquote>"
                f"👤 {c_name}: выпало <b>{v1}</b>\n"
                f"👤 {o_name}: выпало <b>{v2}</b>\n\n"
                f"{res}"
                f"</blockquote>",
                parse_mode="HTML",
            )

        if len(d["players"]) >= 6:
            await c.answer("🔫 Комната полная (6/6)! Начинаем!")
            return await _start_russian_roulette(did)

    await c.answer("🔫 Ты вошёл в Русскую рулетку!")
    try:
        await c.message.edit_text(render_rr_lobby(d), reply_markup=rr_lobby_kb(did), parse_mode="HTML")
    except Exception:
        pass

async def _start_russian_roulette(did: str):
    d = DUELS.get(did)
    if not d or d["state"] != "waiting":
        return
    d["state"] = "playing"
    d["alive"] = list(d["players"].keys())
    random.shuffle(d["alive"])
    d["turn_idx"] = 0
    d["chamber"] = 0
    d["bullet"] = random.randint(1, 6)
    d["turn_token"] = 1

    kb = InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="🔫 Нажать на курок", callback_data=f"dl_shot|{did}")]
    ])
    try:
        await d["msg"].edit_text(render_rr_turn(d), reply_markup=kb, parse_mode="HTML")
    except Exception:
        pass
    asyncio.create_task(_rr_turn_timer(did, d["turn_token"]))

@dp.callback_query(F.data.startswith("dl_start|"))
async def cb_duel_rr_start(c: CallbackQuery):
    did = c.data.split("|")[1]
    d = DUELS.get(did)
    if not d or d["state"] != "waiting":
        return await c.answer("Игра уже идёт или устарела ⏳", show_alert=True)
    if c.from_user.id != d["creator_id"]:
        return await c.answer("Запустить может только создатель ❌", show_alert=True)
    if len(d["players"]) < 2:
        return await c.answer("Нужно минимум 2 игрока! 👥", show_alert=True)

    await c.answer("🔥 Перестрелка началась!")
    await _start_russian_roulette(did)

@dp.callback_query(F.data.startswith("dl_shot|"))
async def cb_duel_rr_shot(c: CallbackQuery):
    did = c.data.split("|")[1]
    d = DUELS.get(did)
    if not d or d["state"] != "playing":
        return await c.answer("Игра уже завершена ⏳", show_alert=True)

    uid = c.from_user.id
    if uid not in d["alive"]:
        return await c.answer("Ты уже выбыл или не участвуешь ❌", show_alert=True)
    if uid != d["alive"][d["turn_idx"]]:
        return await c.answer("Сейчас не твой ход! ⏳", show_alert=True)

    await c.answer("🔫 Щёлк...")
    await _process_rr_shot(did, auto=False)

# ------------------- ЛОТЕРЕЯ ЧАТА -------------------
CHAT_LOTTERIES: dict[int, dict] = {}

def lottery_kb(chat_id: int, price: int) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text=f"🎟 Купить билет ({fmt_num(price)} 💵)", callback_data=f"lot_buy|{chat_id}")]
    ])

def render_lottery_text(lot: dict, sec_left: int) -> str:
    players = lot["players"]
    bank = lot["price"] * len(players)
    prize = int(Decimal(bank) * Decimal("0.90"))
    p_list = ", ".join(html.escape(name) for name in players.values()) if players else "<i>пока никого</i>"
    return (
        f"🎟 <b>ЛОТЕРЕЯ ЧАТА · РОЗЫГРЫШ БАНКА</b>\n"
        f"<blockquote>"
        f"⏳ До розыгрыша: <b>{sec_left} сек.</b>\n"
        f"🏷 Цена билета: <b>{fmt_num(lot['price'])} 💵</b>\n"
        f"💰 Текущий приз (90%): <b>{fmt_num(prize)} 💵</b>\n"
        f"👥 Участников ({len(players)}): {p_list}"
        f"</blockquote>\n"
        f"👇 Жми на кнопку ниже, чтобы участвовать!"
    )

async def _run_chat_lottery(chat_id: int, lot: dict):
    msg = lot["msg"]
    try:
        for sec in range(45, 0, -15):
            await asyncio.sleep(15)
            if CHAT_LOTTERIES.get(chat_id) is not lot:
                return
            lot["sec_left"] = sec
            try:
                await msg.edit_text(render_lottery_text(lot, sec), reply_markup=lottery_kb(chat_id, lot["price"]), parse_mode="HTML")
            except Exception:
                pass

        await asyncio.sleep(15)
        if CHAT_LOTTERIES.pop(chat_id, None) is not lot:
            return

        lot["ended"] = True
        players = lot["players"]
        if len(players) == 0:
            return await _safe_edit_final(msg, "❌ <b>ЛОТЕРЕЯ ОТМЕНЕНА</b> (никто не купил билет).")

        if len(players) == 1:
            only_uid = next(iter(players.keys()))
            setbal(chat_id, only_uid, row(chat_id, only_uid)[0] + lot["price"])
            return await _safe_edit_final(
                msg,
                f"🎟 <b>ЛОТЕРЕЯ ОТМЕНЕНА</b>\n<blockquote>Участвовал только 1 игрок — стоимость билета (<b>{fmt_num(lot['price'])} 💵</b>) возвращена.</blockquote>",
            )

        winner_uid = random.choice(list(players.keys()))
        winner_name = html.escape(players[winner_uid])
        total_bank = lot["price"] * len(players)
        prize = int(Decimal(total_bank) * Decimal("0.90"))

        setbal(chat_id, winner_uid, row(chat_id, winner_uid)[0] + prize)

        await _safe_edit_final(
            msg,
            f"🎉 <b>ЛОТЕРЕЯ ЗАВЕРШЕНА!</b>\n"
            f"<blockquote>"
            f"👥 Всего билетов куплено: <b>{len(players)}</b>\n"
            f"🏆 Победитель: <b>{winner_name}</b>\n"
            f"💰 Выигрыш (90% банка): <b>+{fmt_num(prize)} 💵</b>"
            f"</blockquote>",
        )
    except Exception as e:
        logging.error(f"Ошибка в фоновой лотерее (чат {chat_id}): {e}")
        if not lot.get("ended"):
            lot["ended"] = True
            for p_uid in lot.get("players", {}):
                try:
                    setbal(chat_id, p_uid, row(chat_id, p_uid)[0] + lot["price"])
                except Exception:
                    pass
            await _safe_edit_final(msg, "⚠️ <b>ЛОТЕРЕЯ ПРЕРВАНА ИЗ-ЗА СБОЯ СЕТИ.</b> Стоимость билетов возвращена.")
    finally:
        if CHAT_LOTTERIES.get(chat_id) is lot:
            CHAT_LOTTERIES.pop(chat_id, None)

@dp.message(F.text.regexp(r"(?i)^(/lottery(?:@\w+)?|лотерея|лот)(?:\s+(\d+))?$"))
async def cmd_lottery_start(m: Message):
    if m.chat.type == "private":
        return await m.answer("❌ Лотерею можно запустить только в группе!")

    parts = m.text.split()
    if len(parts) < 2:
        return await m.reply("🎟 Укажи цену билета! Пример: <code>лотерея 1000</code> или <code>/lottery 1000</code>", parse_mode="HTML")

    chat_id = m.chat.id
    if chat_id in CHAT_LOTTERIES:
        return await m.answer("⏳ В этом чате уже идёт розыгрыш! Покупай билет по кнопке выше.")

    price = safe_parse_int(parts[1])
    uid = m.from_user.id

    async with get_user_lock(uid):
        if chat_id in CHAT_LOTTERIES:
            return await m.answer("⏳ В этом чате уже идёт розыгрыш!")
        if not await check_bet(m, price):
            return
        spend(m, price)

        lot = {
            "chat": chat_id,
            "price": price,
            "sec_left": 60,
            "players": {uid: m.from_user.first_name or "Игрок"},
            "msg": None,
            "ended": False,
        }
        CHAT_LOTTERIES[chat_id] = lot

    try:
        msg = await m.answer(render_lottery_text(lot, 60), reply_markup=lottery_kb(chat_id, price), parse_mode="HTML")
        lot["msg"] = msg
        asyncio.create_task(_run_chat_lottery(chat_id, lot))
    except Exception as e:
        CHAT_LOTTERIES.pop(chat_id, None)
        setbal(chat_id, uid, row(chat_id, uid)[0] + price)
        logging.error(f"Не удалось запустить Лотерею в чате {chat_id}: {e}")

@dp.callback_query(F.data.startswith("lot_buy|"))
async def cb_lottery_buy(c: CallbackQuery):
    chat_id = int(c.data.split("|")[1])
    uid = c.from_user.id

    async with get_user_lock(uid):
        lot = CHAT_LOTTERIES.get(chat_id)
        if not lot or lot.get("ended"):
            return await c.answer("Розыгрыш уже завершился ⏳", show_alert=True)
        if uid in lot["players"]:
            return await c.answer("Ты уже купил билет в эту лотерею! 🎟", show_alert=True)

        bal = row(chat_id, uid)[0]
        if bal < lot["price"]:
            return await c.answer(f"Не хватает 💵! Билет стоит {fmt_num(lot['price'])}", show_alert=True)

        setbal(chat_id, uid, bal - lot["price"])
        add_ref_game(uid)
        lot["players"][uid] = c.from_user.first_name or "Игрок"

    await c.answer("🎟 Билет куплен! Удачи в розыгрыше!")
    try:
        await c.message.edit_text(
            render_lottery_text(lot, lot["sec_left"]),
            reply_markup=lottery_kb(chat_id, lot["price"]),
            parse_mode="HTML",
        )
    except Exception:
        pass

# ------------------- МИНИ-ОБУЧЕНИЕ ДЛЯ НОВИЧКОВ -------------------
db.execute("ALTER TABLE shop_profile ADD COLUMN IF NOT EXISTS tutorial_done INTEGER DEFAULT 0")

TUTORIAL_STEPS = [
    (
        "🎓 <b>ОБУЧЕНИЕ · ШАГ 1/3: СТАРТОВЫЙ КАПИТАЛ</b>\n"
        "<blockquote>"
        "Привет! В этом клубе ты зарабатываешь 💵, прокачиваешь удачу и соревнуешься с другими игроками.\n\n"
        "💡 <b>Где брать деньги на старт?</b>\n"
        "• Напиши <code>бонус</code> — ежедневная награда до <b>50 000 💵</b>.\n"
        "• Напиши <code>друзья</code> — приглашай друзей и получай от <b>+50 000 💵</b> за каждого.\n\n"
        "<i>ℹ️ Перепройти это обучение можно в любой момент — нажми кнопку <b>«🎓 Обучение»</b> в меню или напиши <code>обучение</code>.</i>"
        "</blockquote>"
    ),
    (
        "🎓 <b>ОБУЧЕНИЕ · ШАГ 2/3: КАК ДЕЛАТЬ СТАВКИ</b>\n"
        "<blockquote>"
        "Все игры запускаются простыми командами в чате или в ЛС:\n\n"
        "• <code>мины 1000 3</code> — сапёр (ставка 1000, 3 мины)\n"
        "• <code>21 1000</code> — карточный блэкджек до x5\n"
        "• <code>рул 1000 к</code> — рулетка на красное (<code>к</code> / <code>ч</code> / <code>з</code>)\n"
        "• <code>краш</code> — общий полёт ракеты для всего чата\n"
        "• <code>дуэль 1000</code> — бой 1 на 1 или русская рулетка"
        "</blockquote>"
    ),
    (
        "🎓 <b>ОБУЧЕНИЕ · ШАГ 3/3: ПРОКАЧКА, БИЗНЕС И ПРЕСТИЖ</b>\n"
        "<blockquote>"
        "Выигрыши можно вкладывать в развитие аккаунта:\n\n"
        "• <code>удача</code> — повышает твой шанс на победу в играх.\n"
        "• <code>магазин</code> — кейсы с редкими титулами для Топа и званиями для Профиля.\n"
        "• <b>Перерождение</b> — накопи <b>2 T</b>, чтобы сбросить прогресс ради очков престижа ⭐.\n"
        "• <code>бизнес</code> — открывается за <b>1 ⭐</b> и приносит пассивный доход даже оффлайн (собирай прибыль каждые 6 часов!)."
        "</blockquote>"
    ),
]

def tutorial_kb(uid: int, step: int) -> InlineKeyboardMarkup:
    if step < len(TUTORIAL_STEPS) - 1:
        return InlineKeyboardMarkup(inline_keyboard=[
            [InlineKeyboardButton(text="➡️ Далее", callback_data=f"tut|{uid}|{step + 1}")],
            [InlineKeyboardButton(text="⏭ Пропустить обучение", callback_data=f"tut|{uid}|skip")],
        ])
    return InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="🎁 Забрать +10 000 💵 и начать!", callback_data=f"tut|{uid}|finish")],
    ])

def is_tutorial_done(uid: int) -> bool:
    r = db.execute("SELECT tutorial_done FROM shop_profile WHERE uid=?", (uid,)).fetchone()
    return bool(r and int(r[0] or 0) == 1)

def mark_tutorial_done(uid: int):
    db.execute(
        "INSERT INTO shop_profile (uid, tutorial_done) VALUES (%s, 1) "
        "ON CONFLICT (uid) DO UPDATE SET tutorial_done = 1",
        (uid,),
    )

@dp.message(Command("tutorial", "обучение"))
@dp.message(F.text.lower().in_({"обучение", "🎓 обучение", "гайд"}))
async def cmd_tutorial(m: Message):
    uid = m.from_user.id
    await m.answer(TUTORIAL_STEPS[0], reply_markup=tutorial_kb(uid, 0), parse_mode="HTML")

@dp.callback_query(F.data.startswith("tut|"))
async def cb_tutorial(c: CallbackQuery):
    _, owner_str, action = c.data.split("|")
    uid = int(owner_str)
    if c.from_user.id != uid:
        return await c.answer("Это не твоё обучение ❌", show_alert=True)

    reopen_hint = (
        "\n\n🔄 <i>Ты всегда можешь пройти обучение заново — нажми кнопку <b>«🎓 Обучение»</b> в меню или напиши <code>обучение</code> / <code>/tutorial</code>.</i>"
    )

    if action == "skip":
        mark_tutorial_done(uid)
        await c.answer("Обучение пропущено")
        return await c.message.edit_text(
            f"⏭ <b>Обучение пропущено.</b>{reopen_hint}",
            parse_mode="HTML",
        )

    if action == "finish":
        async with get_user_lock(uid):
            if not is_tutorial_done(uid):
                mark_tutorial_done(uid)
                chat_id = c.message.chat.id
                new_bal = row(chat_id, uid)[0] + 10_000
                setbal(chat_id, uid, new_bal)
                await c.answer("🎉 Обучение пройдено! Начислено +10 000 💵!", show_alert=True)
                return await c.message.edit_text(
                    f"🎉 <b>ОБУЧЕНИЕ ЗАВЕРШЕНО!</b>\n"
                    f"<blockquote>"
                    f"🎁 Стартовый бонус: <b>+10 000 💵</b>\n"
                    f"💰 Твой баланс: <b>{fmt_num(new_bal)} 💵</b>\n\n"
                    f"🚀 Попробуй свою первую игру: напиши <code>мины 1000 3</code> или <code>бонус</code>!"
                    f"</blockquote>{reopen_hint}",
                    parse_mode="HTML",
                )
            else:
                await c.answer("Ты уже получал награду за обучение! ✅", show_alert=True)
                return await c.message.edit_text(
                    f"✅ <b>Повторное обучение завершено!</b>\n"
                    f"<i>(Стартовый бонус 10 000 💵 выдаётся один раз при первом прохождении.)</i>{reopen_hint}",
                    parse_mode="HTML",
                )

    step = int(action)
    if 0 <= step < len(TUTORIAL_STEPS):
        await c.answer()
        await c.message.edit_text(TUTORIAL_STEPS[step], reply_markup=tutorial_kb(uid, step), parse_mode="HTML")

# ---------------- вебхук / поллинг ----------------
async def _process_update_bg(data: dict):
    try:
        await dp.feed_update(bot, Update.model_validate(data, context={"bot": bot}))
    except Exception as e:
        logging.warning("update error: %s", e)

async def webhook_handler(request: web.Request):
    if request.headers.get("X-Telegram-Bot-Api-Secret-Token") != WEBHOOK_SECRET:
        return web.Response(status=403, text="Forbidden")
    data = await request.json()
    asyncio.create_task(_process_update_bg(data))
    return web.Response(text="ok")

async def health(request: web.Request):
    return web.Response(text="ok")

async def auto_db_maintenance():
    while True:
        await asyncio.sleep(43200)
        try:
            db.execute("DELETE FROM chat_members WHERE uid NOT IN (SELECT uid FROM users WHERE bal > 0)")
            db.execute("VACUUM")
            logging.info("Плановая очистка БД выполнена")
        except Exception as e:
            logging.warning("Ошибка плановой очистки БД: %s", e)

async def start_webhook():
    app = web.Application()
    app.router.add_post("/webhook", webhook_handler)
    app.router.add_get("/", health)
    runner = web.AppRunner(app)
    await runner.setup()
    site = web.TCPSite(runner, "0.0.0.0", PORT)
    await site.start()
    await setup_bot_commands()
    await bot.set_webhook(
        f"{WEBHOOK_URL}/webhook",
        secret_token=WEBHOOK_SECRET,
        drop_pending_updates=True,
    )
    logging.info("webhook set: %s/webhook", WEBHOOK_URL)

async def main():
    asyncio.create_task(auto_db_maintenance())
    if WEBHOOK_URL:
        await start_webhook()
        await asyncio.Event().wait()
    else:
        await setup_bot_commands()
        await dp.start_polling(bot)

if __name__ == "__main__":
    asyncio.run(main())
