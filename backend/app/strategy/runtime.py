"""StrategyRuntime — one per deployment; the backtesting engine's trade semantics, event-driven.

Inputs (all async, called by the worker or the replay harness, in time order):
  on_minute_bar  closed 1-minute candle of the signal instrument (spot; MCX: near future)
  on_tick        LTP of any instrument (legs, underlying)
  on_time        heartbeat (≥ 1/s live; every simulated step in replays)
  on_order       OMS order updates (fills, rejections)

Engine parity (engine.py):
- signals are evaluated on closed candles of the strategy timeframe (resampled from 1-minute bars
  anchored at the session open); time entries read the latest closed value of `filter` and need
  exactly one of bullish/bearish true; signal entries only inside [window_start, last_entry];
  simultaneous bullish+bearish signals are taken in label order (bearish first); one position
  at a time.
- exits: per-leg stop/target (→ on_stop), then combined target, stop, trail (peak − trail once the
  peak reached `activate`), then signal / opposite-signal / underlying-stop triggers, then spot
  move.
  `close` mode checks at every `evaluation.every` close (anchored at the session open, up to the
  square-off); `intrabar` checks on every tick. Square-off at `exits.square_off` (pulled in before
  the broker cutoff by the calendar). Re-entry after a stop/trail for time entries.
- max_trades_per_day, risk.max_loss_per_day (realised net), dte_overrides, pnl_basis.
IndAlgo additions: leg trailing stop, leg re-entry, order execution policy (LegBatch).
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from dataclasses import dataclass, replace
from datetime import date, datetime, time, timedelta
from decimal import Decimal
from typing import Any, Protocol

import numpy as np
import pandas as pd

from app.broker.paper.adapter import QuoteSource
from app.broker.paper.charges import order_charges
from app.core.calendar import MarketCalendar
from app.core.clock import IST, Clock, ist_combine, require_aware
from app.core.enums import Exchange, FeedSegment, Mode, OrderStatus, OrderType, Product, Side
from app.core.logging import get_logger
from app.indicators.compute import DAILY_TFS, TF_MINUTES, resample
from app.instruments.contracts import Contract, ContractKind, ContractUniverse
from app.instruments.ids import ScripRef
from app.instruments.resolver import (
    ChainFetcher,
    ExpiryResolver,
    ResolvedLeg,
    ResolveError,
    resolve_legs,
)
from app.oms.manager import OmsError, OrderManager
from app.oms.models import ManagedOrder, OrderIntent, OrderPurpose
from app.strategy.compiler import CompiledStrategy
from app.strategy.conditions import ConditionEvaluator
from app.strategy.execution import BatchStatus, LegBatch, LegFill, LegOrder
from app.strategy.levels import leg_offset, set_leg_levels, set_trade_levels
from app.strategy.schema import Leg, Operand, all_legs, legs_for
from app.strategy.state import LegState, Phase, RuntimeState, TradeState

log = get_logger(__name__)

ONE_MIN = timedelta(minutes=1)
MAX_EXIT_ATTEMPTS = 3
PROGRESS_SAVE = timedelta(seconds=5)
DIRECTIONS = ("bearish", "bullish")  # engine: sorted labels → bearish first on a tie


class RuntimeStateStore(Protocol):
    async def save(self, state: RuntimeState) -> None: ...

    async def load(self, deployment_id: str) -> RuntimeState | None: ...


class InMemoryRuntimeStateStore:
    def __init__(self) -> None:
        self.states: dict[str, str] = {}

    async def save(self, state: RuntimeState) -> None:
        self.states[state.deployment_id] = state.model_dump_json()

    async def load(self, deployment_id: str) -> RuntimeState | None:
        raw = self.states.get(deployment_id)
        return RuntimeState.model_validate_json(raw) if raw else None


@dataclass
class RuntimeDeps:
    oms: OrderManager
    quotes: QuoteSource
    clock: Clock
    calendar: MarketCalendar
    store: RuntimeStateStore
    universe_for: Callable[[], Awaitable[ContractUniverse]]
    subscribe: Callable[[list[ScripRef]], Awaitable[None]]
    chain_for: ChainFetcher | None = None
    # Notable moments for notifications: exit_triggered, trade_closed, phase. Never raises into us.
    events: Callable[[str, dict[str, Any]], Awaitable[None]] | None = None


@dataclass
class _Batch:
    kind: str  # entry | exit | leg_exit | reentry
    batch: LegBatch
    legs: list[LegState]
    attempts: int = 1


def _contract_of(lg: LegState) -> Contract:
    return Contract(
        security_id=lg.security_id,
        exchange=Exchange(lg.exchange),
        feed_segment=FeedSegment(lg.feed_segment),
        trading_symbol=lg.trading_symbol,
        root="",
        kind=ContractKind(lg.instrument),
        expiry=lg.expiry,
        strike=lg.strike,
        lot_size=lg.lot_size,
        tick_size=lg.tick_size,
        freeze_qty=lg.freeze_qty,
        multiplier=lg.multiplier,
    )


def _ref_of(lg: LegState) -> ScripRef:
    return ScripRef(FeedSegment(lg.feed_segment), lg.security_id)


class StrategyRuntime:
    def __init__(
        self,
        deployment_id: str,
        compiled: CompiledStrategy,
        deps: RuntimeDeps,
        *,
        mode: Mode,
        signal_ref: ScripRef,
        ref_price_ref: ScripRef | None = None,
        state: RuntimeState | None = None,
        history: pd.DataFrame | None = None,
        daily_bars: pd.DataFrame | None = None,
    ) -> None:
        self.id = deployment_id
        self.c = compiled
        self.spec = compiled.spec
        self.d = deps
        self.mode = mode
        self.signal_ref = signal_ref
        self.ref_price_ref = ref_price_ref or signal_ref
        self.state = state or RuntimeState(deployment_id=deployment_id)
        self.daily_bars = daily_bars
        self._m1_rows: list[dict[str, object]] = []
        if history is not None and len(history):
            cols = ["datetime", "open", "high", "low", "close", "volume"]
            records = history[cols].to_dict("records")
            self._m1_rows = [{str(k): v for k, v in r.items()} for r in records]
        self._keep_minutes = self._history_minutes()
        self._batches: list[_Batch] = []
        self._next_check: datetime | None = None
        self._session: tuple[datetime, datetime] | None = None
        self._sq_at: datetime | None = None
        self._universe: ContractUniverse | None = None
        self._exit_attempts = 0
        self._next_exit_retry: datetime | None = None
        self._saved_at: datetime | None = None
        deps.oms.subscribe(self.on_order)

    # ================================================================== lifecycle

    async def start_day(self, day: date) -> None:
        s = self.state
        sched = self.spec.schedule
        new_day = s.day != day
        if new_day:
            s.day, s.trades_today, s.day_realised = day, 0, Decimal(0)
            s.reentries_left = sched.reentry_after_stop
            s.done_entry_times, s.pending_entries, s.free_at = [], [], None
            s.closed_trades = []
        seg = self.signal_ref.segment
        self._session = self.d.calendar.session(seg, day)
        self._universe = await self.d.universe_for()
        leg_seg = self._leg_segment()
        self._sq_at = self.d.calendar.square_off_at(leg_seg, day, self.c.square_off)
        if self._session is None:
            await self._set_phase(Phase.DONE, "not a trading day")
            return
        s.dte = ExpiryResolver(self.d.calendar).dte(self._universe, day, leg_seg)
        if sched.weekdays is not None and day.weekday() not in sched.weekdays:
            await self._set_phase(Phase.DONE, "weekday filtered out")
            return
        if sched.dte is not None and s.dte not in sched.dte:
            await self._set_phase(Phase.DONE, f"dte {s.dte} filtered out")
            return
        # a restart on the same day keeps the phase (a day that is DONE stays done)
        if s.phase is Phase.IDLE or (new_day and s.phase is Phase.DONE):
            await self._set_phase(Phase.WAITING_ENTRY, "day armed")

    async def pause(self) -> None:
        if self.state.phase not in (Phase.PAUSED, Phase.HALTED):
            self.state.resume_phase = self.state.phase
            await self._set_phase(Phase.PAUSED, "paused")

    async def resume(self) -> None:
        if self.state.phase is Phase.PAUSED:
            await self._set_phase(self.state.resume_phase or Phase.WAITING_ENTRY, "resumed")

    async def unhalt(self) -> None:
        """After a kill reset: a flat, halted runtime may take entries again (manual action)."""
        s = self.state
        if s.phase is not Phase.HALTED:
            return
        if s.trade is not None and s.trade.open_legs:
            raise RuntimeError(f"{self.id} still has open legs: flatten them before un-halting")
        s.halt_reason = None
        await self._set_phase(Phase.WAITING_ENTRY if s.day else Phase.IDLE, "un-halted")

    async def halt(self, reason: str) -> None:
        """Kill: cancel working entries, flatten every open leg, accept nothing new. A halted
        runtime stays halted (across restarts) until it is explicitly resumed."""
        self.state.halt_reason = reason
        for b in list(self._batches):
            if b.kind in ("entry", "reentry"):
                await b.batch.abort()
        await self._set_phase(Phase.HALTED, reason)
        t = self.state.trade
        if t is not None:
            legs = [lg for lg in t.open_legs if not self._exiting(lg)]
            if legs:
                t.exit_requested = t.exit_requested or "kill"
                await self._start_exit(legs, "kill", OrderPurpose.KILL, kind="exit")
        await self._save()

    async def recover(self) -> list[str]:
        """Resume after a worker restart. Call after `start_day`, once the OMS store is current
        (paper: `oms.recovery.restore_paper_book`; live: `Reconciler.run`).

        Orders the dead process left in flight are settled from the store: a fill is applied, an
        order still working is cancelled. Then:
          entry in flight   all legs filled → IN_POSITION; some → unwind them; none → WAITING_ENTRY
          in position       unfilled re-entry legs are dropped; unfinished leg exits re-issued;
                            close-mode checks resume (the latest overdue check runs once)
          exit requested    exits re-issued for every leg still open (KILL when HALTED)
        Returns notes (also appended to the trade)."""
        s, t = self.state, self.state.trade
        if t is None:
            return []
        now = self.d.clock.now()
        notes: list[str] = []
        exited: list[LegState] = []
        for lg in list(t.legs):
            for entry in (True, False):
                oid = lg.entry_order if entry else lg.exit_order
                done = lg.entry_price is not None if entry else lg.exit_price is not None
                if oid is None or done or (not entry and lg.entry_price is None):
                    continue
                o = await self._settle_order(oid, notes)
                if o is None or not o.filled_qty or o.avg_price is None:
                    continue
                if entry and o.filled_qty != lg.qty:
                    notes.append(f"{lg.leg_id}: entry filled {o.filled_qty} of {lg.qty}")
                    lg.qty = o.filled_qty
                kind = ("reentry" if t.entry_at else "entry") if entry else "exit"
                self._apply_fill(lg, kind, o.avg_price, o.filled_qty, o.updated_at or now)
                if not entry:
                    exited.append(lg)
        t.notes.extend(notes)
        await self.d.subscribe([_ref_of(lg) for lg in t.legs if lg.is_open] + [self.ref_price_ref])
        halted = s.phase is Phase.HALTED
        if t.entry_at is None:  # the entry was in flight
            filled = [lg for lg in t.legs if lg.entry_price is not None]
            if len(filled) == len(t.legs):
                self._on_entry_complete(t)
                await self._save()
            elif filled:
                t.exit_requested = t.exit_requested or "entry_failed"
                t.entry_at = max(lg.entry_at for lg in filled if lg.entry_at)
                if not halted:
                    await self._set_phase(Phase.EXITING, "restart: unwinding a partial entry")
                await self._start_exit(filled, t.exit_requested, self._exit_purpose(), kind="exit")
            else:
                s.trade = None
                nxt = Phase.WAITING_ENTRY
                if s.phase is Phase.PAUSED:
                    s.resume_phase = nxt
                    await self._save()
                elif not halted:
                    await self._set_phase(nxt, "restart: entry never filled")
            log.info("runtime.recovered", deployment_id=self.id, phase=s.phase, notes=notes)
            return notes
        t.legs = [lg for lg in t.legs if lg.entry_price is not None]
        self._next_check = self._catch_up_check(t.entry_at, now)
        if t.exit_requested:
            legs = t.open_legs
            if legs:
                await self._start_exit(legs, t.exit_requested, self._exit_purpose(), kind="exit")
            else:
                await self._maybe_close_trade(now)
        else:
            for lg in exited:
                await self._maybe_reenter_leg(t, lg, now)
            by_reason: dict[str, list[LegState]] = {}
            for lg in t.open_legs:
                if lg.exit_reason:  # a leg exit was in flight
                    by_reason.setdefault(lg.exit_reason, []).append(lg)
            for reason, legs in by_reason.items():
                await self._start_exit(legs, reason, OrderPurpose.EXIT, kind="leg_exit")
            if not t.open_legs:
                await self._maybe_close_trade(now)
        await self._save()
        log.info("runtime.recovered", deployment_id=self.id, phase=s.phase, notes=notes)
        return notes

    async def _settle_order(self, oid: str, notes: list[str]) -> ManagedOrder | None:
        """The stored order; cancelled first if still working (its legs get re-decided)."""
        o = await self.d.oms.store.get(oid)
        if o is None:
            notes.append(f"order {oid} not found")
            return None
        if not o.is_terminal and o.status is not OrderStatus.UNKNOWN:
            try:
                await self.d.oms.cancel(oid)
            except OmsError as e:
                notes.append(f"cancel {oid}: {e}")
            o = await self.d.oms.store.get(oid) or o
        if not o.is_terminal:
            # Live: the cancel confirmation (or a fill) is still on its way; the reconciler flags a
            # position mismatch if it fills after all.
            notes.append(f"order {oid} still {o.status} after cancel")
        return o

    def _exit_purpose(self) -> OrderPurpose:
        return OrderPurpose.KILL if self.state.phase is Phase.HALTED else OrderPurpose.EXIT

    def _catch_up_check(self, entry_at: datetime, now: datetime) -> datetime | None:
        """Next close-mode check after a restart: the latest one already due (run again; checks are
        idempotent), else the first upcoming one."""
        c = self._first_check(entry_at)
        while c is not None:
            n = self._advance_check(c)
            if n is None or n > now:
                break
            c = n
        return c

    # ================================================================== inputs

    async def on_minute_bar(
        self, start: datetime, o: float, h: float, lo: float, c: float, v: float = 0
    ) -> None:
        start = require_aware(start).astimezone(IST)
        self._m1_rows.append(
            {"datetime": start, "open": o, "high": h, "low": lo, "close": c, "volume": v}
        )
        if len(self._m1_rows) > self._keep_minutes * 2:
            self._m1_rows = self._m1_rows[-self._keep_minutes :]
        if self._session is None or not (self._session[0] <= start < self._session[1]):
            return
        close_t = start + ONE_MIN
        if self._closes_base_candle(start):
            await self._on_base_close(close_t)

    async def on_tick(self, ref: ScripRef, ltp: Decimal, ts: datetime) -> None:
        t = self.state.trade
        if (
            t is None
            or t.entry_at is None
            or self.state.phase not in (Phase.IN_POSITION, Phase.PAUSED)
        ):
            return
        if ref == self.ref_price_ref:
            t.spot_hi = ltp if t.spot_hi is None else max(t.spot_hi, ltp)
            t.spot_lo = ltp if t.spot_lo is None else min(t.spot_lo, ltp)
            self._underlying_check(t, ltp, ts)
        if self.spec.exits.evaluation.mode == "intrabar":
            await self._check_exits(ts, at_check=True)

    async def on_time(self, now: datetime) -> None:
        now = require_aware(now)
        for b in list(self._batches):
            await b.batch.on_time(now)
            await self._settle(b, now)
        s = self.state
        if s.phase in (Phase.DONE, Phase.IDLE, Phase.HALTED) or s.day is None:
            await self._retry_exits(now)
            return
        assert self._sq_at is not None
        t = s.trade
        if (
            t is not None
            and t.entry_at is not None
            and s.phase in (Phase.IN_POSITION, Phase.PAUSED)
        ):
            if now >= self._sq_at and not t.exit_requested:
                await self._exit_all(t, "time", OrderPurpose.SQUARE_OFF)
                return
            if self.spec.exits.evaluation.mode == "close":
                while self._next_check is not None and self._next_check <= now:
                    c = self._next_check
                    self._next_check = self._advance_check(c)
                    await self._check_exits(c, at_check=True)
        await self._retry_exits(now)
        if s.phase is Phase.WAITING_ENTRY:
            if now >= self._sq_at:
                await self._set_phase(Phase.DONE, "square-off time")
                return
            await self._time_entries(now)

    async def on_order(self, order: ManagedOrder, _ev: object) -> None:
        if order.intent.deployment_id != self.id:
            return
        for b in list(self._batches):
            await b.batch.on_order(order)
            await self._settle(b, order.updated_at or self.d.clock.now())

    # ================================================================== signals

    def _closes_base_candle(self, start: datetime) -> bool:
        assert self._session is not None
        tf = self.c.base_tf
        if tf in DAILY_TFS:
            return start + ONE_MIN >= self._session[1]
        k = int((start - self._session[0]).total_seconds() // 60)
        return (k + 1) % TF_MINUTES[tf] == 0 or start + ONE_MIN >= self._session[1]

    def _evaluator(self) -> ConditionEvaluator:
        assert self._session is not None
        m1 = pd.DataFrame(self._m1_rows)
        open_t, close_t = self._session[0].timetz(), self._session[1].timetz()
        frames: dict[str, pd.DataFrame] = {}
        for tf in {self.c.base_tf, *self.c.warmup_bars}:
            if tf in DAILY_TFS:
                continue
            frames[tf] = resample(
                m1, tf, time(open_t.hour, open_t.minute), time(close_t.hour, close_t.minute)
            )
        if self.daily_bars is not None:
            frames["1d"] = self.daily_bars
        dte = (
            {self.state.day: self.state.dte}
            if self.state.day and self.state.dte is not None
            else {}
        )
        return ConditionEvaluator(self.c.base_tf, frames, dte=dte)

    async def _on_base_close(self, t: datetime) -> None:
        s = self.state
        conds = self.c.conditions
        if not conds:
            return
        ev = self._evaluator()
        trade = s.trade
        if trade is not None and trade.entry_at is not None and t > trade.entry_at:
            if "exit_signal" in conds and ev.latest(conds["exit_signal"]):
                self._trigger(t, "signal")
            if trade.direction:
                own = conds.get(f"exit_{trade.direction}")
                if own is not None and ev.latest(own):
                    self._trigger(t, "signal")
                if self.spec.exits.exit_on_opposite_signal:
                    other = "bearish" if trade.direction == "bullish" else "bullish"
                    if other in conds and ev.latest(conds[other]):
                        self._trigger(t, "opposite_signal")
            if self.spec.exits.evaluation.mode == "intrabar" and trade.triggers:
                await self._check_exits(t, at_check=True)
        if not self.c.is_signal_entry:
            return
        e = self.spec.schedule.entry
        if not (e.window_start <= f"{t.astimezone(IST):%H:%M}" <= e.last_entry):
            return
        hit = next(
            (lb for lb in ("signal", *DIRECTIONS) if lb in conds and ev.latest(conds[lb])), None
        )
        if hit is None:
            return
        direction = None if hit == "signal" else hit
        if s.phase is Phase.WAITING_ENTRY:
            await self._try_enter(t, direction)
        elif s.phase in (Phase.ENTERING, Phase.IN_POSITION, Phase.EXITING):
            # Engine: a signal at the exit candle may open the next trade (close mode frees the
            # slot at exit_at). The exit is decided after this candle's entry evaluation, so keep
            # the latest signal; once flat, `_entry_blocked` applies the engine's free_at rule.
            s.pending_entries = [(t, direction)]
            await self._save()

    async def _time_entries(self, now: datetime) -> None:
        s = self.state
        assert s.day is not None
        changed = False
        for when, pending_dir in sorted(s.pending_entries):
            if when <= now:
                changed = True
                s.pending_entries.remove((when, pending_dir))
                await self._try_enter(when, pending_dir)
                if s.phase is not Phase.WAITING_ENTRY:
                    return
        if self.c.is_signal_entry:
            if changed:
                await self._save()
            return
        for et in self.c.entry_times:
            key = f"{et:%H:%M}"
            at = ist_combine(s.day, et)
            if key in s.done_entry_times or at > now:
                continue
            s.done_entry_times.append(key)
            changed = True
            conds = self.c.conditions
            direction: str | None = None
            if "filter" in conds or "bullish" in conds or "bearish" in conds:
                ev = self._evaluator()
                if "filter" in conds and not self._known_true(ev, conds["filter"], at):
                    continue
                hits = [d for d in DIRECTIONS if d in conds and self._known_true(ev, conds[d], at)]
                if "bullish" in conds or "bearish" in conds:
                    if len(hits) != 1:
                        continue
                    direction = hits[0]
            await self._try_enter(at, direction)
            if s.phase is not Phase.WAITING_ENTRY:
                return
        if changed:  # on_time runs every second: don't write state that didn't change
            await self._save()

    @staticmethod
    def _known_true(ev: ConditionEvaluator, cond: object, at: datetime) -> bool:
        s = ev.evaluate(cond)  # type: ignore[arg-type]
        known = s[s.index <= pd.Timestamp(at)]
        return bool(len(known)) and bool(known.iloc[-1])

    # ================================================================== entries

    def _entry_blocked(self, t: datetime) -> str | None:
        s = self.state
        if s.phase is not Phase.WAITING_ENTRY:
            return f"phase {s.phase}"
        if s.free_at is not None and t < s.free_at:
            return "previous trade just closed"
        if s.trades_today >= self.spec.schedule.max_trades_per_day:
            return "max trades per day reached"
        lim = self.spec.risk.max_loss_per_day
        if lim and s.day_realised <= -Decimal(str(lim)):
            return "daily loss limit reached"
        if self._sq_at is not None and t >= self._sq_at:
            return "at/after square-off"
        return None

    async def _try_enter(self, t: datetime, direction: str | None) -> None:
        s = self.state
        why = self._entry_blocked(t)
        if why:
            log.info("runtime.entry_skipped", deployment_id=self.id, at=str(t), reason=why)
            if why in ("max trades per day reached", "daily loss limit reached"):
                await self._set_phase(Phase.DONE, why)
            return
        q = self.d.quotes.quote(self.ref_price_ref)
        if q is None:
            log.warning("runtime.no_reference_price", deployment_id=self.id)
            return
        universe = self._universe or await self.d.universe_for()
        sized = self.spec.sizing.mode != "fixed_lots"
        try:
            resolved = await resolve_legs(
                legs_for(self.spec, direction),
                strategy_lots=1 if sized else self.spec.lots,
                universe=universe,
                ref_price=q.ltp,
                now=t,
                calendar=self.d.calendar,
                session_close=self._session[1].timetz() if self._session else time(15, 30),
                chain_for=self.d.chain_for,
            )
        except ResolveError as e:
            log.warning("runtime.resolve_failed", deployment_id=self.id, reason=str(e))
            return
        lots = self.spec.lots
        if sized:
            await self.d.subscribe([r.contract.ref for r in resolved])  # sizing prices the legs
            n = await self._size(resolved)
            if n is None:
                return
            lots = n
            resolved = [replace(r, lots=r.lots * n, qty=r.qty * n) for r in resolved]
        spec_legs = {lg.id: lg for lg in all_legs(self.spec)}
        legs = [
            LegState(
                leg_id=r.leg_id,
                action=r.action,
                instrument=r.contract.kind.value,
                security_id=r.contract.security_id,
                feed_segment=r.contract.feed_segment.value,
                exchange=r.contract.exchange.value,
                trading_symbol=r.contract.trading_symbol,
                expiry=r.contract.expiry,
                strike=r.contract.strike,
                lot_size=r.contract.lot_size,
                tick_size=r.contract.tick_size,
                freeze_qty=r.contract.freeze_qty,
                multiplier=r.contract.multiplier,
                qty=r.qty,
                side=1 if r.action == "buy" else -1,
                reentries_left=self._leg_reentries(spec_legs.get(r.leg_id)),
            )
            for r in resolved
        ]
        s.trade = TradeState(
            n=s.trades_today + 1,
            lots=lots,
            direction=direction,
            dte=s.dte or 0,
            signal_at=t,
            ref_entry=q.ltp,
            legs=legs,
        )
        await self._set_phase(
            Phase.ENTERING, f"entering trade {s.trade.n} ({direction or 'neutral'})"
        )
        await self.d.subscribe([_ref_of(lg) for lg in legs])
        await self._start_batch("entry", legs, OrderPurpose.ENTRY, t)

    async def _size(self, resolved: list[ResolvedLeg]) -> int | None:
        """Strategy lots for this entry (risk_pct / capital_pct sizing); None: no entry."""
        unit = [
            OrderIntent(
                deployment_id=self.id,
                leg_id=r.leg_id,
                contract=r.contract,
                side=Side.BUY if r.action == "buy" else Side.SELL,
                qty=r.qty,
                order_type=OrderType.MARKET,
                product=Product(self.spec.execution.product),
                mode=self.mode,
                purpose=OrderPurpose.ENTRY,
            )
            for r in resolved
        ]
        res = await self.d.oms.risk.size_entry(
            self.spec,
            self.id,
            unit,
            risk_per_lot=self._risk_per_lot(resolved),
            max_leg_lots=max(r.lots for r in resolved),
        )
        if not res.ok:
            log.warning("runtime.sizing_refused", deployment_id=self.id, reason=res.reason)
            return None
        return res.lots

    def _risk_per_lot(self, resolved: list[ResolvedLeg]) -> Decimal | None:
        """₹ lost at the stop for one strategy lot, priced at LTP; None when there is no stop
        that scales with size (or a leg has no quote yet)."""
        x = self.spec.exits
        combined = x.dte_overrides.get(self.state.dte or 0, x.combined)

        def ltp(c: Contract) -> Decimal | None:
            q = self.d.quotes.quote(c.ref)
            return q.ltp if q is not None else None

        if combined.stop is not None:
            v = Decimal(str(combined.stop.value))
            if combined.stop.unit == "points":
                c = resolved[0].contract
                return v * c.lot_size * c.multiplier
            if combined.stop.unit != "pct":
                return None
            premium = Decimal(0)
            for r in resolved:
                p = ltp(r.contract)
                if p is None:
                    return None
                premium += (1 if r.action == "buy" else -1) * r.qty * p * r.contract.multiplier
            return v / 100 * abs(premium)
        spec_legs = {lg.id: lg for lg in all_legs(self.spec)}
        total = Decimal(0)
        for r in resolved:
            sl = spec_legs.get(r.leg_id)
            ex = (sl.exits if sl else None) or x.per_leg
            if ex is None or ex.stop is None or ex.stop.unit == "rupees":
                return None
            v = Decimal(str(ex.stop.value))
            if ex.stop.unit == "pct":
                p = ltp(r.contract)
                if p is None:
                    return None
                v = v / 100 * p
            total += v * r.qty * r.contract.multiplier
        return total

    @staticmethod
    def _leg_reentries(leg: Leg | None) -> int:
        return leg.reentry.max if leg is not None and leg.reentry is not None else 0

    def _on_entry_complete(self, t: TradeState) -> None:
        s = self.state
        t.entry_at = max(lg.entry_at for lg in t.legs if lg.entry_at)
        t.premium = sum(
            (lg.side * lg.qty * (lg.entry_price or Decimal(0)) * lg.multiplier for lg in t.legs),
            Decimal(0),
        )
        lots = t.lots or self.spec.lots
        unit = t.legs[0].lot_size * lots * t.legs[0].multiplier  # ₹ per point
        set_trade_levels(self.spec, t, unit)
        self._underlying_levels(t)
        s.trades_today += 1
        t.spot_hi = t.spot_lo = t.ref_entry
        t.triggers = []
        self._next_check = self._first_check(t.entry_at)
        s.phase = Phase.IN_POSITION if s.phase is not Phase.PAUSED else Phase.PAUSED
        log.info(
            "runtime.entered",
            deployment_id=self.id,
            trade=t.n,
            premium=str(t.premium),
            target=str(t.target),
            stop=str(t.stop),
        )

    # ================================================================== exits

    def _trigger(self, at: datetime, reason: str) -> None:
        if self.state.trade is not None:
            self.state.trade.triggers.append((at, reason))

    def _underlying_levels(self, t: TradeState) -> None:
        us = self.spec.exits.underlying_stop
        if us is None or t.ref_entry is None:
            return
        if us.points:
            dist = Decimal(str(us.points))
        else:
            atr = self._atr_at(t.entry_at or t.signal_at, us.tf, us.atr_period)
            if atr is None or not atr > 0:
                t.notes.append("no ATR at entry: underlying stop off")
                return
            dist = Decimal(str(us.atr_mult or 2.0)) * Decimal(str(atr))
        t.u_dist = dist
        t.u_target = Decimal(str(us.target_mult)) * dist if us.target_mult else None
        t.u_best = t.ref_entry

    def _atr_at(self, at: datetime, tf: str, period: int) -> float | None:
        """ATR(period) on `tf` from the latest candle closed at/before `at` (engine `_atr_at`)."""
        if tf in DAILY_TFS:
            frame = self.daily_bars
        else:
            assert self._session is not None
            o = self._session[0].timetz()
            frame = resample(pd.DataFrame(self._m1_rows), tf, time(o.hour, o.minute))
        if frame is None or frame.empty:
            return None
        atr = ConditionEvaluator(tf, {tf: frame}).operand(
            Operand(ind="atr", params={"period": period})
        )
        atr = atr.dropna()
        atr = atr[atr.index <= pd.Timestamp(at)]
        return float(atr.iloc[-1]) if len(atr) else None

    def _direction_sign(self, t: TradeState) -> int:
        if t.direction in ("bullish", "bearish"):
            return 1 if t.direction == "bullish" else -1
        return int(np.sign(sum(lg.side for lg in t.legs if lg.instrument == "FUT")))

    def _underlying_check(self, t: TradeState, px: Decimal, ts: datetime) -> None:
        if t.u_dist is None or t.ref_entry is None or t.exit_requested:
            return
        sign, entry, dist = self._direction_sign(t), t.ref_entry, t.u_dist
        us = self.spec.exits.underlying_stop
        assert us is not None
        if sign == 0:
            if abs(px - entry) >= dist:
                self._trigger(ts, "underlying_stop")
            return
        best = t.u_best if t.u_best is not None else entry
        stop_lvl = (sign * best if us.trail else sign * entry) - dist
        if sign * px <= stop_lvl:
            self._trigger(ts, "underlying_stop")
        elif t.u_target is not None and sign * px >= sign * entry + t.u_target:
            self._trigger(ts, "underlying_target")
        if sign * px > sign * best:
            t.u_best = px

    def _first_check(self, entry_at: datetime) -> datetime | None:
        if self.spec.exits.evaluation.mode != "close" or self._session is None:
            return None
        every = TF_MINUTES[self.spec.exits.evaluation.every]
        open_t = self._session[0]
        mins = max(0, int((entry_at - open_t).total_seconds() // 60)) // every * every
        return self._cap_check(open_t + timedelta(minutes=mins + every))

    def _advance_check(self, c: datetime) -> datetime | None:
        every = TF_MINUTES[self.spec.exits.evaluation.every]
        return self._cap_check(c + timedelta(minutes=every))

    def _cap_check(self, c: datetime) -> datetime | None:
        assert self._session is not None
        sq = ist_combine(c.astimezone(IST).date(), self.c.square_off)
        return c if c <= sq and c - timedelta(minutes=1) < self._session[1] else None

    def _prices(self, t: TradeState) -> dict[int, Decimal] | None:
        out: dict[int, Decimal] = {}
        for i, lg in enumerate(t.legs):
            if lg.is_open:
                q = self.d.quotes.quote(_ref_of(lg))
                if q is None:
                    return None
                out[i] = q.ltp
        return out

    def _charges(self, lg: LegState, side: Side, price: Decimal, qty: int, on: date) -> Decimal:
        brokerage = Decimal(str(self.spec.costs.brokerage_per_order))
        if not self.spec.costs.taxes:
            return brokerage
        return order_charges(
            exchange=Exchange(lg.exchange),
            is_option=lg.instrument != "FUT",
            side=side,
            price=price,
            qty=qty,
            on=on,
            brokerage=brokerage,
            multiplier=lg.multiplier,
        ).total

    async def _check_exits(self, at: datetime, *, at_check: bool) -> None:
        s, t = self.state, self.state.trade
        if (
            t is None
            or t.entry_at is None
            or t.exit_requested
            or s.phase not in (Phase.IN_POSITION, Phase.PAUSED)
        ):
            return
        prices = self._prices(t)
        if prices is None:
            return
        on_stop = self.spec.exits.per_leg.on_stop if self.spec.exits.per_leg else "keep_others"
        # 1. per-leg stops / targets (incl. IndAlgo leg trail)
        for i, lg in enumerate(t.legs):
            if not lg.is_open or self._exiting(lg) or i not in prices:
                continue
            px = prices[i]
            self._leg_trail(lg, px)
            hit = None
            if lg.stop_px is not None and lg.side * (px - lg.stop_px) <= 0:
                hit = "leg_trail" if lg.trail_on else "leg_stop"
            elif lg.target_px is not None and lg.side * (px - lg.target_px) >= 0:
                hit = "leg_target"
            if hit is None:
                continue
            if hit != "leg_target" and on_stop == "exit_all":
                await self._exit_all(t, "leg_stop", OrderPurpose.EXIT)
                return
            await self._emit(
                "exit_triggered", reason=hit, trade=t.n, legs=[lg.trading_symbol], price=str(px)
            )
            await self._start_exit([lg], hit, OrderPurpose.EXIT, kind="leg_exit")
            if hit != "leg_target" and on_stop == "others_to_cost":
                for other in t.legs:
                    if other is not lg and other.is_open:
                        other.stop_px = other.entry_price
        open_legs = [lg for lg in t.legs if lg.is_open and not self._exiting(lg)]
        if not open_legs:
            return
        # 2. combined P&L
        gross = t.realised + sum(
            (lg.pnl(prices[i]) for i, lg in enumerate(t.legs) if lg.is_open and i in prices),
            Decimal(0),
        )
        pnl = gross
        if self.spec.exits.pnl_basis == "net":
            est = sum(
                (
                    self._charges(
                        lg,
                        Side.SELL if lg.side > 0 else Side.BUY,
                        prices[i],
                        lg.qty,
                        at.astimezone(IST).date(),
                    )
                    for i, lg in enumerate(t.legs)
                    if lg.is_open and i in prices
                ),
                Decimal(0),
            )
            pnl = gross - t.entry_cost - t.exit_cost - est
        t.mfe = pnl if t.mfe is None else max(t.mfe, pnl)
        t.mae = pnl if t.mae is None else min(t.mae, pnl)
        reason = None
        if t.target is not None and pnl >= t.target:
            reason = "target"
        elif t.stop is not None and pnl <= -t.stop:
            reason = "stop"
        elif (
            t.trail_by is not None
            and t.trailing_on
            and t.peak is not None
            and pnl <= t.peak - t.trail_by
        ):
            reason = "trail"
        else:
            due = [r for tt, r in sorted(t.triggers) if t.entry_at < tt <= at]
            if due:
                reason = due[0]
            elif self.spec.exits.spot_move_points and t.ref_entry is not None:
                lim = Decimal(str(self.spec.exits.spot_move_points))
                hi, lo = t.spot_hi, t.spot_lo
                if (hi is not None and hi - t.ref_entry >= lim) or (
                    lo is not None and t.ref_entry - lo >= lim
                ):
                    reason = "spot_move"
        if t.trail_activate is not None:
            t.peak = pnl if t.peak is None else max(t.peak, pnl)
            t.trailing_on = t.trailing_on or t.peak >= t.trail_activate
        if reason:
            await self._exit_all(t, reason, OrderPurpose.EXIT)
        elif at_check:
            await self._progress_save()

    def _leg_trail(self, lg: LegState, px: Decimal) -> None:
        spec_leg = next((x for x in all_legs(self.spec) if x.id == lg.leg_id), None)
        if spec_leg is None or spec_leg.trail is None or lg.entry_price is None:
            return
        act, by = leg_offset(spec_leg.trail.activate, lg), leg_offset(spec_leg.trail.trail, lg)
        fav = lg.side * (px - lg.entry_price)
        if not lg.trail_on and fav >= act:
            lg.trail_on, lg.trail_best = True, px
        if lg.trail_on:
            if lg.trail_best is None or lg.side * (px - lg.trail_best) > 0:
                lg.trail_best = px
            new_stop = lg.trail_best - lg.side * by
            if lg.stop_px is None or lg.side * (new_stop - lg.stop_px) > 0:
                lg.stop_px = new_stop

    def _exiting(self, lg: LegState) -> bool:
        return any(
            lg in b.legs
            and b.kind in ("exit", "leg_exit")
            and b.batch.status is BatchStatus.WORKING
            for b in self._batches
        )

    async def _exit_all(self, t: TradeState, reason: str, purpose: OrderPurpose) -> None:
        if t.exit_requested is None:
            await self._emit(
                "exit_triggered",
                reason=reason,
                trade=t.n,
                legs=[lg.trading_symbol for lg in t.open_legs],
            )
        t.exit_requested = reason
        for b in list(self._batches):
            if b.kind in ("entry", "reentry"):
                await b.batch.abort()
        legs = [lg for lg in t.open_legs if not self._exiting(lg)]
        if self.state.phase is not Phase.HALTED:
            await self._set_phase(Phase.EXITING, f"exit: {reason}")
        if legs:
            await self._start_exit(legs, reason, purpose, kind="exit")
        else:
            await self._maybe_close_trade(self.d.clock.now())

    async def _start_exit(
        self, legs: list[LegState], reason: str, purpose: OrderPurpose, *, kind: str
    ) -> None:
        for lg in legs:
            lg.exit_reason = reason
        await self._start_batch(kind, legs, purpose, self.d.clock.now())

    async def _retry_exits(self, now: datetime) -> None:
        t = self.state.trade
        if t is None or not t.exit_requested:
            return
        stranded = [lg for lg in t.open_legs if not self._exiting(lg)]
        if not stranded or any(b.batch.status is BatchStatus.WORKING for b in self._batches):
            return
        # Square-off ladder: MAX_EXIT_ATTEMPTS immediate retries; then HALTED (no new entries) and
        # retries with backoff (10 s, 20 s, 40 s, then every 60 s) until flat — never give up on a
        # position (the broker's own cutoff square-off is the last resort).
        if self._next_exit_retry is not None and now < self._next_exit_retry:
            return
        self._exit_attempts += 1
        if self._exit_attempts > MAX_EXIT_ATTEMPTS:
            n = self._exit_attempts - MAX_EXIT_ATTEMPTS
            self._next_exit_retry = now + timedelta(seconds=min(10 * 2 ** (n - 1), 60))
            log.error(
                "runtime.exit_failing",
                deployment_id=self.id,
                legs=[lg.leg_id for lg in stranded],
                attempt=self._exit_attempts,
            )
            if self.state.phase is not Phase.HALTED:
                self.state.halt_reason = "exit orders keep failing: retrying, check the broker"
                await self._set_phase(Phase.HALTED, self.state.halt_reason)
        purpose = OrderPurpose.KILL if self.state.phase is Phase.HALTED else OrderPurpose.EXIT
        await self._start_exit(stranded, t.exit_requested, purpose, kind="exit")

    # ================================================================== batches

    async def _start_batch(
        self, kind: str, legs: list[LegState], purpose: OrderPurpose, now: datetime
    ) -> None:
        entry = kind in ("entry", "reentry")
        orders = [
            LegOrder(
                lg.leg_id,
                _contract_of(lg),
                (Side.BUY if lg.side > 0 else Side.SELL)
                if entry
                else (Side.SELL if lg.side > 0 else Side.BUY),
                lg.qty,
            )
            for lg in legs
        ]
        by_id = {lg.leg_id: lg for lg in legs}

        def on_fill(f: LegFill) -> None:
            self._apply_fill(by_id[f.leg_id], kind, f.price, f.qty, f.ts)

        async def on_placed(leg_id: str, order_id: str) -> None:
            if entry:
                by_id[leg_id].entry_order = order_id
            else:
                by_id[leg_id].exit_order = order_id
            await self._save()  # before the broker sees the order: a restart can always find it

        basket_id = None
        if entry:
            approval = await self.d.oms.risk.approve_basket(
                [self._preview_intent(o, purpose) for o in orders]
            )
            if not approval.ok:
                await self._entry_refused(kind, legs, approval.reason or "risk refused the entry")
                return
            basket_id = approval.basket_id
        batch = LegBatch.build(
            orders,
            hedge_first=self.spec.execution.hedge_first,
            oms=self.d.oms,
            quotes=self.d.quotes,
            execution=self.spec.execution,
            deployment_id=self.id,
            mode=self.mode,
            purpose=purpose,
            on_fill=on_fill,
            on_placed=on_placed,
            basket_id=basket_id,
        )
        b = _Batch(kind, batch, legs)
        self._batches.append(b)
        await self._save()
        await batch.start(now)
        await self._settle(b, now)

    def _preview_intent(self, o: LegOrder, purpose: OrderPurpose) -> OrderIntent:
        """What the basket's order for this leg will look like (margin is priced at LTP)."""
        return OrderIntent(
            deployment_id=self.id,
            leg_id=o.leg_id,
            contract=o.contract,
            side=o.side,
            qty=o.qty,
            order_type=OrderType.MARKET,
            product=Product(self.spec.execution.product),
            mode=self.mode,
            purpose=purpose,
        )

    async def _entry_refused(self, kind: str, legs: list[LegState], reason: str) -> None:
        """The risk gate refused a basket before any order: nothing to unwind."""
        log.warning("runtime.entry_refused", deployment_id=self.id, kind=kind, reason=reason)
        t = self.state.trade
        if t is None:
            return
        t.notes.append(f"{kind} refused: {reason}")
        if kind == "reentry":
            t.legs = [lg for lg in t.legs if lg not in legs]
            await self._save()
            return
        self.state.trade = None
        await self._set_phase(Phase.WAITING_ENTRY, f"entry refused: {reason}")

    def _apply_fill(self, lg: LegState, kind: str, price: Decimal, qty: int, ts: datetime) -> None:
        entry = kind in ("entry", "reentry")
        side = (
            (Side.BUY if lg.side > 0 else Side.SELL)
            if entry
            else (Side.SELL if lg.side > 0 else Side.BUY)
        )
        cost = self._charges(lg, side, price, qty, ts.astimezone(IST).date())
        if entry:
            lg.entry_price, lg.entry_at, lg.entry_cost = price, ts, cost
            if kind == "reentry" and self.state.trade is not None:
                set_leg_levels(self.spec, lg)
        else:
            lg.exit_price, lg.exit_at, lg.exit_cost = price, ts, cost
            if self.state.trade is not None:
                self.state.trade.realised += lg.pnl(price)
        log.info(
            "runtime.fill",
            deployment_id=self.id,
            leg=lg.leg_id,
            kind=kind,
            price=str(price),
            qty=qty,
        )

    async def _settle(self, b: _Batch, now: datetime) -> None:
        if b not in self._batches or b.batch.status is BatchStatus.WORKING:
            return
        self._batches.remove(b)
        if b.kind in ("entry", "reentry"):
            self.d.oms.risk.release_basket(b.batch.basket_id)
        s, t = self.state, self.state.trade
        if t is None:
            return
        if b.kind == "entry":
            if b.batch.status is BatchStatus.DONE:
                self._on_entry_complete(t)
                await self._save()
                await self._emit(
                    "phase", from_phase=Phase.ENTERING.value, to=self.state.phase.value,
                    why=f"trade {t.n} entered", premium=str(t.premium),
                )  # fmt: skip
                return
            await b.batch.abort()
            filled = [lg for lg in b.legs if lg.is_open]
            t.notes.append(f"entry failed: {b.batch.failure}")
            log.warning("runtime.entry_failed", deployment_id=self.id, reason=b.batch.failure)
            if filled:
                t.exit_requested = "entry_failed"
                t.entry_at = t.entry_at or max(lg.entry_at for lg in filled if lg.entry_at)
                await self._set_phase(Phase.EXITING, "unwinding a partial entry")
                await self._start_exit(filled, "entry_failed", OrderPurpose.EXIT, kind="exit")
            else:
                s.trade = None
                await self._set_phase(Phase.WAITING_ENTRY, "entry failed, nothing filled")
            return
        if b.kind == "reentry":
            if b.batch.status is not BatchStatus.DONE:
                t.legs = [lg for lg in t.legs if lg not in b.legs or lg.entry_price is not None]
            await self._save()
            return
        # exits
        if b.batch.status is BatchStatus.FAILED:
            log.error("runtime.exit_batch_failed", deployment_id=self.id, reason=b.batch.failure)
            if b.kind == "leg_exit":
                t.exit_requested = t.exit_requested or "leg_stop"  # make sure the leg gets closed
            await self._save()
            return
        self._exit_attempts, self._next_exit_retry = 0, None
        if b.kind == "leg_exit":
            for lg in b.legs:
                await self._maybe_reenter_leg(t, lg, now)
        await self._maybe_close_trade(now)

    async def _maybe_reenter_leg(self, t: TradeState, lg: LegState, now: datetime) -> None:
        if (
            lg.exit_reason not in ("leg_stop", "leg_trail")
            or lg.reentries_left <= 0
            or t.exit_requested
        ):
            return
        if self._sq_at is not None and now >= self._sq_at:
            return
        spec_leg = next((x for x in all_legs(self.spec) if x.id == lg.leg_id), None)
        if spec_leg is None or spec_leg.reentry is None:
            return
        new = lg.model_copy(
            update={
                "entry_order": None,
                "exit_order": None,
                "entry_price": None,
                "entry_at": None,
                "exit_price": None,
                "exit_at": None,
                "exit_reason": None,
                "stop_px": None,
                "target_px": None,
                "trail_best": None,
                "trail_on": False,
                "reentries_left": lg.reentries_left - 1,
                "entry_cost": Decimal(0),
                "exit_cost": Decimal(0),
            }
        )
        if spec_leg.reentry.mode == "new_strike":
            resolved = await self._resolve_one(spec_leg, t)
            if resolved is None:
                return
            new = new.model_copy(update=resolved)
        lg.reentries_left = 0
        t.legs.append(new)
        await self.d.subscribe([_ref_of(new)])
        await self._start_batch("reentry", [new], OrderPurpose.ENTRY, now)

    async def _resolve_one(self, spec_leg: Leg, t: TradeState) -> dict[str, object] | None:
        q = self.d.quotes.quote(self.ref_price_ref)
        if q is None or self._universe is None:
            return None
        leg = legs_for(self.spec, t.direction)
        target = next((x for x in leg if x.id == spec_leg.id), spec_leg)
        try:
            (r,) = await resolve_legs(
                [target],
                strategy_lots=t.lots or self.spec.lots,
                universe=self._universe,
                ref_price=q.ltp,
                now=self.d.clock.now(),
                calendar=self.d.calendar,
                session_close=self._session[1].timetz() if self._session else time(15, 30),
                chain_for=self.d.chain_for,
            )
        except ResolveError as e:
            t.notes.append(f"leg {spec_leg.id} re-entry skipped: {e}")
            return None
        c = r.contract
        return {
            "security_id": c.security_id,
            "trading_symbol": c.trading_symbol,
            "expiry": c.expiry,
            "strike": c.strike,
            "lot_size": c.lot_size,
            "tick_size": c.tick_size,
            "freeze_qty": c.freeze_qty,
            "multiplier": c.multiplier,
            "qty": r.qty,
        }

    async def _maybe_close_trade(self, now: datetime) -> None:
        s, t = self.state, self.state.trade
        if (
            t is None
            or t.open_legs
            or any(b.batch.status is BatchStatus.WORKING for b in self._batches)
        ):
            return
        exits = [lg for lg in t.legs if lg.exit_at is not None]
        t.exit_at = max((lg.exit_at for lg in exits if lg.exit_at), default=now)
        t.exit_reason = t.exit_requested or (
            max(exits, key=lambda lg: lg.exit_at or now).exit_reason if exits else "time"
        )
        s.day_realised += t.net
        s.closed_trades.append(t)
        s.trade = None
        await self._emit(
            "trade_closed",
            trade=t.n,
            reason=t.exit_reason,
            direction=t.direction,
            gross=str(t.gross),
            net=str(t.net),
            day_realised=str(s.day_realised),
        )
        log.info(
            "runtime.trade_closed",
            deployment_id=self.id,
            trade=t.n,
            reason=t.exit_reason,
            gross=str(t.gross),
            net=str(t.net),
        )
        if s.phase is Phase.HALTED:
            await self._save()
            return
        intrabar = self.spec.exits.evaluation.mode == "intrabar"
        s.free_at = t.exit_at + (ONE_MIN if intrabar else timedelta(0))
        e = self.spec.schedule.entry
        if (
            e.type == "time"
            and t.exit_reason in ("stop", "trail")
            and s.reentries_left > 0
            and f"{t.exit_at.astimezone(IST):%H:%M}" < e.last_entry
            and t.exit_at.astimezone(IST).date() == s.day
        ):
            s.reentries_left -= 1
            s.pending_entries.append((t.exit_at + ONE_MIN, t.direction))
        nxt = Phase.WAITING_ENTRY
        if s.trades_today >= self.spec.schedule.max_trades_per_day and not s.pending_entries:
            nxt = Phase.DONE
        if self._sq_at is not None and now >= self._sq_at:
            nxt = Phase.DONE
        if s.phase is Phase.PAUSED:
            s.resume_phase = nxt
            await self._save()
            return
        await self._set_phase(nxt, f"trade {t.n} closed ({t.exit_reason})")

    # ================================================================== helpers

    def _leg_segment(self) -> FeedSegment:
        if self._universe is not None:
            for e in self._universe.future_expiries[:1]:
                f = self._universe.future(e)
                if f is not None:
                    return f.feed_segment
        return (
            FeedSegment.MCX
            if self.spec.exchange == "MCX"
            else (FeedSegment.BFO if self.spec.exchange == "BSE" else FeedSegment.NFO)
        )

    def _history_minutes(self) -> int:
        need = 375
        for tf, bars in self.c.warmup_bars.items():
            need = max(need, bars * TF_MINUTES.get(tf, 1))
        return need + 2 * 1000

    async def _set_phase(self, phase: Phase, why: str) -> None:
        before = self.state.phase
        if before is not phase:
            log.info("runtime.phase", deployment_id=self.id, from_=before, to=phase, why=why)
        self.state.phase = phase
        await self._save()
        if before is not phase:
            await self._emit("phase", from_phase=before.value, to=phase.value, why=why)

    async def _emit(self, kind: str, **data: Any) -> None:
        if self.d.events is None:
            return
        try:
            await self.d.events(kind, {"deployment_id": self.id, **data})
        except Exception as e:  # notifications must never break trading
            log.warning("runtime.event_failed", deployment_id=self.id, kind=kind, error=str(e))

    async def _progress_save(self) -> None:
        """Trade progress (peak, MFE/MAE, trailing levels) changes on every tick: persist it at most
        every PROGRESS_SAVE (a restart may see a peak that much older). Transitions and order ids
        always save immediately."""
        now = self.d.clock.now()
        if self._saved_at is None or now - self._saved_at >= PROGRESS_SAVE:
            await self._save()

    async def _save(self) -> None:
        self._saved_at = self.d.clock.now()
        self.state.version += 1
        await self.d.store.save(self.state)

    @property
    def session(self) -> tuple[datetime, datetime] | None:
        return self._session
