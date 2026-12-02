import os, random, sqlite3, datetime, logging, asyncio
from aiogram import Bot, Dispatcher, F
from aiogram.types import (
    Message,
    CallbackQuery,
    InlineKeyboardMarkup,
    InlineKeyboardButton,
    ReplyKeyboardMarkup,
    KeyboardButton,
    BotCommand,
    Update,
)
from aiogram.filters import Command
from aiohttp import web

logging.basicConfig(level=logging.INFO)
logging.getLogger("aiohttp").setLevel(logging.WARNING)

BOT_TOKEN = os.environ["BOT_TOKEN"]
WEBHOOK_URL = os.environ.get("WEBHOOK_URL", "").rstrip("/")
PORT = int(os.environ.get("PORT", 8080))
ADMIN_ID = int(os.environ.get("ADMIN_ID", 0))
DAILY_TRANSFER_LIMIT = 10_000_000

bot = Bot(token=BOT_TOKEN)
dp = Dispatcher()

def is_admin(uid: int) -> bool:
    return ADMIN_ID != 0 and uid == ADMIN_ID

# ---------------- база ----------------
DB_PATH = os.environ.get("DB_PATH", "game.db")
db = sqlite3.connect(DB_PATH)
db.execute("""CREATE TABLE IF NOT EXISTS users(
 chat INTEGER, uid INTEGER, bal INTEGER, bday TEXT,
 PRIMARY KEY(chat, uid))""")
db.execute("""CREATE TABLE IF NOT EXISTS transfers(
 chat INTEGER, uid INTEGER, tday TEXT, sent INTEGER DEFAULT 0, unlimited INTEGER DEFAULT 0,
 PRIMARY KEY(chat, uid))""")
db.execute("""CREATE TABLE IF NOT EXISTS luck(
 chat INTEGER, uid INTEGER, mult INTEGER DEFAULT 1,
 PRIMARY KEY(chat, uid))""")
db.commit()

def row(chat, uid):
    r = db.execute("SELECT bal, bday FROM users WHERE chat=? AND uid=?",
                   (chat, uid)).fetchone()
    return r if r else (0, "")

def setbal(chat, uid, v):
    bday = row(chat, uid)[1]
    db.execute("INSERT OR REPLACE INTO users VALUES(?,?,?,?)", (chat, uid, max(0, v), bday))
    db.commit()

def get_luck(chat, uid) -> int:
    r = db.execute("SELECT mult FROM luck WHERE chat=? AND uid=?", (chat, uid)).fetchone()
    return r[0] if r else 1

def set_luck(chat, uid, mult: int):
    db.execute("INSERT OR REPLACE INTO luck VALUES(?,?,?)", (chat, uid, max(1, mult)))
    db.commit()

def get_transfer_info(chat, uid):
    today = datetime.date.today().isoformat()
    r = db.execute("SELECT tday, sent, unlimited FROM transfers WHERE chat=? AND uid=?",
                   (chat, uid)).fetchone()
    if not r:
        return today, 0, 0
    tday, sent, unlimited = r
    if tday != today:
        sent = 0
        db.execute("INSERT OR REPLACE INTO transfers VALUES(?,?,?,?,?)",
                   (chat, uid, today, 0, unlimited))
        db.commit()
    return today, sent, unlimited

def add_transfer_sent(chat, uid, amount):
    today, sent, unlimited = get_transfer_info(chat, uid)
    db.execute("INSERT OR REPLACE INTO transfers VALUES(?,?,?,?,?)",
               (chat, uid, today, sent + amount, unlimited))
    db.commit()

def set_unlimited(chat, uid, flag: int):
    today, sent, _ = get_transfer_info(chat, uid)
    db.execute("INSERT OR REPLACE INTO transfers VALUES(?,?,?,?,?)",
               (chat, uid, today, sent, flag))
    db.commit()

def reset_daily_sent(chat, uid):
    today, _, unlimited = get_transfer_info(chat, uid)
    db.execute("INSERT OR REPLACE INTO transfers VALUES(?,?,?,?,?)",
               (chat, uid, today, 0, unlimited))
    db.commit()

def claim_bonus(chat, uid):
    today = datetime.date.today().isoformat()
    bal, bday = row(chat, uid)
    if bday == today:
        return None
    amount = 50000 if bal == 0 else 5000
    db.execute("INSERT OR REPLACE INTO users VALUES(?,?,?,?)",
               (chat, uid, bal + amount, today))
    db.commit()
    return amount
# ---------------- быстрое меню на / ----------------
async def setup_bot_commands():
    commands = [
        BotCommand(command="start", description="📋 Главное меню и список игр"),
        BotCommand(command="balance", description="💵 Проверить баланс, удачу и лимит"),
        BotCommand(command="bonus", description="🎁 Забрать ежедневный бонус"),
        BotCommand(command="top", description="🏆 Топ богачей чата"),
        BotCommand(command="help", description="ℹ️ Правила и команды"),
    ]
    await bot.set_my_commands(commands)

# ---------------- общие ----------------
GAMES = {}

def get_main_kb(uid: int) -> ReplyKeyboardMarkup:
    rows = [
        [KeyboardButton(text="💵 Баланс"), KeyboardButton(text="🎁 Бонус"), KeyboardButton(text="🏆 Топ")],
        [KeyboardButton(text="📋 Меню")],
    ]
    if is_admin(uid):
        rows.append([KeyboardButton(text="👑 Админ")])
    return ReplyKeyboardMarkup(keyboard=rows, resize_keyboard=True)

def admin_inline_kb() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[
        [
            InlineKeyboardButton(text="➕ +100 000 💵", callback_data="adm|add|100000"),
            InlineKeyboardButton(text="➕ +1 000 000 💵", callback_data="adm|add|1000000"),
        ],
        [
            InlineKeyboardButton(text="🍀 Себе x2", callback_data="adm|luck|2"),
            InlineKeyboardButton(text="🍀 Себе x5", callback_data="adm|luck|5"),
            InlineKeyboardButton(text="🍀 Себе x10", callback_data="adm|luck|10"),
            InlineKeyboardButton(text="🍀 Себе x100", callback_data="adm|luck|100"),
        ],
        [
            InlineKeyboardButton(text="🍀 Сбросить удачу (x1)", callback_data="adm|luck|1"),
            InlineKeyboardButton(text="🔄 Обнулить свой баланс", callback_data="adm|zero|0"),
        ],
        [
            InlineKeyboardButton(text="📊 Статистика", callback_data="adm|stat|0"),
        ],
    ])

MENU = (
    "⚡ EXTRACOIN — игры на 💵\n\n"
    "💵 б / /balance — баланс, удача и лимит переводов\n"
    "🎁 бонус / /bonus — ежедневный бонус\n"
    "💸 перевод 5000 — ответом на сообщение игрока (лимит 10 млн/день)\n"
    "🏆 топ / /top — рейтинг чата\n\n"
    "💣 мины 1000 — минное поле 5×5\n"
    "🃏 джокер 1000 — найди джокера\n"
    "🂡 21 1000 — набери ровно 21\n"
    "🂡 бж 1000 — блэкджек против дилера\n"
    "🎲 куб 1000 3 — угадай число 1–6\n"
    "🎲 куб 1000 больше 4 — больше / меньше\n"
    "🎡 рул 1000 к — рулетка: к=красное, ч=чёрное, з=зелёное\n"
    "🎡 рул 1000 17 — на конкретное число\n"
    "🎰 слот 1000 — слоты 3×3\n"
)

async def check_bet(m: Message, bet: int):
    b = row(m.chat.id, m.from_user.id)[0]
    if bet <= 0:
        await m.answer("Ставка должна быть больше нуля.")
        return False
    if bet > b:
        await m.answer(f"Не хватает 💵. У тебя {b}.")
        return False
    return True

def new_game(chat, uid, gtype, bet, **kw):
    gid = str(random.randint(100000, 999999))
    g = {"gid": gid, "chat": chat, "uid": uid, "type": gtype, "bet": bet}
    g.update(kw)
    GAMES[gid] = g
    return gid

def lose(g):
    setbal(g["chat"], g["uid"], row(g["chat"], g["uid"])[0])

def win(g, mult):
    chat, uid = g["chat"], g["uid"]
    luck = get_luck(chat, uid)
    amount = int(g["bet"] * mult * luck)
    setbal(chat, uid, row(chat, uid)[0] - g["bet"] + amount)
    return amount

def win_text(chat, uid, amount):
    luck = get_luck(chat, uid)
    return f"{amount} 💵 (🍀 x{luck})" if luck > 1 else f"{amount} 💵"

def spend(m, bet):
    chat, uid = m.chat.id, m.from_user.id
    setbal(chat, uid, row(chat, uid)[0] - bet)

def lucky_roll(chat, uid, base_win: bool) -> bool:
    if base_win:
        return True
    luck = get_luck(chat, uid)
    if luck <= 1:
        return False
    extra_tries = 1 if luck == 2 else (2 if luck == 5 else (4 if luck == 10 else 15))
    chance = 0.25 if luck < 10 else (0.5 if luck == 10 else 0.85)
    for _ in range(extra_tries):
        if random.random() < chance:
            return True
    return False
# ---------------- АДМИН-ПАНЕЛЬ ----------------
@dp.message(Command("admin"))
@dp.message(F.text.lower().in_({"админ", "👑 админ"}))
async def cmd_admin(m: Message):
    if not is_admin(m.from_user.id):
        return
    cur_luck = get_luck(m.chat.id, m.from_user.id)
    await m.answer(
        f"👑 Панель создателя (твоя удача: 🍀 x{cur_luck}):\n\n"
        "• Кнопки ниже — деньги и удача для себя\n"
        "• `себе 50000` — начислить себе любую сумму\n"
        "• `удача 2` / `5` / `10` / `100` / `1` — удача себе (или ответом на игрока)\n"
        "• Ответом на сообщение игрока:\n"
        "  — `выдать 50000` / `забрать 50000`\n"
        "  — `безлимит` — снять лимит переводов 10 млн/день\n"
        "  — `вернутьлимит` — вернуть лимит 10 млн/день\n"
        "  — `сброслимит` — обнулить переведённое за сегодня",
        reply_markup=admin_inline_kb(),
    )

@dp.callback_query(F.data.regexp(r"^adm\|(add|zero|stat|luck)\|(\d+)$"))
async def cb_admin(c: CallbackQuery):
    if not is_admin(c.from_user.id):
        return await c.answer("Доступ запрещён ❌", show_alert=True)
    action, val = c.match.group(1), int(c.match.group(2))
    chat, uid = c.message.chat.id, c.from_user.id
    if action == "add":
        new_bal = row(chat, uid)[0] + val
        setbal(chat, uid, new_bal)
        await c.answer(f"+{val} 💵 начислено!")
        await c.message.edit_text(
            f"👑 Панель создателя\n💵 Твой баланс: {new_bal}\n🍀 Твоя удача: x{get_luck(chat, uid)}",
            reply_markup=admin_inline_kb(),
        )
    elif action == "luck":
        set_luck(chat, uid, val)
        await c.answer(f"Установлена удача 🍀 x{val}!")
        await c.message.edit_text(
            f"👑 Панель создателя\n💵 Твой баланс: {row(chat, uid)[0]}\n🍀 Твоя удача: x{val}",
            reply_markup=admin_inline_kb(),
        )
    elif action == "zero":
        setbal(chat, uid, 0)
        await c.answer("Баланс обнулён")
        await c.message.edit_text(
            f"👑 Панель создателя\n💵 Твой баланс: 0\n🍀 Твоя удача: x{get_luck(chat, uid)}",
            reply_markup=admin_inline_kb(),
        )
    elif action == "stat":
        total_users = db.execute("SELECT COUNT(DISTINCT uid) FROM users").fetchone()[0]
        await c.answer()
        await c.message.edit_text(
            f"👑 Панель создателя\n👥 Уникальных игроков в базе: {total_users}\n🎮 Активных игр сейчас: {len(GAMES)}",
            reply_markup=admin_inline_kb(),
        )

@dp.message(F.text.regexp(r"(?i)^удача\s+(1|2|5|10|100)$"))
async def cmd_admin_luck(m: Message):
    if not is_admin(m.from_user.id):
        return
    mult = int(m.text.split()[1])
    if m.reply_to_message:
        target = m.reply_to_message.from_user
        set_luck(m.chat.id, target.id, mult)
        await m.answer(f"👑 Игроку {target.first_name} установлена удача 🍀 x{mult}!")
    else:
        set_luck(m.chat.id, m.from_user.id, mult)
        await m.answer(f"👑 Тебе установлена удача 🍀 x{mult}!")

@dp.message(F.text.regexp(r"(?i)^себе\s+(\d+)$"))
async def cmd_admin_self(m: Message):
    if not is_admin(m.from_user.id):
        return
    amount = int(m.text.split()[1])
    new_bal = row(m.chat.id, m.from_user.id)[0] + amount
    setbal(m.chat.id, m.from_user.id, new_bal)
    await m.answer(f"👑 Начислено +{amount} 💵\nТвой баланс: {new_bal}")

@dp.message(F.text.regexp(r"(?i)^(выдать|забрать)\s+(\d+)$"))
async def cmd_admin_give(m: Message):
    if not is_admin(m.from_user.id):
        return
    if not m.reply_to_message:
        return await m.answer("Используй эту команду ответом (Reply) на сообщение игрока.")
    parts = m.text.split()
    action, amount = parts[0].lower(), int(parts[1])
    target = m.reply_to_message.from_user
    cur = row(m.chat.id, target.id)[0]
    new_bal = cur + amount if action == "выдать" else max(0, cur - amount)
    setbal(m.chat.id, target.id, new_bal)
    sign = "+" if action == "выдать" else "-"
    await m.answer(f"👑 {target.first_name}: {sign}{amount} 💵\nНовый баланс: {new_bal} 💵")

@dp.message(F.text.lower().in_({"безлимит", "снятьлимит"}))
async def cmd_admin_unlim(m: Message):
    if not is_admin(m.from_user.id):
        return
    if not m.reply_to_message:
        return await m.answer("Ответь (Reply) этой командой на сообщение игрока.")
    target = m.reply_to_message.from_user
    set_unlimited(m.chat.id, target.id, 1)
    await m.answer(f"👑 Для игрока {target.first_name} снят дневной лимит переводов (безлимит ♾️).")

@dp.message(F.text.lower().in_({"вернутьлимит", "лимит"}))
async def cmd_admin_relim(m: Message):
    if not is_admin(m.from_user.id):
        return
    if not m.reply_to_message:
        return await m.answer("Ответь (Reply) этой командой на сообщение игрока.")
    target = m.reply_to_message.from_user
    set_unlimited(m.chat.id, target.id, 0)
    await m.answer(f"👑 Для игрока {target.first_name} возвращён лимит 10 000 000 💵 в день.")

@dp.message(F.text.lower() == "сброслимит")
async def cmd_admin_reset_lim(m: Message):
    if not is_admin(m.from_user.id):
        return
    if not m.reply_to_message:
        return await m.answer("Ответь (Reply) этой командой на сообщение игрока.")
    target = m.reply_to_message.from_user
    reset_daily_sent(m.chat.id, target.id)
    await m.answer(f"👑 Дневной счётчик переводов для {target.first_name} сброшен на 0.")

# ---------------- ПЕРЕВОДЫ МЕЖДУ ИГРОКАМИ ----------------
@dp.message(F.text.regexp(r"(?i)^(перевод|передать|дать)\s+(\d+)$"))
async def cmd_transfer(m: Message):
    if not m.reply_to_message:
        return await m.answer("Чтобы перевести 💵, ответь (Reply) на сообщение игрока и напиши:\n`перевод 5000`")
    sender = m.from_user
    target = m.reply_to_message.from_user
    if target.is_bot:
        return await m.answer("Ботам переводить 💵 нельзя.")
    if target.id == sender.id:
        return await m.answer("Нельзя перевести деньги самому себе.")

    amount = int(m.text.split()[1])
    if amount <= 0:
        return await m.answer("Сумма перевода должна быть больше нуля.")

    chat = m.chat.id
    sender_bal = row(chat, sender.id)[0]
    if amount > sender_bal:
        return await m.answer(f"Не хватает 💵. Твой баланс: {sender_bal}")

    _, sent_today, unlimited = get_transfer_info(chat, sender.id)
    if not is_admin(sender.id) and unlimited == 0:
        left = DAILY_TRANSFER_LIMIT - sent_today
        if amount > left:
            return await m.answer(
                f"🚫 Превышен дневной лимит переводов (10 000 000 💵 в день).\n"
                f"Сегодня уже переведено: {sent_today} 💵\n"
                f"Осталось доступно сегодня: {max(0, left)} 💵"
            )

    setbal(chat, sender.id, sender_bal - amount)
    setbal(chat, target.id, row(chat, target.id)[0] + amount)
    if not is_admin(sender.id) and unlimited == 0:
        add_transfer_sent(chat, sender.id, amount)

    await m.answer(
        f"💸 {sender.first_name} перевёл(а) {amount} 💵 игроку {target.first_name}!"
    )

# ---------------- меню ----------------
@dp.message(Command("start", "menu", "help"))
@dp.message(F.text.lower().in_({"меню", "📋 меню", "помощь"}))
async def cmd_start(m: Message):
    await m.answer(MENU, reply_markup=get_main_kb(m.from_user.id))

@dp.message(Command("balance", "bal", "баланс"))
@dp.message(F.text.lower().in_({"б", "баланс", "💵 баланс"}))
async def cmd_bal(m: Message):
    bal = row(m.chat.id, m.from_user.id)[0]
    luck = get_luck(m.chat.id, m.from_user.id)
    _, sent_today, unlimited = get_transfer_info(m.chat.id, m.from_user.id)
    if is_admin(m.from_user.id) or unlimited == 1:
        lim_text = "♾️ безлимит"
    else:
        lim_text = f"{max(0, DAILY_TRANSFER_LIMIT - sent_today)} / {DAILY_TRANSFER_LIMIT} 💵"
    await m.answer(
        f"💵 Твой баланс: {bal}\n🍀 Удача: x{luck}\n💸 Лимит переводов сегодня: {lim_text}",
        reply_markup=get_main_kb(m.from_user.id),
    )

@dp.message(Command("bonus", "бонус"))
@dp.message(F.text.lower().in_({"бонус", "🎁 бонус", "получить бонус"}))
async def cmd_bonus(m: Message):
    got = claim_bonus(m.chat.id, m.from_user.id)
    if got is None:
        await m.answer("Бонус уже получен сегодня. Приходи завтра 😼", reply_markup=get_main_kb(m.from_user.id))
    else:
        await m.answer(f"🎁 +{got} 💵\nБаланс: {row(m.chat.id, m.from_user.id)[0]}", reply_markup=get_main_kb(m.from_user.id))

@dp.message(Command("top", "топ"))
@dp.message(F.text.lower().in_({"топ", "🏆 топ"}))
async def cmd_top(m: Message):
    r = db.execute("SELECT uid, bal FROM users WHERE chat=? ORDER BY bal DESC LIMIT 5",
                   (m.chat.id,)).fetchall()
    if not r:
        return await m.answer("Пока пусто. Сыграй первым!")
    lines = []
    for i, (uid, bal) in enumerate(r, 1):
        try:
            name = (await bot.get_chat_member(m.chat.id, uid)).user.first_name or "?"
        except Exception:
            name = "?"
        lines.append(f"{i}. {name} — {bal} 💵")
    await m.answer("🏆 Топ чата:\n" + "\n".join(lines))
# ---------------- МИНЫ ----------------
# ---------------- МИНЫ ----------------
def mines_kb(gid, g):
    kb = []
    luck = get_luck(g["chat"], g["uid"])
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
    potential = int(g["bet"] * g["mult"] * luck)
    kb.append([InlineKeyboardButton(text=f"💰 Забрать {potential}",
                                    callback_data=f"mnc|{gid}")])
    return InlineKeyboardMarkup(inline_keyboard=kb)

@dp.message(F.text.regexp(r"(?i)^мины\s+(\d+)$"))
async def cmd_mines(m: Message):
    bet = int(m.text.split()[1])
    if not await check_bet(m, bet):
        return
    board = [-1] * 3 + [0] * 22
    random.shuffle(board)
    gid = new_game(m.chat.id, m.from_user.id, "mines", bet,
                   board=board, opened=set(), mult=1.0)
    g = GAMES[gid]
    spend(m, bet)
    await m.answer("💣 Мины: 3 бомбы на поле 25.\nМножитель x1.00",
                   reply_markup=mines_kb(gid, g))

@dp.callback_query(F.data.startswith("mn|"))
async def cb_mines(c: CallbackQuery):
    parts = c.data.split("|")
    gid, idx = parts[1], int(parts[2])
    g = GAMES.get(gid)
    if not g:
        return await c.answer("Игра устарела, начни новую ⏳", show_alert=True)
    if g["uid"] != c.from_user.id:
        return await c.answer("Это не твоя игра ❌", show_alert=True)
    if idx in g["opened"]:
        return await c.answer("Уже открыто.")

    luck = get_luck(g["chat"], g["uid"])
    if g["board"][idx] == -1 and luck > 1:
        save_chance = 0.4 if luck == 2 else (0.65 if luck == 5 else (0.85 if luck == 10 else 0.97))
        if random.random() < save_chance:
            safe_cells = [i for i in range(25) if i not in g["opened"] and g["board"][i] == 0]
            if safe_cells:
                swap = random.choice(safe_cells)
                g["board"][idx], g["board"][swap] = 0, -1

    g["opened"].add(idx)
    if g["board"][idx] == -1:
        lose(g)
        GAMES.pop(gid, None)
        return await c.message.edit_text(f"💥 Бомба! Ставка {g['bet']} 💵 сгорела.")
    g["mult"] *= 1.35
    if len(g["opened"]) == 22:
        amount = win(g, g["mult"])
        GAMES.pop(gid, None)
        return await c.message.edit_text(f"🎉 Все клетки чистые! Забрал {win_text(g['chat'], g['uid'], amount)}")
    potential = int(g["bet"] * g["mult"] * luck)
    await c.message.edit_text(
        f"💣 Мины · множитель x{g['mult']:.2f} · забрать {potential}",
        reply_markup=mines_kb(gid, g))
    await c.answer()

@dp.callback_query(F.data.startswith("mnc|"))
async def cb_mines_cash(c: CallbackQuery):
    gid = c.data.split("|")[1]
    g = GAMES.get(gid)
    if not g:
        return await c.answer("Игра устарела ⏳", show_alert=True)
    if g["uid"] != c.from_user.id:
        return await c.answer("Это не твоя игра ❌", show_alert=True)
    amount = win(g, g["mult"])
    GAMES.pop(gid, None)
    await c.message.edit_text(f"💰 Забрал {win_text(g['chat'], g['uid'], amount)}")
    await c.answer()

# ---------------- ДЖОКЕР ----------------
def joker_kb(gid, g):
    kb = []
    luck = get_luck(g["chat"], g["uid"])
    for r in range(3):
        done = r in g["rows_open"]
        t = "✅" if done else "❓ Открыть ряд"
        kb.append([InlineKeyboardButton(text=t, callback_data=f"jk|{gid}|{r}")])
    potential = int(g["bet"] * g["mult"] * luck)
    kb.append([InlineKeyboardButton(text=f"💰 Забрать {potential}",
                                    callback_data=f"jkc|{gid}")])
    return InlineKeyboardMarkup(inline_keyboard=kb)

@dp.message(F.text.regexp(r"(?i)^джокер\s+(\d+)$"))
async def cmd_joker(m: Message):
    bet = int(m.text.split()[1])
    if not await check_bet(m, bet):
        return
    joker_rows = {random.randint(0, 2)}
    rows = []
    for i in range(3):
        r = ["💀"] * 5
        if i in joker_rows:
            r[random.randint(0, 4)] = "🃏"
        random.shuffle(r)
        rows.append(r)
    gid = new_game(m.chat.id, m.from_user.id, "joker", bet,
                   rows=rows, rows_open=set(), mult=1.0, joker_rows=joker_rows)
    g = GAMES[gid]
    spend(m, bet)
    await m.answer("🃏 Джокер: в каждом ряду один джокер и четыре черепа.\n"
                   "Открывай ряды, множитель растёт.",
                   reply_markup=joker_kb(gid, g))

@dp.callback_query(F.data.startswith("jk|"))
async def cb_joker(c: CallbackQuery):
    parts = c.data.split("|")
    gid, r = parts[1], int(parts[2])
    g = GAMES.get(gid)
    if not g:
        return await c.answer("Игра устарела, начни новую ⏳", show_alert=True)
    if g["uid"] != c.from_user.id:
        return await c.answer("Это не твоя игра ❌", show_alert=True)
    if r in g["rows_open"]:
        return await c.answer("Этот ряд уже открыт.")

    luck = get_luck(g["chat"], g["uid"])
    if r not in g["joker_rows"] and luck > 1:
        save_chance = 0.35 if luck == 2 else (0.6 if luck == 5 else (0.8 if luck == 10 else 0.95))
        if random.random() < save_chance:
            g["joker_rows"].add(r)

    g["rows_open"].add(r)
    g["mult"] *= 2.0
    if r not in g["joker_rows"]:
        lose(g)
        GAMES.pop(gid, None)
        return await c.message.edit_text("💀 Череп. Ставка сгорела.")
    await c.message.edit_text(
        f"🃏 Джокер найден! Множитель x{g['mult']:.2f}",
        reply_markup=joker_kb(gid, g))
    await c.answer()

@dp.callback_query(F.data.startswith("jkc|"))
async def cb_joker_cash(c: CallbackQuery):
    gid = c.data.split("|")[1]
    g = GAMES.get(gid)
    if not g:
        return await c.answer("Игра устарела ⏳", show_alert=True)
    if g["uid"] != c.from_user.id:
        return await c.answer("Это не твоя игра ❌", show_alert=True)
    amount = win(g, g["mult"])
    GAMES.pop(gid, None)
    await c.message.edit_text(f"💰 Забрал {win_text(g['chat'], g['uid'], amount)}")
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
    return " ".join(cards) + f"  = {total(cards)}"

def card_kb(gid):
    return InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="🃏 Добрать", callback_data=f"cd|{gid}")],
        [InlineKeyboardButton(text="✋ Стоп", callback_data=f"cs|{gid}")],
    ])

@dp.message(F.text.regexp(r"(?i)^(21|блэкджек|бж)\s+(\d+)$"))
async def cmd_cards(m: Message):
    bet = int(m.text.split()[1])
    if not await check_bet(m, bet):
        return
    mode = "bj" if m.text.lower().startswith(("блэкджек", "бж")) else "21"
    deck = new_deck()
    random.shuffle(deck)
    player = [deck.pop(), deck.pop()]
    dealer = [deck.pop()]
    gid = new_game(m.chat.id, m.from_user.id, "cards", bet,
                   deck=deck, player=player, dealer=dealer, mode=mode)
    g = GAMES[gid]
    spend(m, bet)
    hint = "собери ровно 21" if mode == "bj" else "не хватит — больше 21 = проигрыш"
    text = (f"🂡 Блэкджек: {hint}\n\n"
            f"Твои: {cards_str(player)}\nДилер: {dealer[0]} ?\n")
    if total(player) == 21:
        amount = win(g, 3.0 if mode == "bj" else 2.0)
        GAMES.pop(gid, None)
        return await m.answer(text + f"\n🎉 Ровно 21! Забрал {win_text(g['chat'], g['uid'], amount)}")
    await m.answer(text, reply_markup=card_kb(gid))

@dp.callback_query(F.data.regexp(r"^cd\|(\d+)$"))
async def cb_hit(c: CallbackQuery):
    gid = c.match.group(1)
    g = GAMES.get(gid)
    if not g or g["uid"] != c.from_user.id:
        return await c.answer("Это не твоя игра ❌")
    if not g["deck"]:
        return await c.answer("Колода кончилась.")
    g["player"].append(g["deck"].pop())
    t = total(g["player"])
    if t > 21:
        lose(g)
        GAMES.pop(gid, None)
        return await c.message.edit_text(
            f"💥 Перебор! {cards_str(g['player'])}\nСтавка {g['bet']} 💵 сгорела.")
    if t == 21:
        amount = win(g, 3.0 if g["mode"] == "bj" else 2.0)
        GAMES.pop(gid, None)
        return await c.message.edit_text(
            f"🎉 21! {cards_str(g['player'])}\nЗабрал {win_text(g['chat'], g['uid'], amount)}")
    await c.message.edit_text(
        f"Твои: {cards_str(g['player'])}\nДилер: {g['dealer'][0]} ?",
        reply_markup=card_kb(gid))
    await c.answer()

@dp.callback_query(F.data.regexp(r"^cs\|(\d+)$"))
async def cb_stand(c: CallbackQuery):
    gid = c.match.group(1)
    g = GAMES.get(gid)
    if not g or g["uid"] != c.from_user.id:
        return await c.answer("Это не твоя игра ❌")
    while total(g["dealer"]) < 17 and g["deck"]:
        g["dealer"].append(g["deck"].pop())
    pt, dt = total(g["player"]), total(g["dealer"])
    if dt > 21 or pt > dt:
        amount = win(g, 2.0)
        res = f"🎉 Ты выиграл! Забрал {win_text(g['chat'], g['uid'], amount)}"
    elif pt == dt:
        setbal(g["chat"], g["uid"], row(g["chat"], g["uid"])[0] + int(g["bet"] * 0.5))
        res = "🤝 Ничья. Вернул половину ставки."
    else:
        lose(g)
        res = f"💥 Проиграл. Дилер: {cards_str(g['dealer'])}"
    GAMES.pop(gid, None)
    await c.message.edit_text(
        f"Твои: {cards_str(g['player'])}\nДилер: {cards_str(g['dealer'])}\n\n{res}")
    await c.answer()

# ---------------- КУБ ----------------
@dp.message(F.text.regexp(r"(?i)^куб\s+(\d+)\s+(\d+)$"))
async def cmd_cube(m: Message):
    parts = m.text.split()
    bet, n = int(parts[1]), int(parts[2])
    if not await check_bet(m, bet):
        return
    if not 1 <= n <= 6:
        return await m.answer("Число от 1 до 6.")
    dice = random.randint(1, 6)
    won = lucky_roll(m.chat.id, m.from_user.id, dice == n)
    if won:
        dice = n
    g = {"bet": bet, "chat": m.chat.id, "uid": m.from_user.id}
    if won:
        amount = win(g, 6.0)
        await m.answer(f"🎲 Выпало {dice}! Угадал! Забрал {win_text(g['chat'], g['uid'], amount)}")
    else:
        lose(g)
        await m.answer(f"🎲 Выпало {dice}. Не угадал 💀")

@dp.message(F.text.regexp(r"(?i)^куб\s+(\d+)\s+(больше|меньше)\s+(\d+)$"))
async def cmd_cube_big(m: Message):
    parts = m.text.split()
    bet, side, n = int(parts[1]), parts[2].lower(), int(parts[3])
    if not await check_bet(m, bet):
        return
    dice = random.randint(1, 6)
    ok = (dice > n) if side == "больше" else (dice < n)
    if not ok and lucky_roll(m.chat.id, m.from_user.id, False):
        valid = [d for d in range(1, 7) if ((d > n) if side == "больше" else (d < n))]
        if valid:
            dice = random.choice(valid)
            ok = True
    g = {"bet": bet, "chat": m.chat.id, "uid": m.from_user.id}
    if ok:
        amount = win(g, 2.0)
        await m.answer(f"🎲 Выпало {dice}. Верно! Забрал {win_text(g['chat'], g['uid'], amount)}")
    else:
        lose(g)
        await m.answer(f"🎲 Выпало {dice}. Не угадал 💀")

# ---------------- РУЛЕТКА ----------------
@dp.message(F.text.regexp(r"(?i)^рул\s+(\d+)\s+(\S+)$"))
async def cmd_roul(m: Message):
    bet = int(m.text.split()[1])
    target = m.text.split()[2].lower()
    if not await check_bet(m, bet):
        return
    if target in ("к", "кр", "крас"):
        won = random.choice([True] * 18 + [False] * 18)
        mult = 2.0
    elif target in ("ч", "черн"):
        won = random.choice([True] * 18 + [False] * 18)
        mult = 2.0
    elif target in ("з", "зел"):
        won = random.random() < 1 / 37
        mult = 36.0
    else:
        try:
            num = int(target)
        except ValueError:
            return await m.answer("Ставь: к, ч, з или число 0–36.")
        if not 0 <= num <= 36:
            return await m.answer("Число от 0 до 36.")
        won = random.randint(0, 36) == num
        mult = 36.0
    won = lucky_roll(m.chat.id, m.from_user.id, won)
    g = {"bet": bet, "chat": m.chat.id, "uid": m.from_user.id}
    if won:
        amount = win(g, mult)
        await m.answer(f"🎡 Выиграл! Забрал {win_text(g['chat'], g['uid'], amount)}")
    else:
        lose(g)
        await m.answer("🎡 Мимо. Ставка сгорела 💀")

# ---------------- СЛОТЫ (АНИМИРОВАННЫЙ 🎰) ----------------
def slot_mult(val: int) -> float:
    if val == 64:
        return 10.0  # 7️⃣ 7️⃣ 7️⃣
    if val in (1, 22, 43):
        return 3.0   # три одинаковых (BAR, ягоды или лимоны)
    v = val - 1
    c1, c2, c3 = v % 4, (v // 4) % 4, (v // 16) % 4
    if c1 == c2 or c2 == c3 or c1 == c3:
        return 1.5   # любые 2 одинаковых символа
    return 0.0

@dp.message(F.text.regexp(r"(?i)^слот\s+(\d+)$"))
async def cmd_slot(m: Message):
    bet = int(m.text.split()[1])
    if not await check_bet(m, bet):
        return

    msg = await m.answer_dice(emoji="🎰")
    val = msg.dice.value  # от 1 до 64
    mult = slot_mult(val)

    await asyncio.sleep(2.2)

    g = {"bet": bet, "chat": m.chat.id, "uid": m.from_user.id}
    if mult > 0:
        amount = win(g, mult)
        label = "🔥 ДЖЕКПОТ 777 (x10)!" if mult == 10.0 else (
            "🎉 Три одинаковых (x3)!" if mult == 3.0 else "✨ Два одинаковых (x1.5)!"
        )
        await m.reply(f"{label}\nЗабрал {win_text(g['chat'], g['uid'], amount)}")
    else:
        lose(g)
        await m.reply("💥 Все символы разные. Ставка сгорела.")


# ---------------- вебхук / поллинг ----------------
async def webhook_handler(request: web.Request):
    data = await request.json()
    try:
        await dp.feed_update(bot, Update.model_validate(data, context={"bot": bot}))
    except Exception as e:
        logging.warning("update error: %s", e)
    return web.Response(text="ok")

async def health(request: web.Request):
    return web.Response(text="ok")

async def start_webhook():
    app = web.Application()
    app.router.add_post("/webhook", webhook_handler)
    app.router.add_get("/", health)
    runner = web.AppRunner(app)
    await runner.setup()
    site = web.TCPSite(runner, "0.0.0.0", PORT)
    await site.start()
    await setup_bot_commands()
    await bot.set_webhook(f"{WEBHOOK_URL}/webhook")
    logging.info("webhook set: %s/webhook", WEBHOOK_URL)

async def main():
    if WEBHOOK_URL:
        await start_webhook()
        await asyncio.Event().wait()
    else:
        await setup_bot_commands()
        await dp.start_polling(bot)

if __name__ == "__main__":
    asyncio.run(main())
