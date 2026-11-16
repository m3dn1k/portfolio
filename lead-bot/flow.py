"""Lead bot logic without Telegram: start, questions, owner card. Easy to test."""
from __future__ import annotations

import hmac
import json
import logging
import re
import secrets
from dataclasses import dataclass, field
from pathlib import Path
from typing import Awaitable, Callable

log = logging.getLogger("lead-bot")

CODE_RE = re.compile(r"^[A-Za-z0-9_-]{1,64}$")
ANSWER_MAX = 1000
LABELS = {"pain": "Задача", "who": "Роль", "tried": "Пробовали", "when": "Срок"}

HELLO = "Привет! Это бот заявок Ильи Медникова."
HELLO_LEAD = HELLO + "\nВаша заявка с сайта:\n«{pain}»\n\nЗадам три коротких вопроса, и Илья вам напишет."
HELLO_NO_SITE = HELLO + "\nТекст с сайта подтянуть не получилось, но это не страшно. Задам пару вопросов, и Илья вам напишет."
HELLO_PLAIN = HELLO + "\nЗадам пару коротких вопросов, и Илья вам напишет."
ASK_PAIN = {"key": "pain", "text": "Что уже достало? Опишите задачу в паре предложений."}
DONE = "Спасибо! Передал Илье, он напишет вам сюда, в Telegram."
TEXT_ONLY = "Ответьте, пожалуйста, текстом."
IDLE = "Чтобы оставить заявку, нажмите /start."
CANCELLED = "Ок, отменил. Если что, /start."
OWNER_OK = "Готово, заявки будут приходить в этот чат."
OWNER_IDLE = "Вы владелец бота, заявки приходят сюда."
OWNER_BAD = "Код не подошёл."


@dataclass
class User:
    id: int
    chat_id: int
    username: str = ""
    name: str = ""


@dataclass
class Session:
    user: User
    pain: str = ""
    lang: str = ""
    code: str = ""
    site_ok: bool = False
    steps: list = field(default_factory=list)
    answers: list = field(default_factory=list)


def load_questions(path: Path) -> list[dict]:
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return []
    items = raw.get("questions") if isinstance(raw, dict) else raw
    out = []
    for i, item in enumerate(items or [], 1):
        if isinstance(item, str) and item.strip():
            out.append({"key": f"q{i}", "text": item.strip()})
        elif isinstance(item, dict) and str(item.get("text") or "").strip():
            out.append({"key": str(item.get("key") or f"q{i}"), "text": str(item["text"]).strip()})
    return out


class Store:
    """Owner chat id, owner code and undelivered cards in a small data dir."""

    def __init__(self, root: Path) -> None:
        self.root = root
        root.mkdir(parents=True, exist_ok=True)

    def owner(self) -> int | None:
        try:
            return int(json.loads((self.root / "owner.json").read_text(encoding="utf-8"))["chat_id"])
        except (OSError, ValueError, KeyError, TypeError, json.JSONDecodeError):
            return None

    def set_owner(self, chat_id: int) -> None:
        (self.root / "owner.json").write_text(json.dumps({"chat_id": chat_id}), encoding="utf-8")

    def owner_code(self) -> str:
        p = self.root / "owner_code.txt"
        if not p.exists():
            p.write_text(secrets.token_urlsafe(12), encoding="utf-8")
            p.chmod(0o600)
        return p.read_text(encoding="utf-8").strip()

    def park(self, card: str) -> None:
        with (self.root / "pending.jsonl").open("a", encoding="utf-8") as f:
            f.write(json.dumps({"card": card}, ensure_ascii=False) + "\n")

    def unpark(self) -> list[str]:
        p = self.root / "pending.jsonl"
        if not p.exists():
            return []
        cards = []
        for line in p.read_text(encoding="utf-8").splitlines():
            try:
                cards.append(json.loads(line)["card"])
            except (ValueError, KeyError, TypeError):
                continue
        p.unlink()
        return cards


Send = Callable[[int, str], Awaitable[None]]
Fetch = Callable[[str], Awaitable[dict | None]]


class Flow:
    def __init__(self, store: Store, questions: list[dict], send: Send, fetch: Fetch, owner_username: str = "m3dn1kkk") -> None:
        self.store = store
        self.questions = questions
        self.send = send
        self.fetch = fetch
        self.owner_username = owner_username.lstrip("@").lower()
        self.sessions: dict[int, Session] = {}

    def is_owner(self, user: User) -> bool:
        return self.store.owner() == user.chat_id

    async def _register_owner(self, user: User) -> None:
        self.store.set_owner(user.chat_id)
        log.info("owner set chat=%s", user.chat_id)
        await self.send(user.chat_id, OWNER_OK)
        for card in self.store.unpark():
            await self.send(user.chat_id, card)

    async def on_start(self, user: User, arg: str) -> None:
        arg = (arg or "").strip()
        if not arg and user.username.lower() == self.owner_username and self.owner_username:
            await self._register_owner(user)
            return
        s = Session(user=user)
        if arg and CODE_RE.match(arg):
            s.code = arg
            row = None
            try:
                row = await self.fetch(arg)
            except Exception as exc:  # site down or unreachable from here
                log.warning("pull failed: %s", exc.__class__.__name__)
            if row and str(row.get("pain") or "").strip():
                s.pain = str(row["pain"]).strip()[:ANSWER_MAX]
                s.lang = str(row.get("lang") or "")
                s.site_ok = True
        s.steps = ([] if s.pain else [ASK_PAIN]) + list(self.questions)
        self.sessions[user.id] = s
        if s.site_ok:
            hello = HELLO_LEAD.format(pain=s.pain)
        elif s.code:
            hello = HELLO_NO_SITE
        else:
            hello = HELLO_PLAIN
        await self.send(user.chat_id, hello)
        await self._next(s)

    async def on_owner_code(self, user: User, arg: str) -> None:
        if hmac.compare_digest((arg or "").strip().encode(), self.store.owner_code().encode()):
            await self._register_owner(user)
        else:
            await self.send(user.chat_id, OWNER_BAD)

    async def on_cancel(self, user: User) -> None:
        self.sessions.pop(user.id, None)
        await self.send(user.chat_id, CANCELLED)

    async def on_text(self, user: User, text: str | None) -> None:
        s = self.sessions.get(user.id)
        if not s:
            await self.send(user.chat_id, OWNER_IDLE if self.is_owner(user) else IDLE)
            return
        if not text or not text.strip():
            await self.send(user.chat_id, TEXT_ONLY)
            return
        step = s.steps[len(s.answers)]
        answer = text.strip()[:ANSWER_MAX]
        if step["key"] == "pain":
            s.pain = answer
        s.answers.append((step["key"], answer))
        await self._next(s)

    async def _next(self, s: Session) -> None:
        if len(s.answers) < len(s.steps):
            await self.send(s.user.chat_id, s.steps[len(s.answers)]["text"])
            return
        self.sessions.pop(s.user.id, None)
        card = self.card(s)
        owner = self.store.owner()
        if owner:
            await self.send(owner, card)
        else:
            self.store.park(card)
            log.warning("owner unknown, card parked")
        await self.send(s.user.chat_id, DONE)
        log.info("lead done site=%s code=%s", s.site_ok, bool(s.code))

    def card(self, s: Session) -> str:
        u = s.user
        who = u.name or "без имени"
        if u.username:
            who += f" (@{u.username})"
        lines = ["Новая заявка", f"От: {who}, id {u.id}"]
        if s.site_ok:
            lines.append(f"С сайта ({s.lang or '?'}): «{s.pain}»")
        elif s.code:
            lines.append("С сайта, но текст формы не получен")
        else:
            lines.append("Пришёл в бота напрямую")
        lines.append("")
        for key, answer in s.answers:
            lines.append(f"{LABELS.get(key, key)}: {answer}")
        return "\n".join(lines)
