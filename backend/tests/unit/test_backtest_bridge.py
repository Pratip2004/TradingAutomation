"""Backtest bridge: translator golden output (engine-validated), engine client error mapping,
date checks, result summary. The engine is faked with httpx.MockTransport; nothing is imported
from it (tests/fixtures/backtest/engine_specs.json was produced by running the translator and then
validated by the engine's own StrategySpec + validate_spec in its own process)."""

from __future__ import annotations

import json
from datetime import date
from pathlib import Path
from typing import Any

import httpx
import pytest

from app.backtest_bridge.client import (
    EngineClient,
    EngineRejected,
    EngineUnreachable,
    JobLost,
)
from app.backtest_bridge.service import BacktestRefused, check_dates, summarize
from app.backtest_bridge.translator import backtestability, to_engine_spec
from app.strategy.schema import StrategySpec
from app.strategy.templates import list_templates

FIXTURE = Path(__file__).parents[1] / "fixtures" / "backtest" / "engine_specs.json"
URL = "http://engine.test"


def _templates() -> dict[str, StrategySpec]:
    return {t["id"]: StrategySpec.model_validate(t["spec"]) for t in list_templates()}


def test_translator_matches_engine_validated_fixture() -> None:
    golden: dict[str, Any] = json.loads(FIXTURE.read_text())
    specs = _templates()
    backtestable = {k for k, s in specs.items() if not backtestability(s)}
    assert backtestable == set(golden)  # every NIFTY template; GOLDM is excluded
    for k in backtestable:
        assert to_engine_spec(specs[k]) == golden[k], k


def test_translator_strips_every_indalgo_extension() -> None:
    for spec in json.loads(FIXTURE.read_text()).values():
        for key in ("exchange", "price_source", "execution", "sizing", "tags"):
            assert key not in spec
        pos = spec["position"]
        for leg in (
            (pos.get("legs") or []) + (pos.get("bullish") or []) + (pos.get("bearish") or [])
        ):
            assert "trail" not in leg and "reentry" not in leg


def test_goldm_is_not_backtestable_with_reasons() -> None:
    reasons = backtestability(_templates()["goldm_supertrend"])
    assert any("MCX" in r for r in reasons)
    with pytest.raises(ValueError, match="MCX"):
        to_engine_spec(_templates()["goldm_supertrend"])


def _client(handler: Any) -> EngineClient:
    return EngineClient(URL, "/", transport=httpx.MockTransport(handler))


async def test_health_reachable_and_down() -> None:
    ok = _client(lambda r: httpx.Response(200, json={"message": "server is on",
                                                     "breeze_connected": True}))  # fmt: skip
    h = await ok.health()
    assert h.reachable and h.breeze_connected is True and h.latency_ms is not None

    def refuse(r: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("refused", request=r)

    h = await _client(refuse).health()
    assert not h.reachable and h.error


async def test_submit_and_job_errors() -> None:
    def handler(r: httpx.Request) -> httpx.Response:
        if r.url.path == "/strategies/run":
            body = json.loads(r.content)
            if body["spec"].get("name") == "bad":
                return httpx.Response(422, json={"detail": "schedule: entry after square-off"})
            return httpx.Response(200, json={"job_id": "abc123"})
        if r.url.path == "/options/jobs/abc123":
            return httpx.Response(200, json={"id": "abc123", "status": "running", "done": 3,
                                             "total": 10, "message": "day 3", "result": None,
                                             "error": None})  # fmt: skip
        if r.url.path.startswith("/options/jobs/"):
            return httpx.Response(404, json={"detail": "Unknown job"})
        return httpx.Response(500)

    c = _client(handler)
    assert await c.submit({"name": "ok"}, date(2026, 1, 1), date(2026, 2, 1)) == "abc123"
    with pytest.raises(EngineRejected, match="entry after square-off"):
        await c.submit({"name": "bad"}, date(2026, 1, 1), date(2026, 2, 1))
    job = await c.job("abc123")
    assert (job.status, job.done, job.total) == ("running", 3, 10)
    with pytest.raises(JobLost):
        await c.job("gone")
    with pytest.raises(EngineUnreachable):
        await c.data_check("NIFTY", date(2026, 1, 1), date(2026, 2, 1))


def test_check_dates() -> None:
    today = date(2026, 12, 26)
    check_dates(date(2026, 1, 1), date(2026, 12, 24), today)
    for a, b in [
        (date(2026, 2, 1), date(2026, 1, 1)),
        (date(2026, 1, 1), date(2026, 12, 27)),
        (date(2022, 1, 1), date(2026, 1, 1)),
    ]:
        with pytest.raises(BacktestRefused):
            check_dates(a, b, today)


def test_summarize_picks_headline_metrics() -> None:
    s = summarize({"metrics": {"net_pnl": 1234.5, "trades": 40, "win_rate": 55.0,
                               "max_drawdown": -900.0, "sortino": 1.1}, "engine_version": 6})  # fmt: skip
    assert s == {"net_pnl": 1234.5, "trades": 40, "win_rate": 55.0, "max_drawdown": -900.0,
                 "engine_version": 6}  # fmt: skip
