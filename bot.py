import asyncio, logging, os, re, shlex
from datetime import timedelta, timezone

import asyncpg
from aiohttp import web
from aiogram import Bot, Dispatcher, F, Router
from aiogram.exceptions import TelegramBadRequest
from aiogram.filters import Command
from aiogram.types import CallbackQuery, InlineKeyboardButton as Btn, InlineKeyboardMarkup as Kb, Message
from telethon import TelegramClient, types
from telethon.sessions import StringSession

TOKEN = os.environ["BOT_TOKEN"]
GROUP_ID = int(os.environ["GROUP_ID"])
ALLOWED = {int(x) for x in os.getenv("ALLOWED_IDS", "").replace(" ", "").split(",") if x}
DB_URL = os.environ["DATABASE_URL"].split("?")[0]
TZ = timezone(timedelta(hours=5))  # Toshkent
PAGE = 8
ICON = {"rasm": "🖼", "video": "🎬", "fayl": "📄", "havola": "🔗", "audio": "🎵",
        "ovoz": "🎤", "stiker": "🧩", "matn": "💬"}
URL_RE = re.compile(r"(https?://|www\.|t\.me/)\S+", re.I)

router = Router()
db: asyncpg.Pool
queries: dict[int, str] = {}


def norm(s: str) -> str:
    return re.sub(r"['’‘ʻʼ`]", "", s.lower())


async def save(rows):
    await db.executemany(
        """INSERT INTO items VALUES($1,$2,$3,$4,$5,$6,$7)
        ON CONFLICT(id) DO UPDATE SET topic_id=$2, kind=$3, name=$4, day=$5, search=$6, has_link=$7""",
        rows)


async def save_topic(tid, name):
    await db.execute("INSERT INTO topics VALUES($1,$2) ON CONFLICT(id) DO UPDATE SET name=$2", tid, name)


def row(mid, topic, kind, filename, text, links, day):
    if kind == "matn" and links:
        kind = "havola"
    name = filename or " ".join(text.split())[:60] or (links[0] if links else kind)
    search = norm(" ".join([filename or "", text, *links]))
    return (mid, topic, kind, name, day, search, bool(links))


# ---------- guruhdagi yangi xabarlar ----------
@router.message(F.chat.id == GROUP_ID)
@router.edited_message(F.chat.id == GROUP_ID)
async def index_live(m: Message):
    tid = m.message_thread_id if m.is_topic_message else 1
    if m.forum_topic_created:
        return await save_topic(m.message_thread_id, m.forum_topic_created.name)
    if m.forum_topic_edited and m.forum_topic_edited.name:
        return await save_topic(tid, m.forum_topic_edited.name)
    parent = m.reply_to_message
    if parent and parent.forum_topic_created:
        await save_topic(tid, parent.forum_topic_created.name)

    kind, media = "matn", None
    for attr, k in (("photo", "rasm"), ("video", "video"), ("video_note", "video"),
                    ("animation", "video"), ("voice", "ovoz"), ("audio", "audio"),
                    ("sticker", "stiker"), ("document", "fayl")):
        if getattr(m, attr):
            kind, media = k, getattr(m, attr)
            break
    text = m.text or m.caption or ""
    if not media and not text:
        return
    links = []
    for e in m.entities or m.caption_entities or []:
        if e.type == "url":
            links.append(e.extract_from(text))
        elif e.type == "text_link":
            links.append(e.url)
    filename = getattr(media, "file_name", None)
    day = m.date.astimezone(TZ).strftime("%Y-%m-%d")
    await save([row(m.message_id, tid, kind, filename, text, links, day)])


# ---------- eski xabarlarni import qilish (shaxsiy sessiya orqali) ----------
private = (F.chat.type == "private") & F.from_user.id.in_(ALLOWED)
import_lock = asyncio.Lock()


async def import_history():
    client = TelegramClient(StringSession(os.environ["SESSION_STRING"]),
                            int(os.environ["API_ID"]), os.environ["API_HASH"])
    await client.connect()
    try:
        if not await client.is_user_authorized():
            raise RuntimeError("SESSION_STRING yaroqsiz, qaytadan oling.")
        await client.get_dialogs()  # guruhni keshga olish
        rows, count = [], 0
        async for x in client.iter_messages(GROUP_ID, reverse=True):
            r = x.reply_to
            tid = (r.reply_to_top_id or r.reply_to_msg_id) if r and getattr(r, "forum_topic", False) else 1
            if isinstance(x, types.MessageService):
                if isinstance(x.action, types.MessageActionTopicCreate):
                    await save_topic(x.id, x.action.title)
                elif isinstance(x.action, types.MessageActionTopicEdit) and x.action.title:
                    await save_topic(tid, x.action.title)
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
            rows.append(row(x.id, tid, kind, filename, text, links, day))
            if len(rows) == 500:
                await save(rows)
                count, rows = count + 500, []
        if rows:
            await save(rows)
        return count + len(rows)
    finally:
        await client.disconnect()


@router.message(private, Command("import"))
async def import_cmd(m: Message):
    if import_lock.locked():
        return await m.answer("Import allaqachon ketyapti.")
    async with import_lock:
        await m.answer("⏳ Import boshlandi...")
        try:
            n = await import_history()
        except Exception as e:
            logging.exception("import")
            return await m.answer(f"❌ Xato: {e}"[:500])
        await m.answer(f"✅ Import tugadi: {n} ta yozuv.")


# ---------- qidiruv ----------
def like(s):
    return "%" + s.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"


def build(q):
    where, args = ["TRUE"], []

    def add(cond, val):
        args.append(val)
        where.append(cond.replace("?", f"${len(args)}"))

    try:
        words = shlex.split(re.sub("[“”«»]", '"', q.replace("'", "ʼ")))
    except ValueError:
        words = q.split()
    for w in words:
        key, sep, val = w.partition(":")
        key = key.lower()
        if sep and key == "tur":
            if val.lower() == "havola":
                where.append("has_link")
            else:
                add("kind = ?", val.lower())
        elif sep and key == "topic":
            add("topic_id IN (SELECT id FROM topics WHERE "
                "translate(lower(name), $$'’‘ʻʼ`$$, '') LIKE ?)", like(norm(val)))
        elif sep and key == "tid" and val.isdigit():
            add("topic_id = ?", int(val))
        elif sep and key == "sana":
            add("day LIKE ?", val + "%")
        elif sep and key == "id" and val.isdigit():
            add("id = ?", int(val))
        else:
            add("search LIKE ?", like(norm(w)))
    return " AND ".join(where), args


async def results(q, page):
    where, args = build(q)
    total = await db.fetchval(f"SELECT count(*) FROM items WHERE {where}", *args)
    found = await db.fetch(
        f"SELECT id,kind,name,day FROM items WHERE {where} ORDER BY id DESC "
        f"LIMIT {PAGE} OFFSET {page * PAGE}", *args)
    kb = [[Btn(text=f"{ICON.get(r['kind'], '•')} {r['name'][:45]} · {r['day']}",
               callback_data=f"g:{r['id']}")] for r in found]
    nav = []
    if page:
        nav.append(Btn(text="⬅️", callback_data=f"p:{page - 1}"))
    if (page + 1) * PAGE < total:
        nav.append(Btn(text="➡️", callback_data=f"p:{page + 1}"))
    if nav:
        kb.append(nav)
    return f"Topildi: {total} (sahifa {page + 1})", Kb(inline_keyboard=kb)


@router.message(private, Command("start", "help"))
async def start(m: Message):
    await m.answer(
        "So‘z yoki harflarni yozing.\n\nFiltrlar (birga yozsa bo‘ladi):\n"
        "tur:rasm | video | fayl | havola | audio | ovoz | matn\n"
        'topic:"nomi"\nsana:2026-03 yoki sana:2026-03-15\nid:1234\n\n'
        "/topics — topiclar\n/last — oxirgilar\n\n/import — eski xabarlarni yuklash")


@router.message(private, Command("topics"))
async def topics_cmd(m: Message):
    rows = await db.fetch(
        "SELECT t.id, t.name, count(i.id) n FROM topics t LEFT JOIN items i ON i.topic_id=t.id "
        "GROUP BY t.id ORDER BY t.name LIMIT 90")
    kb = [[Btn(text=f"📁 {r['name']} ({r['n']})", callback_data=f"t:{r['id']}")] for r in rows]
    await m.answer("Topiclar:" if kb else "Hali topic yo‘q.", reply_markup=Kb(inline_keyboard=kb))


@router.message(private, F.text)
async def search(m: Message):
    q = "" if m.text == "/last" else m.text
    queries[m.from_user.id] = q
    text, kb = await results(q, 0)
    await m.answer(text, reply_markup=kb)


@router.callback_query(F.from_user.id.in_(ALLOWED))
async def click(c: CallbackQuery, bot: Bot):
    kind, val = c.data.split(":")
    uid = c.from_user.id
    if kind == "g":
        try:
            await bot.copy_message(uid, GROUP_ID, int(val))
        except TelegramBadRequest as e:
            if "not found" in e.message.lower() and "message" in e.message.lower():
                if "chat not found" not in e.message.lower():
                    await db.execute("DELETE FROM items WHERE id=$1", int(val))
            return await c.answer(f"Yuborilmadi: {e.message}"[:200], show_alert=True)
    elif kind == "t":
        queries[uid] = f"tid:{val}"
        text, kb = await results(queries[uid], 0)
        await bot.send_message(uid, text, reply_markup=kb)
    elif uid in queries:
        text, kb = await results(queries[uid], int(val))
        await c.message.edit_text(text, reply_markup=kb)
    else:
        return await c.answer("Qayta qidiring.")
    await c.answer()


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
    global db
    logging.basicConfig(level=logging.INFO)
    db = await asyncpg.create_pool(
        DB_URL, ssl="require", min_size=0, max_size=4,
        statement_cache_size=0, max_inactive_connection_lifetime=60)
    await db.execute("""
        CREATE TABLE IF NOT EXISTS items(id BIGINT PRIMARY KEY, topic_id BIGINT, kind TEXT,
            name TEXT, day TEXT, search TEXT, has_link BOOLEAN);
        CREATE TABLE IF NOT EXISTS topics(id BIGINT PRIMARY KEY, name TEXT);
        INSERT INTO topics VALUES(1,'General') ON CONFLICT DO NOTHING;""")

    app = web.Application()  # Render port + UptimeRobot uchun
    app.router.add_get("/", health)
    runner = web.AppRunner(app)
    await runner.setup()
    await web.TCPSite(runner, "0.0.0.0", int(os.getenv("PORT", "10000"))).start()

    dp = Dispatcher()
    dp.include_router(router)
    await dp.start_polling(Bot(TOKEN))


if __name__ == "__main__":
    asyncio.run(main())
