"""Lead bot flow: site pull, site down, plain /start, owner by username or code, parked cards, form poll."""
from __future__ import annotations

import asyncio
import json
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(HERE))

import flow
from flow import Flow, Store, User, load_questions

OWNER = User(id=1, chat_id=1, username="m3dn1kkk", name="Илья")
LEAD = User(id=7, chat_id=7, username="client", name="Анна")


def make(fetch):
    sent: list[tuple[int, str]] = []

    async def send(chat_id, text):
        sent.append((chat_id, text))

    store = Store(Path(tempfile.mkdtemp()))
    qs = load_questions(HERE / "questions.json")
    return Flow(store, qs, send, fetch), store, sent, qs


async def answer_all(f, user, n):
    for i in range(n):
        await f.on_text(user, f"ответ {i + 1}")


async def run() -> None:
    root_q = json.loads((HERE.parent / "bot_questions.json").read_text(encoding="utf-8"))
    assert json.loads((HERE / "questions.json").read_text(encoding="utf-8")) == root_q, "questions.json out of sync"

    # 1. site code works: form text shown, 3 questions, card to owner
    pulled = []

    async def fetch_ok(code):
        pulled.append(code)
        return {"pain": "свожу таблицу руками", "lang": "ru"}

    f, store, sent, qs = make(fetch_ok)
    assert len(qs) == 3
    await f.on_start(OWNER, "")
    assert store.owner() == 1 and sent[-1] == (1, flow.OWNER_OK)
    sent.clear()
    await f.on_start(LEAD, "Abc_12-x")
    assert pulled == ["Abc_12-x"]
    assert "«свожу таблицу руками»" in sent[0][1] and sent[1][1] == qs[0]["text"]
    await answer_all(f, LEAD, 3)
    card = [t for c, t in sent if c == 1][-1]
    assert "Новая заявка" in card and "@client" in card and "«свожу таблицу руками»" in card, card
    assert "Роль: ответ 1" in card and "Пробовали: ответ 2" in card and "Срок: ответ 3" in card, card
    assert sent[-1] == (7, flow.DONE)
    assert 7 not in f.sessions

    # 2. site unreachable: still asks, first asks for the task, card says text missing
    async def fetch_down(code):
        raise OSError("timeout")

    f, store, sent, qs = make(fetch_down)
    store.set_owner(1)
    await f.on_start(LEAD, "code1")
    assert sent[0][1] == flow.HELLO_NO_SITE and sent[1][1] == flow.ASK_PAIN["text"]
    await answer_all(f, LEAD, 4)
    card = [t for c, t in sent if c == 1][-1]
    assert "текст формы не получен" in card and "Задача: ответ 1" in card and "Срок: ответ 4" in card, card

    # 3. plain /start, bad code chars are not sent to the site, owner unknown -> parked, delivered on /iamowner
    async def fetch_never(code):
        raise AssertionError("must not fetch")

    f, store, sent, qs = make(fetch_never)
    await f.on_start(LEAD, "")
    assert sent[0][1] == flow.HELLO_PLAIN
    await f.on_text(LEAD, None)
    assert sent[-1][1] == flow.TEXT_ONLY
    await answer_all(f, LEAD, 4)
    assert store.owner() is None and (store.root / "pending.jsonl").exists()
    await f.on_start(LEAD, "../etc/passwd")
    await f.on_cancel(LEAD)
    stranger = User(id=9, chat_id=9, username="m3dn1kkk_fake")
    await f.on_owner_code(stranger, "wrong")
    assert sent[-1] == (9, flow.OWNER_BAD) and store.owner() is None
    sent.clear()
    await f.on_owner_code(User(id=5, chat_id=5), store.owner_code())
    assert store.owner() == 5 and sent[0] == (5, flow.OWNER_OK)
    assert any(c == 5 and "Пришёл в бота напрямую" in t for c, t in sent)
    assert not (store.root / "pending.jsonl").exists()

    # 4. idle messages
    sent.clear()
    await f.on_text(LEAD, "привет")
    await f.on_text(User(id=5, chat_id=5), "ну что")
    assert sent == [(7, flow.IDLE), (5, flow.OWNER_IDLE)]

    # 5. site form leads: polled, carded with MSK time, acked only after delivery
    await form_poll()


async def form_poll() -> None:
    row = {"id": 3, "pain": "сводим отчёт руками", "lang": "en", "created": "2026-11-16T08:05:00+00:00",
           "contact": "@client", "answers": {"who": "владелец", "tried": "", "when": "к пятнице"}}
    card = flow.form_card(row)
    assert "Контакт: @client" in card and "Язык: EN · 16.11.2026 11:05 МСК" in card, card
    assert "Задача: сводим отчёт руками" in card and "Роль: владелец" in card and "Срок: к пятнице" in card
    assert "Пробовали" not in card
    assert flow.msk_time("2026-11-16T22:30:00") == "17.11.2026 01:30 МСК"

    queue = [dict(row), dict(row, id=4, contact="a@b.io", answers={})]
    acked: list[list[int]] = []
    sent: list[tuple[int, str]] = []
    fail = {"send": False, "ack": False}

    async def fetch_ready():
        return [r for r in queue if r["id"] not in {i for a in acked for i in a}] + [{"id": "bad"}]

    async def ack(ids):
        if fail["ack"]:
            raise RuntimeError("down")
        acked.append(list(ids))

    async def send(chat_id, text):
        if fail["send"]:
            raise RuntimeError("tg down")
        sent.append((chat_id, text))

    store = Store(Path(tempfile.mkdtemp()))
    # owner unknown: nothing sent, nothing acked, the site keeps the leads
    assert await flow.poll_once(fetch_ready, ack, send, store) == 0 and not sent and not acked
    store.set_owner(42)
    # Telegram down: no ack
    fail["send"] = True
    assert await flow.poll_once(fetch_ready, ack, send, store) == 0 and not acked
    fail["send"] = False
    # ack lost after sending: next round re-acks without a second card
    fail["ack"] = True
    try:
        await flow.poll_once(fetch_ready, ack, send, store)
    except RuntimeError:
        pass
    assert len(sent) == 2 and not acked
    fail["ack"] = False
    assert await flow.poll_once(fetch_ready, ack, send, store) == 2
    assert len(sent) == 2 and acked == [[3, 4]], (sent, acked)
    assert all(c == 42 for c, _ in sent) and "a@b.io" in sent[1][1]
    assert await flow.poll_once(fetch_ready, ack, send, store) == 0 and acked == [[3, 4]]


def main() -> int:
    asyncio.run(run())
    print("ok")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
