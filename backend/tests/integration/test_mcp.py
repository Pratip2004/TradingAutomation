"""Phase 6: the MCP server. Tools in-memory against Postgres + Redis + a stub worker; the bearer
guard over ASGI. No broker, and no tool can go live."""

from __future__ import annotations

import json
from typing import Any

import httpx
import pytest
from fastmcp import Client
from fastmcp.exceptions import ToolError
from pydantic import SecretStr
from redis.asyncio import Redis

from app.api.deps import ApiState
from app.main import create_app
from app.mcp.server import build_mcp
from app.trading.bus import STATE_KEY
from tests.integration.test_api import straddle

READS = {"get_status", "get_positions", "get_orders", "get_pnl", "get_alerts", "list_strategies",
         "get_strategy", "get_option_chain", "get_quotes", "get_candles"}  # fmt: skip
WRITES = {"validate_strategy", "create_strategy_version", "start_paper_deployment",
          "pause_deployment", "kill"}  # fmt: skip


def data(r: Any) -> Any:
    return r.data if r.data is not None else r.structured_content


async def test_tool_set_has_no_live_path(state: ApiState) -> None:
    async with Client(build_mcp(lambda: state)) as c:
        tools = {t.name: t for t in await c.list_tools()}
    assert set(tools) == READS | WRITES
    assert not any("live" in n or ("order" in n and n != "get_orders") for n in tools)
    dep_schema = json.dumps(tools["start_paper_deployment"].input_schema)
    assert "mode" not in dep_schema  # mode can't even be passed
    for n in READS:
        assert tools[n].annotations is not None and tools[n].annotations.read_only_hint


async def test_strategy_round_trip_and_paper_deploy(
    state: ApiState, redis: Redis, worker: list[Any]
) -> None:
    async with Client(build_mcp(lambda: state)) as c:
        bad = data(await c.call_tool("validate_strategy", {"spec": {"timeframe": "7m"}}))
        assert bad["ok"] is False and bad["errors"]
        created = data(await c.call_tool("create_strategy_version", {"spec": straddle()}))
        sid = created["id"]
        v2 = data(await c.call_tool("create_strategy_version",
                                    {"spec": straddle() | {"name": "v2"}, "strategy_id": sid}))  # fmt: skip
        assert v2["version"] == 2
        got = data(await c.call_tool("get_strategy", {"strategy_id": sid, "version": 1}))
        assert got["version"]["spec"]["name"] == "NIFTY 09:20 short straddle"
        assert len(data(await c.call_tool("list_strategies", {}))) == 1
        dep = data(
            await c.call_tool("start_paper_deployment", {"strategy_id": sid, "capital": 150000})
        )
        assert dep["mode"] == "PAPER" and worker[-1] == ("deployment.start", {"id": dep["id"]})
        out = data(await c.call_tool("pause_deployment", {"deployment_id": dep["id"][-6:]}))
        assert out == {"paused": dep["id"]} and worker[-1][0] == "deployment.pause"
        with pytest.raises(ToolError, match=r"no such strategy"):
            await c.call_tool("get_strategy", {"strategy_id": "st_nope"})


async def test_reads_and_kill(state: ApiState, redis: Redis, worker: list[Any]) -> None:
    await redis.set(STATE_KEY, json.dumps({
        "at": "x", "day": "2026-12-21", "mode": "PAPER",
        "kill": {"active": False, "reason": None, "since": None, "scopes": []},
        "pnl": {"account": {"realised": "0", "unrealised": "0", "charges": "0", "net": "0",
                            "open_positions": 0}, "by_deployment": {}, "unpriced": []},
        "funds": {"paper_balance": "500000", "blocked": "0"},
        "deployments": [], "positions": [], "limits": {},
    }))  # fmt: skip
    async with Client(build_mcp(lambda: state)) as c:
        st = data(await c.call_tool("get_status", {}))
        assert st["worker_up"] is True and st["engine"]["mode"] == "PAPER"
        assert data(await c.call_tool("get_positions", {})) == []
        assert data(await c.call_tool("get_orders", {"open_only": True})) == []
        pnl = data(await c.call_tool("get_pnl", {"days": 5}))
        assert pnl["today"]["account"]["net"] == "0" and pnl["daily"] == []
        assert data(await c.call_tool("get_alerts", {})) == []
        with pytest.raises(ToolError, match="broker client unavailable"):
            await c.call_tool("get_quotes", {"symbols": ["NSE_2885"]})
        with pytest.raises(ToolError):
            await c.call_tool("kill", {"confirm": "yes", "reason": "x"})
        assert not any(n == "kill" for n, _ in worker)
        k = data(await c.call_tool("kill", {"confirm": "KILL", "reason": "user asked"}))
        assert k["queued"] is False and worker[-1] == (
            "kill",
            {"scope": "account", "reason": "MCP: user asked"},
        )


async def test_bearer_guard(state: ApiState) -> None:
    async def post(key: str, auth: str | None) -> int:
        s = state.settings.model_copy(update={"mcp_api_key": SecretStr(key)})
        app = create_app(s, state=state)
        headers = {"authorization": auth} if auth else {}
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://t"
        ) as c:
            return (await c.post("/mcp/", json={}, headers=headers)).status_code

    assert await post("", "Bearer anything") == 503  # disabled until a key is set
    assert await post("k" * 32, None) == 401
    assert await post("k" * 32, "Bearer wrong") == 401
    assert await post("k" * 32, "k" * 32) == 401  # scheme required
