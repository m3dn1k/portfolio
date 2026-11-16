"""Site side of the remote lead bot: form -> code, one-time pull by secret, TTL, rate limit."""
from __future__ import annotations

import json
import os
import sys
import tempfile
import threading
import urllib.error
import urllib.request
from datetime import datetime, timedelta, timezone
from http.server import ThreadingHTTPServer
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import lead
import server

UA = "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/605.1.15 (KHTML, like Gecko) Version/18.1 Safari/605.1.15"
SECRET = "test-secret-0123456789abcdef"


def req(base, path, data=None, headers=None):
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
    finally:
        httpd.shutdown()
        server._lead_hits.clear()
    print("ok")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
