def read(f):
    return open(f, encoding="utf-8").read()


def write(f, s):
    open(f, "w", encoding="utf-8").write(s)


def rep(f, old, new):
    s = read(f)
    assert s.count(old) == 1, (f, old)
    write(f, s.replace(old, new))


def cut(f, start, end, new):
    s = read(f)
    assert s.count(start) == 1 and s.count(end) == 1, (f, start, end)
    a, b = s.index(start), s.index(end)
    assert a < b, (f, start)
    write(f, s[:a] + new + s[b:])


rep("bot.py", "from aiogram.types import KeyboardButton, ReplyKeyboardMarkup, ReplyKeyboardRemove\n", "")
cut("bot.py", "SECRET = os.getenv(", "TZ = timezone(",
    'GUESTS: set[int] = set()  # faqat fayl yuklay oladi\nBAZA_TOPIC = "\U0001F510 Baza"\ncache = {"last": 0}  # indeksdagi oxirgi xabar\n')
cut("bot.py", "asking: set[int]", "pending: dict[tuple, list]", "")
rep("bot.py", "async def load_history():\n",
    "async def load_index(client):\n    pass\n\n\nasync def load_history():\n")
rep("bot.py", "        found = {}\n        async for x in client.iter_messages(GROUP_ID, reverse=True):\n",
    '        found = {}\n        await load_index(client)\n        async for x in client.iter_messages(GROUP_ID, reverse=True, min_id=cache["last"]):\n')
rep("bot.py", "        items.clear()\n        items.update(found)\n",
    '        if not cache["last"]:\n            items.clear()\n        items.update(found)\n')

GUEST = '''# ---------- mehmonlar: faqat fayl yuklash ----------
guest = (F.chat.type == "private") & F.from_user.id.in_(GUESTS)


def guest_topics():
    return sorted(((t, n) for t, n in topics.items() if n != BAZA_TOPIC), key=lambda t: t[1])[:90]


@router.message(guest, F.photo | F.video | F.video_note | F.animation
                | F.voice | F.audio | F.sticker | F.document)
async def guest_file(m: Message):
    key = str(m.media_group_id or m.message_id)
    batch = pending.setdefault((m.from_user.id, key), [])
    batch.append(m)
    if len(batch) > 1:
        return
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
    await add_save(c, bot, key, int(tid))


'''
cut("bot.py", "# ---------- kalit so", "# ---------- begonalar", GUEST)

rep("vault.py", "secrets, time\n", "secrets, time, zlib\n")
rep("vault.py", "from aiogram.filters import Command\n",
    "from aiogram.exceptions import TelegramBadRequest\nfrom aiogram.filters import Command\nfrom telethon.tl.types import InputMessagesFilterPinned\n")

BASE = '''# ---------- baza va indeks ----------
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


'''
cut("vault.py", "# ---------- baza ----------", "# ---------- kalit bilan kirganlarning harakati ----------", BASE)

rep("vault.py", "not m.text or uid in bot.ALLOWED:", "not m.text or uid in bot.ALLOWED or uid in bot.GUESTS:")
rep("vault.py", 'bot.ALLOWED.add(u.id)\n    await m.answer("\u2705 Ruxsat berildi. /help",',
    'bot.GUESTS.add(u.id)\n    await m.answer("\u2705 Ruxsat berildi. Endi fayl yuboring.",')
rep("vault.py", 'bot.ALLOWED.discard(r["uid"])', 'bot.GUESTS.discard(r["uid"])')
