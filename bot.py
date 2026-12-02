import os, random, sqlite3, datetime, logging
from aiogram import Bot, Dispatcher, F
from aiogram.types import Message, CallbackQuery, InlineKeyboardMarkup, InlineKeyboardButton, Update
from aiogram.filters import Command
from aiohttp import web

logging.basicConfig(level=logging.INFO)
logging.getLogger("aiohttp").setLevel(logging.WARNING)

BOT_TOKEN = os.environ["BOT_TOKEN"]
WEBHOOK_URL = os.environ.get("WEBHOOK_URL", "").rstrip("/")
PORT = int(os.environ.get("PORT", 8080))

bot = Bot(token=BOT_TOKEN)
dp = Dispatcher()

# ---------------- база ----------------
DB_PATH = os.environ.get("DB_PATH", "game.db")
db = sqlite3.connect(DB_PATH)
db.execute("""CREATE TABLE IF NOT EXISTS users(
 chat INTEGER, uid INTEGER, bal INTEGER, bday TEXT,
 PRIMARY KEY(chat, uid))""")
db.commit()

def row(chat, uid):
    r = db.execute("SELECT bal, bday FROM users WHERE chat=? AND uid=?",
                   (chat, uid)).fetchone()
    return r if r else (0, "")

def setbal(chat, uid, v):
    bday = row(chat, uid)[1]
    db.execute("INSERT OR REPLACE INTO users VALUES(?,?,?,?)", (chat, uid, v, bday))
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

# ---------------- общие ----------------
GAMES = {}

MENU = (
    "⚡ EXTRACOIN — игры на 🪙\n\n"
    "🪙 б — баланс\n"
    "🎁 бонус — получить бонус (раз в день)\n"
    "🏆 топ — рейтинг чата\n\n"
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

def check_bet(m, bet):
    b = row(m.chat.id, m.from_user.id)[0]
    if bet <= 0:
        m.answer("Ставка должна быть больше нуля.")
        return False
    if bet > b:
        m.answer(f"Не хватает 🪙. У тебя {b}.")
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
    amount = int(g["bet"] * mult)
    chat, uid = g["chat"], g["uid"]
    setbal(chat, uid, row(chat, uid)[0] - g["bet"] + amount)
    return amount

def spend(m, bet):
    chat, uid = m.chat.id, m.from_user.id
    setbal(chat, uid, row(chat, uid)[0] - bet)

# ---------------- меню ----------------
@dp.message(Command("start"))
@dp.message(Command("menu"))
@dp.message(Command("help"))
async def cmd_start(m: Message):
    await m.answer(MENU)

@dp.message(Command("баланс"))
@dp.message(F.text.regexp(r"^б$"))
async def cmd_bal(m: Message):
    await m.answer(f"🪙 Твой баланс: {row(m.chat.id, m.from_user.id)[0]}")

@dp.message(Command("бонус"))
async def cmd_bonus(m: Message):
    got = claim_bonus(m.chat.id, m.from_user.id)
    if got is None:
        await m.answer("Бонус уже получен сегодня. Приходи завтра 😼")
    else:
        await m.answer(f"🎁 +{got} 🪙\nБаланс: {row(m.chat.id, m.from_user.id)[0]}")

@dp.message(Command("топ"))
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
        lines.append(f"{i}. {name} — {bal} 🪙")
    await m.answer("🏆 Топ чата:\n" + "\n".join(lines))

# ---------------- МИНЫ ----------------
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
    kb.append([InlineKeyboardButton(text=f"💰 Забрать {int(g['bet']*g['mult'])}",
                                    callback_data=f"mnc|{gid}")])
    return InlineKeyboardMarkup(inline_keyboard=kb)

@dp.message(F.text.regexp(r"^мины\s+(\d+)$"))
async def cmd_mines(m: Message):
    bet = int(m.text.split()[1])
    if not check_bet(m, bet):
        return
    board = [-1] * 3 + [0] * 22
    random.shuffle(board)
    gid = new_game(m.chat.id, m.from_user.id, "mines", bet,
                   board=board, opened=set(), mult=1.0)
    g = GAMES[gid]
    spend(m, bet)
    await m.answer("💣 Мины: 3 бомбы на поле 25.\nМножитель x1.00",
                   reply_markup=mines_kb(gid, g))

@dp.callback_query(F.data.regexp(r"^mn\|(\d+)\|(\d+)$"))
async def cb_mines(c: CallbackQuery):
    gid, idx = c.match.group(1), int(c.match.group(2))
    g = GAMES.get(gid)
    if not g or g["uid"] != c.from_user.id:
        return await c.answer("Это не твоя игра ❌")
    if idx in g["opened"]:
        return await c.answer("Уже открыто.")
    g["opened"].add(idx)
    if g["board"][idx] == -1:
        lose(g)
        GAMES.pop(gid, None)
        return await c.message.edit_text(f"💥 Бомба! Ставка {g['bet']} 🪙 сгорела.")
    g["mult"] *= 1.35
    if len(g["opened"]) == 22:
        amount = win(g, g["mult"])
        GAMES.pop(gid, None)
        return await c.message.edit_text(f"🎉 Все клетки чистые! Забрал {amount} 🪙")
    await c.message.edit_text(
        f"💣 Мины · множитель x{g['mult']:.2f} · забрать {int(g['bet']*g['mult'])}",
        reply_markup=mines_kb(gid, g))
    await c.answer()

@dp.callback_query(F.data.regexp(r"^mnc\|(\d+)$"))
async def cb_mines_cash(c: CallbackQuery):
    gid = c.match.group(1)
    g = GAMES.get(gid)
    if not g or g["uid"] != c.from_user.id:
        return await c.answer("Это не твоя игра ❌")
    amount = win(g, g["mult"])
    GAMES.pop(gid, None)
    await c.message.edit_text(f"💰 Забрал {amount} 🪙")
    await c.answer()

# ---------------- ДЖОКЕР ----------------
def joker_kb(gid, g):
    kb = []
    for r in range(3):
        done = r in g["rows_open"]
        t = "✅" if done else "❓ Открыть ряд"
        kb.append([InlineKeyboardButton(text=t, callback_data=f"jk|{gid}|{r}")])
    kb.append([InlineKeyboardButton(text=f"💰 Забрать {int(g['bet']*g['mult'])}",
                                    callback_data=f"jkc|{gid}")])
    return InlineKeyboardMarkup(inline_keyboard=kb)

@dp.message(F.text.regexp(r"^джокер\s+(\d+)$"))
async def cmd_joker(m: Message):
    bet = int(m.text.split()[1])
    if not check_bet(m, bet):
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

@dp.callback_query(F.data.regexp(r"^jk\|(\d+)\|(\d+)$"))
async def cb_joker(c: CallbackQuery):
    gid, r = c.match.group(1), int(c.match.group(2))
    g = GAMES.get(gid)
    if not g or g["uid"] != c.from_user.id:
        return await c.answer("Это не твоя игра ❌")
    if r in g["rows_open"]:
        return await c.answer("Этот ряд уже открыт.")
    g["rows_open"].add(r)
    g["mult"] *= 2.0
    if r not in g["joker_rows"]:
        lose(g)
        GAMES.pop(gid, None)
        return await c.message.edit_text("💀 Череп. Ставка сгорела.")
    await c.message.edit_text(f"🃏 Джокер найден! Множитель x{g['mult']:.2f}",
                              reply_markup=joker_kb(gid, g))
    await c.answer()

@dp.callback_query(F.data.regexp(r"^jkc\|(\d+)$"))
async def cb_joker_cash(c: CallbackQuery):
    gid = c.match.group(1)
    g = GAMES.get(gid)
    if not g or g["uid"] != c.from_user.id:
        return await c.answer("Это не твоя игра ❌")
    amount = win(g, g["mult"])
    GAMES.pop(gid, None)
    await c.message.edit_text(f"💰 Забрал {amount} 🪙")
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

@dp.message(F.text.regexp(r"^(21|блэкджек|бж)\s+(\d+)$"))
async def cmd_cards(m: Message):
    bet = int(m.text.split()[1])
    if not check_bet(m, bet):
        return
    mode = "bj" if m.text.startswith(("блэкджек", "бж")) else "21"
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
        return await m.answer(text + f"\n🎉 Ровно 21! Забрал {amount} 🪙")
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
            f"💥 Перебор! {cards_str(g['player'])}\nСтавка {g['bet']} 🪙 сгорела.")
    if t == 21:
        amount = win(g, 3.0 if g["mode"] == "bj" else 2.0)
        GAMES.pop(gid, None)
        return await c.message.edit_text(
            f"🎉 21! {cards_str(g['player'])}\nЗабрал {amount} 🪙")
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
        res = f"🎉 Ты выиграл! Забрал {amount} 🪙"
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
@dp.message(F.text.regexp(r"^куб\s+(\d+)\s+(\d+)$"))
async def cmd_cube(m: Message):
    parts = m.text.split()
    bet, n = int(parts[1]), int(parts[2])
    if not check_bet(m, bet):
        return
    if not 1 <= n <= 6:
        return await m.answer("Число от 1 до 6.")
    dice = random.randint(1, 6)
    g = {"bet": bet, "chat": m.chat.id, "uid": m.from_user.id}
    if dice == n:
        amount = win(g, 6.0)
        await m.answer(f"🎲 Выпало {dice}! Угадал! Забрал {amount} 🪙")
    else:
        lose(g)
        await m.answer(f"🎲 Выпало {dice}. Не угадал 💀")

@dp.message(F.text.regexp(r"^куб\s+(\d+)\s+(больше|меньше)\s+(\d+)$"))
async def cmd_cube_big(m: Message):
    parts = m.text.split()
    bet, side, n = int(parts[1]), parts[2], int(parts[3])
    if not check_bet(m, bet):
        return
    dice = random.randint(1, 6)
    ok = (dice > n) if side == "больше" else (dice < n)
    g = {"bet": bet, "chat": m.chat.id, "uid": m.from_user.id}
    if ok:
        amount = win(g, 2.0)
        await m.answer(f"🎲 Выпало {dice}. Верно! Забрал {amount} 🪙")
    else:
        lose(g)
        await m.answer(f"🎲 Выпало {dice}. Не угадал 💀")

# ---------------- РУЛЕТКА ----------------
@dp.message(F.text.regexp(r"^рул\s+(\d+)\s+(\S+)$"))
async def cmd_roul(m: Message):
    bet = int(m.text.split()[1])
    target = m.text.split()[2].lower()
    if not check_bet(m, bet):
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
    g = {"bet": bet, "chat": m.chat.id, "uid": m.from_user.id}
    if won:
        amount = win(g, mult)
        await m.answer(f"🎡 Выиграл! Забрал {amount} 🪙")
    else:
        lose(g)
        await m.answer("🎡 Мимо. Ставка сгорела 💀")

# ---------------- СЛОТЫ ----------------
SLOT_SYM = ["🍒", "🍋", "🍊", "🍉", "🔔", "⭐", "💎", "7️⃣"]

@dp.message(F.text.regexp(r"^слот\s+(\d+)$"))
async def cmd_slot(m: Message):
    bet = int(m.text.split()[1])
    if not check_bet(m, bet):
        return
    grid = [[random.choice(SLOT_SYM) for _ in range(3)] for _ in range(3)]
    lines = [" | ".join(r) for r in grid]
    count = sum(1 for r in grid if r[0] == r[1] == r[2])
    if count >= 3:
        mult = 8.0
    elif count == 2:
        mult = 3.0
    elif count == 1:
        mult = 1.5
    else:
        mult = 0.0
    g = {"bet": bet, "chat": m.chat.id, "uid": m.from_user.id}
    text = "🎰 Слоты:\n" + "\n".join(lines)
    if mult > 0:
        amount = win(g, mult)
        text += f"\n\n🎉 Линий: {count}! Забрал {amount} 🪙"
    else:
        lose(g)
        text += "\n\n💥 Мимо. Ставка сгорела."
    await m.answer(text)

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
    await bot.set_webhook(f"{WEBHOOK_URL}/webhook")
    logging.info("webhook set: %s/webhook", WEBHOOK_URL)

async def main():
    if WEBHOOK_URL:
        await start_webhook()
        await asyncio.Event().wait()
    else:
        await dp.start_polling(bot)

if __name__ == "__main__":
    import asyncio
    asyncio.run(main())