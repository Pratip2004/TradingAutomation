"""Per-deployment runtime state — persisted (JSON) on every transition so a restart resumes.

Phases: IDLE → WAITING_ENTRY → ENTERING → IN_POSITION → EXITING → WAITING_ENTRY (re-entry) | DONE,
plus PAUSED (no new entries; positions are managed) and HALTED (kill: flatten, nothing else).
"""

from __future__ import annotations

from datetime import date, datetime
from decimal import Decimal
from enum import StrEnum

from pydantic import BaseModel, ConfigDict, Field


class Phase(StrEnum):
    IDLE = "IDLE"
    WAITING_ENTRY = "WAITING_ENTRY"
    ENTERING = "ENTERING"
    IN_POSITION = "IN_POSITION"
    EXITING = "EXITING"
    DONE = "DONE"
    PAUSED = "PAUSED"
    HALTED = "HALTED"


class _S(BaseModel):
    model_config = ConfigDict(validate_assignment=False)


class LegState(_S):
    leg_id: str
    action: str  # buy | sell
    instrument: str  # CE | PE | FUT
    security_id: str
    feed_segment: str
    exchange: str
    trading_symbol: str
    expiry: date
    strike: Decimal | None = None
    lot_size: int
    tick_size: Decimal
    freeze_qty: int | None = None
    multiplier: Decimal = Decimal(1)  # ₹ per price point per unit (Contract.multiplier)
    qty: int
    side: int  # +1 long, −1 short
    entry_order: str | None = None  # internal order ids
    exit_order: str | None = None
    entry_price: Decimal | None = None
    entry_at: datetime | None = None
    exit_price: Decimal | None = None
    exit_at: datetime | None = None
    exit_reason: str | None = None
    stop_px: Decimal | None = None
    target_px: Decimal | None = None
    trail_best: Decimal | None = None  # IndAlgo leg trail: best favourable price since activation
    trail_on: bool = False
    reentries_left: int = 0
    entry_cost: Decimal = Decimal(0)
    exit_cost: Decimal = Decimal(0)

    @property
    def is_open(self) -> bool:
        return self.entry_price is not None and self.exit_price is None

    @property
    def is_hedge(self) -> bool:
        return self.side > 0

    def pnl(self, price: Decimal) -> Decimal:
        assert self.entry_price is not None
        return self.side * self.qty * (price - self.entry_price) * self.multiplier


class TradeState(_S):
    n: int  # trade number of the day (1-based)
    lots: int = 0  # strategy lots this trade was sized at (0: older state → spec.lots)
    direction: str | None = None  # bullish | bearish | None
    dte: int = 0
    signal_at: datetime
    entry_at: datetime | None = None
    exit_at: datetime | None = None
    exit_reason: str | None = None
    ref_entry: Decimal | None = None  # underlying/reference price at entry (ATM basis, spot-move)
    legs: list[LegState] = Field(default_factory=list)
    premium: Decimal = Decimal(0)  # signed: + paid (debit), − received (credit)
    realised: Decimal = Decimal(0)  # gross P&L of legs already closed
    peak: Decimal | None = None
    trailing_on: bool = False
    mfe: Decimal | None = None
    mae: Decimal | None = None
    # resolved ₹ levels (combined) and the underlying stop
    target: Decimal | None = None
    stop: Decimal | None = None
    trail_activate: Decimal | None = None
    trail_by: Decimal | None = None
    u_dist: Decimal | None = None
    u_target: Decimal | None = None
    u_best: Decimal | None = None
    exit_requested: str | None = None
    # underlying extremes since entry (spot-move exit) and pending signal/underlying triggers
    spot_hi: Decimal | None = None
    spot_lo: Decimal | None = None
    triggers: list[tuple[datetime, str]] = Field(default_factory=list)
    notes: list[str] = Field(default_factory=list)

    @property
    def capital(self) -> Decimal:
        return abs(self.premium)

    @property
    def open_legs(self) -> list[LegState]:
        return [lg for lg in self.legs if lg.is_open]

    @property
    def entry_cost(self) -> Decimal:
        return sum((lg.entry_cost for lg in self.legs), Decimal(0))

    @property
    def exit_cost(self) -> Decimal:
        return sum((lg.exit_cost for lg in self.legs), Decimal(0))

    @property
    def gross(self) -> Decimal:
        return sum(
            (
                lg.pnl(lg.exit_price)
                for lg in self.legs
                if lg.exit_price is not None and lg.entry_price is not None
            ),
            Decimal(0),
        )

    @property
    def net(self) -> Decimal:
        return self.gross - self.entry_cost - self.exit_cost


class RuntimeState(_S):
    deployment_id: str
    phase: Phase = Phase.IDLE
    resume_phase: Phase | None = None  # where PAUSED returns to
    day: date | None = None
    dte: int | None = None
    trades_today: int = 0
    reentries_left: int = 0
    day_realised: Decimal = Decimal(0)  # net of charges
    free_at: datetime | None = (
        None  # no new entry before this (engine: exit minute + 1 for intrabar)
    )
    done_entry_times: list[str] = Field(default_factory=list)
    pending_entries: list[tuple[datetime, str | None]] = Field(default_factory=list)  # re-entries
    trade: TradeState | None = None
    closed_trades: list[TradeState] = Field(default_factory=list)
    last_eval_at: datetime | None = None
    halt_reason: str | None = None
    version: int = 0
