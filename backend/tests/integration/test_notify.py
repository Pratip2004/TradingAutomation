"""Phase 6: outbox → notifier → alerts table → sender, and the Telegram command logic, against
Postgres + Redis with a stub worker. No Telegram, no broker."""

from __future__ import annotations

import json
from datetime import timedelta
from typing import Any

from redis.asyncio import Redis

from app.api.deps import ApiState
from app.core.enums import Mode
from app.notify.format import Formatter
from app.notify.outbox import NOTIFY_QUEUE, Outbox
from app.notify.service import Notifier
from app.notify.store import AlertStore
from app.notify.telegram.commands import BotCommands
from app.strategy.schema import StrategySpec
from app.trading.bus import STATE_KEY, RedisSink
from tests.integration.test_api import straddle


class FakeSender:
    def __init__(self, fail: bool = False) -> None:
        self.sent: list[str] = []
        self.fail = fail

    async def send(self, text: str) -> None:
        if self.fail:
            raise RuntimeError("telegram down")
        self.sent.append(text)


async def _drain(n: Notifier, redis: Redis) -> int:
    count = 0
    while raw := await redis.lpop(NOTIFY_QUEUE):
        await n.handle(str(raw))
        count += 1
    return count


async def test_outbox_to_store_and_sender(state: ApiState, redis: Redis) -> None:
    sink = RedisSink(redis)
    fill = {"internal_id": "io_1", "deployment_id": "dep_1", "symbol": "NIFTYFUT", "side": "BUY",
            "qty": 75, "filled_qty": 75, "avg_price": "24010", "status": "FILLED",
            "purpose": "ENTRY", "mode": "PAPER", "reason": None}  # fmt: skip
    await sink.event("order", fill)
    await sink.event("order", fill | {"status": "OPEN", "internal_id": "io_2"})  # not notable
    await sink.event("snapshot_like", {"x": 1})  # not a notify kind: never queued
    await Outbox(redis).alert("critical", "Token generation failed")
    assert await redis.llen(NOTIFY_QUEUE) == 3

    s = state.settings.model_copy(update={"notify_fills": False})
    sender = FakeSender()
    n = Notifier(redis=redis, store=AlertStore(state.sessions), settings=s, sender=sender)
    assert await _drain(n, redis) == 3
    rows = await AlertStore(state.sessions).recent()
    assert [r.category for r in rows] == ["critical", "fill"]  # newest first
    crit, filled = rows
    assert crit.sent_at is not None and filled.sent_at is None  # fills disabled: stored only
    assert len(sender.sent) == 1 and "Token generation failed" in sender.sent[0]


async def test_send_failure_is_recorded(state: ApiState, redis: Redis) -> None:
    n = Notifier(redis=redis, store=AlertStore(state.sessions), settings=state.settings,
                 sender=FakeSender(fail=True))  # fmt: skip
    await Outbox(redis).alert("error", "boom")
    await _drain(n, redis)
    (row,) = await AlertStore(state.sessions).recent()
    assert row.sent_at is None and row.send_error == "telegram down"
    assert await n.handle("not json") is None  # malformed items are skipped


async def _deployment(state: ApiState) -> str:
    v = await state.strategies.create(StrategySpec.model_validate(straddle()))
    d = await state.strategies.create_deployment(v.strategy_id, v.version, mode=Mode.PAPER)
    return d.id


async def test_bot_reads_and_pause(state: ApiState, redis: Redis, worker: list[Any]) -> None:
    dep = await _deployment(state)
    bot = BotCommands(state)
    snap = {
        "day": "2026-12-21", "mode": "PAPER",
        "kill": {"active": False, "reason": None, "since": None, "scopes": []},
        "pnl": {"account": {"net": "-120.5", "realised": "0", "unrealised": "-120.5",
                            "charges": "40", "open_positions": 2},
                "by_deployment": {dep: {"net": "-120.5"}}, "unpriced": []},
        "deployments": [{"id": dep, "name": "Straddle", "status": "RUNNING",
                         "phase": "IN_POSITION", "mtm": "-120.5"}],
        "positions": [{"deployment_id": dep, "symbol": "NIFTYCE", "net_qty": -75, "avg": "110",
                       "ltp": "112", "unrealised": "-150"}],
    }  # fmt: skip
    await redis.set(STATE_KEY, json.dumps(snap))
    status = await bot.handle(1, "/status")
    assert "Worker: running" in status and "-₹120.50" in status and "Kill: off" in status
    assert "1 running" in status and "Token: unknown" in status
    assert "NIFTYCE -75" in await bot.handle(1, "/positions")
    assert "Straddle" in await bot.handle(1, "/pnl")
    deps = await bot.handle(1, "/deployments@IndAlgoBot")
    assert dep[-6:] in deps and "IN_POSITION" in deps
    assert "No orders today" in await bot.handle(1, "/orders")
    out = await bot.handle(1, f"/pause {dep[-6:]}")
    assert "Paused" in out and worker[-1] == ("deployment.pause", {"id": dep})
    assert "no deployment matches" in await bot.handle(1, "/pause zzzz")
    assert "Unknown command" in await bot.handle(1, "/rm -rf")


async def test_bot_kill_needs_confirm_from_same_chat(state: ApiState, worker: list[Any]) -> None:
    bot = BotCommands(state)
    armed = await bot.handle(7, "/kill")
    code = armed.split("/confirm ")[1].split("<")[0]
    assert worker == []  # nothing happens before confirming
    assert "No pending action" in await bot.handle(8, f"/confirm {code}")  # another chat
    assert "No pending action" in await bot.handle(7, "/confirm WRONG1")
    armed = await bot.handle(7, "/kill all")
    code = armed.split("/confirm ")[1].split("<")[0]
    assert "Kill switch triggered" in await bot.handle(7, f"/confirm {code.lower()}")
    assert worker[-1][0] == "kill" and worker[-1][1]["scope"] == "account"
    assert "No pending action" in await bot.handle(7, f"/confirm {code}")  # single use


async def test_bot_confirm_expires_and_squareoff(state: ApiState, worker: list[Any]) -> None:
    dep = await _deployment(state)
    bot = BotCommands(state)
    armed = await bot.handle(7, f"/squareoff {dep}")
    code = armed.split("/confirm ")[1].split("<")[0]
    bot.pending[code].expires -= timedelta(seconds=61)
    assert "No pending action" in await bot.handle(7, f"/confirm {code}")
    armed = await bot.handle(7, f"/squareoff {dep}")
    code = armed.split("/confirm ")[1].split("<")[0]
    assert "Squaring off" in await bot.handle(7, f"/confirm {code}")
    assert worker[-1] == ("deployment.stop", {"id": dep})


async def test_bot_kill_with_worker_down_is_stored(state: ApiState) -> None:
    bot = BotCommands(state)
    armed = await bot.handle(7, "/kill")
    code = armed.split("/confirm ")[1].split("<")[0]
    assert "worker is DOWN" in await bot.handle(7, f"/confirm {code}")
    (ev,) = await state.kills.events()
    assert ev.active and ev.scope == "account" and "Telegram" in ev.reason
    assert "trading worker isn&#x27;t running" in await bot.handle(7, "/pnl")


def test_formatter_seeded_names_are_used() -> None:
    f = Formatter({"dep_1": "EMA"})
    n = f("deployment_state", {"id": "dep_1", "status": "HALTED", "halt_reason": "kill"})
    assert n is not None and n.title == "EMA (dep_1) halted" and "Halt reason: kill" in n.message
