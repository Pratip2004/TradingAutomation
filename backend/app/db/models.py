"""SQLAlchemy models. Phase 1: tokens, instruments. More tables arrive per phase (§8)."""

from __future__ import annotations

from datetime import date, datetime
from decimal import Decimal

from sqlalchemy import (
    Boolean,
    Date,
    DateTime,
    Index,
    Integer,
    Numeric,
    String,
    Text,
    func,
)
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
