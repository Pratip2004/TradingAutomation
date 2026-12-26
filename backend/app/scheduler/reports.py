"""Scheduled reports (§6.10): pre-market ready/blocked check at 08:45, the NSE close at 15:35 and
the end of day at 23:59. They go through the outbox, so they are stored and sent by the notifier.

The pre-market check tests the broker path with a read-only `/funds` call and never places an
order.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any

from apscheduler.schedulers.asyncio import AsyncIOScheduler
from apscheduler.triggers.cron import CronTrigger

from app.broker.indstocks.auth import TokenStatus
from app.core.clock import IST
from app.core.container import Container
from app.core.logging import get_logger
from app.marketdata.service import MarketDataService
from app.notify.format import inr
from app.notify.outbox import Outbox
from app.trading.wiring import EngineRunner

log = get_logger(__name__)


def premarket_lines(
    *,
    token: TokenStatus | None,
    funds_error: str | None,
    feed_overall: str | None,
    kill: dict[str, Any],
    deployments: list[dict[str, Any]],
    live_enabled: bool,
) -> tuple[bool, list[str]]:
    """(ready, lines). Blocked = anything that would stop strategies trading today."""
    lines: list[str] = []
    ready = True
    if token is None or not token.valid:
        ready = False
        lines.append("❌ Token missing or expired")
    else:
        exp = token.expires_at.astimezone(IST).strftime("%d %b %H:%M") if token.expires_at else "?"
        lines.append(f"✅ Token valid until {exp}")
    if funds_error:
        ready = False
        lines.append(f"❌ Broker API (funds) failed: {funds_error[:200]}")
    else:
        lines.append("✅ Broker API reachable (funds, read-only)")
    if feed_overall in (None, "disconnected"):
        ready = False
        lines.append(f"❌ Price feed {feed_overall or 'not running'}")
    else:
        lines.append(f"✅ Price feed {feed_overall}")
    if kill.get("active") or kill.get("scopes"):
        ready = False
        lines.append(
            f"❌ Kill switch active: {kill.get('reason') or ', '.join(kill.get('scopes', []))}"
        )
    else:
        lines.append("✅ Kill switch off")
    running = [d for d in deployments if d.get("status") == "RUNNING"]
    lines.append(
        f"Deployments armed: {len(running)} ({'LIVE enabled' if live_enabled else 'paper only'})"
    )
    return ready, lines


def eod_lines(state: dict[str, Any]) -> list[str]:
    pnl = state.get("pnl") or {}
    a = pnl.get("account") or {}
    names = {d["id"]: d.get("name", "") for d in state.get("deployments") or []}
    trades = {d["id"]: d.get("trades_today", 0) for d in state.get("deployments") or []}
    lines = [
        f"Net {inr(a.get('net', 0), signed=True)}"
        f" · realised {inr(a.get('realised', 0), signed=True)}"
        f" · open {inr(a.get('unrealised', 0), signed=True)} · charges {inr(a.get('charges', 0))}",
        f"Open positions: {a.get('open_positions', 0)}",
    ]
    for dep, b in (pnl.get("by_deployment") or {}).items():
        lines.append(
            f"• {names.get(dep) or dep[-6:]}: {inr(b.get('net', 0), signed=True)}"
            f" ({trades.get(dep, 0)} trade(s))"
        )
    kill = state.get("kill") or {}
    if kill.get("active"):
        lines.append(f"Kill switch active: {kill.get('reason') or ''}")
    return lines


async def job_premarket(c: Container, runner: EngineRunner, md: MarketDataService) -> None:
    try:
        token = await c.tokens.status()
        funds_error = None
        try:
            await c.client.get_funds()
        except Exception as e:
            funds_error = str(e)
        now = datetime.now(IST)
        feed = md.health.evaluate(now, [x.conn_id for x in md.pool.connections])
        state = runner.engine.state()
        ready, lines = premarket_lines(
            token=token,
            funds_error=funds_error,
            feed_overall=str(feed.get("overall")) if feed else None,
            kill=state.get("kill") or {},
            deployments=state.get("deployments") or [],
            live_enabled=c.settings.live_trading_enabled,
        )
        title = "Pre-market: READY" if ready else "Pre-market: BLOCKED"
        await Outbox(c.redis).report(title, lines, level="info" if ready else "critical")
    except Exception as e:
        log.exception("job_premarket_failed")
        await Outbox(c.redis).alert("error", f"Pre-market check failed to run: {e}")


async def job_eod(c: Container, runner: EngineRunner, title: str) -> None:
    try:
        state = runner.engine.state()
        await Outbox(c.redis).report(f"{title} · {state.get('day', '')}", eod_lines(state))
    except Exception:
        log.exception("job_eod_failed")


def add_report_jobs(
    sched: AsyncIOScheduler, c: Container, runner: EngineRunner, md: MarketDataService
) -> None:
    common: dict[str, Any] = {"misfire_grace_time": 600, "coalesce": True, "max_instances": 1}
    weekdays = "mon-fri"
    sched.add_job(
        job_premarket,
        CronTrigger(day_of_week=weekdays, hour=8, minute=45, timezone=IST),
        args=[c, runner, md],
        id="premarket",
        **common,
    )
    sched.add_job(
        job_eod,
        CronTrigger(day_of_week=weekdays, hour=15, minute=35, timezone=IST),
        args=[c, runner, "NSE close report"],
        id="nse_eod",
        **common,
    )
    sched.add_job(
        job_eod,
        CronTrigger(day_of_week=weekdays, hour=23, minute=59, timezone=IST),
        args=[c, runner, "End-of-day report"],
        id="eod",
        **common,
    )
