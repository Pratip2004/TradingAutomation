"""Thin async HTTP client for the user's backtesting engine (reference-only: talked to over HTTP,
never imported). Endpoints per docs/backtest-engine-notes.md §5:

    GET  {health_path}                 → {"message", "breeze_connected"}
    POST /strategies/run               → {"job_id"} (422 + detail if the spec is invalid)
    GET  /options/jobs/{job_id}        → {id, status running|done|error, done, total, message,
                                          result, error} (404 after an engine restart)
    GET  /strategies/data-check        → {underlying, weekdays, spot_days, option_days}

Read-only from the broker's point of view: the engine never places orders.
"""

from __future__ import annotations

import time
from dataclasses import dataclass
from datetime import date
from typing import Any

import httpx
from pydantic import BaseModel

HEALTH_TIMEOUT_S = 2.0


class EngineError(Exception):
    """Any engine failure."""


class EngineUnreachable(EngineError):
    """Connection refused / timed out / 5xx."""


class EngineRejected(EngineError):
    """The engine refused the request (4xx); the message is the engine's detail."""


class JobLost(EngineError):
    """The engine no longer knows the job (it restarted; jobs are in-memory)."""


class EngineHealth(BaseModel):
    reachable: bool
    latency_ms: int | None = None
    engine_version: int | None = None
    breeze_connected: bool | None = None
    error: str | None = None


class EngineJob(BaseModel):
    status: str  # running | done | error
    done: int = 0
    total: int = 0
    message: str = ""
    result: dict[str, Any] | None = None
    error: str | None = None


@dataclass
class EngineClient:
    base_url: str
    health_path: str = "/"
    timeout_s: float = 10.0
    transport: httpx.AsyncBaseTransport | None = None  # tests

    def _client(self, timeout: float | None = None) -> httpx.AsyncClient:
        return httpx.AsyncClient(
            base_url=self.base_url.rstrip("/"),
            timeout=timeout or self.timeout_s,
            transport=self.transport,
        )

    async def _send(self, method: str, path: str, *, wait_s: float | None = None, **kw: Any) -> Any:
        try:
            async with self._client(wait_s) as c:
                r = await c.request(method, path, **kw)
        except httpx.HTTPError as e:
            raise EngineUnreachable(f"{type(e).__name__}: {e}".rstrip(": ")) from e
        if r.status_code >= 500:
            raise EngineUnreachable(f"engine HTTP {r.status_code}")
        if r.status_code >= 400:
            raise EngineRejected(_detail(r), r.status_code)
        try:
            return r.json()
        except ValueError as e:
            raise EngineError("engine returned non-JSON") from e

    async def health(self) -> EngineHealth:
        path = "/" + self.health_path.lstrip("/")
        t0 = time.perf_counter()
        try:
            body = await self._send("GET", path, wait_s=HEALTH_TIMEOUT_S)
        except EngineError as e:
            return EngineHealth(reachable=False, error=str(e) or type(e).__name__)
        ms = int((time.perf_counter() - t0) * 1000)
        breeze = body.get("breeze_connected") if isinstance(body, dict) else None
        version = body.get("engine_version") if isinstance(body, dict) else None
        return EngineHealth(
            reachable=True,
            latency_ms=ms,
            breeze_connected=breeze if isinstance(breeze, bool) else None,
            engine_version=version if isinstance(version, int) else None,
        )

    async def submit(self, engine_spec: dict[str, Any], from_date: date, to_date: date) -> str:
        body = {
            "spec": engine_spec,
            "from_date": from_date.isoformat(),
            "to_date": to_date.isoformat(),
        }
        out = await self._send("POST", "/strategies/run", json=body)
        job_id = out.get("job_id") if isinstance(out, dict) else None
        if not isinstance(job_id, str) or not job_id:
            raise EngineError("engine did not return a job_id")
        return job_id

    async def job(self, job_id: str) -> EngineJob:
        try:
            out = await self._send("GET", f"/options/jobs/{job_id}")
        except EngineRejected as e:
            if e.args[1:] and e.args[1] == 404:
                raise JobLost(e.args[0]) from e
            raise
        return EngineJob.model_validate(out)

    async def data_check(self, underlying: str, from_date: date, to_date: date) -> dict[str, Any]:
        params = {
            "underlying": underlying,
            "from_date": from_date.isoformat(),
            "to_date": to_date.isoformat(),
        }
        out = await self._send("GET", "/strategies/data-check", params=params)
        return out if isinstance(out, dict) else {}


def _detail(r: httpx.Response) -> str:
    try:
        d = r.json().get("detail")
    except (ValueError, AttributeError):
        return f"engine HTTP {r.status_code}"
    if isinstance(d, str):
        return d
    if isinstance(d, list):  # FastAPI request-validation errors
        return "; ".join(
            f"{'.'.join(str(p) for p in x.get('loc', []))}: {x.get('msg', '')}"
            for x in d
            if isinstance(x, dict)
        )
    return f"engine HTTP {r.status_code}"
