"""Anti-spam checks for the on-site lead form. Stdlib only."""
from __future__ import annotations

import hashlib
import hmac
import json
import os
import re
import secrets
import threading
import time
import urllib.parse
import urllib.request

MIN_FILL = 3          # seconds: faster than this after the stamp was issued = bot
MAX_AGE = 24 * 3600   # a stamp older than a day is stale
LIMITS = ((3, 3600), (10, 86400))  # form sends per IP: 3/hour and 10/day
DAY = 86400

_fallback_secret = secrets.token_bytes(32)
_lock = threading.Lock()
_sends: dict[str, list[float]] = {}
_used: dict[str, float] = {}


def _secret() -> bytes:
    for name in ("FORM_SIGN_SECRET", "LEAD_PULL_SECRET"):
        v = (os.environ.get(name) or "").strip()
        if len(v) >= 16:
            return hashlib.sha256(("form-stamp:" + v).encode()).digest()
    return _fallback_secret


def _sig(ts: int, nonce: str) -> str:
    return hmac.new(_secret(), f"{ts}.{nonce}".encode(), hashlib.sha256).hexdigest()[:32]


def issue_stamp(now: float | None = None) -> str:
    ts = int(time.time() if now is None else now)
    nonce = secrets.token_hex(8)
    return f"{ts}.{nonce}.{_sig(ts, nonce)}"


def check_stamp(stamp, now: float | None = None, consume: bool = True) -> str:
    """'ok', or the reason to drop silently: 'missing', 'bad', 'fast', 'stale', 'reused'."""
    now = time.time() if now is None else now
    parts = str(stamp or "").split(".")
    if len(parts) != 3 or not parts[0].isdigit():
        return "missing" if not stamp else "bad"
    ts, nonce, sig = int(parts[0]), parts[1], parts[2]
    if not hmac.compare_digest(sig, _sig(ts, nonce)):
        return "bad"
    age = now - ts
    if age < MIN_FILL:
        return "fast"
    if age > MAX_AGE:
        return "stale"
    if consume:
        with _lock:
            for k, t in list(_used.items()):
                if now - t > MAX_AGE:
                    del _used[k]
            if nonce in _used:
                return "reused"
            _used[nonce] = now
    return "ok"


def allow_send(ip: str, now: float | None = None) -> bool:
    """Count one form send from ip; False when an hourly or daily limit is hit."""
    now = time.time() if now is None else now
    with _lock:
        hits = [t for t in _sends.get(ip, []) if now - t < DAY]
        for limit, window in LIMITS:
            if sum(1 for t in hits if now - t < window) >= limit:
                _sends[ip] = hits
                return False
        hits.append(now)
        _sends[ip] = hits
        if len(_sends) > 10000:
            for k in [k for k, v in _sends.items() if not v or now - v[-1] >= DAY]:
                del _sends[k]
        return True


def clear_limits() -> None:
    with _lock:
        _sends.clear()
        _used.clear()


# --- content ---------------------------------------------------------------

_PHONE = re.compile(r"\+?\d[\d\s()\-]{5,}\d")
_BAIT = re.compile(
    r"whats\s*app|whatsap|ватс?ап|вотсап|вацап|мессенджер|messenger|telegram|телеграм|телеграмм?|viber|вайбер|"
    r"могу\s+не\s+ответить|не\s+отвечу|пишите|напишите|свяжитесь|свяжись|позвоните|наберите|"
    r"write\s+(?:me|to\s+me)|contact\s+me|message\s+me|text\s+me|reach\s+me",
    re.I,
)
_FILLER = re.compile(
    r"уточню(?:\s+по\s+телефону)?|по\s+телефону|если\s+что|пожалуйста|подробности|детали|привет|здравствуйте|"
    r"hello|hi|please|thanks|спасибо|срочно|интересно|хочу\s+узнать|сотрудничество|предложение",
    re.I,
)
_WORD = re.compile(r"[a-zа-яё]+|[\u4e00-\u9fff]", re.I)
MIN_MEANING = 3   # letters: shorter than this is not a task
MIN_REST = 15     # letters left after removing bait/phones/fillers


def _norm(s: str) -> str:
    return (s or "").lower().replace("ё", "е")


_CJK = re.compile(r"[\u4e00-\u9fff]")


def _letters(s: str) -> int:
    # a Chinese character carries about as much meaning as a short word
    return sum(len(w) for w in _WORD.findall(s)) + len(_CJK.findall(s))


def task_too_short(pain: str) -> bool:
    return _letters(_PHONE.sub(" ", _norm(pain))) < MIN_MEANING


def is_suspect(pain: str, answers: dict | None = None, contact: str = "") -> bool:
    """The task is just 'write me in WhatsApp/messenger' (+ a phone), with no description."""
    text = _norm(pain)
    extra = _norm(" ".join(str(v) for v in (answers or {}).values()))
    blob = text + " " + extra
    if not _BAIT.search(blob):
        return False
    rest = _FILLER.sub(" ", _BAIT.sub(" ", _PHONE.sub(" ", text)))
    # filler answers like "уточню по телефону" add nothing; a real answer does
    ans_rest = _FILLER.sub(" ", _BAIT.sub(" ", _PHONE.sub(" ", extra)))
    return _letters(rest) + _letters(ans_rest) < MIN_REST


# --- Yandex SmartCaptcha (only when both keys are set) ------------------------

VALIDATE_URL = "https://smartcaptcha.yandexcloud.net/validate"


def captcha_keys() -> tuple[str, str]:
    return (os.environ.get("SMARTCAPTCHA_CLIENT_KEY") or "").strip(), (os.environ.get("SMARTCAPTCHA_SERVER_KEY") or "").strip()


def captcha_enabled() -> bool:
    c, s = captcha_keys()
    return bool(c and s)


def _log_captcha(msg: str) -> None:
    import lead
    lead.log.warning("smartcaptcha unavailable, lead accepted without check: %s", msg)


def captcha_ok(token: str, ip: str) -> bool:
    """Server-side check. Yandex asks to treat its own errors as 'ok' so leads are not lost."""
    _, secret = captcha_keys()
    if not token:
        return False
    data = urllib.parse.urlencode({"secret": secret, "token": token, "ip": ip}).encode()
    req = urllib.request.Request(VALIDATE_URL, data=data, method="POST")
    try:
        with urllib.request.urlopen(req, timeout=5) as resp:
            out = json.loads(resp.read().decode("utf-8", "replace") or "{}")
    except urllib.error.HTTPError as exc:
        # 403 "Authentication failed" = wrong server key: fail open, but say so in the log
        try:
            msg = exc.read().decode("utf-8", "replace")[:200]
        except Exception:
            msg = ""
        _log_captcha("http %s %s" % (exc.code, msg))
        return True
    except Exception as exc:
        _log_captcha(type(exc).__name__)
        return True
    return str(out.get("status") or "") == "ok"
