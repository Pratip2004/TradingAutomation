"""Single-user auth: argon2 password hash (ADMIN_PASSWORD_HASH), a JWT in an httpOnly
SameSite=Strict cookie, and a double-submit CSRF token (readable cookie echoed in X-CSRF-Token)
on every state-changing request. The WebSocket authenticates with the same cookie."""

from __future__ import annotations

import secrets
from dataclasses import dataclass, field
from datetime import datetime, timedelta

import jwt
from argon2 import PasswordHasher
from argon2.exceptions import InvalidHashError, VerificationError

from app.core.clock import Clock

SESSION_COOKIE = "ia_session"
CSRF_COOKIE = "ia_csrf"
CSRF_HEADER = "X-CSRF-Token"
SESSION_TTL = timedelta(hours=12)
ALGORITHM = "HS256"

_hasher = PasswordHasher()


def hash_password(password: str) -> str:
    return _hasher.hash(password)


def verify_password(password: str, hashed: str) -> bool:
    if not hashed:
        return False
    try:
        return _hasher.verify(hashed, password)
    except (VerificationError, InvalidHashError):
        return False


def new_csrf() -> str:
    return secrets.token_urlsafe(24)


def issue(username: str, secret: str, now: datetime) -> str:
    claims = {
        "sub": username,
        "iat": int(now.timestamp()),
        "exp": int((now + SESSION_TTL).timestamp()),
    }
    return jwt.encode(claims, secret, algorithm=ALGORITHM)


def read(token: str, secret: str) -> str | None:
    """The username in a valid, unexpired token."""
    try:
        claims = jwt.decode(
            token, secret, algorithms=[ALGORITHM], options={"require": ["exp", "sub"]}
        )
    except jwt.PyJWTError:
        return None
    sub = claims.get("sub")
    return sub if isinstance(sub, str) else None


@dataclass
class LoginThrottle:
    """5 failed logins → locked for 60 s (in memory; one user, one API process)."""

    clock: Clock
    max_failures: int = 5
    lock_for: timedelta = timedelta(seconds=60)
    _failures: int = 0
    _locked_until: datetime | None = field(default=None)

    def locked(self) -> bool:
        return self._locked_until is not None and self.clock.now() < self._locked_until

    def failed(self) -> None:
        self._failures += 1
        if self._failures >= self.max_failures:
            self._locked_until = self.clock.now() + self.lock_for
            self._failures = 0

    def ok(self) -> None:
        self._failures = 0
        self._locked_until = None
