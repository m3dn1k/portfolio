"""Public live counters: bump persists, unknown keys fail."""
import json
import sys
import tempfile
import threading
import urllib.error
import urllib.request
from http.server import ThreadingHTTPServer
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import server


def main() -> int:
    assert server.STATS == ROOT / "data" / "stats.json"
    d = Path(tempfile.mkdtemp())
    server.STATS = d / "stats.json"
    a = server.bump("visits")
    assert a == {"visits": 1, "invite": 0, "project": 0, "wink": 0}, a
    b = server.bump("wink")
    assert b["wink"] == 1 and b["visits"] == 1, b
    c = server.bump("wink")
    assert c["wink"] == 2, c
    try:
        server.bump("nope")
        raise AssertionError("bad key passed")
    except ValueError:
        pass
    on_disk = json.loads(server.STATS.read_text(encoding="utf-8"))
    assert on_disk["wink"] == 2
    check_bots()
    check_dedupe()
    check_http()
    check_public()
    print("ok")
    return 0


CHROME = "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
SAFARI = "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/605.1.15 (KHTML, like Gecko) Version/18.1 Safari/605.1.15"
TG_ANDROID = "Mozilla/5.0 (Linux; Android 14; Pixel 8) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0 Mobile Safari/537.36 Telegram-Android/11.4.2"


def check_bots() -> None:
    for ua in (CHROME, SAFARI, TG_ANDROID):
        assert not server.is_bot(ua), ua
    for ua in (
        "",
        "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) HeadlessChrome/156.0.0.0 Safari/537.36",
        "Mozilla/5.0 (compatible; Googlebot/2.1; +http://www.google.com/bot.html)",
        "Mozilla/5.0 (compatible; YandexBot/3.0)",
        "TelegramBot (like TwitterBot)",
        "curl/8.5.0",
        "python-requests/2.32",
        "Python-urllib/3.12",
        "Wget/1.21",
        "Mozilla/5.0 (Linux; Android 11; moto g power (2022)) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120 Mobile Safari/537.36 Chrome-Lighthouse",
        "Mozilla/5.0 Playwright/1.49",
        "Some spider 1.0",
    ):
        assert server.is_bot(ua), ua


def check_dedupe() -> None:
    server._seen.clear()
    assert server.fresh_visit("1.2.3.4", CHROME, now=1000)
    assert not server.fresh_visit("1.2.3.4", CHROME, now=1000 + 60)
    assert server.fresh_visit("1.2.3.4", SAFARI, now=1000 + 60)
    assert server.fresh_visit("5.6.7.8", CHROME, now=1000 + 60)
    assert server.fresh_visit("1.2.3.4", CHROME, now=1000 + server.VISIT_TTL + 1)
    server._seen.clear()


def check_http() -> None:
    import threading
    import urllib.request
    from http.server import ThreadingHTTPServer

    server.STATS = Path(tempfile.mkdtemp()) / "stats.json"
    server._seen.clear()
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), server.Handler)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    url = "http://127.0.0.1:%d/api/hit" % httpd.server_address[1]

    def hit(k, ua, ctype="application/json", ip=None, extra=None):
        h = {"User-Agent": ua, "Content-Type": ctype}
        if ip:
            h["X-Forwarded-For"] = ip  # what Caddy sends: the real remote address
        h.update(extra or {})
        req = urllib.request.Request(url, data=json.dumps({"k": k}).encode(), headers=h, method="POST")
        with urllib.request.urlopen(req, timeout=5) as r:
            return json.loads(r.read())

    try:
        assert hit("visits", CHROME, ip="9.9.9.9")["visits"] == 1
        assert hit("visits", CHROME, ip="9.9.9.9")["visits"] == 1  # same IP+UA within 30 min
        assert hit("visits", SAFARI, ip="9.9.9.9")["visits"] == 2
        assert hit("visits", "HeadlessChrome/156", ip="8.8.8.8")["visits"] == 2
        assert hit("visits", "curl/8.5.0", ip="8.8.8.8")["visits"] == 2
        assert hit("visits", CHROME, ctype="text/plain", ip="7.7.7.7")["visits"] == 2
        # spoofed headers must not bypass the 30-minute dedupe
        assert hit("visits", CHROME, ip="9.9.9.9", extra={"X-Real-IP": "1.1.1.1"})["visits"] == 2
        assert hit("visits", CHROME, extra={"X-Real-IP": "2.2.2.2", "X-Forwarded-For": "3.3.3.3, 9.9.9.9"})["visits"] == 2
        assert hit("visits", CHROME, extra={"X-Forwarded-For": "4.4.4.4,5.5.5.5 , 9.9.9.9"})["visits"] == 2
        # no proxy header: falls back to the socket address (127.0.0.1 here), X-Real-IP ignored
        assert hit("visits", CHROME, extra={"X-Real-IP": "6.6.6.6"})["visits"] == 3
        assert hit("visits", CHROME, extra={"X-Real-IP": "6.6.6.7"})["visits"] == 3
        # a genuinely new remote address still counts
        assert hit("visits", CHROME, ip="10.0.0.1")["visits"] == 4
        assert hit("wink", CHROME)["wink"] == 1
        assert hit("wink", CHROME)["wink"] == 2  # winks are not deduped
        assert hit("wink", "Googlebot/2.1")["wink"] == 2
        try:
            hit("nope", CHROME)
            raise AssertionError("bad key passed")
        except urllib.error.HTTPError as e:
            assert e.code == 400
    finally:
        httpd.shutdown()
        server._seen.clear()


def check_public() -> None:
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), server.Handler)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    base = "http://127.0.0.1:%d" % httpd.server_address[1]

    def get(path: str):
        req = urllib.request.Request(base + path, headers={"User-Agent": CHROME})
        try:
            with urllib.request.urlopen(req, timeout=5) as r:
                return r.status, r.headers.get("Content-Type") or "", r.headers.get("Cache-Control") or "", r.read()
        except urllib.error.HTTPError as e:
            return e.code, "", "", b""

    try:
        for hidden in ("/.env", "/.env.example", "/.git/config", "/server.py", "/lead-bot/.env.example", "/data/stats.json"):
            assert get(hidden)[0] == 404, hidden
        status, ctype, cache, body = get("/")
        assert status == 200 and b"og-ru.jpg" in body and b"<title>\xd0" in body, status
        assert "no-cache" in cache
        status, ctype, cache, body = get("/?lang=en")
        assert status == 200, status
        assert b'property="og:image" content="https://m3dn1k.tech/img/og-en.jpg"' in body
        assert b"<title>Ilya Mednikov" in body
        assert b'<html lang="en"' in body
        assert b"og-ru.jpg" in body  # JSON-LD stays on the canonical Russian entity
        status, ctype, cache, body = get("/?lang=zh")
        assert b'<html lang="zh-CN"' in body
        assert "伊利亚".encode() in body
        assert b'content="https://m3dn1k.tech/img/og-ru.jpg"' in body
        status, ctype, cache, body = get("/?lang=nope")
        assert b"<title>Ilya Mednikov" not in body
        status, ctype, cache, body = get("/fonts/manrope-latin.woff2")
        assert status == 200 and ctype.startswith("font/woff2"), ctype
        assert "max-age=604800" in cache
        status, ctype, cache, body = get("/img/avatar.webp")
        assert status == 200 and ctype.startswith("image/webp"), ctype
        status, ctype, cache, _body = get("/styles.css?v=128")
        assert status == 200 and "immutable" in cache
        assert get("/api/stats")[0] == 200
    finally:
        httpd.shutdown()


if __name__ == "__main__":
    raise SystemExit(main())
