"""Instruments persistence."""

from __future__ import annotations

from collections.abc import Iterable, Sequence
from dataclasses import asdict
from datetime import date
from typing import Any, Protocol

from sqlalchemy import delete, func, or_, select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.enums import Exchange, InstrumentSource
from app.core.logging import get_logger
from app.db.models import Instrument
from app.instruments.contracts import INDEX_SPOT_NAMES, Contract, contract_from_row
from app.instruments.parsing import InstrumentRow

log = get_logger(__name__)

UPSERT_CHUNK = 1000  # ~25 cols → stays under asyncpg's 32767 bind params


def _row_dict(r: InstrumentRow, refreshed_on: date) -> dict[str, Any]:
    d = asdict(r)
    for k in ("source", "exchange", "feed_segment"):
        d[k] = d[k].value
    d["refreshed_on"] = refreshed_on
    return d


class InstrumentRepository(Protocol):
    async def replace_source(
        self, source: InstrumentSource, rows: Sequence[InstrumentRow], refreshed_on: date
    ) -> int: ...

    async def find_by_symbol(self, symbol: str, limit: int = 20) -> list[Instrument]: ...

    async def contracts_for(self, exchange: Exchange, root: str) -> list[Contract]: ...

    async def spot_for(self, exchange: Exchange, root: str) -> Instrument | None: ...


class PostgresInstrumentRepository:
    def __init__(self, sessions: async_sessionmaker[AsyncSession]) -> None:
        self._sessions = sessions

    async def replace_source(
        self, source: InstrumentSource, rows: Sequence[InstrumentRow], refreshed_on: date
    ) -> int:
        """Upsert all rows, then drop rows of this source not seen in this refresh."""
        if not rows:
            raise ValueError(f"refusing to replace {source} with an empty instrument set")
        # The master CSV contains occasional duplicate ids; last row wins. A duplicate inside one
        # INSERT ... ON CONFLICT batch would otherwise fail.
        unique = {(r.exchange, r.security_id): r for r in rows}
        if len(unique) != len(rows):
            log.warning(
                "instruments_duplicates", source=source.value, count=len(rows) - len(unique)
            )
        rows = list(unique.values())
        async with self._sessions() as s, s.begin():
            for chunk in _chunks(rows, UPSERT_CHUNK):
                values = [_row_dict(r, refreshed_on) for r in chunk]
                stmt = pg_insert(Instrument).values(values)
                update_cols = {
                    c.name: stmt.excluded[c.name]
                    for c in Instrument.__table__.columns
                    if c.name not in ("source", "exchange", "security_id")
                }
                await s.execute(
                    stmt.on_conflict_do_update(
                        index_elements=["source", "exchange", "security_id"], set_=update_cols
                    )
                )
            await s.execute(
                delete(Instrument).where(
                    Instrument.source == source.value, Instrument.refreshed_on != refreshed_on
                )
            )
        return len(rows)

    async def find_by_symbol(self, symbol: str, limit: int = 20) -> list[Instrument]:
        sym = symbol.strip().upper()
        async with self._sessions() as s:
            res = await s.execute(
                select(Instrument)
                .where(
                    or_(
                        Instrument.trading_symbol == sym,
                        Instrument.symbol_name == sym,
                        Instrument.custom_symbol == sym,
                    )
                )
                .limit(limit)
            )
            return list(res.scalars().all())

    async def contracts_for(self, exchange: Exchange, root: str) -> list[Contract]:
        """Every live futures/options contract of a root (NIFTY, RELIANCE, GOLDM…)."""
        r = root.strip().upper()
        if exchange is Exchange.MCX:
            cond = (Instrument.source == "mcx") & (func.upper(Instrument.symbol_name) == r)
        else:
            cond = (Instrument.source == "fno") & Instrument.trading_symbol.like(f"{r}-%")
        async with self._sessions() as s:
            res = await s.execute(
                select(Instrument).where(cond, Instrument.exchange == exchange.value)
            )
            rows = res.scalars().all()
        return [c for c in (contract_from_row(x) for x in rows) if c is not None]

    async def spot_for(self, exchange: Exchange, root: str) -> Instrument | None:
        """The cash/index instrument a root's derivatives are written on (None for MCX)."""
        r = root.strip().upper()
        if exchange is Exchange.MCX:
            return None
        if r in INDEX_SPOT_NAMES:
            ex, name = INDEX_SPOT_NAMES[r]
            cond = (Instrument.source == "index") & (Instrument.exchange == ex.value)
            cond = cond & (func.upper(Instrument.trading_symbol) == name.upper())
        else:
            cond = (Instrument.source == "equity") & (Instrument.exchange == exchange.value)
            cond = cond & (Instrument.trading_symbol == r)
        async with self._sessions() as s:
            res = await s.execute(select(Instrument).where(cond).limit(1))
            return res.scalars().first()


def _chunks(rows: Sequence[InstrumentRow], n: int) -> Iterable[Sequence[InstrumentRow]]:
    for i in range(0, len(rows), n):
        yield rows[i : i + n]
