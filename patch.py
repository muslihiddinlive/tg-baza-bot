def rep(f, old, new):
    s = open(f, encoding="utf-8").read()
    assert s.count(old) == 1, (f, old)
    open(f, "w", encoding="utf-8").write(s.replace(old, new))


rep("bot.py", "from aiogram.filters import Command\n",
    "from aiogram.filters import Command\nfrom aiogram.types import KeyboardButton, ReplyKeyboardMarkup\n")
rep("bot.py", "async def load_index(client):\n",
    "def touch(uid):\n    pass\n\n\nasync def load_index(client):\n")
rep("bot.py", "def guest_topics():\n",
    'DONE = "\u2705 Bo\u02bbldi"\nDONE_KB = ReplyKeyboardMarkup(keyboard=[[KeyboardButton(text=DONE)]], resize_keyboard=True)\n\n\ndef guest_topics():\n')
rep("bot.py", "    batch.append(m)\n    if len(batch) > 1:\n        return\n",
    '    batch.append(m)\n    touch(m.from_user.id)\n    if len(batch) > 1:\n        return\n    await m.answer("Yana fayl yuborishingiz mumkin. Tugatgach \u00abBo\u02bbldi\u00bbni bosing. "\n                   "5 daqiqa faollik bo\u02bblmasa, ruxsat o\u02bbzi yopiladi.", reply_markup=DONE_KB)\n')
rep("bot.py", "    await add_save(c, bot, key, int(tid))\n",
    "    touch(c.from_user.id)\n    await add_save(c, bot, key, int(tid))\n")

TIMER = '''# ---------- mehmon vaqti ----------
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
        text += f"\\nTopic tanlanmagan {lost} ta fayl saqlanmadi."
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
    await revoke(m.from_user.id, "\u2705 Qabul qilindi. Ruxsat yopildi.")


async def expirer():
    while True:
        await asyncio.sleep(5)
        if not ready:
            continue
        late = {r["uid"] for r in data["used"].values()
                if r["active"] and r.get("until", 0) < time.time()}
        for uid in late:
            await revoke(uid, "\u23f0 Vaqt tugadi, ruxsat avtomatik bekor qilindi.")


'''
rep("vault.py", "# ---------- begona kalit yuborsa ----------", TIMER + "# ---------- begona kalit yuborsa ----------")
rep("vault.py", '"active": True, "log": []}', '"active": True, "log": [], "until": time.time() + LIMIT}')
rep("vault.py", "Endi fayl yuboring.", "5 daqiqa ichida fayl yuboring.")
rep("vault.py", "asyncio.create_task(saver())]", "asyncio.create_task(saver()),\n             asyncio.create_task(expirer())]")
