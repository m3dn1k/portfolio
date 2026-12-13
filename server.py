"""Static site + public live counters + lead drafts. Stdlib only."""
from __future__ import annotations

import hmac
import json
import mimetypes
import os
import re
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

mimetypes.add_type("font/woff2", ".woff2")
mimetypes.add_type("image/webp", ".webp")
mimetypes.add_type("application/manifest+json", ".webmanifest")

import lead
import antispam

ROOT = Path(__file__).resolve().parent
STATS = lead.DATA / "stats.json"
KEYS = ("visits", "invite", "project", "wink")
_lock = threading.Lock()

# Automated clients never move the public counters.
BOT_UA = re.compile(
    r"bot|crawl|spider|slurp|headless|phantomjs|puppeteer|playwright|selenium|webdriver|"
    r"lighthouse|pagespeed|gtmetrix|pingdom|uptimerobot|statuscake|"
    r"curl|wget|httpie|python|aiohttp|httpx|go-http-client|okhttp|java/|libwww|node-fetch|axios|"
    r"scrapy|postman|insomnia|facebookexternalhit|embedly",
    re.I,
)
VISIT_TTL = 30 * 60  # one visit per IP+UA per 30 minutes
_seen: dict[tuple[str, str], float] = {}


LEAD_RATE = (5, 10 * 60)  # at most 5 form sends per IP per 10 minutes
_lead_hits: dict[str, list[float]] = {}


def lead_allowed(ip: str, now: float | None = None) -> bool:
    now = time.time() if now is None else now
    limit, window = LEAD_RATE
    with _lock:
        for k in list(_lead_hits):
            _lead_hits[k] = [t for t in _lead_hits[k] if now - t < window]
            if not _lead_hits[k]:
                del _lead_hits[k]
        hits = _lead_hits.setdefault(ip, [])
        if len(hits) >= limit:
            return False
        hits.append(now)
        return True


def _attr(text: str) -> str:
    return text.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;").replace('"', "&quot;")


def _set_meta(html: str, attr: str, name: str, value: str) -> str:
    pat = rf'(<meta {attr}="{re.escape(name)}" content=")[^"]*(")'
    return re.sub(pat, lambda m: m.group(1) + _attr(value) + m.group(2), html, count=1)


def i18n_share(lang: str) -> dict[str, str] | None:
    """Title and description already written in i18n.js. Social crawlers do not run that script."""
    if lang not in ("en", "zh"):
        return None
    text = (ROOT / "i18n.js").read_text(encoding="utf-8")
    block = re.search(rf"\b{lang}:\s*\{{(.*?)\n  \}}", text, re.S)
    if not block:
        return None
    out: dict[str, str] = {}
    for key in ("title", "desc"):
        found = re.search(rf'\b{key}:\s*"((?:\\.|[^"\\])*)"', block.group(1))
        if not found:
            return None
        out[key] = json.loads('"' + found.group(1) + '"')
    return out


def localized_index(raw_path: str) -> bytes | None:
    qs = urllib.parse.parse_qs(urllib.parse.urlparse(raw_path).query)
    lang = (qs.get("lang") or ["ru"])[0]
    pack = i18n_share(lang)
    if not pack:
        return None
    html = (ROOT / "index.html").read_text(encoding="utf-8")
    html_lang = "zh-CN" if lang == "zh" else "en"
    locale = "zh_CN" if lang == "zh" else "en_US"
    html = html.replace('<html lang="ru"', f'<html lang="{html_lang}"', 1)
    html = re.sub(r"<title>[^<]*</title>", "<title>" + _attr(pack["title"]) + "</title>", html, count=1)
    html = _set_meta(html, "name", "description", pack["desc"])
    html = _set_meta(html, "property", "og:title", pack["title"])
    html = _set_meta(html, "property", "og:description", pack["desc"])
    html = _set_meta(html, "property", "og:image:alt", pack["title"])
    html = _set_meta(html, "property", "og:locale", locale)
    html = _set_meta(html, "name", "twitter:title", pack["title"])
    html = _set_meta(html, "name", "twitter:description", pack["desc"])
    if lang == "en":
        html = _set_meta(html, "property", "og:image", "https://m3dn1k.tech/img/og-en.jpg")
        html = _set_meta(html, "name", "twitter:image", "https://m3dn1k.tech/img/og-en.jpg")
    return html.encode("utf-8")


def blocked_path(path: str) -> bool:
    parts = [urllib.parse.unquote(p) for p in path.split("/") if p]
    if any(p.startswith(".") for p in parts):
        return True
    leaf = parts[-1] if parts else ""
    if leaf.endswith((".py", ".db")) or ".env" in leaf:
        return True
    return path == "/data" or path.startswith("/data/")


_ASSET_CACHE = {
    "css": "public, max-age=31536000, immutable",
    "js": "public, max-age=31536000, immutable",
    "woff2": "public, max-age=604800",
    "png": "public, max-age=604800",
    "jpg": "public, max-age=604800",
    "jpeg": "public, max-age=604800",
    "webp": "public, max-age=604800",
    "svg": "public, max-age=604800",
    "ico": "public, max-age=604800",
    "webmanifest": "public, max-age=86400",
}


def pull_secret_ok(given: str | None) -> bool:
    secret = (os.environ.get("LEAD_PULL_SECRET") or "").strip()
    if len(secret) < 16 or not given:
        return False
    return hmac.compare_digest(secret.encode(), given.strip().encode())


def is_bot(ua: str | None) -> bool:
    ua = (ua or "").strip()
    return not ua or bool(BOT_UA.search(ua)) or not ua.startswith("Mozilla/")


def fresh_visit(ip: str, ua: str, now: float | None = None) -> bool:
    """True for the first visit from this IP+UA within VISIT_TTL."""
    now = time.time() if now is None else now
    with _lock:
        for k, t in list(_seen.items()):
            if now - t >= VISIT_TTL:
                del _seen[k]
        key = (ip, ua)
        if key in _seen:
            return False
        _seen[key] = now
        return True
lead.load_dotenv()


def empty() -> dict[str, int]:
    return {k: 0 for k in KEYS}


def load() -> dict[str, int]:
    if not STATS.exists():
        return empty()
    try:
        raw = json.loads(STATS.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return empty()
    return {k: int(raw.get(k, 0) or 0) for k in KEYS}


def save(data: dict[str, int]) -> None:
    STATS.parent.mkdir(parents=True, exist_ok=True)
    tmp = STATS.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
    tmp.replace(STATS)


def bump(key: str) -> dict[str, int]:
    if key not in KEYS:
        raise ValueError(key)
    with _lock:
        data = load()
        data[key] += 1
        save(data)
        return dict(data)


class Handler(SimpleHTTPRequestHandler):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, directory=str(ROOT), **kwargs)

    def end_headers(self) -> None:
        sent = b"".join(self._headers_buffer).lower()
        if self.command in ("GET", "HEAD") and b"cache-control:" not in sent:
            path = urllib.parse.urlparse(self.path).path
            leaf = path.rsplit("/", 1)[-1]
            ext = leaf.rsplit(".", 1)[-1].lower() if "." in leaf else ""
            cache = _ASSET_CACHE.get(ext)
            if cache:
                self.send_header("Cache-Control", cache)
            elif ext == "html" or path in ("/", "/index.html"):
                self.send_header("Cache-Control", "no-cache")
        super().end_headers()

    def _html(self, body: bytes) -> None:
        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Cache-Control", "no-cache")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _json(self, code: int, payload: dict) -> None:
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self) -> None:
        path = self.path.split("?", 1)[0]
        if path == "/api/form/stamp":
            # signed time the page was opened; the form asks for it on load
            self._json(200, {"stamp": antispam.issue_stamp(),
                             "captcha": antispam.captcha_keys()[0] if antispam.captcha_enabled() else ""})
            return
        if path == "/api/stats":
            with _lock:
                self._json(200, load())
            return
        if path == "/api/leads/ready":
            if not pull_secret_ok(self.headers.get("X-Lead-Secret")):
                self.send_error(404)
                return
            self._json(200, {"leads": lead.ready_leads()})
            return
        if path.startswith("/api/lead/"):
            # private: the Telegram bot on another server pulls a form draft once
            if not pull_secret_ok(self.headers.get("X-Lead-Secret")):
                self.send_error(404)
                return
            row = lead.pull_lead(path[len("/api/lead/"):])
            if not row:
                self._json(404, {"error": "gone"})
                return
            lead.log.info("pull ok lang=%s", row["lang"])
            self._json(200, row)
            return
        if blocked_path(path):
            self.send_error(404)
            return
        if path in ("/", "/index.html"):
            body = localized_index(self.path)
            if body is not None:
                self._html(body)
                return
        super().do_GET()

    def do_POST(self) -> None:
        path = self.path.split("?", 1)[0]
        n = int(self.headers.get("Content-Length") or 0)
        limit = 32768 if path == "/api/nn" else 4096
        if n > limit:
            self._json(413, {"error": "too big"})
            return
        raw = self.rfile.read(max(n, 0)).decode("utf-8", "replace") if n else ""
        if path == "/api/leads/ack":
            if not pull_secret_ok(self.headers.get("X-Lead-Secret")):
                self.send_error(404)
                return
            try:
                ids = (json.loads(raw or "{}") or {}).get("ids") or []
            except (json.JSONDecodeError, AttributeError):
                self._json(400, {"error": "bad json"})
                return
            if not isinstance(ids, list):
                self._json(400, {"error": "bad ids"})
                return
            n = lead.ack_leads(ids)
            lead.log.info("ack %s", n)
            self._json(200, {"acked": n})
            return
        if path == "/api/lead":
            if is_bot(self.headers.get("User-Agent")):
                self._json(403, {"error": "bot"})
                return
            ip = self.client_ip()
            # the Telegram-link path keeps the old burst limit; the on-site form has its own 3/hour, 10/day
            if not _is_form_send(raw) and not lead_allowed(ip):
                self._json(429, {"error": "slow down"})
                return
            code, payload = api_lead(raw, ip)
            self._json(code, payload)
            return
        if path == "/api/nn":
            code, payload = api_nn(raw)
            self._json(code, payload)
            return
        if path != "/api/hit":
            self.send_error(404)
            return
        key = ""
        try:
            key = str((json.loads(raw) or {}).get("k") or "")
        except json.JSONDecodeError:
            self._json(400, {"error": "bad json"})
            return
        if key not in KEYS:
            self._json(400, {"error": "bad key"})
            return
        ua = self.headers.get("User-Agent") or ""
        # live.js always sends JSON from the page itself; a bare POST is not a browser visit
        browser = "application/json" in (self.headers.get("Content-Type") or "")
        counted = browser and not is_bot(ua)
        if counted and key == "visits":
            counted = fresh_visit(self.client_ip(), ua)
        if not counted:
            with _lock:
                self._json(200, load())
            return
        self._json(200, bump(key))

    def client_ip(self) -> str:
        # Caddy writes the real remote address as the last X-Forwarded-For entry;
        # anything before it (and X-Real-IP) can be sent by the client and is ignored.
        hops = [h.strip() for h in ",".join(self.headers.get_all("X-Forwarded-For") or []).split(",")]
        hops = [h for h in hops if h]
        return hops[-1] if hops else self.client_address[0]


FORM_OK = {"ok": True}  # same answer for stored and silently dropped sends


def _is_form_send(raw: str) -> bool:
    try:
        body = json.loads(raw or "")
    except json.JSONDecodeError:
        return False
    return isinstance(body, dict) and "contact" in body


def api_lead(raw: str, ip: str = "") -> tuple[int, dict]:
    try:
        body = json.loads(raw or "") or {}
    except json.JSONDecodeError:
        return 400, {"error": "bad json"}
    if not isinstance(body, dict):
        return 400, {"error": "bad json"}
    if "contact" in body:
        return api_form_lead(body, ip)
    if str(body.get("website") or "").strip():
        # honeypot: a hidden field only bots fill; pretend all is fine
        lead.log.info("form honeypot")
        return 200, {"ok": True}
    bot = lead.bot_username()
    try:
        token = lead.create_lead(str(body.get("pain") or ""), str(body.get("lang") or "ru"))
    except ValueError:
        lead.log.warning("form 400 bad pain")
        return 400, {"error": "bad pain"}
    lead.log.info("form token=%s bot=%s lang=%s", token, bot, body.get("lang") or "ru")
    return 200, {"token": token, "bot": bot, "url": lead.bot_link(token)}


def api_form_lead(body: dict, ip: str) -> tuple[int, dict]:
    """On-site form (answers + contact), with anti-spam checks."""
    if str(body.get("website") or "").strip():
        lead.log.info("form honeypot ip=%s", ip)
        return 200, dict(FORM_OK)
    why = antispam.check_stamp(body.get("stamp"), consume=False)
    if why != "ok":
        lead.log.info("form dropped stamp=%s ip=%s", why, ip)
        return 200, dict(FORM_OK)
    if not antispam.allow_send(ip):
        lead.log.info("form 429 ip=%s", ip)
        return 429, {"error": "rate"}
    why = antispam.check_stamp(body.get("stamp"))  # one send per stamp
    if why != "ok":
        lead.log.info("form dropped stamp=%s ip=%s", why, ip)
        return 200, dict(FORM_OK)
    if antispam.captcha_enabled() and not antispam.captcha_ok(str(body.get("captcha") or ""), ip):
        lead.log.info("form captcha fail ip=%s", ip)
        return 400, {"error": "captcha"}
    pain = str(body.get("pain") or "")
    contact = str(body.get("contact") or "")
    answers = body.get("answers") if isinstance(body.get("answers"), dict) else {}
    if pain.strip() and len(pain.strip()) <= lead.PAIN_MAX and antispam.task_too_short(pain):
        lead.log.info("form 400 short task ip=%s", ip)
        return 400, {"error": "short"}
    suspect = antispam.is_suspect(pain, answers, contact)
    try:
        token = lead.create_form_lead(
            pain, str(body.get("lang") or "ru"), answers, contact, "suspect" if suspect else "ready"
        )
    except ValueError as exc:
        lead.log.warning("form 400 bad %s", exc)
        return 400, {"error": "bad " + str(exc)}
    if suspect:
        lead.log.info("form suspect token=%s lang=%s (stored, not sent to the bot)", token, body.get("lang") or "ru")
    else:
        lead.log.info("form ready token=%s lang=%s", token, body.get("lang") or "ru")
    return 200, {"ok": True, "token": token}


NN_SYS = """Ты разбираешь лид. Верни JSON с полем analytics.
Пиши только по-русски. Не цитируй инструкцию. Не копируй одно поле в analytics.
analytics: роль, боль, срок, красные флаги. 4-6 коротких предложений. Без оффера и без прайса.

Пример 1
Проблема: каждую пятницу руками свожу одну таблицу
Роль: владелец
Пробовали: макросы, не взлетело
Срок: на этой неделе
{"analytics":"Владелец. Ручная сверка каждую пятницу. Срок эта неделя. Макросы уже жгли. Красный флаг: процесс живой, софт пробовали."}

Пример 2
Проблема: слишком долго реагируем на проблему на клиентском сайте
Роль: менеджер
Пробовали: -
Срок: по-хорошему завтра
{"analytics":"Менеджер, скорее не ЛПР. Боль: медленная реакция на косяки сайта. Ничего не пробовали. Ждёт завтра, можно чуть позже. Красный флаг: без того кто платит срок из пальца."}

Пример 3
Проблема: заявки из Telegram руками переношу в таблицу
Роль: техдир
Пробовали: zapier, отвалился
Срок: через месяц
{"analytics":"Техдир. Ручной перенос заявок из Telegram в таблицу. Zapier уже сгорел. Срок месяц, не горит. Красный флаг: интеграция, не просто бот."}"""
OLLAMA_TIMEOUT = 90


def _ollama_url() -> str:
    return (os.environ.get("OLLAMA_URL") or "http://127.0.0.1:11434").rstrip("/")


def _nn_model() -> str:
    return (os.environ.get("NN_MODEL") or "qwen2.5:3b").strip()


def _json_obj(raw: str) -> dict | None:
    text = (raw or "").strip()
    if not text:
        return None
    try:
        data = json.loads(text)
    except json.JSONDecodeError:
        i, j = text.find("{"), text.rfind("}")
        if i < 0 or j <= i:
            return None
        try:
            data = json.loads(text[i : j + 1])
        except json.JSONDecodeError:
            return None
    return data if isinstance(data, dict) else None


def _ask_ollama(payload: dict) -> dict:
    empty = {"analytics": ""}
    model = _nn_model()
    if not model:
        return empty
    pain = str(payload.get("problem") or "").strip()
    answers = payload.get("answers") if isinstance(payload.get("answers"), list) else []
    lines = ["Проблема: " + (pain or "нет")]
    for item in answers:
        if not isinstance(item, dict):
            continue
        key = str(item.get("key") or "").strip()
        q = lead.q_label(key) or str(item.get("q") or "").strip()
        a = str(item.get("a") or "").strip()
        if a:
            lines.append((q + ": " if q else "") + a)
    body = json.dumps(
        {
            "model": model,
            "stream": False,
            "format": "json",
            "messages": [
                {"role": "system", "content": NN_SYS},
                {"role": "user", "content": "\n".join(lines)},
            ],
            "options": {"temperature": 0.2, "num_predict": 400},
        },
        ensure_ascii=False,
    ).encode("utf-8")
    req = urllib.request.Request(
        _ollama_url() + "/api/chat",
        data=body,
        method="POST",
        headers={"Content-Type": "application/json; charset=utf-8"},
    )
    try:
        with urllib.request.urlopen(req, timeout=OLLAMA_TIMEOUT) as resp:
            raw = resp.read().decode("utf-8", "replace")
    except (urllib.error.URLError, TimeoutError, OSError, ValueError) as exc:
        lead.log.warning("ollama fail model=%s %s", model, exc)
        return empty
    outer = _json_obj(raw)
    if not outer:
        lead.log.warning("ollama bad json model=%s", model)
        return empty
    msg = outer.get("message") if isinstance(outer.get("message"), dict) else {}
    data = _json_obj(str(msg.get("content") or "")) or empty
    analytics = str(data.get("analytics") or "").strip()
    if analytics:
        lead.log.info("ollama model=%s analytics=%s", model, analytics)
    else:
        lead.log.info("ollama model=%s empty", model)
    return {"analytics": analytics}


def api_nn(raw: str) -> tuple[int, dict]:
    try:
        body = json.loads(raw or "") or {}
    except json.JSONDecodeError:
        return 400, {"error": "bad json"}
    if not isinstance(body, dict):
        return 400, {"error": "bad json"}
    return 200, _ask_ollama(body)


def main() -> None:
    lead.setup_log("http")
    host = os.environ.get("HOST") or "127.0.0.1"
    port = int(os.environ.get("PORT") or "8790")
    httpd = ThreadingHTTPServer((host, port), Handler)
    lead.log.info("http://%s:%s/", host, port)
    print(f"http://{host}:{port}/", flush=True)
    httpd.serve_forever()


if __name__ == "__main__":
    main()
