"""A replay world whose worker process can crash and restart mid-day.

Stores (orders, runtime state), the clock and the market-data feed outlive the process; the
PaperBroker, OrderManager and StrategyRuntime are rebuilt on restart, following the production
startup order in `app.oms.recovery`."""

from __future__ import annotations

from datetime import datetime
from typing import Any

import pandas as pd

import tests.unit.test_runtime as base
from app.broker.paper.adapter import PaperBroker
from app.core.calendar import MarketCalendar
from app.core.clock import FixedClock
from app.core.enums import Mode
from app.instruments.contracts import ContractUniverse
from app.instruments.ids import ScripRef
from app.marketdata.quotebook import QuoteBook
from app.oms.manager import OrderManager
from app.oms.reconciler import Reconciler, ReconcileReport
from app.oms.recovery import restore_paper_book
from app.oms.store import InMemoryOrderStore, OrderStore
from app.risk.manager import KillState, RiskManager
from app.strategy.compiler import compile_spec
from app.strategy.replay import ReplayHarness
from app.strategy.runtime import (
    InMemoryRuntimeStateStore,
    RuntimeDeps,
    RuntimeStateStore,
    StrategyRuntime,
)
from app.strategy.schema import StrategySpec


class RestartEnv:
    def __init__(
        self,
        spec: StrategySpec,
        spot: pd.DataFrame,
        *,
        history: pd.DataFrame | None = None,
        deployment_id: str = "dep_test0001",
        orders: OrderStore | None = None,
        states: RuntimeStateStore | None = None,
    ) -> None:
        self.dep = deployment_id
        self.clock = FixedClock(base.OPEN)
        self.cal = MarketCalendar()
        self.quotes = QuoteBook()
        self.kill = KillState()
        self.store: OrderStore = orders or InMemoryOrderStore()
        self.states: RuntimeStateStore = states or InMemoryRuntimeStateStore()
        self.compiled = compile_spec(spec)
        self.spot = spot
        self.history0 = history
        self.world = base.World(spot)
        self.harness: ReplayHarness | None = None
        self.restarts = 0
        self._boot(None, history)

    def _boot(self, state: Any, history: pd.DataFrame | None) -> None:
        self.broker = PaperBroker(
            self.quotes, lambda _s, i: base.BY_ID.get(i), self.clock, self.cal
        )
        risk = RiskManager(
            clock=self.clock, calendar=self.cal, kill=self.kill, hard_max_lots_per_order=10
        )
        self.oms = OrderManager(
            self.broker, self.store, risk, clock=self.clock, ops_bucket=base._bucket()
        )

        async def universe() -> ContractUniverse:
            return base.UNIVERSE

        async def subscribe(refs: list[ScripRef]) -> None:
            assert self.harness is not None
            await self.harness.subscribe(refs)

        deps = RuntimeDeps(
            self.oms, self.quotes, self.clock, self.cal, self.states, universe, subscribe
        )
        self.rt = StrategyRuntime(
            self.dep,
            self.compiled,
            deps,
            mode=Mode.PAPER,
            signal_ref=base.SPOT,
            state=state,
            history=history,
        )
        if self.harness is None:
            self.harness = ReplayHarness(self.rt, self.broker, self.quotes, self.clock, self.world)
        else:
            self.harness.runtime, self.harness.broker = self.rt, self.broker

    async def run(
        self, *, until: datetime | None = None, resume_at: datetime | None = None
    ) -> None:
        assert self.harness is not None
        await self.harness.run_day(base.DAY, until=until, resume_at=resume_at)

    async def restart(self, at: datetime) -> tuple[list[str], ReconcileReport]:
        """The process died; a new one starts at `at` (a minute boundary)."""
        self.restarts += 1
        self.clock.set(at)
        state = await self.states.load(self.dep)
        today = self.spot[self.spot["datetime"] < at]
        history = today if self.history0 is None else pd.concat([self.history0, today])
        self._boot(state, history.reset_index(drop=True))
        await restore_paper_book(self.broker, self.store, at)
        report = await Reconciler(self.oms, clock=self.clock).run()
        await self.rt.start_day(base.DAY)
        notes = await self.rt.recover()
        return notes, report

    @property
    def trades(self) -> list[Any]:
        return self.rt.state.closed_trades


def trade_summary(trades: list[Any]) -> list[tuple[Any, ...]]:
    return [
        (
            t.n,
            t.direction,
            t.entry_at,
            t.exit_at,
            t.exit_reason,
            t.net,
            tuple(
                (lg.leg_id, lg.security_id, lg.qty, lg.entry_price, lg.exit_price, lg.exit_reason)
                for lg in t.legs
            ),
        )
        for t in trades
    ]
