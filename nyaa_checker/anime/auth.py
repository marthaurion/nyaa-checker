"""Login for the web catalog: one password, like gundam-tcg and manga-queue.

With ANIME_WEB_PASSWORD set, you log in at /login and get a signed session
cookie for 30 days. ANIME_WEB_SECRET signs the cookie, so logins survive
restarts (without it a random one is used and everyone is logged out on
restart). Changing the password also logs everyone out.
ANIME_WEB_SECURE_COOKIE=1 sends the cookie over HTTPS only.

Without a password there's no login: `anime serve` allows that only on
127.0.0.1, for using it on your own PC.

Uses only the standard library: the cookie is "<expiry>.<HMAC-SHA256 of the expiry>".
"""
from __future__ import annotations

import hashlib
import hmac
import os
import secrets
import time
from collections.abc import Mapping

COOKIE = "anime_session"
SESSION_DAYS = 30
LOGIN_WINDOW_S, LOGIN_TRIES = 15 * 60, 5  # failed logins allowed per client per window


class AuthConfigError(RuntimeError):
    pass


class Auth:
    def __init__(self, env: Mapping[str, str] = os.environ):
        self.password = env.get("ANIME_WEB_PASSWORD", "")
        self.secureCookie = env.get("ANIME_WEB_SECURE_COOKIE", "") == "1"
        secret = env.get("ANIME_WEB_SECRET", "")
        self.randomSecret = not secret
        # Mixing the password in means a password change logs every device out.
        self._key = hashlib.sha256(((secret or secrets.token_hex(32)) + "\0" + self.password).encode()).digest()
        self._failures: dict[str, list[float]] = {}
        if self.password and (len(self.password) < 8 or self.password == "change-me"):
            raise AuthConfigError("Set ANIME_WEB_PASSWORD to 8+ characters (not the example value).")

    @property
    def enabled(self) -> bool:
        return bool(self.password)

    # ---------------------------------------------------------------- sessions
    def _sign(self, exp: int) -> str:
        return hmac.new(self._key, f"session:{exp}".encode(), hashlib.sha256).hexdigest()

    def newSession(self, now: float | None = None) -> str:
        exp = int((now or time.time()) + SESSION_DAYS * 86400)
        return f"{exp}.{self._sign(exp)}"

    def validSession(self, value: str | None, now: float | None = None) -> bool:
        try:
            expS, sig = str(value or "").split(".", 1)
            exp = int(expS)
        except ValueError:
            return False
        return exp > (now or time.time()) and hmac.compare_digest(sig, self._sign(exp))

    def loggedIn(self, cookieValue: str | None) -> bool:
        return not self.enabled or self.validSession(cookieValue)

    # ---------------------------------------------------------------- login attempts
    def tryLogin(self, client: str, password: str, now: float | None = None) -> str:
        """'ok', 'wrong' or 'locked' (too many recent failures from this client)."""
        now = now or time.time()
        recent = [t for t in self._failures.get(client, []) if now - t < LOGIN_WINDOW_S]
        if len(recent) >= LOGIN_TRIES:
            self._failures[client] = recent
            return "locked"
        if self.password and hmac.compare_digest(password.encode(), self.password.encode()):
            self._failures.pop(client, None)
            return "ok"
        self._failures[client] = recent + [now]
        return "wrong"


def safeNext(url: str | None) -> str:
    """Only same-site paths, so the login can't be used to bounce you elsewhere."""
    url = url or "/"
    return url if url.startswith("/") and not url.startswith("//") and "\\" not in url else "/"
