"""运行指标访问控制。密钥只来自环境变量。"""
from __future__ import annotations

import hashlib
import hmac
import time
from collections import OrderedDict
from http.cookies import SimpleCookie
from threading import Lock
from typing import Mapping

COOKIE_NAME = "virt_metrics_session"


class LoginBudget:
    """Bound login attempts per transport peer; forget idle peers and successful logins."""

    def __init__(self, limit: int = 8, window: int = 60):
        self.limit, self.window = limit, window
        self._peers: OrderedDict[str, tuple[float, int]] = OrderedDict()
        self._lock = Lock()

    def reserve(self, peer: str) -> int:
        now = time.monotonic()
        with self._lock:
            until, count = self._peers.get(peer, (now + self.window, 0))
            if until <= now:
                until, count = now + self.window, 0
            if count >= self.limit:
                return max(1, int(until - now + 0.999))
            self._peers[peer] = (until, count + 1)
            self._peers.move_to_end(peer)
            if len(self._peers) > 4096:
                self._peers.popitem(last=False)
            return 0

    def clear(self, peer: str) -> None:
        with self._lock:
            self._peers.pop(peer, None)


def issue_session(access_key: str, ttl_hours: int, now: int | None = None) -> str:
    expires = (int(time.time()) if now is None else now) + max(1, ttl_hours) * 3600
    payload = str(expires)
    signature = hmac.new(access_key.encode(), payload.encode(), hashlib.sha256).hexdigest()
    return f"{payload}.{signature}"


def verify_session(token: str, access_key: str, now: int | None = None) -> bool:
    try:
        expires_text, signature = token.split(".", 1)
        expires = int(expires_text)
    except (AttributeError, TypeError, ValueError):
        return False
    current = int(time.time()) if now is None else now
    expected = hmac.new(access_key.encode(), expires_text.encode(), hashlib.sha256).hexdigest()
    return expires >= current and hmac.compare_digest(signature.encode(), expected.encode())


def is_authorized(headers: Mapping[str, str], access_key: str | None,
                  now: int | None = None) -> bool:
    if not access_key:
        return False
    authorization = headers.get("Authorization", "")
    if authorization.startswith("Bearer ") and hmac.compare_digest(
            authorization[7:].strip().encode(), access_key.encode()):
        return True
    cookie = SimpleCookie()
    try:
        cookie.load(headers.get("Cookie", ""))
    except Exception:
        return False
    morsel = cookie.get(COOKIE_NAME)
    return bool(morsel and verify_session(morsel.value, access_key, now))
