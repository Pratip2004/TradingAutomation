from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta

import httpx
import pyotp
import pytest
import respx

from app.broker.indstocks.auth import TokenManager
from app.broker.indstocks.errors import (
    InvalidMpinError,
    InvalidTotpError,
    TokenThrottledError,
)
from app.broker.indstocks.token_store import InMemoryTokenStore, StoredToken
from app.core.clock import FixedClock

URL = "https://api.indmoney.test/generate/token"
SECRET = "JBSWY3DPEHPK3PXPJBSWY3DPEHPK3PXP"
EXPIRES = int(datetime(2026, 12, 22, 1, 30, tzinfo=UTC).timestamp())  # 07:00 IST next day


class Harness:
    def __init__(self, t0: datetime, store: InMemoryTokenStore | None = None) -> None:
        self.clock = FixedClock(t0)
        self.store = store or InMemoryTokenStore()
        self.alerts: list[tuple[str, str]] = []
        self.slept: list[float] = []
        self.http = httpx.AsyncClient()

        async def sleep(s: float) -> None:
            self.slept.append(s)
            self.clock.advance(timedelta(seconds=s))

        async def alert(level: str, msg: str) -> None:
            self.alerts.append((level, msg))

        self.tm = TokenManager(
            client_id="client-xyz-0001",
            mpin="135790",
            totp_secret=SECRET,
            token_url=URL,
            store=self.store,
            http=self.http,
            clock=self.clock,
            sleep=sleep,
            alert=alert,
        )


def ok(token: str = "new-token-aaaa1111") -> httpx.Response:
    return httpx.Response(200, json={"token": token, "expires_in": EXPIRES})


def err(status: int, msg: str) -> httpx.Response:
    return httpx.Response(status, json={"message": msg})


@respx.mock
async def test_generate_success_request_shape(t0: datetime) -> None:
    h = Harness(t0)
    route = respx.post(URL).mock(return_value=ok())
    t = await h.tm.generate()
    assert t.token == "new-token-aaaa1111"
    assert t.expires_at == datetime.fromtimestamp(EXPIRES, tz=UTC)
    req = route.calls[0].request
    assert req.headers["x-api-key"] == "client-xyz-0001"
    assert "authorization" not in req.headers
    body = json.loads(req.content)
    assert body["mpin"] == "135790"
    assert body["totp"] == pyotp.TOTP(SECRET).at(t0)
    assert h.store.current is not None
    assert h.slept == []


@respx.mock
async def test_reuses_valid_stored_token(t0: datetime) -> None:
    stored = StoredToken("stored-token-zzzz", t0 + timedelta(hours=5), t0)
    h = Harness(t0, InMemoryTokenStore(stored))
    route = respx.post(URL).mock(return_value=ok())
    assert await h.tm.get_token() == "stored-token-zzzz"
    assert not route.called


@respx.mock
async def test_regenerates_expired_token(t0: datetime) -> None:
    stored = StoredToken("old-token-zzzz", t0 - timedelta(minutes=1), t0 - timedelta(days=1))
    h = Harness(t0, InMemoryTokenStore(stored))
    respx.post(URL).mock(return_value=ok())
    assert await h.tm.get_token() == "new-token-aaaa1111"


@respx.mock
async def test_waits_for_fresh_totp_window(t0: datetime) -> None:
    h = Harness(t0 + timedelta(seconds=17))  # 27s into the window → 3s left
    route = respx.post(URL).mock(return_value=ok())
    await h.tm.generate()
    assert h.slept == [pytest.approx(3.5)]
    sent = json.loads(route.calls[0].request.content)["totp"]
    assert sent == pyotp.TOTP(SECRET).at(h.clock.now() - timedelta(seconds=0))


@respx.mock
async def test_cooldown_blocks_second_generation(t0: datetime) -> None:
    h = Harness(t0)
    route = respx.post(URL).mock(return_value=ok())
    await h.tm.generate()
    h.clock.advance(timedelta(seconds=30))
    with pytest.raises(TokenThrottledError):
        await h.tm.generate(force=True)
    assert route.call_count == 1
    h.clock.advance(timedelta(seconds=31))
    await h.tm.generate(force=True)
    assert route.call_count == 2


@respx.mock
async def test_invalid_totp_retries_once_then_succeeds(t0: datetime) -> None:
    h = Harness(t0)
    route = respx.post(URL).mock(side_effect=[err(400, "Invalid TOTP code."), ok()])
    t = await h.tm.generate()
    assert t.token == "new-token-aaaa1111"
    assert route.call_count == 2
    # waited ≥60s after first attempt (API 1/min) and landed in a later TOTP window
    assert sum(h.slept) >= 60
    first = json.loads(route.calls[0].request.content)["totp"]
    second = json.loads(route.calls[1].request.content)["totp"]
    assert first != second


@respx.mock
async def test_invalid_totp_twice_stops_and_alerts(t0: datetime) -> None:
    h = Harness(t0)
    route = respx.post(URL).mock(return_value=err(400, "Invalid TOTP code."))
    with pytest.raises(InvalidTotpError):
        await h.tm.generate()
    assert route.call_count == 2  # never loops
    assert any(level == "critical" for level, _ in h.alerts)


@respx.mock
async def test_local_lockout_guard(t0: datetime) -> None:
    h = Harness(t0)
    route = respx.post(URL).mock(return_value=err(400, "Invalid TOTP code."))
    with pytest.raises(InvalidTotpError):
        await h.tm.generate()
    h.clock.advance(timedelta(seconds=61))
    # 3rd failure allowed, then the 4th is refused locally (5 = account lockout)
    with pytest.raises((InvalidTotpError, TokenThrottledError)):
        await h.tm.generate()
    calls = route.call_count
    h.clock.advance(timedelta(seconds=61))
    with pytest.raises(TokenThrottledError):
        await h.tm.generate()
    assert route.call_count == calls
    assert calls <= 4


@respx.mock
async def test_invalid_mpin_no_retry(t0: datetime) -> None:
    h = Harness(t0)
    route = respx.post(URL).mock(return_value=err(400, "Invalid PIN."))
    with pytest.raises(InvalidMpinError):
        await h.tm.generate()
    assert route.call_count == 1


@respx.mock
async def test_handle_rejection_adopts_newer_stored_token(t0: datetime) -> None:
    h = Harness(t0)
    route = respx.post(URL).mock(return_value=ok("first-token-1111"))
    await h.tm.get_token()
    # another process regenerated
    await h.store.save(StoredToken("other-proc-token-2222", t0 + timedelta(hours=3), t0))
    assert await h.tm.handle_rejection() is True
    assert await h.tm.get_token() == "other-proc-token-2222"
    assert route.call_count == 1


@respx.mock
async def test_handle_rejection_respects_cooldown(t0: datetime) -> None:
    h = Harness(t0)
    respx.post(URL).mock(return_value=ok())
    await h.tm.get_token()
    assert await h.tm.handle_rejection() is False  # <60s since last generation
    assert any(level == "critical" for level, _ in h.alerts)


def test_stored_token_repr_masks() -> None:
    t = StoredToken(
        "super-secret-token", datetime(2026, 1, 1, tzinfo=UTC), datetime(2026, 1, 1, tzinfo=UTC)
    )
    assert "super-secret" not in repr(t)


def test_relative_expires_in_is_handled() -> None:
    from app.broker.indstocks.models import TokenResponse

    now = datetime(2026, 12, 21, tzinfo=UTC)
    assert TokenResponse(token="x", expires_in=3600).expires_at(now) == now + timedelta(hours=1)


async def test_missing_credentials_only_block_generation(t0: datetime) -> None:
    from app.broker.indstocks.errors import TokenGenerationError

    stored = StoredToken("stored-token-zzzz", t0 + timedelta(hours=5), t0)
    tm = TokenManager(
        client_id="",
        mpin="",
        totp_secret="",
        token_url=URL,
        store=InMemoryTokenStore(stored),
        clock=FixedClock(t0),
    )
    assert (await tm.status()).valid
    assert await tm.get_token() == "stored-token-zzzz"
    with pytest.raises(TokenGenerationError, match="INDSTOCKS_MPIN"):
        await tm.generate(force=True)
    await tm.aclose()
