"""Phase 7 round-trip against a fake engine (httpx.MockTransport): health, run (draft + saved
version), the watcher (running → done / lost / error), stored results, refusals and the alert
pushed to the notify outbox. Postgres + Redis as in the other integration tests; no real engine."""

from __future__ import annotations

import asyncio
import json
from collections.abc import AsyncIterator
from dataclasses import dataclass, field
from typing import Any

import httpx
import pytest
from redis.asyncio import Redis

from app.api.deps import ApiState
from app.api.security import CSRF_COOKIE, CSRF_HEADER
from app.main import create_app
from app.notify.outbox import NOTIFY_QUEUE
from app.strategy.templates import TEMPLATES
from tests.integration.conftest import PASSWORD

RESULT: dict[str, Any] = {
    "params": {},
    "metrics": {
        "net_pnl": 4321.5,
        "trades": 12,
        "win_rate": 58.33,
        "max_drawdown": -1500.0,
        "profit_factor": 1.6,
        "sharpe": 1.2,
        "avg_trade": 360.1,
        "costs": 900.0,
    },
    "breakdowns": {"monthly": {"2026-11": {"trades": 12, "net_pnl": 4321.5, "win_rate": 58.3}}},
    "equity": [{"t": "2026-11-03 15:10", "equity": 500.0}],
    "daily": [{"d": "2026-11-03", "pnl": 500.0}],
    "trades": [
        {
            "trade_day": "2026-11-03",
            "entry_at": "2026-11-03 09:20",
            "net": 500.0,
            "reason": "time",
            "legs": [],
        }
    ],
    "engine_version": 6,
    "run_id": "run42",
}


@dataclass
class FakeEngine:
    up: bool = True
    jobs: dict[str, dict[str, Any]] = field(default_factory=dict)
    submitted: list[dict[str, Any]] = field(default_factory=list)

    def handler(self, r: httpx.Request) -> httpx.Response:
        if not self.up:
            raise httpx.ConnectError("refused", request=r)
        p = r.url.path
        if p == "/":
            return httpx.Response(200, json={"message": "server is on", "breeze_connected": True})
        if p == "/strategies/run":
            body = json.loads(r.content)
            self.submitted.append(body)
            jid = f"job{len(self.submitted)}"
            self.jobs[jid] = {"id": jid, "status": "running", "done": 0, "total": 20,
                              "message": "Starting", "result": None, "error": None}  # fmt: skip
            return httpx.Response(200, json={"job_id": jid})
        if p.startswith("/options/jobs/"):
            job = self.jobs.get(p.rsplit("/", 1)[1])
            if job is None:
                return httpx.Response(404, json={"detail": "Unknown job"})
            return httpx.Response(200, json=job)
        if p == "/strategies/data-check":
            return httpx.Response(200, json={"underlying": "NIFTY", "weekdays": 21,
                                             "spot_days": 21, "option_days": 15})  # fmt: skip
        return httpx.Response(404)


@pytest.fixture
def engine(state: ApiState) -> FakeEngine:
    fake = FakeEngine()
    state.backtests.client.transport = httpx.MockTransport(fake.handler)
    return fake


@pytest.fixture
async def api(state: ApiState) -> AsyncIterator[httpx.AsyncClient]:
    app = create_app(state.settings, state=state)
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="https://testserver"
    ) as c:
        r = await c.post("/api/auth/login", json={"username": "pratip", "password": PASSWORD})
        assert r.status_code == 200, r.text
        c.headers[CSRF_HEADER] = c.cookies[CSRF_COOKIE]
        yield c


def spec(key: str = "nifty_920_short_straddle") -> dict[str, Any]:
    return dict(TEMPLATES[key]["spec"])


PERIOD = {"from_date": "2026-11-01", "to_date": "2026-11-30"}


async def test_health_reachable_and_down(
    api: httpx.AsyncClient, state: ApiState, engine: FakeEngine
) -> None:
    r = await api.get("/api/backtest/health")
    assert r.status_code == 200
    h = r.json()
    assert h["reachable"] and h["breeze_connected"] is True and h["url"]
    engine.up = False
    cached = (await api.get("/api/backtest/health")).json()
    assert cached["reachable"]  # cached for 10 s
    fresh = (await api.get("/api/backtest/health?fresh=true")).json()
    assert not fresh["reachable"] and fresh["error"]


async def test_draft_round_trip_running_then_done(
    api: httpx.AsyncClient, state: ApiState, engine: FakeEngine, redis: Redis
) -> None:
    r = await api.post("/api/backtest/run", json={"spec": spec(), **PERIOD})
    assert r.status_code == 201, r.text
    bt = r.json()
    assert bt["status"] == "running" and bt["strategy_id"] is None
    sent = engine.submitted[0]
    assert sent["from_date"] == "2026-11-01" and sent["to_date"] == "2026-11-30"
    assert "execution" not in sent["spec"] and "exchange" not in sent["spec"]

    engine.jobs["job1"].update(done=7, message="03 Nov 2026 · 2 trades")
    assert await state.backtests.poll_once() == 1
    got = (await api.get(f"/api/backtest/{bt['id']}")).json()
    assert (got["progress_done"], got["progress_total"]) == (7, 20)
    assert got["message"].startswith("03 Nov") and got["result"] is None

    engine.jobs["job1"].update(status="done", done=20, result=RESULT)
    assert await state.backtests.poll_once() == 0
    got = (await api.get(f"/api/backtest/{bt['id']}")).json()
    assert got["status"] == "done" and got["engine_run_id"] == "run42"
    assert got["summary"]["net_pnl"] == 4321.5 and got["summary"]["trades"] == 12
    assert got["result"]["trades"][0]["net"] == 500.0
    assert got["spec"]["execution"]  # the IndAlgo snapshot keeps the extensions
    assert "execution" not in got["engine_spec"]
    assert got["finished_at"] is not None

    listed = (await api.get("/api/backtest")).json()
    assert [x["id"] for x in listed] == [bt["id"]] and "result" not in listed[0]

    queued = [json.loads(x) for x in await redis.lrange(NOTIFY_QUEUE, 0, -1)]
    assert any("Backtest done" in q["payload"].get("message", "") for q in queued)

    # a finished row is never rewritten by a late poll
    engine.jobs["job1"].update(status="error", error="late")
    await state.backtests.poll_once()
    assert (await api.get(f"/api/backtest/{bt['id']}")).json()["status"] == "done"

    assert (await api.delete(f"/api/backtest/{bt['id']}")).status_code == 204
    assert (await api.get(f"/api/backtest/{bt['id']}")).status_code == 404


async def test_saved_version_and_lost_and_error(
    api: httpx.AsyncClient, state: ApiState, engine: FakeEngine
) -> None:
    created = await api.post("/api/strategies", json={"spec": spec("nifty_iron_condor")})
    assert created.status_code in (200, 201), created.text
    sid = created.json()["id"]
    r = await api.post("/api/backtest/run", json={"strategy_id": sid, **PERIOD})
    assert r.status_code == 201, r.text
    a = r.json()
    assert a["strategy_id"] == sid and a["strategy_version"] == 1
    assert (await api.get(f"/api/backtest?strategy_id={sid}")).json()[0]["id"] == a["id"]

    b = (await api.post("/api/backtest/run", json={"spec": spec(), **PERIOD})).json()
    engine.jobs.pop("job1")  # the engine restarted: job unknown
    engine.jobs["job2"].update(status="error", error="Breeze session expired")
    assert await state.backtests.poll_once() == 0
    assert (await api.get(f"/api/backtest/{a['id']}")).json()["status"] == "lost"
    got_b = (await api.get(f"/api/backtest/{b['id']}")).json()
    assert got_b["status"] == "error" and "Breeze" in got_b["error"]


async def test_watcher_waits_while_engine_down(
    api: httpx.AsyncClient, state: ApiState, engine: FakeEngine
) -> None:
    bt = (await api.post("/api/backtest/run", json={"spec": spec(), **PERIOD})).json()
    engine.up = False
    assert await state.backtests.poll_once() == 1
    got = (await api.get(f"/api/backtest/{bt['id']}")).json()
    assert got["status"] == "running" and "unreachable" in got["message"]


async def test_refusals(api: httpx.AsyncClient, state: ApiState, engine: FakeEngine) -> None:
    r = await api.post("/api/backtest/run", json={"spec": spec("goldm_supertrend"), **PERIOD})
    assert r.status_code == 422 and "MCX" in r.json()["detail"]
    r = await api.post(
        "/api/backtest/run",
        json={"spec": spec(), "from_date": "2026-11-30", "to_date": "2026-11-01"},
    )
    assert r.status_code == 422 and "before" in r.json()["detail"]
    r = await api.post("/api/backtest/run", json={"spec": {"name": "x"}, **PERIOD})
    assert r.status_code == 422 and r.json()["detail"]["ok"] is False
    r = await api.post("/api/backtest/run", json=PERIOD)
    assert r.status_code == 422
    r = await api.post("/api/backtest/run", json={"strategy_id": "nope", **PERIOD})
    assert r.status_code == 404
    engine.up = False
    r = await api.post("/api/backtest/run", json={"spec": spec(), **PERIOD})
    assert r.status_code == 503 and "unreachable" in r.json()["detail"]
    assert engine.submitted == []
    assert (await api.get("/api/backtest")).json() == []


async def test_data_check_proxy(api: httpx.AsyncClient, engine: FakeEngine) -> None:
    r = await api.get(
        "/api/backtest/data-check",
        params={"underlying": "NIFTY", "from_date": "2026-11-01", "to_date": "2026-11-30"},
    )
    assert r.status_code == 200 and r.json()["option_days"] == 15
    engine.up = False
    r = await api.get(
        "/api/backtest/data-check",
        params={"underlying": "NIFTY", "from_date": "2026-11-01", "to_date": "2026-11-30"},
    )
    assert r.status_code == 503


async def test_watcher_loop_finishes_a_job_and_stops(
    api: httpx.AsyncClient, state: ApiState, engine: FakeEngine
) -> None:
    bt = (await api.post("/api/backtest/run", json={"spec": spec(), **PERIOD})).json()
    engine.jobs["job1"].update(status="done", done=20, result=RESULT)
    stop = asyncio.Event()
    task = asyncio.create_task(state.backtests.run(stop))
    for _ in range(50):
        if (await api.get(f"/api/backtest/{bt['id']}")).json()["status"] == "done":
            break
        await asyncio.sleep(0.05)
    stop.set()
    await asyncio.wait_for(task, timeout=2)
    assert (await api.get(f"/api/backtest/{bt['id']}")).json()["status"] == "done"
