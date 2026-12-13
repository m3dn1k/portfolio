"""Site side of the remote lead bot: form -> code, one-time pull by secret, TTL, rate limit."""
from __future__ import annotations

import json
import os
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.request
from datetime import datetime, timedelta, timezone
from http.server import ThreadingHTTPServer
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import lead
import server
import antispam

UA = "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/605.1.15 (KHTML, like Gecko) Version/18.1 Safari/605.1.15"
SECRET = "test-secret-0123456789abcdef"


AUTO_STAMP = [True]


def req(base, path, data=None, headers=None):
    if AUTO_STAMP[0] and isinstance(data, dict) and "contact" in data and not data.get("_keep"):
        data = dict(data, stamp=aged_stamp())
    h = {"User-Agent": UA}
    if data is not None:
        h["Content-Type"] = "application/json"
    h.update(headers or {})
    r = urllib.request.Request(base + path, data=json.dumps(data).encode() if data is not None else None, headers=h)
    try:
        with urllib.request.urlopen(r, timeout=5) as resp:
            return resp.status, json.loads(resp.read() or b"{}")
    except urllib.error.HTTPError as e:
        body = e.read()
        try:
            return e.code, json.loads(body)
        except json.JSONDecodeError:
            return e.code, {}


DAY = 86400


def aged_stamp(seconds: int = 10) -> str:
    return antispam.issue_stamp(time.time() - seconds)


def main() -> int:
    d = Path(tempfile.mkdtemp())
    lead.DB = d / "leads.db"
    server.STATS = d / "stats.json"
    os.environ.pop("BOT_USERNAME", None)
    os.environ["LEAD_PULL_SECRET"] = SECRET
    assert lead.bot_username() == "m3dn1k_trrg_bot"

    # TTL and one-time pull at the module level
    t = lead.create_lead("каждую пятницу свожу таблицу", "ru")
    old = lead.create_lead("старая заявка", "en")
    later = datetime.now(timezone.utc) + timedelta(seconds=lead.LEAD_TTL + 5)
    assert lead.pull_lead(old, now=later) is None
    assert lead.get_lead(old)["status"] == "expired"
    row = lead.pull_lead(t)
    assert row and row["pain"] == "каждую пятницу свожу таблицу" and row["lang"] == "ru", row
    assert lead.pull_lead(t) is None
    assert lead.pull_lead("") is None and lead.pull_lead("x" * 65) is None

    httpd = ThreadingHTTPServer(("127.0.0.1", 0), server.Handler)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    base = "http://127.0.0.1:%d" % httpd.server_address[1]
    try:
        server._lead_hits.clear()
        code, out = req(base, "/api/lead", {"pain": "алерты руками", "lang": "zh"}, {"X-Forwarded-For": "5.5.5.5"})
        assert code == 200, (code, out)
        token = out["token"]
        assert out["url"] == "https://t.me/m3dn1k_trrg_bot?start=" + token, out
        assert "алерты" not in out["url"]

        # no / wrong secret: looks like nothing is there, and the code is not burnt
        assert req(base, "/api/lead/" + token)[0] == 404
        assert req(base, "/api/lead/" + token, headers={"X-Lead-Secret": "nope"})[0] == 404
        code, out = req(base, "/api/lead/" + token, headers={"X-Lead-Secret": SECRET})
        assert code == 200 and out["pain"] == "алерты руками" and out["lang"] == "zh", (code, out)
        code, out = req(base, "/api/lead/" + token, headers={"X-Lead-Secret": SECRET})
        assert code == 404 and out == {"error": "gone"}, (code, out)

        # empty secret on the server disables the endpoint entirely
        os.environ["LEAD_PULL_SECRET"] = ""
        t2 = lead.create_lead("ещё одна", "ru")
        assert req(base, "/api/lead/" + t2, headers={"X-Lead-Secret": ""})[0] == 404
        os.environ["LEAD_PULL_SECRET"] = SECRET

        # bots can't create leads, and one IP gets LEAD_RATE[0] sends per window
        assert req(base, "/api/lead", {"pain": "x"}, {"User-Agent": "curl/8.5"})[0] == 403
        server._lead_hits.clear()
        for _ in range(server.LEAD_RATE[0]):
            assert req(base, "/api/lead", {"pain": "x"}, {"X-Forwarded-For": "6.6.6.6"})[0] == 200
        assert req(base, "/api/lead", {"pain": "x"}, {"X-Forwarded-For": "6.6.6.6"})[0] == 429
        assert req(base, "/api/lead", {"pain": "x"}, {"X-Forwarded-For": "7.7.7.7"})[0] == 200
        assert req(base, "/api/lead", {"pain": ""}, {"X-Forwarded-For": "8.8.8.8"})[0] == 400

        # on-site form: answers + contact -> ready lead, no Telegram hop
        server._lead_hits.clear()
        form = {"pain": "сводим отчёт из трёх таблиц", "lang": "en", "contact": "@client",
                "answers": {"who": "owner", "tried": "macros", "when": "next week", "junk": "dropped"}}
        code, out = req(base, "/api/lead", form, {"X-Forwarded-For": "9.9.9.1"})
        assert code == 200 and out.get("ok") and "url" not in out, (code, out)
        assert req(base, "/api/lead", dict(form, contact="  "), {"X-Forwarded-For": "9.9.9.2"}) == (400, {"error": "bad contact"})
        assert req(base, "/api/lead", dict(form, contact="x" * (lead.CONTACT_MAX + 1)), {"X-Forwarded-For": "9.9.9.3"})[0] == 400
        assert req(base, "/api/lead", dict(form, pain="x" * (lead.PAIN_MAX + 1)), {"X-Forwarded-For": "9.9.9.4"})[0] == 400
        long_ans = dict(form, answers={"who": "x" * (lead.ANSWER_MAX + 1)})
        assert req(base, "/api/lead", long_ans, {"X-Forwarded-For": "9.9.9.5"})[0] == 400
        assert req(base, "/api/lead", form, {"User-Agent": "python-requests/2.31"})[0] == 403
        # honeypot: looks fine to the bot, nothing is stored
        code, out = req(base, "/api/lead", dict(form, contact="@spam", website="http://spam"), {"X-Forwarded-For": "9.9.9.6"})
        assert code == 200 and out == {"ok": True}, (code, out)
        code, out = req(base, "/api/lead", dict(form, contact="mail@x.io", answers={}), {"X-Forwarded-For": "9.9.9.7"})
        assert code == 200, (code, out)

        # ready queue is behind the secret
        assert req(base, "/api/leads/ready")[0] == 404
        assert req(base, "/api/leads/ready", headers={"X-Lead-Secret": "nope"})[0] == 404
        assert req(base, "/api/leads/ack", {"ids": [1]}, {"X-Lead-Secret": "nope"})[0] == 404
        code, out = req(base, "/api/leads/ready", headers={"X-Lead-Secret": SECRET})
        assert code == 200, (code, out)
        ready = out["leads"]
        assert [r["contact"] for r in ready] == ["@client", "mail@x.io"], ready
        first = ready[0]
        assert first["pain"] == form["pain"] and first["lang"] == "en", first
        assert first["answers"] == {"who": "owner", "tried": "macros", "when": "next week"}, first
        assert "@spam" not in json.dumps(ready)
        # not acked yet -> still there on the next poll (nothing lost if the bot fails to send)
        assert len(req(base, "/api/leads/ready", headers={"X-Lead-Secret": SECRET})[1]["leads"]) == 2
        code, out = req(base, "/api/leads/ack", {"ids": [first["id"]]}, {"X-Lead-Secret": SECRET})
        assert code == 200 and out == {"acked": 1}, (code, out)
        left = req(base, "/api/leads/ready", headers={"X-Lead-Secret": SECRET})[1]["leads"]
        assert [r["contact"] for r in left] == ["mail@x.io"], left
        # ack is idempotent and ignores junk
        assert req(base, "/api/leads/ack", {"ids": [first["id"], "x", None]}, {"X-Lead-Secret": SECRET}) == (200, {"acked": 0})
        assert req(base, "/api/leads/ack", {"ids": "1"}, {"X-Lead-Secret": SECRET})[0] == 400
        # draft code leads never show up in the ready queue
        assert all(r["contact"] for r in left)

        # --- anti-spam ---
        antispam.clear_limits()
        good = {"pain": "каждую пятницу руками свожу таблицу", "lang": "ru", "contact": "@good", "answers": {}}
        n0 = len(lead.ready_leads(100))
        code, out = req(base, "/api/form/stamp")
        assert code == 200 and out["stamp"].count(".") == 2 and out["captcha"] == "", out
        # honeypot: 200, nothing stored
        assert req(base, "/api/lead", dict(good, website="x"), {"X-Forwarded-For": "10.0.0.1"}) == (200, {"ok": True})
        # no stamp / forged stamp / fresh stamp (< 3 s) / stale stamp: silent 200, nothing stored
        AUTO_STAMP[0] = False
        nos = dict(good, stamp="")
        forged = dict(good, stamp=str(int(time.time()) - 10) + ".abcd." + "0" * 32)
        fast = dict(good, stamp=antispam.issue_stamp())
        stale = dict(good, stamp=aged_stamp(antispam.MAX_AGE + 60))
        for d in (nos, forged, fast, stale):
            assert req(base, "/api/lead", d, {"X-Forwarded-For": "10.0.0.2"}) == (200, {"ok": True}), d
        assert len(lead.ready_leads(100)) == n0
        # one stamp = one send
        AUTO_STAMP[0] = True
        one = aged_stamp()
        assert req(base, "/api/lead", dict(good, stamp=one, _keep=True), {"X-Forwarded-For": "10.0.0.3"})[0] == 200
        assert len(lead.ready_leads(100)) == n0 + 1
        assert req(base, "/api/lead", dict(good, stamp=one, _keep=True), {"X-Forwarded-For": "10.0.0.3"}) == (200, {"ok": True})
        assert len(lead.ready_leads(100)) == n0 + 1
        # flood: 3 per hour per IP, the 4th gets 429; another IP is fine
        for i in range(3):
            assert req(base, "/api/lead", dict(good, contact="@f%d" % i), {"X-Forwarded-For": "10.0.0.4"})[0] == 200
        assert req(base, "/api/lead", dict(good), {"X-Forwarded-For": "1.1.1.1, 10.0.0.4"})[0] == 429
        assert req(base, "/api/lead", dict(good), {"X-Forwarded-For": "10.0.0.5"})[0] == 200
        # 10 per day: hourly window slides
        t = time.time()
        ip = "10.0.0.6"
        for i in range(10):
            assert antispam.allow_send(ip, now=t + i * 3600)
        assert not antispam.allow_send(ip, now=t + 10 * 3600)
        assert antispam.allow_send(ip, now=t + DAY + 1)
        # short / meaningless task -> 400
        assert req(base, "/api/lead", dict(good, pain="??"), {"X-Forwarded-For": "10.0.0.7"}) == (400, {"error": "short"})
        # "write me in WhatsApp" -> stored as suspect, sender sees ok, bot does not get it
        n1 = len(lead.ready_leads(100))
        for i, spam in enumerate(("Могу не ответить, если что пишите в WhatsApp +7 999 123-45-67",
                                  "свяжитесь со мной через мессенджер")):
            code, out = req(base, "/api/lead", dict(good, pain=spam, contact="+7999123456%d" % i,
                                                    answers={"who": "уточню по телефону"}), {"X-Forwarded-For": "10.0.1.%d" % i})
            assert code == 200 and out.get("ok"), (code, out)
        assert len(lead.ready_leads(100)) == n1
        import sqlite3
        conn = sqlite3.connect(lead.DB)
        assert conn.execute("SELECT COUNT(*) FROM leads WHERE status = 'suspect'").fetchone()[0] == 2
        conn.close()
        # a real task that mentions WhatsApp still goes to the bot
        assert req(base, "/api/lead", dict(good, pain="Нужен бот, который пересылает заявки с сайта в WhatsApp менеджерам"),
                   {"X-Forwarded-For": "10.0.0.8"})[0] == 200
        assert len(lead.ready_leads(100)) == n1 + 1
        # captcha off without keys; with keys a missing token is rejected
        assert not antispam.captcha_enabled()
        os.environ["SMARTCAPTCHA_CLIENT_KEY"] = "client"
        os.environ["SMARTCAPTCHA_SERVER_KEY"] = "server"
        try:
            assert req(base, "/api/form/stamp")[1]["captcha"] == "client"
            assert req(base, "/api/lead", dict(good), {"X-Forwarded-For": "10.0.0.9"}) == (400, {"error": "captcha"})
            real = antispam.captcha_ok
            antispam.captcha_ok = lambda token, ip: token == "valid"
            assert req(base, "/api/lead", dict(good, captcha="valid"), {"X-Forwarded-For": "10.0.0.10"})[0] == 200
            antispam.captcha_ok = real
        finally:
            os.environ.pop("SMARTCAPTCHA_CLIENT_KEY")
            os.environ.pop("SMARTCAPTCHA_SERVER_KEY")
    finally:
        httpd.shutdown()
        server._lead_hits.clear()
    print("ok")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
