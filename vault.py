"""Kalitlar va shifrlangan baza. Ishga tushirish: python vault.py"""
import asyncio, base64, hashlib, json, logging, os, re, secrets, time, zlib
from datetime import datetime

from aiohttp import web
from aiogram import Bot, Dispatcher, F, Router
from aiogram.exceptions import TelegramBadRequest
from aiogram.filters import Command
from telethon.tl.types import InputMessagesFilterPinned
from aiogram.types import (BufferedInputFile, CallbackQuery, InlineKeyboardButton as Btn,
                           InlineKeyboardMarkup as Kb, InputMediaDocument, KeyboardButton,
                           Message, ReplyKeyboardMarkup, ReplyKeyboardRemove)
from cryptography.fernet import Fernet, InvalidToken
from telethon import TelegramClient
from telethon.sessions import StringSession

import bot

OWNERS = frozenset(bot.ALLOWED)  # faqat env'dagi ID'lar
FERNET = Fernet(base64.urlsafe_b64encode(hashlib.sha256(os.environ["DB_KEY"].encode()).digest()))
DB_NAME, TOPIC = "baza.enc", "🔐 Baza"

data = {"keys": {}, "used": {}}
db_msg = None
ready = dirty = False
tg: Bot
lock = asyncio.Lock()
router = Router()
state: dict[int, dict] = {}       # egasining qadami
waiting: dict[int, str] = {}      # raqami kutilayotganlar: uid -> kalit id
tries: dict[int, list] = {}


def now():
    return datetime.now(bot.TZ).strftime("%Y-%m-%d %H:%M")


def canon(s):
    return re.sub(r"[’‘ʻʼ`]", "'", s.strip())


# ---------- baza va indeks ----------
IDX_NAME = "index.enc"
idx_msg = None
idx_hash = b""
db_ids: set[int] = set()
original_load = bot.load_history


async def load_index(client):
    """Ishga tushishda qadalgan indeksni o'qiydi. /reload esa to'liq qayta o'qiydi."""
    global idx_msg
    bot.cache["last"] = 0
    if ready:
        return
    async for msg in client.iter_messages(bot.GROUP_ID, filter=InputMessagesFilterPinned):
        if not msg.file or msg.file.name != IDX_NAME:
            continue
        try:
            raw = FERNET.decrypt(await client.download_media(msg, bytes))
        except InvalidToken:
            continue
        idx = json.loads(zlib.decompress(raw))
        for row in idx["items"]:
            bot.items.setdefault(row[0], bot.Item(*row))
        bot.topics.update({int(k): v for k, v in idx["topics"].items()})
        bot.cache["last"] = idx["last"]
        db_ids.update(idx["db"])
        idx_msg = msg.id
        return


async def load_with_db():
    global db_msg, ready
    await original_load()
    found = {i.id for i in bot.items.values() if i.name == DB_NAME} | db_ids
    for mid, item in list(bot.items.items()):  # xizmat fayllari qidiruvda ko'rinmasin
        if item.name in (DB_NAME, IDX_NAME):
            bot.items.pop(mid)
    if ready:
        return
    if found:
        client = TelegramClient(StringSession(os.environ["SESSION_STRING"]),
                                int(os.environ["API_ID"]), os.environ["API_HASH"])
        await client.connect()
        try:
            await client.get_dialogs()
            bad = False
            for mid in sorted(found, reverse=True):
                msg = await client.get_messages(bot.GROUP_ID, ids=mid)
                if not msg:
                    continue
                try:
                    data.update(json.loads(FERNET.decrypt(await client.download_media(msg, bytes))))
                    db_msg = mid
                    break
                except InvalidToken:
                    bad = True
            if bad and not db_msg:
                raise RuntimeError("Baza ochilmadi: DB_KEY noto'g'ri.")
        finally:
            await client.disconnect()
    bot.GUESTS.update(r["uid"] for r in data["used"].values() if r["active"])
    ready = True


bot.load_index = load_index
bot.load_history = load_with_db


async def baza_topic():
    tid = next((t for t, n in bot.topics.items() if n == TOPIC), None)
    if not tid:
        tid = (await tg.create_forum_topic(bot.GROUP_ID, TOPIC)).message_thread_id
        bot.topics[tid] = TOPIC
    return tid


async def put(mid, name, blob, pin=False):
    """Xabarni yangilaydi; o'chirilgan bo'lsa yangisini yuboradi."""
    file = BufferedInputFile(FERNET.encrypt(blob), name)
    if mid:
        try:
            await tg.edit_message_media(media=InputMediaDocument(media=file),
                                        chat_id=bot.GROUP_ID, message_id=mid)
            return mid
        except TelegramBadRequest as e:
            if "not modified" in e.message:
                return mid
            if "not found" not in e.message:
                raise
    tid = await baza_topic()
    try:
        sent = await tg.send_document(bot.GROUP_ID, file, message_thread_id=tid)
    except TelegramBadRequest as e:
        if "thread not found" not in e.message:
            raise
        bot.topics.pop(tid, None)
        sent = await tg.send_document(bot.GROUP_ID, file, message_thread_id=await baza_topic())
    if pin:
        try:
            await tg.pin_chat_message(bot.GROUP_ID, sent.message_id, disable_notification=True)
        except TelegramBadRequest as e:
            logging.warning("Indeks qadalmadi: %s", e.message)
    return sent.message_id


async def save():
    global db_msg, dirty
    async with lock:
        dirty = False
        db_msg = await put(db_msg, DB_NAME, json.dumps(data).encode())


async def save_index():
    global idx_msg, idx_hash
    async with lock:
        raw = json.dumps({"last": max(bot.items, default=0), "db": [db_msg] if db_msg else [],
                          "topics": bot.topics, "items": list(bot.items.values())}).encode()
        digest = hashlib.sha256(raw).digest()
        if digest == idx_hash:
            return
        idx_msg = await put(idx_msg, IDX_NAME, zlib.compress(raw), pin=True)
        idx_hash = digest


async def saver():
    global dirty
    while True:
        await asyncio.sleep(30)
        if dirty:
            try:
                await save()
            except Exception:
                dirty = True
                logging.exception("saqlash")
        if ready and not bot.import_lock.locked():
            try:
                await save_index()
            except Exception:
                logging.exception("indeks")


# ---------- kalit bilan kirganlarning harakati ----------
async def track(handler, event, extra):
    global dirty
    uid = event.from_user.id if event.from_user else 0
    rec = next((r for r in data["used"].values() if r["uid"] == uid and r["active"]), None)
    if rec and uid not in OWNERS:
        if isinstance(event, CallbackQuery):
            what = event.data
            if what.startswith("g:"):
                item = bot.items.get(int(what[2:]))
                what = f"oldi: {item.name if item else what[2:]}"
        else:
            what = event.text or f"[{event.content_type}]"
        if not isinstance(event, Message) or event.chat.type == "private":
            rec["log"] = rec["log"][-29:] + [f"{now()} {what[:60]}"]
            dirty = True
    return await handler(event, extra)


# ---------- /2fa menyu ----------
def kb(*rows):
    return Kb(inline_keyboard=[[Btn(text=t, callback_data=d) for t, d in row] for row in rows])


MENU = kb([("🔑 Aktiv kalitlar", "f:list")], [("➕ Kalit qo‘shish", "f:add")],
          [("➖ Olib tashlash", "f:rm")], [("📜 Ishlatilganlar", "f:used")])
BACK = [("⬅️ Menyu", "f:menu")]


@router.message(F.chat.type == "private", F.from_user.id.in_(OWNERS), Command("2fa", ignore_case=True))
async def menu(m: Message):
    state.pop(m.from_user.id, None)
    if not ready:
        return await m.answer(bot.status or "⏳ Baza yuklanmoqda.")
    await m.answer("🔐 2FA", reply_markup=MENU)


def confirm(st):
    return (f"Qo‘shaymi? ({st['n']}/2)\n\n{st['key']}",
            kb([("✅ Ha", "f:yes"), ("❌ Yo‘q", "f:menu"), ("✏️ Tahrirlash", "f:change")]))


@router.message(F.chat.type == "private", F.from_user.id.in_(OWNERS), F.text,
                ~F.text.startswith("/"), lambda m: state.get(m.from_user.id, {}).get("step") == "type")
async def typed(m: Message):
    st, key = state[m.from_user.id], canon(m.text)
    if len(key) < 8:
        return await m.answer("Kamida 8 ta belgi yozing.", reply_markup=kb(BACK))
    if key in data["keys"].values():
        return await m.answer("Bu kalit bor. Boshqasini yozing.", reply_markup=kb(BACK))
    st.update(step="confirm", key=key, n=1)
    text, markup = confirm(st)
    await m.answer(text, reply_markup=markup)


@router.callback_query(F.data.startswith("f:"), F.from_user.id.in_(OWNERS))
async def panel(c: CallbackQuery):
    if not ready:
        return await c.answer("Baza hali tayyor emas.", show_alert=True)
    uid = c.from_user.id
    _, act, *args = c.data.split(":")
    kid = args[0] if args else None
    step = args[1] if len(args) > 1 else "1"
    st = state.get(uid)

    async def show(text, markup=None):
        await c.message.edit_text(text, reply_markup=markup or kb(BACK))
        await c.answer()

    if act == "menu":
        state.pop(uid, None)
        return await show("🔐 2FA", MENU)
    if act in ("add", "edit"):
        state[uid] = {"step": "type", "edit": kid}
        return await show("Kalitni yozib yuboring:")
    if act in ("yes", "change"):
        if not st or st["step"] != "confirm":
            return await show("Eskirgan.", MENU)
        if act == "change":
            st["step"] = "type"
            return await show("Kalitni qayta yozing:")
        if st["n"] == 1:
            st["n"] = 2
            return await show(*confirm(st))
        data["keys"][st["edit"] or secrets.token_hex(4)] = st["key"]
        state.pop(uid)
        await save()
        return await show("✅ Saqlandi.", MENU)
    if act in ("list", "rm"):
        prefix, tail = ("f:k:", "") if act == "list" else ("f:del:", ":1")
        rows = [[(k[:40], f"{prefix}{i}{tail}")] for i, k in list(data["keys"].items())[-90:]]
        return await show("Kalitni tanlang:" if rows else "Aktiv kalit yo‘q.", kb(*rows, BACK))
    if act == "used":
        rows = [[(f"{r['at']} · {r['name']}"[:60], f"f:u:{i}")]
                for i, r in list(data["used"].items())[-90:]]
        return await show("Ishlatilganlar:" if rows else "Hali yo‘q.", kb(*rows, BACK))
    if act == "u" and kid in data["used"]:
        r = data["used"][kid]
        text = (f"👤 {r['name']}\n@{r['user'] or '-'}\nID: {r['uid']}\n📱 {r['phone']}\n"
                f"🔑 {r['key']}\n🕒 {r['at']}\nRuxsat: {'bor' if r['active'] else 'bekor'}\n\n"
                + ("\n".join(r["log"]) or "Harakat yo‘q."))
        rows = [[("🚫 Ruxsatni bekor qilish", f"f:rev:{kid}:1")]] if r["active"] else []
        return await show(text, kb(*rows, BACK))
    if act == "rev" and kid in data["used"]:
        if step != "3":
            return await show(f"Bekor qilaymi? ({step}/2)",
                              kb([("✅ Ha", f"f:rev:{kid}:{int(step) + 1}"), ("❌ Yo‘q", f"f:u:{kid}")]))
        r = data["used"][kid]
        r["active"] = False
        if r["uid"] not in OWNERS and not any(
                x["active"] and x["uid"] == r["uid"] for x in data["used"].values()):
            bot.GUESTS.discard(r["uid"])
        await save()
        return await show("🚫 Bekor qilindi.", MENU)
    if act == "k" and kid in data["keys"]:
        return await show(data["keys"][kid], kb(
            [("✏️ Tahrirlash", f"f:edit:{kid}"), ("🗑 O‘chirish", f"f:del:{kid}:1")], BACK))
    if act == "del" and kid in data["keys"]:
        if step != "3":
            return await show(f"O‘chiraymi? ({step}/2)\n\n{data['keys'][kid]}",
                              kb([("✅ Ha", f"f:del:{kid}:{int(step) + 1}"), ("❌ Yo‘q", "f:menu")]))
        del data["keys"][kid]
        await save()
        return await show("🗑 O‘chirildi.", MENU)
    await show("Topilmadi.", MENU)


# ---------- mehmon vaqti ----------
LIMIT = 5 * 60


def touch(uid):
    global dirty
    for r in data["used"].values():
        if r["uid"] == uid and r["active"]:
            r["until"] = time.time() + LIMIT
            dirty = True


bot.touch = touch


async def revoke(uid, text):
    global dirty
    for r in data["used"].values():
        if r["uid"] == uid:
            r["active"] = False
    bot.GUESTS.discard(uid)
    lost = sum(len(bot.pending.pop(k)) for k in list(bot.pending) if k[0] == uid)
    if lost:
        text += f"\nTopic tanlanmagan {lost} ta fayl saqlanmadi."
    dirty = True
    try:
        await save()
    except Exception:
        dirty = True
        logging.exception("saqlash")
    try:
        await tg.send_message(uid, text, reply_markup=ReplyKeyboardRemove())
    except Exception:
        logging.warning("Mehmonga xabar bormadi: %s", uid)


@router.message(F.chat.type == "private", F.from_user.id.in_(bot.GUESTS), F.text == bot.DONE)
async def done(m: Message):
    await revoke(m.from_user.id, "✅ Qabul qilindi. Ruxsat yopildi.")


async def expirer():
    while True:
        await asyncio.sleep(5)
        if not ready:
            continue
        late = {r["uid"] for r in data["used"].values()
                if r["active"] and r.get("until", 0) < time.time()}
        for uid in late:
            await revoke(uid, "⏰ Vaqt tugadi, ruxsat avtomatik bekor qilindi.")


# ---------- begona kalit yuborsa ----------
def key_filter(m: Message):
    uid = m.from_user.id
    if not ready or not m.text or uid in bot.ALLOWED or uid in bot.GUESTS:
        return False
    recent = [t for t in tries.get(uid, []) if t > time.time() - 3600]
    tries[uid] = recent + [time.time()]
    if len(recent) >= 20:  # taxmin qilishga qarshi
        return False
    kid = next((i for i, k in data["keys"].items() if k == canon(m.text)), None)
    return {"kid": kid} if kid else False


@router.message(F.chat.type == "private", key_filter)
async def got_key(m: Message, kid: str):
    waiting[m.from_user.id] = kid
    button = KeyboardButton(text="📱 Raqamimni ulashish", request_contact=True)
    await m.answer("Raqamingizni ulashing. Raqam va botdagi harakatlaringiz bot egasiga ko‘rinadi.",
                   reply_markup=ReplyKeyboardMarkup(
                       keyboard=[[button]], resize_keyboard=True, one_time_keyboard=True))


@router.message(F.chat.type == "private", F.contact, F.from_user.id.in_(waiting))
async def got_contact(m: Message):
    u = m.from_user
    kid = waiting.pop(u.id)
    if m.contact.user_id != u.id or kid not in data["keys"]:
        return await m.answer("❌", reply_markup=ReplyKeyboardRemove())
    key = data["keys"].pop(kid)
    data["used"][kid] = {"key": key, "at": now(), "uid": u.id, "name": u.full_name,
                         "user": u.username, "phone": m.contact.phone_number,
                         "active": True, "log": [], "until": time.time() + LIMIT}
    try:
        await save()
    except Exception:
        logging.exception("saqlash")
        data["keys"][kid] = data["used"].pop(kid)["key"]
        return await m.answer("Xato, keyinroq urinib ko‘ring.", reply_markup=ReplyKeyboardRemove())
    bot.GUESTS.add(u.id)
    await m.answer("✅ Ruxsat berildi. 5 daqiqa ichida fayl yuboring.", reply_markup=ReplyKeyboardRemove())
    for owner in OWNERS:
        try:
            await tg.send_message(owner, f"🔔 Kalit ishlatildi: {u.full_name} ({u.id})")
        except Exception:
            logging.warning("Egaga xabar bormadi: %s", owner)


async def main():
    global tg
    logging.basicConfig(level=logging.INFO)
    app = web.Application()
    app.router.add_get("/", bot.health)
    runner = web.AppRunner(app)
    await runner.setup()
    await web.TCPSite(runner, "0.0.0.0", int(os.getenv("PORT", "10000"))).start()

    tg = Bot(bot.TOKEN)
    dp = Dispatcher()
    dp.message.outer_middleware(track)
    dp.callback_query.outer_middleware(track)
    dp.include_routers(router, bot.router)  # avval vault
    tasks = [asyncio.create_task(bot.reload()), asyncio.create_task(saver()),
             asyncio.create_task(expirer())]
    await dp.start_polling(tg)


if __name__ == "__main__":
    asyncio.run(main())
