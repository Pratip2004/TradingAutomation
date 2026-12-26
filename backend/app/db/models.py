"""SQLAlchemy models (§8). Phase 1: tokens, instruments. Phase 3: strategies, versions,
deployments, runtime state, orders, order events, fills."""

from __future__ import annotations

from datetime import date, datetime
from decimal import Decimal
from typing import Any

from sqlalchemy import (
    BigInteger,
    Boolean,
    Date,
    DateTime,
    ForeignKey,
    ForeignKeyConstraint,
    Index,
    Integer,
    Numeric,
    String,
    Text,
    func,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base


class TokenRecord(Base):
    __tablename__ = "tokens"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    encrypted_token: Mapped[str] = mapped_column(Text, nullable=False)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    generated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )


class Instrument(Base):
    __tablename__ = "instruments"

    source: Mapped[str] = mapped_column(String(8), primary_key=True)
    exchange: Mapped[str] = mapped_column(String(8), primary_key=True)
    security_id: Mapped[str] = mapped_column(String(32), primary_key=True)
    feed_segment: Mapped[str] = mapped_column(String(8), nullable=False)
    trading_symbol: Mapped[str | None] = mapped_column(String(128))
    instrument_name: Mapped[str | None] = mapped_column(String(64))
    instrument_type: Mapped[str | None] = mapped_column(String(32))
    symbol_name: Mapped[str | None] = mapped_column(String(128))
    underlying_symbol: Mapped[str | None] = mapped_column(String(128))
    custom_symbol: Mapped[str | None] = mapped_column(String(128))
    series: Mapped[str | None] = mapped_column(String(16))
    isin: Mapped[str | None] = mapped_column(String(16))
    expiry_code: Mapped[str | None] = mapped_column(String(16))
    expiry_flag: Mapped[str | None] = mapped_column(String(16))
    expiry_date: Mapped[date | None] = mapped_column(Date)
    strike_price: Mapped[Decimal | None] = mapped_column(Numeric(18, 4))
    option_type: Mapped[str | None] = mapped_column(String(4))
    lot_size: Mapped[int | None] = mapped_column(Integer)
    tick_size: Mapped[Decimal | None] = mapped_column(Numeric(12, 4))
    freeze_qty: Mapped[int | None] = mapped_column(Integer)
    upper_limit: Mapped[Decimal | None] = mapped_column(Numeric(18, 4))
    lower_limit: Mapped[Decimal | None] = mapped_column(Numeric(18, 4))
    limits_are_pct: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    general_factor: Mapped[Decimal | None] = mapped_column(Numeric(18, 6))
    delivery_unit: Mapped[str | None] = mapped_column(String(16))
    segment_raw: Mapped[str | None] = mapped_column(String(32))
    refreshed_on: Mapped[date] = mapped_column(Date, nullable=False)

    __table_args__ = (
        Index("ix_instruments_trading_symbol", "trading_symbol"),
        Index("ix_instruments_underlying_expiry", "underlying_symbol", "expiry_date"),
        Index("ix_instruments_feed", "feed_segment", "security_id"),
    )


# ---------------------------------------------------------------- phase 3: strategies & runtime


def _now_col() -> Mapped[datetime]:
    return mapped_column(DateTime(timezone=True), server_default=func.now(), nullable=False)


class StrategyRecord(Base):
    __tablename__ = "strategies"

    id: Mapped[str] = mapped_column(String(40), primary_key=True)
    name: Mapped[str] = mapped_column(String(200), nullable=False)
    latest_version: Mapped[int] = mapped_column(Integer, nullable=False)
    tags: Mapped[list[str]] = mapped_column(JSONB, nullable=False, default=list)
    created_at: Mapped[datetime] = _now_col()
    updated_at: Mapped[datetime] = _now_col()


class StrategyVersionRecord(Base):
    """Immutable once written: edits create a new version (§7)."""

    __tablename__ = "strategy_versions"

    strategy_id: Mapped[str] = mapped_column(
        String(40), ForeignKey("strategies.id", ondelete="CASCADE"), primary_key=True
    )
    version: Mapped[int] = mapped_column(Integer, primary_key=True)
    spec: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False)
    created_at: Mapped[datetime] = _now_col()


class DeploymentRecord(Base):
    __tablename__ = "deployments"
    __table_args__ = (
        ForeignKeyConstraint(
            ["strategy_id", "strategy_version"],
            ["strategy_versions.strategy_id", "strategy_versions.version"],
        ),
    )

    id: Mapped[str] = mapped_column(String(40), primary_key=True)
    strategy_id: Mapped[str] = mapped_column(String(40), nullable=False, index=True)
    strategy_version: Mapped[int] = mapped_column(Integer, nullable=False)
    mode: Mapped[str] = mapped_column(String(8), nullable=False)
    status: Mapped[str] = mapped_column(String(16), nullable=False)
    capital: Mapped[Decimal | None] = mapped_column(Numeric(18, 2))
    risk_overrides: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False, default=dict)
    created_by: Mapped[str | None] = mapped_column(String(64))
    created_at: Mapped[datetime] = _now_col()
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    stopped_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class RuntimeStateRecord(Base):
    __tablename__ = "runtime_state"

    deployment_id: Mapped[str] = mapped_column(
        String(40), ForeignKey("deployments.id", ondelete="CASCADE"), primary_key=True
    )
    phase: Mapped[str] = mapped_column(String(16), nullable=False)
    version: Mapped[int] = mapped_column(Integer, nullable=False)
    state: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)


class OrderRecord(Base):
    __tablename__ = "orders"
    __table_args__ = (
        Index("ix_orders_open", "status", "mode"),
        Index("ix_orders_deployment", "deployment_id", "created_at"),
    )

    internal_id: Mapped[str] = mapped_column(String(40), primary_key=True)
    broker_order_id: Mapped[str | None] = mapped_column(String(64), index=True)
    deployment_id: Mapped[str] = mapped_column(String(40), nullable=False)
    leg_id: Mapped[str] = mapped_column(String(40), nullable=False)
    mode: Mapped[str] = mapped_column(String(8), nullable=False)
    purpose: Mapped[str] = mapped_column(String(16), nullable=False)
    security_id: Mapped[str] = mapped_column(String(32), nullable=False)
    exchange: Mapped[str] = mapped_column(String(8), nullable=False)
    segment: Mapped[str] = mapped_column(String(16), nullable=False)
    product: Mapped[str] = mapped_column(String(16), nullable=False)
    side: Mapped[str] = mapped_column(String(4), nullable=False)
    order_type: Mapped[str] = mapped_column(String(8), nullable=False)
    intent_qty: Mapped[int] = mapped_column(Integer, nullable=False)
    intent_price: Mapped[Decimal | None] = mapped_column(Numeric(18, 4))
    contract: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False)
    qty: Mapped[int] = mapped_column(Integer, nullable=False)
    price: Mapped[Decimal | None] = mapped_column(Numeric(18, 4))  # current limit price
    filled_qty: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    avg_price: Mapped[Decimal | None] = mapped_column(Numeric(18, 4))
    status: Mapped[str] = mapped_column(String(16), nullable=False)
    remarks: Mapped[str] = mapped_column(String(100), nullable=False, unique=True)
    reason: Mapped[str | None] = mapped_column(Text)
    modifications: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    needs_reconcile: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    raw: Mapped[list[Any]] = mapped_column(JSONB, nullable=False, default=list)  # status trail
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)


class OrderEventRecord(Base):
    __tablename__ = "order_events"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    order_id: Mapped[str] = mapped_column(
        String(40), ForeignKey("orders.internal_id", ondelete="CASCADE"), index=True
    )
    status: Mapped[str] = mapped_column(String(16), nullable=False)
    payload: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False)
    ts: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)


class FillRecord(Base):
    __tablename__ = "fills"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    order_id: Mapped[str] = mapped_column(
        String(40), ForeignKey("orders.internal_id", ondelete="CASCADE"), index=True
    )
    deployment_id: Mapped[str] = mapped_column(String(40), nullable=False, index=True)
    leg_id: Mapped[str] = mapped_column(String(40), nullable=False)
    security_id: Mapped[str] = mapped_column(String(32), nullable=False)
    side: Mapped[str] = mapped_column(String(4), nullable=False)
    qty: Mapped[int] = mapped_column(Integer, nullable=False)
    price: Mapped[Decimal] = mapped_column(Numeric(18, 4), nullable=False)
    ts: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    trade_id: Mapped[str | None] = mapped_column(String(64))


# ---------------------------------------------------------------- phase 4: risk


class RiskLimitRecord(Base):
    """Editable risk limits (§8): scope `account` (deployment overrides live on the deployment)."""

    __tablename__ = "risk_limits"

    scope: Mapped[str] = mapped_column(String(40), primary_key=True)
    key: Mapped[str] = mapped_column(String(64), primary_key=True)
    value: Mapped[Any] = mapped_column(JSONB, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)


class KillEventRecord(Base):
    """Append-only kill-switch log; the latest event per scope is the current state."""

    __tablename__ = "kill_events"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    scope: Mapped[str] = mapped_column(String(40), nullable=False, index=True)
    active: Mapped[bool] = mapped_column(Boolean, nullable=False)
    reason: Mapped[str] = mapped_column(Text, nullable=False)
    source: Mapped[str] = mapped_column(String(16), nullable=False)
    policy: Mapped[str | None] = mapped_column(String(32))
    at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)


class AlertRecord(Base):
    """Every user-facing alert (Phase 6): stored before it's sent, so nothing is lost if Telegram
    is down. `sent_at` is set once delivered (or stays null with `send_error`)."""

    __tablename__ = "alerts"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, index=True)
    level: Mapped[str] = mapped_column(String(16), nullable=False)
    category: Mapped[str] = mapped_column(String(24), nullable=False, index=True)
    title: Mapped[str] = mapped_column(String(200), nullable=False)
    message: Mapped[str] = mapped_column(Text, nullable=False, default="")
    deployment_id: Mapped[str | None] = mapped_column(String(40), index=True)
    data: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False, default=dict)
    sent_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    send_error: Mapped[str | None] = mapped_column(Text)


class BacktestRequestRecord(Base):
    """A backtest sent to the external engine (Phase 7). `spec` is the IndAlgo spec snapshot,
    `engine_spec` exactly what was sent. The full engine result is kept once done (the engine's
    jobs are in-memory, so IndAlgo is the durable copy). Engine numbers are analytics floats."""

    __tablename__ = "backtest_requests"

    id: Mapped[str] = mapped_column(String(40), primary_key=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, index=True
    )
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    name: Mapped[str] = mapped_column(String(200), nullable=False)
    underlying: Mapped[str] = mapped_column(String(40), nullable=False)
    strategy_id: Mapped[str | None] = mapped_column(String(40), index=True)
    strategy_version: Mapped[int | None] = mapped_column(Integer)
    from_date: Mapped[date] = mapped_column(Date, nullable=False)
    to_date: Mapped[date] = mapped_column(Date, nullable=False)
    status: Mapped[str] = mapped_column(String(16), nullable=False, index=True)
    engine_job_id: Mapped[str | None] = mapped_column(String(64))
    engine_run_id: Mapped[str | None] = mapped_column(String(64))
    progress_done: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    progress_total: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    message: Mapped[str] = mapped_column(Text, nullable=False, default="")
    error: Mapped[str | None] = mapped_column(Text)
    spec: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False)
    engine_spec: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False)
    summary: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False, default=dict)
    result: Mapped[dict[str, Any] | None] = mapped_column(JSONB)
