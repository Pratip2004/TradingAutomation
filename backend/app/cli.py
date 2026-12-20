"""IndAlgo CLI (Typer). Phase 1: read-only broker commands. Never places orders."""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable, Coroutine
from datetime import date, datetime, time, timedelta
from decimal import Decimal
from typing import Annotated, Any

import typer

from app.broker.indstocks.errors import IndstocksError
from app.config import get_settings
from app.core.clock import ist_combine, to_ist
from app.core.container import Container, build_container
from app.core.enums import (
    CandleInterval,
    Exchange,
    InstrumentSource,
    OptionChainSegment,
    Segment,
)
from app.core.logging import configure_logging
from app.core.money import format_inr
from app.instruments.ids import ScripRef
from app.instruments.repository import PostgresInstrumentRepository
from app.instruments.service import InstrumentsService
from app.marketdata.history import CandleStore, HistoryBackfiller

app = typer.Typer(no_args_is_help=True, help="IndAlgo CLI (read-only in Phase 1)")
token_app = typer.Typer(no_args_is_help=True, help="Access token")
instruments_app = typer.Typer(no_args_is_help=True, help="Instruments master")
account_app = typer.Typer(no_args_is_help=True, help="Account (read-only)")
market_app = typer.Typer(no_args_is_help=True, help="Market data (read-only)")
app.add_typer(token_app, name="token")
app.add_typer(instruments_app, name="instruments")
app.add_typer(account_app, name="account")
app.add_typer(market_app, name="market")


def _run[T](fn: Callable[[Container], Awaitable[T]]) -> T:
    settings = get_settings()
    configure_logging(settings.log_level, json=False)

    async def main() -> T:
        async with build_container(settings) as c:
            return await fn(c)

    coro: Coroutine[Any, Any, T] = main()
    try:
        return asyncio.run(coro)
    except IndstocksError as e:
        typer.secho(f"INDstocks error: {e}", fg=typer.colors.RED, err=True)
        raise typer.Exit(2) from e
    except ValueError as e:
        typer.secho(f"Error: {e}", fg=typer.colors.RED, err=True)
        raise typer.Exit(2) from e


def _fmt_dt(dt: datetime | None) -> str:
    return to_ist(dt).strftime("%Y-%m-%d %H:%M:%S IST") if dt else "-"


def _money(v: Decimal | None) -> str:
    return format_inr(v) if v is not None else "-"


# ------------------------------------------------------------------ token


@token_app.command("status")
def token_status() -> None:
    """Show stored token expiry (never prints the token)."""

    async def go(c: Container) -> None:
        s = await c.tokens.status()
        if not s.has_token:
            typer.echo("No token stored. Run: indalgo token generate")
            return
        typer.echo(f"token      : {s.masked}")
        typer.echo(f"valid      : {s.valid}")
        typer.echo(f"generated  : {_fmt_dt(s.generated_at)}")
        typer.echo(f"expires    : {_fmt_dt(s.expires_at)}  ({s.seconds_left}s left)")

    _run(go)


@token_app.command("generate")
def token_generate(
    force: Annotated[
        bool, typer.Option("--force", help="Regenerate even if valid. Invalidates the old token.")
    ] = False,
) -> None:
    """Generate the daily access token (TOTP). Reuses a valid stored token unless --force."""
    if force:
        typer.confirm(
            "Regenerating invalidates the current token everywhere (incl. dashboard copies). "
            "Continue?",
            abort=True,
        )

    async def go(c: Container) -> None:
        t = await c.tokens.generate(force=force)
        typer.echo(f"Token OK, expires {_fmt_dt(t.expires_at)}")

    _run(go)


# ------------------------------------------------------------------ instruments


@instruments_app.command("refresh")
def instruments_refresh(
    source: Annotated[
        list[InstrumentSource] | None, typer.Option("--source", "-s", help="Repeatable")
    ] = None,
) -> None:
    """Download the instruments master CSV(s) and upsert into Postgres."""
    sources = tuple(source) if source else tuple(InstrumentSource)

    async def go(c: Container) -> None:
        svc = InstrumentsService(
            c.client, PostgresInstrumentRepository(c.sessions), c.settings.data_dir
        )
        for r in await svc.refresh(sources):
            typer.echo(f"{r.source.value:7s} {r.rows:>8d} rows   raw: {r.raw_path}")

    _run(go)


@instruments_app.command("find")
def instruments_find(symbol: str) -> None:
    """Look up instruments by trading/symbol name."""

    async def go(c: Container) -> None:
        rows = await PostgresInstrumentRepository(c.sessions).find_by_symbol(symbol)
        if not rows:
            typer.echo("no match")
        for r in rows:
            typer.echo(
                f"{r.feed_segment}_{r.security_id:<10s} {r.trading_symbol or '-':30s} "
                f"lot={r.lot_size} tick={r.tick_size} exp={r.expiry_date} "
                f"freeze={r.freeze_qty}"
            )

    _run(go)


# ------------------------------------------------------------------ account


@account_app.command("profile")
def account_profile() -> None:
    async def go(c: Container) -> None:
        p = await c.client.get_profile()
        typer.echo(f"user_id={p.user_id} ucc={p.ucc} nse_fno={p.is_nse_fno_onboarded}")

    _run(go)


@account_app.command("funds")
def account_funds() -> None:
    async def go(c: Container) -> None:
        f = await c.client.get_funds()
        typer.echo(f"SOD balance     : {_money(f.sod_balance)}")
        typer.echo(f"Withdrawable    : {_money(f.withdrawal_balance)}")
        typer.echo(f"Realised P&L    : {_money(f.realized_pnl)}")
        typer.echo(f"Unrealised P&L  : {_money(f.unrealized_pnl)}")
        if f.detailed_avl_balance:
            for k, v in f.detailed_avl_balance.model_dump().items():
                if v is not None:
                    typer.echo(f"  avl.{k:14s}: {_money(v)}")

    _run(go)


@account_app.command("positions")
def account_positions() -> None:
    async def go(c: Container) -> None:
        rows = await c.client.get_positions()
        if not rows:
            typer.echo("no positions")
        for p in rows:
            typer.echo(
                f"{p.exchange or '-':4s} {p.security_id:<10s} {p.symbol or '-':28s} "
                f"{p.product or '-':9s} net={p.net_qty:<6d} avg={p.avg_price} "
                f"realised={_money(p.realized_profit)}"
            )

    _run(go)


@account_app.command("holdings")
def account_holdings() -> None:
    async def go(c: Container) -> None:
        rows = await c.client.get_holdings()
        if not rows:
            typer.echo("no holdings")
        for h in rows:
            typer.echo(f"{h.symbol or h.security_id:20s} qty={h.total_qty} avg={h.avg_price}")

    _run(go)


@account_app.command("orders")
def account_orders() -> None:
    """Today's order book (read-only)."""

    async def go(c: Container) -> None:
        rows = await c.client.get_order_book()
        if not rows:
            typer.echo("no orders")
        for o in rows:
            typer.echo(
                f"{o.id:22s} {o.status:22s} {o.txn_type or '-':4s} {o.name or '-':24s} "
                f"{o.traded_qty}/{o.requested_qty} @ {o.requested_price} {o.remarks or ''}"
            )

    _run(go)


# ------------------------------------------------------------------ market


@market_app.command("quotes")
def market_quotes(
    codes: Annotated[list[str], typer.Argument(help="Scrip codes like NSE_2885 NIDX_40000001")],
    mode: Annotated[str, typer.Option(help="ltp | full | mkt")] = "full",
) -> None:
    if mode not in ("ltp", "full", "mkt"):
        raise typer.BadParameter("mode must be ltp, full or mkt")
    refs = [ScripRef.parse(c) for c in codes]

    async def go(c: Container) -> None:
        res = await c.client.get_quotes(refs, mode)  # type: ignore[arg-type]
        for code, q in res.data.items():
            typer.echo(
                f"{code:18s} ltp={q.live_price} chg={q.day_change_percentage}% "
                f"o={q.day_open} h={q.day_high} l={q.day_low} pc={q.prev_close} vol={q.volume}"
            )
        for code, e in res.errors.items():
            typer.secho(f"{code:18s} {e.error_code}: {e.message}", fg=typer.colors.YELLOW)

    _run(go)


@market_app.command("expiries")
def market_expiries(
    underlying: str,
    segment: Annotated[Segment, typer.Option(help="DERIVATIVE or COMMODITY")] = Segment.DERIVATIVE,
) -> None:
    async def go(c: Container) -> None:
        for d in await c.client.get_expiries(underlying, segment):
            typer.echo(d.isoformat())

    _run(go)


@market_app.command("option-chain")
def market_option_chain(
    underlying_security_id: Annotated[str, typer.Argument(help="e.g. 40000001 for NIFTY 50")],
    expiry: Annotated[datetime, typer.Argument(formats=["%Y-%m-%d"])],
    exchange: Exchange = Exchange.NSE,
    segment: OptionChainSegment = OptionChainSegment.INDEX,
    strikes: Annotated[int, typer.Option(help="per side of ATM, ≤50")] = 10,
) -> None:
    async def go(c: Container) -> None:
        ch = await c.client.get_option_chain(
            exchange, segment, underlying_security_id, expiry.date(), strikes
        )
        typer.echo(f"Underlying LTP {ch.underlying_ltp}  expiry {ch.expiry}  PCR {ch.pcr()}")
        typer.echo(
            f"{'CE OI':>10} {'CE IV':>7} {'CE Δ':>7} {'CE LTP':>9} | {'STRIKE':^9} | "
            f"{'PE LTP':<9} {'PE Δ':<7} {'PE IV':<7} {'PE OI':<10}"
        )

        def cell(v: object) -> str:
            return "" if v is None else str(v)

        for k, row in ch.sorted_strikes():
            ce, pe = row.ce, row.pe
            cd = ce.greeks.delta if ce and ce.greeks else None
            pdl = pe.greeks.delta if pe and pe.greeks else None
            typer.echo(
                f"{cell(ce and ce.oi):>10} {cell(ce and ce.iv):>7} {cell(cd):>7} "
                f"{cell(ce and ce.last_price):>9} | {k!s:^9} | "
                f"{cell(pe and pe.last_price):<9} {cell(pdl):<7} "
                f"{cell(pe and pe.iv):<7} {cell(pe and pe.oi):<10}"
            )

    _run(go)


# ------------------------------------------------------------------ backfill


def _parse_day(s: str) -> date:
    return date.fromisoformat(s)


@app.command("backfill")
def backfill(
    symbol: Annotated[str, typer.Argument(help="Scrip code (NSE_2885) or trading symbol")],
    interval: CandleInterval,
    start: Annotated[str, typer.Argument(help="YYYY-MM-DD (IST, inclusive)")],
    end: Annotated[str, typer.Argument(help="YYYY-MM-DD (IST, inclusive)")],
) -> None:
    """Backfill historical candles into the Parquet store."""
    s_dt = ist_combine(_parse_day(start), time(0, 0))
    e_dt = ist_combine(_parse_day(end) + timedelta(days=1), time(0, 0))  # API end is exclusive

    async def go(c: Container) -> None:
        if ScripRef.looks_like_code(symbol):
            ref = ScripRef.parse(symbol)
        else:
            matches = await PostgresInstrumentRepository(c.sessions).find_by_symbol(symbol)
            if len(matches) != 1:
                opts = ", ".join(f"{m.feed_segment}_{m.security_id}" for m in matches) or "none"
                raise ValueError(
                    f"'{symbol}' matched {len(matches)} instruments ({opts}); "
                    "pass a scrip code instead"
                )
            m = matches[0]
            ref = ScripRef.parse(f"{m.feed_segment}_{m.security_id}")
        bf = HistoryBackfiller(c.client, CandleStore(c.settings.data_dir))
        counts = await bf.backfill([ref], interval, s_dt, e_dt)
        for code, n in counts.items():
            typer.echo(f"{code}: {n} candles stored")

    _run(go)


if __name__ == "__main__":
    app()
