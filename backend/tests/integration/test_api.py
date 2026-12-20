"""Phase 5 step 2: the REST API and /ws/stream against Postgres + Redis (a separate Redis DB), with a
stub worker answering the command channel. Never touches the broker."""

from __future__ import annotations

import asyncio
import json
import threading
import time
from collections.abc import AsyncIterator, Iterator
from typing import Any

import httpx
import pytest
import redis as redis_sync
from fastapi.testclient import TestClient
from pydantic import SecretStr
from redis.asyncio import Redis
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.api.deps import ApiState
from app.api.security import CSRF_COOKIE, CSRF_HEADER, hash_password
from app.config import Settings, get_settings
from app.core.clock import SystemClock
from app.main import create_app
from app.strategy.templates import TEMPLATES
from app.trading.bus import HEARTBEAT_KEY, STATE_KEY, CommandServer

PASSWORD = "correct horse battery"


def _redis_url() -> str:
    base = get_settings().redis_url.rsplit("/", 1)[0]
    return f"{base}/14"


def _settings() -> Settings:
    s = get_settings().model_copy()
    s.admin_username = "pratip"
    s.admin_password_hash = SecretStr(hash_password(PASSWORD))
    s.jwt_secret = SecretStr("x" * 48)
    s.app_env = "test"
    return s


@pytest.fixture
async def redis() -> AsyncIterator[Redis]:
    r: Redis = Redis.from_url(_redis_url(), decode_responses=True)
    try:
        await r.ping()
    except Exception as e:
        pytest.skip(f"redis unavailable: {e}")
    await r.flushdb()
    yield r
    await r.flushdb()
    await r.aclose()


@pytest.fixture
def state(sessions: async_sessionmaker[AsyncSession], redis: Redis) -> ApiState:
    return ApiState.build(settings=_settings(), clock=SystemClock(), sessions=sessions,
                          redis=redis, client=None, tokens=None)  # fmt: skip


@pytest.fixture
async def api(state: ApiState) -> AsyncIterator[httpx.AsyncClient]:
    app = create_app(state.settings, state=state)
    # cookies are Secure only outside APP_ENV=local; the test client talks https
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="https://testserver"
    ) as c:
        yield c


async def login(c: httpx.AsyncClient) -> None:
    r = await c.post("/api/auth/login", json={"username": "pratip", "password": PASSWORD})
    assert r.status_code == 200, r.text
    c.headers[CSRF_HEADER] = c.cookies[CSRF_COOKIE]


def straddle() -> dict[str, Any]:
    return dict(TEMPLATES["nifty_920_short_straddle"]["spec"])


# ---------------------------------------------------------------- auth


async def test_auth_and_csrf(api: httpx.AsyncClient) -> None:
    assert (await api.get("/api/auth/me")).status_code == 401
    bad = await api.post("/api/auth/login", json={"username": "pratip", "password": "nope"})
    assert bad.status_code == 401
    await login(api)
    me = (await api.get("/api/auth/me")).json()
    assert me["username"] == "pratip" and me["live_trading_enabled"] is False
    # a write without the CSRF header is refused
    tok = api.headers.pop(CSRF_HEADER)
    r = await api.post("/api/strategies/validate", json={"spec": straddle()})
    assert r.status_code == 403
    api.headers[CSRF_HEADER] = tok
    assert (
        await api.post("/api/strategies/validate", json={"spec": straddle()})
    ).status_code == 200


async def test_login_throttle(api: httpx.AsyncClient) -> None:
    for _ in range(5):
        await api.post("/api/auth/login", json={"username": "pratip", "password": "x"})
    r = await api.post("/api/auth/login", json={"username": "pratip", "password": PASSWORD})
    assert r.status_code == 429


# ---------------------------------------------------------------- strategies


async def test_strategy_crud(api: httpx.AsyncClient) -> None:
    await login(api)
    tpl = (await api.get("/api/strategies/templates")).json()
    assert {t["id"] for t in tpl} >= {"nifty_920_short_straddle", "goldm_supertrend"}
    bad = (await api.post("/api/strategies/validate", json={"spec": {"timeframe": "7m"}})).json()
    assert not bad["ok"] and bad["errors"] and bad["spec"] is None
    v = (await api.post("/api/strategies/validate", json={"spec": straddle()})).json()
    assert v["ok"] and v["deployable"] and v["backtest_blockers"] == []
    created = await api.post("/api/strategies", json={"spec": straddle()})
    assert created.status_code == 201
    sid = created.json()["id"]
    assert (await api.post("/api/strategies", json={"spec": {"x": 1}})).status_code == 422
    spec2 = straddle() | {"name": "Straddle v2"}
    v2 = await api.post(f"/api/strategies/{sid}/versions", json={"spec": spec2})
    assert v2.status_code == 201 and v2.json()["version"] == 2
    d = (await api.get(f"/api/strategies/{sid}")).json()
    assert d["versions"] == [1, 2] and d["name"] == "Straddle v2" and d["underlying"] == "NIFTY"
    one = (await api.get(f"/api/strategies/{sid}/versions/1")).json()
    assert one["spec"]["name"] == "NIFTY 09:20 short straddle"
    dup = (await api.post(f"/api/strategies/{sid}/duplicate")).json()
    assert dup["name"].endswith("(copy)") and dup["id"] != sid
    assert len((await api.get("/api/strategies")).json()) == 2
    assert (await api.get("/api/strategies/st_nope")).status_code == 404


async def test_builder_pickers(api: httpx.AsyncClient) -> None:
    await login(api)
    cat = {c["name"]: c for c in (await api.get("/api/strategies/catalog")).json()}
    assert cat["ema"]["params"]["period"] == 20 and cat["macd"]["fields"] == [
        "line",
        "signal",
        "hist",
    ]
    assert all(isinstance(c["runtime_supported"], bool) for c in cat.values())
    und = await api.get("/api/instruments/underlyings")  # empty master in tests is fine
    assert und.status_code == 200 and isinstance(und.json(), list)


# ---------------------------------------------------------------- deployments + worker


@pytest.fixture
async def worker(redis: Redis) -> AsyncIterator[list[tuple[str, dict[str, Any]]]]:
    """A stub worker: records commands, answers them, keeps a heartbeat and a state snapshot."""
    calls: list[tuple[str, dict[str, Any]]] = []

    def handler(name: str) -> Any:
        async def run(args: dict[str, Any]) -> Any:
            calls.append((name, args))
            if name == "kill":
                return {"scope": args["scope"], "activated": True}
            if name == "token.regenerate":
                return {"started": True, "finished": False}
            return {"ok": True}

        return run

    names = ["token.regenerate", "deployment.start", "deployment.pause", "deployment.stop", "kill", "kill.reset",
             "limits.reload"]  # fmt: skip
    srv = CommandServer(redis, {n: handler(n) for n in names})
    await redis.set(HEARTBEAT_KEY, "now", ex=60)
    task = asyncio.create_task(srv.run())
    yield calls
    task.cancel()


async def test_deployments(api: httpx.AsyncClient, worker: list[Any], redis: Redis) -> None:
    await login(api)
    sid = (await api.post("/api/strategies", json={"spec": straddle()})).json()["id"]
    live = await api.post("/api/deployments", json={"strategy_id": sid, "mode": "LIVE"})
    assert live.status_code == 403
    r = await api.post("/api/deployments", json={"strategy_id": sid, "capital": 200000})
    assert r.status_code == 201, r.text
    dep = r.json()
    assert dep["mode"] == "PAPER" and dep["status"] == "CREATED" and dep["version"] == 1
    assert worker == [("deployment.start", {"id": dep["id"]})]
    # live state from the engine snapshot is merged in
    snap = {
        "deployments": [
            {
                "id": dep["id"],
                "phase": "IN_POSITION",
                "mtm": "-120.5",
                "trades_today": 1,
                "halt_reason": None,
                "kill": None,
                "legs": [],
            }
        ]
    }
    await redis.set(STATE_KEY, json.dumps(snap))
    (row,) = (await api.get("/api/deployments")).json()
    assert row["phase"] == "IN_POSITION" and row["mtm"] == "-120.5"
    assert (await api.post(f"/api/deployments/{dep['id']}/pause")).status_code == 200
    assert worker[-1] == ("deployment.pause", {"id": dep["id"]})
    bad = await api.post("/api/deployments",
                         json={"strategy_id": sid, "risk_overrides": {"nope": 1}})  # fmt: skip
    assert bad.status_code == 422


async def test_worker_down(api: httpx.AsyncClient, state: ApiState) -> None:
    await login(api)
    sid = (await api.post("/api/strategies", json={"spec": straddle()})).json()["id"]
    r = await api.post("/api/deployments", json={"strategy_id": sid})
    assert r.status_code == 503 and "worker" in r.json()["detail"]
    s = (await api.get("/api/state")).json()
    assert s == {"worker_up": False, "heartbeat": None, "engine": None}
    # a kill with the worker down is stored and applied when the worker starts
    assert (await api.post("/api/risk/kill", json={"confirm": "nope"})).status_code == 422
    k = await api.post("/api/risk/kill", json={"confirm": "KILL", "reason": "test"})
    assert k.json() == {"queued": True, "result": None}
    (ev,) = (await api.get("/api/risk/kill/events")).json()
    assert ev["active"] and ev["scope"] == "account" and ev["reason"] == "test"


async def test_risk_limits(api: httpx.AsyncClient, worker: list[Any]) -> None:
    await login(api)
    got = (await api.get("/api/risk/limits")).json()
    assert got["limits"]["account_daily_loss"] == "5000"
    body = got["limits"] | {"account_daily_loss": "999999", "max_lots_per_order": 1}
    put = (await api.put("/api/risk/limits", json=body)).json()
    assert put["applied"] and put["limits"]["max_lots_per_order"] == 1
    assert put["limits"]["account_daily_loss"] == got["hard_caps"]["daily_loss"]  # clamped
    assert put["notes"] and worker[-1][0] == "limits.reload"
    k = (await api.post("/api/risk/kill", json={"confirm": "KILL"})).json()
    assert k["queued"] is False and k["result"]["activated"]
    assert (await api.post("/api/risk/kill/reset", json={"confirm": "RESET"})).json() == {
        "reset": True
    }


async def test_reads_on_empty_book(api: httpx.AsyncClient) -> None:
    await login(api)
    for path in ("/api/orders", "/api/trades", "/api/positions", "/api/pnl/daily",
                 "/api/pnl/equity-curve", "/api/deployments"):  # fmt: skip
        r = await api.get(path)
        assert r.status_code == 200 and r.json() == [], path
    st = (await api.get("/api/broker/status")).json()
    assert st["worker_up"] is False and st["token"] is None


# ---------------------------------------------------------------- websocket


@pytest.fixture
def sync_redis(redis: Redis) -> Iterator[redis_sync.Redis]:
    r = redis_sync.Redis.from_url(_redis_url())
    yield r
    r.close()


def test_stream_requires_login_and_relays(state: ApiState, sync_redis: redis_sync.Redis) -> None:
    state.settings.app_env = "local"  # plain-http cookies, as on localhost
    # TestClient runs the app on its own event loop: give it a Redis client not bound to ours
    fresh = ApiState.build(settings=state.settings, clock=SystemClock(), sessions=state.sessions,
                           redis=Redis.from_url(_redis_url(), decode_responses=True),
                           client=None, tokens=None)  # fmt: skip
    app = create_app(state.settings, state=fresh)
    with TestClient(app) as client:
        with pytest.raises(Exception), client.websocket_connect("/ws/stream") as ws:  # noqa: B017
            ws.receive_json()
        r = client.post("/api/auth/login", json={"username": "pratip", "password": PASSWORD})
        assert r.status_code == 200
        with client.websocket_connect("/ws/stream") as ws:
            ws.send_json({"action": "subscribe", "topics": ["tick:NFO:51011", "snapshot"]})
            assert ws.receive_json()["event"] == "subscribed"

            def publish() -> None:
                time.sleep(0.3)
                sync_redis.publish("stream:tick", json.dumps({"instrument": "NSE:1"}))  # filtered
                sync_redis.publish("stream:tick", json.dumps({"instrument": "NFO:51011"}))
                sync_redis.publish("stream:snapshot", json.dumps({"day": "2026-12-21"}))

            threading.Thread(target=publish, daemon=True).start()
            first, second = ws.receive_json(), ws.receive_json()
    assert first == {"event": "tick", "data": {"instrument": "NFO:51011"}}
    assert second == {"event": "snapshot", "data": {"day": "2026-12-21"}}


async def test_token_regenerate(api: httpx.AsyncClient, worker: list[Any]) -> None:
    await login(api)
    url = "/api/broker/token/regenerate"
    assert (await api.post(url, json={"confirm": "yes"})).status_code == 400
    r = await api.post(url, json={"confirm": "REGENERATE"})
    assert r.status_code == 200 and r.json()["started"] is True
    assert worker[-1] == ("token.regenerate", {})
    st = (await api.get("/api/broker/status")).json()
    assert "token" in st and "whitelisted_ip" in st
    assert st["token"] is None or "token" not in st["token"]  # the token itself is never served
