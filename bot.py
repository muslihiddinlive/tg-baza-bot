import asyncio, logging, os, re, shlex
from collections import Counter, namedtuple
from datetime import timedelta, timezone

from aiohttp import web
from aiogram import Bot, Dispatcher, F, Router
from aiogram.exceptions import TelegramBadRequest
from aiogram.filters import Command
from aiogram.types import KeyboardButton, ReplyKeyboardMarkup
from aiogram.types import CallbackQuery, InlineKeyboardButton as Btn, InlineKeyboardMarkup as Kb, Message
from telethon import TelegramClient, types
from telethon.sessions import StringSession

TOKEN = os.environ["BOT_TOKEN"]
GROUP_ID = int(os.environ["GROUP_ID"])
ALLOWED = {int(x) for x in os.getenv("ALLOWED_IDS", "").replace(" ", "").split(",") if x}
GUESTS: set[int] = set()  # faqat fayl yuklay oladi
BAZA_TOPIC = "🔐 Baza"
cache = {"last": 0}  # indeksdagi oxirgi xabar
TZ = timezone(timedelta(hours=5))  # Toshkent
PAGE = 8
ICON = {"rasm": "🖼", "video": "🎬", "fayl": "📄", "havola": "🔗", "audio": "🎵",
        "ovoz": "🎤", "stiker": "🧩", "matn": "💬"}

router = Router()
Item = namedtuple("Item", "id topic kind name day search has_link")
items: dict[int, Item] = {}  # xotiradagi ro'yxat (DB yo'q)
topics: dict[int, str] = {1: "General"}
status = ""  # yuklanish holati
queries: dict[int, str] = {}
pending: dict[tuple, list] = {}  # topic tanlanishini kutayotgan xabarlar


def norm(s: str) -> str:
    return re.sub(r"['’‘ʻʼ`]", "", s.lower())


def row(mid, topic, kind, filename, text, links, day):
    if kind == "matn" and links:
        kind = "havola"
    name = filename or " ".join(text.split())[:60] or (links[0] if links else kind)
    search = norm(" ".join([filename or "", text, *links]))
    return Item(mid, topic, kind, name, day, search, bool(links))


# ---------- guruhdagi yangi xabarlar ----------
@router.message(F.chat.id == GROUP_ID)
@router.edited_message(F.chat.id == GROUP_ID)
async def index_live(m: Message):
    tid = m.message_thread_id if m.is_topic_message else 1
    if m.forum_topic_created:
        topics[m.message_thread_id] = m.forum_topic_created.name
        return
    if m.forum_topic_edited and m.forum_topic_edited.name:
        topics[tid] = m.forum_topic_edited.name
        return
    parent = m.reply_to_message
    if parent and parent.forum_topic_created:
        topics.setdefault(tid, parent.forum_topic_created.name)
    item = parse(m, m.message_id, tid)
    if item:
        items[item.id] = item


def parse(m: Message, mid: int, tid: int):
    kind, media = "matn", None
    for attr, k in (("photo", "rasm"), ("video", "video"), ("video_note", "video"),
                    ("animation", "video"), ("voice", "ovoz"), ("audio", "audio"),
                    ("sticker", "stiker"), ("document", "fayl")):
        if getattr(m, attr):
            kind, media = k, getattr(m, attr)
            break
    text = m.text or m.caption or ""
    if not media and not text:
        return None
    links = []
    for e in m.entities or m.caption_entities or []:
        if e.type == "url":
            links.append(e.extract_from(text))
        elif e.type == "text_link":
            links.append(e.url)
    filename = getattr(media, "file_name", None)
    day = m.date.astimezone(TZ).strftime("%Y-%m-%d")
    return row(mid, tid, kind, filename, text, links, day)


# ---------- guruh tarixini yuklash (shaxsiy sessiya orqali) ----------
private = (F.chat.type == "private") & F.from_user.id.in_(ALLOWED)
import_lock = asyncio.Lock()


def touch(uid):
    pass


async def load_index(client):
    pass


async def load_history():
    client = TelegramClient(StringSession(os.environ["SESSION_STRING"]),
                            int(os.environ["API_ID"]), os.environ["API_HASH"])
    await client.connect()
    try:
        if not await client.is_user_authorized():
            raise RuntimeError("SESSION_STRING yaroqsiz, qaytadan oling.")
        await client.get_dialogs()  # guruhni keshga olish
        found = {}
        await load_index(client)
        async for x in client.iter_messages(GROUP_ID, reverse=True, min_id=cache["last"]):
            r = x.reply_to
            tid = (r.reply_to_top_id or r.reply_to_msg_id) if r and getattr(r, "forum_topic", False) else 1
            if isinstance(x, types.MessageService):
                if isinstance(x.action, types.MessageActionTopicCreate):
                    topics[x.id] = x.action.title
                elif isinstance(x.action, types.MessageActionTopicEdit) and x.action.title:
                    topics[tid] = x.action.title
                continue
            kind, media = "matn", False
            if x.media and not isinstance(x.media, types.MessageMediaWebPage):
                for attr, k in (("photo", "rasm"), ("video", "video"), ("video_note", "video"),
                                ("gif", "video"), ("voice", "ovoz"), ("audio", "audio"),
                                ("sticker", "stiker"), ("document", "fayl")):
                    if getattr(x, attr):
                        kind, media = k, True
                        break
            text = x.raw_text or ""
            if not media and not text:
                continue
            links = [e.url if isinstance(e, types.MessageEntityTextUrl) else part
                     for e, part in x.get_entities_text()
                     if isinstance(e, (types.MessageEntityUrl, types.MessageEntityTextUrl))]
            filename = x.file.name if media else None
            day = x.date.astimezone(TZ).strftime("%Y-%m-%d")
            found[x.id] = row(x.id, tid, kind, filename, text, links, day)
        last = max(found, default=0)
        found.update({k: v for k, v in items.items() if k > last})  # yuklash paytida kelganlar
        if not cache["last"]:
            items.clear()
        items.update(found)
    finally:
        await client.disconnect()


async def reload():
    global status
    async with import_lock:
        status = "⏳ Yuklanmoqda, natija hali to‘liq emas."
        try:
            await load_history()
            status = ""
        except Exception as e:
            logging.exception("yuklash")
            status = f"❌ Yuklash xatosi: {e}"[:300]


@router.message(private, Command("reload"))
async def reload_cmd(m: Message):
    if import_lock.locked():
        return await m.answer("Yuklash allaqachon ketyapti.")
    await m.answer("⏳ Qayta yuklanmoqda...")
    await reload()
    await m.answer(status or f"✅ {len(items)} ta yozuv.")


# ---------- qidiruv ----------
def find(q):
    try:
        words = shlex.split(re.sub("[“”«»]", '"', q.replace("'", "ʼ")))
    except ValueError:
        words = q.split()
    found = list(items.values())
    for w in words:
        key, sep, val = w.partition(":")
        key = key.lower() if sep else ""
        if key == "tur":
            v = val.lower()
            ok = lambda i: i.has_link if v == "havola" else i.kind == v
        elif key == "topic":
            ok = lambda i: norm(val) in norm(topics.get(i.topic, ""))
        elif key == "tid":
            ok = lambda i: str(i.topic) == val
        elif key == "sana":
            ok = lambda i: i.day.startswith(val)
        elif key == "id":
            ok = lambda i: str(i.id) == val
        else:
            ok = lambda i: norm(w) in i.search
        found = [i for i in found if ok(i)]
    return sorted(found, key=lambda i: i.id, reverse=True)


def results(q, page):
    found = find(q)
    total = len(found)
    kb = [[Btn(text=f"{ICON.get(i.kind, '•')} {i.name[:45]} · {i.day}", callback_data=f"g:{i.id}")]
          for i in found[page * PAGE:(page + 1) * PAGE]]
    nav = []
    if page:
        nav.append(Btn(text="⬅️", callback_data=f"p:{page - 1}"))
    if (page + 1) * PAGE < total:
        nav.append(Btn(text="➡️", callback_data=f"p:{page + 1}"))
    if nav:
        kb.append(nav)
    return f"{status}\nTopildi: {total} (sahifa {page + 1})".strip(), Kb(inline_keyboard=kb)


@router.message(private, Command("start", "help"))
async def start(m: Message):
    await m.answer(
        "So‘z yoki harflarni yozing.\n\nFiltrlar (birga yozsa bo‘ladi):\n"
        "tur:rasm | video | fayl | havola | audio | ovoz | matn\n"
        'topic:"nomi"\nsana:2026-03 yoki sana:2026-03-15\nid:1234\n\n'
        "/topics — topiclar\n/last — oxirgilar\n\n/reload — guruhni qayta o‘qish\n\n"
        "Saqlash: fayl yuboring yoki forward qiling. Matn/havola uchun boshiga + qo‘ying.")


@router.message(private, Command("topics"))
async def topics_cmd(m: Message):
    n = Counter(i.topic for i in items.values())
    kb = [[Btn(text=f"📁 {name} ({n[tid]})", callback_data=f"t:{tid}")]
          for tid, name in sorted(topics.items(), key=lambda t: t[1])[:90]]
    await m.answer("Topiclar:" if kb else "Hali topic yo‘q.", reply_markup=Kb(inline_keyboard=kb))


# ---------- boshqa joylardan qo'shish ----------
@router.message(private, F.forward_origin | F.photo | F.video | F.video_note | F.animation
                | F.voice | F.audio | F.sticker | F.document | F.text.startswith("+"))
async def add_ask(m: Message):
    key = str(m.media_group_id or m.message_id)
    batch = pending.setdefault((m.from_user.id, key), [])
    batch.append(m)
    if len(batch) > 1:  # albom: tugmalar bir marta chiqadi
        return
    kb = [[Btn(text=f"📁 {name}", callback_data=f"a:{key}:{tid}")]
          for tid, name in sorted(topics.items(), key=lambda t: t[1])[:90]]
    await m.reply("Qaysi topicga saqlay?", reply_markup=Kb(inline_keyboard=kb))


async def add_save(c: CallbackQuery, bot: Bot, key: str, tid: int):
    batch = pending.pop((c.from_user.id, key), None)
    if not batch:
        return await c.answer("Eskirgan, qaytadan yuboring.", show_alert=True)
    batch.sort(key=lambda m: m.message_id)
    first, thread = batch[0], None if tid == 1 else tid
    try:
        if first.text and first.text.startswith("+") and not first.forward_origin:
            sent = await bot.send_message(GROUP_ID, first.text[1:].strip() or "+", message_thread_id=thread)
            new_ids = [sent.message_id]
            batch = [sent]
        else:
            copies = await bot.copy_messages(
                GROUP_ID, first.chat.id, [m.message_id for m in batch], message_thread_id=thread)
            new_ids = [x.message_id for x in copies]
    except TelegramBadRequest as e:
        return await c.answer(f"Saqlanmadi: {e.message}"[:200], show_alert=True)
    for m, mid in zip(batch, new_ids):
        item = parse(m, mid, tid)
        if item:
            items[mid] = item
    await c.message.edit_text(f"✅ Saqlandi: {topics.get(tid, tid)} ({len(new_ids)} ta)")
    await c.answer()


@router.message(private, F.text)
async def search(m: Message):
    q = "" if m.text == "/last" else m.text
    queries[m.from_user.id] = q
    text, kb = results(q, 0)
    await m.answer(text, reply_markup=kb)


@router.callback_query(F.from_user.id.in_(ALLOWED))
async def click(c: CallbackQuery, bot: Bot):
    kind, val, *rest = c.data.split(":")
    uid = c.from_user.id
    if kind == "a":
        return await add_save(c, bot, val, int(rest[0]))
    if kind == "g":
        try:
            await bot.copy_message(uid, GROUP_ID, int(val))
        except TelegramBadRequest as e:
            if "not found" in e.message.lower() and "message" in e.message.lower():
                if "chat not found" not in e.message.lower():
                    items.pop(int(val), None)
            return await c.answer(f"Yuborilmadi: {e.message}"[:200], show_alert=True)
    elif kind == "t":
        queries[uid] = f"tid:{val}"
        text, kb = results(queries[uid], 0)
        await bot.send_message(uid, text, reply_markup=kb)
    elif uid in queries:
        text, kb = results(queries[uid], int(val))
        await c.message.edit_text(text, reply_markup=kb)
    else:
        return await c.answer("Qayta qidiring.")
    await c.answer()


# ---------- mehmonlar: faqat fayl yuklash ----------
guest = (F.chat.type == "private") & F.from_user.id.in_(GUESTS)


DONE = "✅ Boʻldi"
DONE_KB = ReplyKeyboardMarkup(keyboard=[[KeyboardButton(text=DONE)]], resize_keyboard=True)


def guest_topics():
    return sorted(((t, n) for t, n in topics.items() if n != BAZA_TOPIC), key=lambda t: t[1])[:90]


@router.message(guest, F.photo | F.video | F.video_note | F.animation
                | F.voice | F.audio | F.sticker | F.document)
async def guest_file(m: Message):
    key = str(m.media_group_id or m.message_id)
    batch = pending.setdefault((m.from_user.id, key), [])
    batch.append(m)
    touch(m.from_user.id)
    if len(batch) > 1:
        return
    await m.answer("Yana fayl yuborishingiz mumkin. Tugatgach «Boʻldi»ni bosing. "
                   "5 daqiqa faollik boʻlmasa, ruxsat oʻzi yopiladi.", reply_markup=DONE_KB)
    kb = [[Btn(text=name, callback_data=f"a:{key}:{tid}")] for tid, name in guest_topics()]
    await m.reply("Qaysi topicga saqlay?", reply_markup=Kb(inline_keyboard=kb))


@router.message(guest)
async def guest_other(m: Message):
    await m.answer("Faqat fayl yuborishingiz mumkin.")


@router.callback_query(F.from_user.id.in_(GUESTS), F.data.startswith("a:"))
async def guest_save(c: CallbackQuery, bot: Bot):
    _, key, tid = c.data.split(":")
    if int(tid) not in dict(guest_topics()):
        return await c.answer("Bu topic mavjud emas.", show_alert=True)
    touch(c.from_user.id)
    await add_save(c, bot, key, int(tid))


# ---------- begonalar: faqat o'z xabari qaytadi ----------
@router.message(F.chat.type == "private", ~F.from_user.id.in_(ALLOWED))
async def echo(m: Message):
    logging.info("Begona ID: %s", m.from_user.id)
    try:
        await m.copy_to(m.chat.id)
    except TelegramBadRequest:
        pass


async def health(_):
    return web.Response(text="ok")


async def main():
    logging.basicConfig(level=logging.INFO)
    app = web.Application()  # Render port + UptimeRobot uchun
    app.router.add_get("/", health)
    runner = web.AppRunner(app)
    await runner.setup()
    await web.TCPSite(runner, "0.0.0.0", int(os.getenv("PORT", "10000"))).start()

    task = asyncio.create_task(reload())  # tarixni fonda yuklash
    dp = Dispatcher()
    dp.include_router(router)
    await dp.start_polling(Bot(TOKEN))


if __name__ == "__main__":
    asyncio.run(main())
