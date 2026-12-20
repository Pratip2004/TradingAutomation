"""TokenManager: daily access-token generation with lockout guards (§6.1).

Guards:
- ≤1 generation attempt per 60s (API limit) — never loop.
- If <5s remain in the current TOTP window, wait for the next window.
- Invalid TOTP → retry ONCE in a later window (also ≥60s after the last attempt), then stop+alert.
  (5 bad TOTPs in 15 min = 15-min lockout; 3 lockouts/hour = 1-hour lock.)
- Local hard stop after 3 TOTP failures in 15 minutes.
- Invalid MPIN / invalid client: no retry.
Only ONE token is valid at a time; generating invalidates the previous one (incl. Global).
"""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import datetime, timedelta

import httpx
import pyotp

from app.broker.indstocks.errors import (
    IndstocksError,
    InvalidTotpError,
    TokenGenerationError,
    TokenThrottledError,
    TransportError,
    parse_token_generation_error,
)
from app.broker.indstocks.models import TokenResponse
from app.broker.indstocks.token_store import StoredToken, TokenStore
from app.core.clock import Clock, SystemClock
from app.core.logging import get_logger, register_secret
from app.core.secrets import mask

log = get_logger(__name__)

AlertSink = Callable[[str, str], Awaitable[None]]  # (level, message)

TOTP_STEP_S = 30
MIN_WINDOW_REMAINING_S = 5
GENERATION_COOLDOWN = timedelta(seconds=60)
TOTP_FAILURE_WINDOW = timedelta(minutes=15)
LOCAL_MAX_TOTP_FAILURES = 3


async def _log_alert(level: str, message: str) -> None:
    log.warning("alert", level=level, message=message)


@dataclass(frozen=True, slots=True)
class TokenStatus:
    has_token: bool
    valid: bool
    expires_at: datetime | None
    generated_at: datetime | None
    seconds_left: int | None
    masked: str


class TokenManager:
    def __init__(
        self,
        *,
        client_id: str,
        mpin: str,
        totp_secret: str,
        token_url: str,
        store: TokenStore,
        http: httpx.AsyncClient | None = None,
        clock: Clock | None = None,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
        alert: AlertSink = _log_alert,
        expiry_margin: timedelta = timedelta(minutes=2),
        timeout_s: float = 10.0,
    ) -> None:
        missing = [
            n
            for n, v in (("CLIENT_ID", client_id), ("MPIN", mpin), ("TOTP_SECRET", totp_secret))
            if not v
        ]
        for v in (client_id, mpin, totp_secret):
            if v:
                register_secret(v)
        # Reading the stored token works without credentials; generating does not.
        self._missing_creds = missing
        self._client_id = client_id
        self._mpin = mpin
        self._totp = pyotp.TOTP(totp_secret, interval=TOTP_STEP_S) if totp_secret else None
        self._url = token_url
        self._store = store
        self._own_http = http is None
        self._http = http or httpx.AsyncClient(timeout=timeout_s)
        self._clock = clock or SystemClock()
        self._sleep = sleep
        self._alert = alert
        self._margin = expiry_margin
        self._lock = asyncio.Lock()
        self._current: StoredToken | None = None
        self._last_attempt: datetime | None = None
        self._totp_failures: list[datetime] = []

    async def aclose(self) -> None:
        if self._own_http:
            await self._http.aclose()

    # ------------------------------------------------------------------ public

    def _is_valid(self, t: StoredToken | None) -> bool:
        return t is not None and t.expires_at - self._margin > self._clock.now()

    async def get_token(self) -> str:
        """Token provider for IndstocksClient. Generates on demand if missing/expired."""
        if self._is_valid(self._current):
            assert self._current is not None
            return self._current.token
        stored = await self._store.load()
        if self._is_valid(stored):
            assert stored is not None
            self._adopt(stored)
            return stored.token
        t = await self.generate()
        return t.token

    async def status(self) -> TokenStatus:
        t = self._current or await self._store.load()
        if t is None:
            return TokenStatus(False, False, None, None, None, "")
        left = int((t.expires_at - self._clock.now()).total_seconds())
        return TokenStatus(
            True, self._is_valid(t), t.expires_at, t.generated_at, left, mask(t.token)
        )

    async def handle_rejection(self) -> bool:
        """Called on TokenException. Returns True if a different valid token is now in use.

        First adopts a newer token from the store (another process may have regenerated);
        otherwise regenerates once, subject to all guards. Never loops.
        """
        rejected = self._current
        stored = await self._store.load()
        if (
            stored is not None
            and self._is_valid(stored)
            and (rejected is None or stored.token != rejected.token)
        ):
            self._adopt(stored)
            return True
        try:
            await self.generate(force=True)
        except IndstocksError as e:
            await self._alert(
                "critical",
                f"Token rejected and regeneration failed: {e}. Strategies must pause.",
            )
            return False
        return True

    async def generate(self, *, force: bool = False) -> StoredToken:
        async with self._lock:
            if not force:
                stored = await self._store.load()
                if self._is_valid(stored):
                    assert stored is not None
                    self._adopt(stored)
                    return stored
            self._check_cooldown()
            self._check_local_lockout()
            try:
                return await self._attempt()
            except InvalidTotpError as first:
                self._record_totp_failure()
                await self._alert("warning", f"TOTP rejected ({first}); retrying once")
                await self._wait_for_retry_slot()
                self._check_local_lockout()
                try:
                    return await self._attempt()
                except InvalidTotpError as second:
                    self._record_totp_failure()
                    await self._alert(
                        "critical",
                        "TOTP rejected twice; token generation stopped. "
                        "Check TOTP secret / system clock.",
                    )
                    raise second from first
            except TokenGenerationError as e:
                await self._alert("critical", f"Token generation failed: {e}")
                raise

    # ------------------------------------------------------------------ internals

    def _adopt(self, t: StoredToken) -> None:
        register_secret(t.token)
        self._current = t

    def _check_cooldown(self) -> None:
        if self._last_attempt is None:
            return
        elapsed = self._clock.now() - self._last_attempt
        if elapsed < GENERATION_COOLDOWN:
            wait = int((GENERATION_COOLDOWN - elapsed).total_seconds()) + 1
            raise TokenThrottledError(f"token generated <60s ago; retry in {wait}s")

    def _recent_failures(self) -> list[datetime]:
        cutoff = self._clock.now() - TOTP_FAILURE_WINDOW
        self._totp_failures = [t for t in self._totp_failures if t > cutoff]
        return self._totp_failures

    def _record_totp_failure(self) -> None:
        self._totp_failures.append(self._clock.now())

    def _check_local_lockout(self) -> None:
        if len(self._recent_failures()) >= LOCAL_MAX_TOTP_FAILURES:
            raise TokenThrottledError(
                f"{LOCAL_MAX_TOTP_FAILURES} TOTP failures in 15 min; "
                "refusing to risk an account lockout"
            )

    def _window_remaining(self) -> float:
        ts = self._clock.now().timestamp()
        return TOTP_STEP_S - (ts % TOTP_STEP_S)

    async def _wait_for_fresh_window(self) -> None:
        remaining = self._window_remaining()
        if remaining < MIN_WINDOW_REMAINING_S:
            await self._sleep(remaining + 0.5)

    async def _wait_for_retry_slot(self) -> None:
        """Next TOTP window AND ≥60s after the last attempt."""
        assert self._last_attempt is not None
        until_cooldown = (
            self._last_attempt + GENERATION_COOLDOWN - self._clock.now()
        ).total_seconds()
        wait = max(self._window_remaining() + 0.5, until_cooldown + 0.5)
        log.info("token_retry_wait", seconds=round(wait, 1))
        await self._sleep(wait)

    async def _attempt(self) -> StoredToken:
        if self._missing_creds or self._totp is None:
            raise TokenGenerationError(
                "cannot generate token; not configured: "
                + ", ".join(f"INDSTOCKS_{n}" for n in self._missing_creds)
            )
        await self._wait_for_fresh_window()
        now = self._clock.now()
        code = self._totp.at(now)
        self._last_attempt = now
        log.info("token_generation_attempt")
        try:
            resp = await self._http.post(
                self._url,
                headers={"x-api-key": self._client_id, "Content-Type": "application/json"},
                json={"mpin": self._mpin, "totp": code},
            )
        except httpx.HTTPError as e:
            raise TransportError(f"token endpoint unreachable: {type(e).__name__}") from e
        if resp.status_code >= 400:
            raise parse_token_generation_error(resp.status_code, resp.content)
        try:
            parsed = TokenResponse.model_validate(resp.json())
        except ValueError as e:
            raise TokenGenerationError(
                "unexpected token response shape", http_status=resp.status_code
            ) from e
        register_secret(parsed.token)
        stored = StoredToken(
            token=parsed.token, expires_at=parsed.expires_at(now), generated_at=now
        )
        await self._store.save(stored)
        self._adopt(stored)
        log.info(
            "token_generated", expires_at=stored.expires_at.isoformat(), token=mask(parsed.token)
        )
        await self._alert("info", f"Token generated; expires {stored.expires_at.isoformat()}")
        return stored
