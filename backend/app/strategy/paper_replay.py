"""`indalgo paper replay <date>`: one strategy through the real paper stack (StrategyRuntime → OMS →
RiskManager → PaperBroker) on a recorded session of 1-minute candles.

Candles come from the Parquet store; a day that isn't stored is backfilled from REST historical
(read-only). Contracts come from the instruments master, so a replayed day must still have its
contracts listed (the current expiry cycle). Expired contracts need the expired-contracts endpoints
and aren't supported yet.

`restart_at` simulates a worker crash at that minute. The broker, OMS and runtime are rebuilt from
the stores in the production startup order (`app.oms.recovery`), and the day continues.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date, datetime, time, timedelta
from typing import Protocol

import pandas as pd

from app.broker.indstocks.ratelimit import TokenBucket
from app.broker.paper.adapter import PaperBroker
from app.broker.paper.fill_model import FillConfig, FillModel
from app.core.calendar import MarketCalendar
from app.core.clock import IST, FixedClock, ist_combine
from app.core.enums import CandleInterval, Exchange, FeedSegment, Mode
from app.core.logging import get_logger
from app.db.models import Instrument
from app.indicators.compute import TF_MINUTES
from app.instruments.contracts import Contract, ContractUniverse
from app.instruments.ids import ScripRef
from app.marketdata.history import CandleStore, HistoryBackfiller
from app.marketdata.quotebook import QuoteBook
from app.oms.manager import OrderManager
from app.oms.models import ManagedOrder
from app.oms.reconciler import Reconciler, ReconcileReport
from app.oms.recovery import restore_paper_book
from app.oms.store import InMemoryOrderStore
from app.portfolio.pnl import PnLLedger
from app.risk.kill import InMemoryKillStore, KillEvent
from app.risk.killswitch import KillSwitch
from app.risk.limits import RiskLimits
from app.risk.manager import KillState, RiskManager
from app.strategy.compiler import CompiledStrategy, compile_spec
from app.strategy.replay import ReplayHarness
from app.strategy.runtime import InMemoryRuntimeStateStore, RuntimeDeps, StrategyRuntime
from app.strategy.schema import StrategySpec
from app.strategy.state import Phase, RuntimeState, TradeState

log = get_logger(__name__)

COLUMNS = ["datetime", "open", "high", "low", "close", "volume"]
MAX_LOOKBACK_DAYS = 30


class ContractSource(Protocol):
    async def contracts_for(self, exchange: Exchange, root: str) -> list[Contract]: ...

    async def spot_for(self, exchange: Exchange, root: str) -> Instrument | None: ...


class CandleSource:
    """1-minute candles per instrument and IST day: Parquet store first, REST backfill on a miss."""

    def __init__(
        self,
        store: CandleStore,
        backfiller: HistoryBackfiller | None,
        *,
        refresh: bool = False,
    ) -> None:
        self.store = store
        self.backfiller = backfiller
        self.refresh = refresh
        self._fetched: set[tuple[ScripRef, date]] = set()

    async def minute_bars(self, ref: ScripRef, day: date) -> pd.DataFrame:
        rows = [] if self.refresh else self.store.read(ref, CandleInterval.M1, day, day)
        if (not rows or self.refresh) and self.backfiller is not None:
            if (ref, day) not in self._fetched:
                self._fetched.add((ref, day))
                start = ist_combine(day, time(0, 0))
                await self.backfiller.backfill(
                    [ref], CandleInterval.M1, start, start + timedelta(days=1)
                )
            rows = self.store.read(ref, CandleInterval.M1, day, day)
        df = pd.DataFrame(
            {
                "datetime": [r.ts.astimezone(IST) for r in rows],
                "open": [float(r.open) for r in rows],
                "high": [float(r.high) for r in rows],
                "low": [float(r.low) for r in rows],
                "close": [float(r.close) for r in rows],
                "volume": [float(r.volume) for r in rows],
            },
            columns=COLUMNS,
        )
        return df.sort_values("datetime").reset_index(drop=True)

    async def __call__(self, ref: ScripRef, day: date) -> pd.DataFrame:
        return await self.minute_bars(ref, day)

    async def history(
        self, ref: ScripRef, before: date, minutes: int, calendar: MarketCalendar
    ) -> pd.DataFrame:
        """At least `minutes` 1-minute candles from the trading days before `before` (fewer if the
        data runs out within MAX_LOOKBACK_DAYS)."""
        frames: list[pd.DataFrame] = []
        have, day = 0, before
        for _ in range(MAX_LOOKBACK_DAYS):
            if have >= minutes:
                break
            day -= timedelta(days=1)
            if not calendar.is_trading_day(ref.segment, day):
                continue
            df = await self.minute_bars(ref, day)
            if len(df):
                frames.insert(0, df)
                have += len(df)
        if not frames:
            return pd.DataFrame(columns=COLUMNS)
        return pd.concat(frames, ignore_index=True)


@dataclass
class ReplayResult:
    spec: StrategySpec
    day: date
    deployment_id: str
    signal_ref: ScripRef
    ref_price_ref: ScripRef
    phase: Phase
    trades: list[TradeState]
    orders: list[ManagedOrder]
    net_positions: dict[str, int]
    restart: tuple[list[str], ReconcileReport] | None = None
    warmup_minutes: int = 0
    notes: list[str] = field(default_factory=list)
    kills: list[KillEvent] = field(default_factory=list)


def _refs(
    spec: StrategySpec, universe: ContractUniverse, spot: Instrument | None, day: date
) -> tuple[ScripRef, ScripRef]:
    """Signals run on the spot/index (engine), MCX on the near future; the ATM reference follows
    `price_source`."""
    fut = universe.near_future(day)
    fut_ref = fut.ref if fut is not None else None
    spot_ref = ScripRef(FeedSegment(spot.feed_segment), spot.security_id) if spot else None
    signal = spot_ref if spot_ref is not None and spec.exchange != "MCX" else fut_ref
    if signal is None:
        raise ValueError(f"no spot or futures contract for {spec.underlying} on {day}")
    ref_price = fut_ref if spec.price_source == "futures" and fut_ref is not None else signal
    return signal, ref_price


def _warmup_minutes(c: CompiledStrategy) -> int:
    return max((bars * TF_MINUTES.get(tf, 1) for tf, bars in c.warmup_bars.items()), default=0)


class _Bucket:
    @staticmethod
    def make() -> TokenBucket:
        async def nosleep(_s: float) -> None:  # simulated time: the OPS cap isn't time-bound here
            return None

        return TokenBucket(8, monotonic=lambda: 0.0, sleep=nosleep)


class PaperReplay:
    def __init__(
        self,
        spec: StrategySpec,
        day: date,
        *,
        contracts: ContractSource,
        candles: CandleSource,
        calendar: MarketCalendar | None = None,
        fill: FillConfig | None = None,
        deployment_id: str = "dep_replay",
        hard_max_lots_per_order: int = 10,
        limits: RiskLimits | None = None,
    ) -> None:
        """`limits`: run with the account risk limits — daily loss is watched every minute and a
        breach kills (and flattens) like the worker would; None = strategy logic only."""
        self.spec = spec
        self.day = day
        self.contracts = contracts
        self.candles = candles
        self.calendar = calendar or MarketCalendar()
        self.fill = fill or FillConfig()
        self.dep = deployment_id
        self.max_lots = hard_max_lots_per_order
        self.limits = limits
        self.kill_store = InMemoryKillStore()
        self.compiled = compile_spec(spec)
        self.clock = FixedClock(ist_combine(day, time(9, 0)))
        self.quotes = QuoteBook()
        self.kill = KillState()
        self.store = InMemoryOrderStore()
        self.states = InMemoryRuntimeStateStore()
        self.harness: ReplayHarness | None = None

    async def _prepare(self) -> None:
        ex = Exchange(self.spec.exchange)
        listed = await self.contracts.contracts_for(ex, self.spec.underlying)
        live = [c for c in listed if c.expiry >= self.day]
        if not live:
            raise ValueError(
                f"no {self.spec.underlying} contracts listed for {self.day}: the instruments "
                "master only has live contracts (replay a day of the current expiry cycle)"
            )
        self.universe = ContractUniverse(self.spec.underlying, ex, live)
        self.by_id = {c.security_id: c for c in live}
        spot = await self.contracts.spot_for(ex, self.spec.underlying)
        self.signal_ref, self.ref_price_ref = _refs(self.spec, self.universe, spot, self.day)
        self.warmup = _warmup_minutes(self.compiled)
        self.history0 = await self.candles.history(
            self.signal_ref, self.day, self.warmup, self.calendar
        )

    def _boot(self, state: RuntimeState | None, history: pd.DataFrame) -> None:
        self.broker = PaperBroker(
            self.quotes,
            lambda _seg, sid: self.by_id.get(sid),
            self.clock,
            self.calendar,
            fills=FillModel(self.fill),
        )
        ledger = PnLLedger(self.day) if self.limits is not None else None
        risk = RiskManager(
            clock=self.clock,
            calendar=self.calendar,
            kill=self.kill,
            hard_max_lots_per_order=self.max_lots,
            limits=self.limits,
            ledger=ledger,
            quotes=self.quotes if ledger is not None else None,
            open_orders=self.store.non_terminal if ledger is not None else None,
        )
        self.oms = OrderManager(
            self.broker, self.store, risk, clock=self.clock, ops_bucket=_Bucket.make()
        )
        if ledger is not None:
            self.oms.subscribe(ledger.on_order)
        universe = self.universe

        async def universe_for() -> ContractUniverse:
            return universe

        async def subscribe(refs: list[ScripRef]) -> None:
            assert self.harness is not None
            await self.harness.subscribe(refs)

        deps = RuntimeDeps(
            self.oms, self.quotes, self.clock, self.calendar, self.states, universe_for, subscribe
        )
        self.rt = StrategyRuntime(
            self.dep,
            self.compiled,
            deps,
            mode=Mode.PAPER,
            signal_ref=self.signal_ref,
            ref_price_ref=self.ref_price_ref,
            state=state,
            history=history,
        )
        if self.harness is None:
            self.harness = ReplayHarness(
                self.rt, self.broker, self.quotes, self.clock, self.candles
            )
        else:
            self.harness.runtime, self.harness.broker = self.rt, self.broker
        self.ledger = ledger
        self.switch: KillSwitch | None = None
        if ledger is not None and self.limits is not None:
            limits = self.limits
            self.switch = KillSwitch(
                state=self.kill,
                store=self.kill_store,
                oms=self.oms,
                ledger=lambda: ledger,
                runtimes=lambda: {self.dep: self.rt},
                limits=lambda: limits,
                clock=self.clock,
                mode=Mode.PAPER,
            )
            self.oms.subscribe(self.switch.on_order)
            switch = self.switch

            async def watch(_now: datetime) -> None:
                await switch.watch()

            self.harness.after_minute = watch

    async def run(self, *, restart_at: time | None = None) -> ReplayResult:
        await self._prepare()
        self._boot(None, self.history0)
        assert self.harness is not None
        restart = None
        if restart_at is None:
            await self.harness.run_day(self.day)
        else:
            at = ist_combine(self.day, restart_at)
            await self.harness.run_day(self.day, until=at)
            restart = await self._restart(at)
            await self.harness.run_day(self.day, resume_at=at)
        positions = {p.security_id: p.net_qty for p in await self.broker.positions()}
        return ReplayResult(
            spec=self.spec,
            day=self.day,
            deployment_id=self.dep,
            signal_ref=self.signal_ref,
            ref_price_ref=self.ref_price_ref,
            phase=self.rt.state.phase,
            trades=list(self.rt.state.closed_trades),
            orders=await self.store.list_orders(self.dep),
            net_positions=positions,
            restart=restart,
            warmup_minutes=len(self.history0),
            kills=list(self.kill_store.log),
        )

    async def _restart(self, at: datetime) -> tuple[list[str], ReconcileReport]:
        """The worker died just before `at`: rebuild everything that lives in the process."""
        self.clock.set(at)
        state = await self.states.load(self.dep)
        today = await self.candles.minute_bars(self.signal_ref, self.day)
        today = today[today["datetime"] < at]
        history = pd.concat([self.history0, today], ignore_index=True)
        self._boot(state, history)
        await restore_paper_book(self.broker, self.store, at)
        if self.ledger is not None:
            await self.ledger.load(self.store)
        report = await Reconciler(self.oms, clock=self.clock).run()
        await self.rt.start_day(self.day)
        notes = await self.rt.recover()
        log.info("replay.restarted", at=at.isoformat(), clean=report.clean, notes=notes)
        return notes, report
