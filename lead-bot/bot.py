"""@m3dn1k_trrg_bot: aiogram 3, long polling. Pulls site drafts by a one-time code and polls ready form leads."""
from __future__ import annotations

import asyncio
import logging
import os
from pathlib import Path

import aiohttp
from aiogram import Bot, Dispatcher, F
from aiogram.filters import Command, CommandObject, CommandStart
from aiogram.types import Message

from flow import CODE_RE, Flow, Store, User, load_questions, poll_once

ROOT = Path(__file__).resolve().parent
log = logging.getLogger("lead-bot")


def env(name: str, default: str = "") -> str:
    return (os.environ.get(name) or default).strip()


def make_fetch(site: str, secret: str):
    timeout = aiohttp.ClientTimeout(total=8)

    async def fetch(code: str) -> dict | None:
        if not (site and secret and CODE_RE.match(code)):
            return None
        async with aiohttp.ClientSession(timeout=timeout) as http:
            async with http.get(f"{site}/api/lead/{code}", headers={"X-Lead-Secret": secret}) as r:
                if r.status != 200:
                    log.info("pull status=%s", r.status)
                    return None
                data = await r.json(content_type=None)
                return data if isinstance(data, dict) else None

    return fetch


def make_queue(site: str, secret: str):
    timeout = aiohttp.ClientTimeout(total=10)
    headers = {"X-Lead-Secret": secret}

    async def fetch_ready() -> list:
        async with aiohttp.ClientSession(timeout=timeout) as http:
            async with http.get(f"{site}/api/leads/ready", headers=headers) as r:
                if r.status != 200:
                    log.info("ready status=%s", r.status)
                    return []
                data = await r.json(content_type=None)
                leads = data.get("leads") if isinstance(data, dict) else None
                return leads if isinstance(leads, list) else []

    async def ack(ids: list) -> None:
        async with aiohttp.ClientSession(timeout=timeout) as http:
            async with http.post(f"{site}/api/leads/ack", json={"ids": ids}, headers=headers) as r:
                if r.status != 200:
                    raise RuntimeError(f"ack status={r.status}")

    return fetch_ready, ack


async def poll_site(fetch_ready, ack, send, store: Store, every: float) -> None:
    while True:
        try:
            await poll_once(fetch_ready, ack, send, store)
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # site down, network blip: try again next round
            log.warning("site poll failed: %s", exc.__class__.__name__)
        await asyncio.sleep(every)


def user_of(m: Message) -> User:
    u = m.from_user
    name = " ".join(x for x in (u.first_name, u.last_name) if x) if u else ""
    return User(id=u.id if u else m.chat.id, chat_id=m.chat.id, username=(u.username or "") if u else "", name=name)


async def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    logging.getLogger("aiogram.event").setLevel(logging.WARNING)
    token = env("LEAD_BOT_TOKEN")
    if not token:
        raise SystemExit("LEAD_BOT_TOKEN is not set")
    store = Store(Path(env("DATA_DIR", str(ROOT / "data"))))
    store.owner_code()  # create on first run; read it from the data dir, never from logs
    bot = Bot(token)
    questions = load_questions(Path(env("QUESTIONS", str(ROOT / "questions.json"))))

    async def send(chat_id: int, text: str) -> None:
        await bot.send_message(chat_id, text)

    site = env("SITE_URL", "https://m3dn1k.tech").rstrip("/")
    secret = env("LEAD_PULL_SECRET")
    flow = Flow(store, questions, send, make_fetch(site, secret), owner_username=env("OWNER_USERNAME", "m3dn1kkk"))
    dp = Dispatcher()
    private = F.chat.type == "private"

    @dp.message(CommandStart(), private)
    async def start(m: Message, command: CommandObject) -> None:
        await flow.on_start(user_of(m), command.args or "")

    @dp.message(Command("iamowner"), private)
    async def iamowner(m: Message, command: CommandObject) -> None:
        await flow.on_owner_code(user_of(m), command.args or "")

    @dp.message(Command("cancel"), private)
    async def cancel(m: Message) -> None:
        await flow.on_cancel(user_of(m))

    @dp.message(private)
    async def any_text(m: Message) -> None:
        await flow.on_text(user_of(m), m.text)

    me = await bot.get_me()
    log.info("polling as @%s, questions=%d, owner=%s", me.username, len(questions), "set" if store.owner() else "unset")
    await bot.delete_webhook(drop_pending_updates=False)
    poller = None
    if site and secret:
        every = max(10.0, float(env("POLL_SECONDS", "30") or 30))
        poller = asyncio.create_task(poll_site(*make_queue(site, secret), send, store, every))
        log.info("site poll every %ss", int(every))
    try:
        await dp.start_polling(bot, allowed_updates=["message"])
    finally:
        if poller:
            poller.cancel()


if __name__ == "__main__":
    asyncio.run(main())
