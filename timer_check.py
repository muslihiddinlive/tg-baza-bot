import asyncio

import vault


class FakeTg:
    sent = []

    async def send_message(self, uid, text, **kw):
        self.sent.append((uid, text))


async def noop():
    pass


async def main():
    vault.tg, vault.save, vault.ready = FakeTg(), noop, True
    vault.data["used"]["k"] = {"uid": 5, "active": True}
    vault.bot.GUESTS.add(5)
    vault.touch(5)
    task = asyncio.create_task(vault.expirer())
    await asyncio.sleep(6)
    assert 5 in vault.bot.GUESTS
    vault.data["used"]["k"]["until"] = 0
    await asyncio.sleep(6)
    assert 5 not in vault.bot.GUESTS and not vault.data["used"]["k"]["active"]
    assert vault.tg.sent
    task.cancel()


asyncio.run(main())
