"""One login for every service on the mini PC. This file is the same in each service's repo.

The services share a password and a cookie: logging in to one logs you in to all of them,
and so does logging out. It's turned on by these settings, which must be the same for every
service, so on the mini PC they're in one file, ~/services/login.env:

  SITE_DOMAIN    the domain the services are subdomains of, e.g. example.com
  SITE_PASSWORD  the login password (8+ characters)
  SITE_SECRET    signs the cookie: 32+ random characters (`openssl rand -hex 32`)

With none of them set, a service uses its own password and cookie. Changing the password or
the secret logs everyone out. The cookie is "<expiry>.<HMAC-SHA256 of the expiry>".
"""
from __future__ import annotations

import hashlib
import hmac
import os
import re
import time
from collections.abc import Mapping

COOKIE = "site_session"
SESSION_DAYS = 30


class SiteLoginError(RuntimeError):
    """The settings can't be used; the message says why."""


class SiteLogin:
    def __init__(self, domain: str, password: str, secret: str):
        if not re.fullmatch(r"[a-z0-9-]+(\.[a-z0-9-]+)+", domain):
            raise SiteLoginError("SITE_DOMAIN should look like example.com")
        if len(password) < 8 or password == "change-me":
            raise SiteLoginError("SITE_PASSWORD must be at least 8 characters (and not the example value)")
        if len(secret) < 32:
            raise SiteLoginError("SITE_SECRET must be at least 32 characters")
        self.domain = domain
        self.password = password
        self._key = hashlib.sha256(f"{secret}\0{password}".encode()).digest()

    @classmethod
    def from_env(cls, env: Mapping[str, str] = os.environ) -> SiteLogin | None:
        """None if the shared login isn't set up."""
        values = [env.get(name, "") for name in ("SITE_DOMAIN", "SITE_PASSWORD", "SITE_SECRET")]
        if not any(values):
            return None
        return cls(*values)  # if only some are set, this says which is missing

    def _sign(self, expires: str) -> str:
        return hmac.new(self._key, f"session:{expires}".encode(), hashlib.sha256).hexdigest()

    def new_session(self, now: float | None = None) -> str:
        expires = str(int((now or time.time()) + SESSION_DAYS * 86400))
        return f"{expires}.{self._sign(expires)}"

    def valid_session(self, value: str | None, now: float | None = None) -> bool:
        expires, _, sig = (value or "").partition(".")
        return (re.fullmatch(r"[0-9]{1,12}", expires) is not None and int(expires) > (now or time.time())
                and hmac.compare_digest(sig.encode("utf-8", "replace"), self._sign(expires).encode()))
