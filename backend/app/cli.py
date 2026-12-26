"""IndAlgo CLI (Typer). Phase 1: read-only broker commands. Never places orders."""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable, Coroutine
from datetime import date, datetime, time, timedelta
from decimal import Decimal
from pathlib import Path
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
feed_app = typer.Typer(no_args_is_help=True, help="Live price feed (read-only)")
app.add_typer(feed_app, name="feed")

LIVE_CHECK_DIR = "live_check"


def _run[T](fn: Callable[[Container], Awaitable[T]], *, log_level: str | None = None) -> T:
    settings = get_settings()
    configure_logging(log_level or settings.log_level, json=False)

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


def _read_env(path: Path) -> dict[str, str]:
    lines = path.read_text().splitlines() if path.exists() else []
    return {
        ln.split("=", 1)[0]: ln.split("=", 1)[1]
        for ln in lines
        if "=" in ln and not ln.startswith("#")
    }


def _update_env(path: Path, values: dict[str, str]) -> None:
    """Replace or append KEY=value lines; every other line is kept as is."""
    lines = path.read_text().splitlines() if path.exists() else []
    out, seen = [], set()
    for ln in lines:
        key = ln.split("=", 1)[0] if "=" in ln and not ln.startswith("#") else None
        if key in values:
            out.append(f"{key}={values[key]}")
            seen.add(key)
        else:
            out.append(ln)
    out += [f"{k}={v}" for k, v in values.items() if k not in seen]
    path.write_text("\n".join(out) + "\n")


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


# ------------------------------------------------------------------ feed


@feed_app.command("watch")
def feed_watch(
    codes: Annotated[list[str], typer.Argument(help="e.g. NIDX:40000001 NFO:59306 MCX:578779")],
    minutes: Annotated[float, typer.Option(help="How long to run")] = 30.0,
    mode: Annotated[str, typer.Option(help="ltp | quote | full")] = "full",
    show_ticks: Annotated[bool, typer.Option(help="Print every tick")] = False,
) -> None:
    """Stream live ticks, build candles and store them under data/live_check (pure live, no
    REST gap-fill) so `feed compare` can check them against REST history."""
    import time as _time

    from app.marketdata.history import CandleStore
    from app.marketdata.service import MarketDataService
    from app.marketdata.ticks import FeedMode

    refs = [ScripRef.parse(c) for c in codes]
    fmode = FeedMode(mode)

    async def go(c: Container) -> None:
        md = MarketDataService(
            settings=c.settings,
            client=c.client,
            token_provider=c.tokens.get_token,
            on_auth_failure=c.tokens.handle_rejection,
            redis=None,
            store=CandleStore(c.settings.data_dir / LIVE_CHECK_DIR),
            enable_order_feed=False,
            gap_fill=False,
        )

        def on_bar(b: Any) -> None:
            typer.echo(
                f"BAR {b.interval.value:9s} {b.ref.ws:16s} {to_ist(b.start):%H:%M} "
                f"O={b.open} H={b.high} L={b.low} C={b.close} V={b.volume} ticks={b.ticks}"
            )

        md.add_bar_listener(on_bar)
        q = md.bus.subscribe("cli")
        await md.start()
        await md.watch("cli", refs, fmode)
        end = _time.monotonic() + minutes * 60
        last_report = _time.monotonic()
        counts: dict[str, int] = {}
        try:
            while _time.monotonic() < end:
                try:
                    t = await asyncio.wait_for(q.get(), 1.0)
                except TimeoutError:
                    t = None
                if t is not None:
                    counts[t.ref.ws] = counts.get(t.ref.ws, 0) + 1
                    if show_ticks:
                        typer.echo(
                            f"tick {t.ref.ws:16s} {to_ist(t.ts):%H:%M:%S} ltp={t.ltp} "
                            f"vol={t.volume} exch_ts={t.ts_is_exchange}"
                        )
                if _time.monotonic() - last_report >= 30:
                    last_report = _time.monotonic()
                    st = md.health.evaluate(
                        md.clock.now(), [x.conn_id for x in md.pool.connections]
                    )
                    typer.echo(
                        f"-- feed={st['overall']} ticks={counts} late={md.builder.late_ticks}"
                    )
        finally:
            await md.stop()
        typer.echo(f"done: ticks={counts} bars_written={md.persister.written}")

    _run(go)


@feed_app.command("compare")
def feed_compare(
    code: Annotated[str, typer.Argument(help="Scrip code, e.g. NIDX:40000001")],
    interval: CandleInterval,
    day: Annotated[str, typer.Argument(help="YYYY-MM-DD (IST)")],
    tolerance_pct: Annotated[float, typer.Option(help="OHLC tolerance, % of price")] = 0.05,
) -> None:
    """Compare live-built candles (data/live_check) against REST historical candles."""
    from app.marketdata.history import CandleStore

    ref = ScripRef.parse(code)
    d = _parse_day(day)

    async def go(c: Container) -> None:
        live = {
            int(x.ts.timestamp()): x
            for x in CandleStore(c.settings.data_dir / LIVE_CHECK_DIR).read(ref, interval, d, d)
        }
        if not live:
            raise ValueError(f"no live candles stored for {ref.ws} {interval.value} on {d}")
        res = await c.client.get_historical(
            [ref], interval, ist_combine(d, time(0, 0)), ist_combine(d + timedelta(days=1), time(0))
        )
        series = res.data.get(ref.rest)
        rest = {x.ts: x for x in ((series.candles if series else None) or [])}
        keys = sorted(set(live) & set(rest))
        if len(keys) > 2:
            keys = keys[1:-1]  # first bar may be partial (joined mid-bar); last may be in progress
        tol = Decimal(str(tolerance_pct)) / 100
        bad = 0
        max_rel = Decimal(0)
        for k in keys:
            lv, rv = live[k], rest[k]
            pairs = [
                ("O", lv.open, rv.o),
                ("H", lv.high, rv.h),
                ("L", lv.low, rv.l),
                ("C", lv.close, rv.c),
            ]
            diffs = []
            for name, a, b in pairs:
                rel = abs(a - b) / b if b else Decimal(0)
                max_rel = max(max_rel, rel)
                if rel > tol:
                    diffs.append(f"{name} live={a} rest={b}")
            if diffs:
                bad += 1
                typer.secho(f"{to_ist(lv.ts):%H:%M} " + "; ".join(diffs), fg=typer.colors.YELLOW)
        live_only = sorted(set(live) - set(rest))
        rest_only = [k for k in sorted(set(rest) - set(live)) if min(live) <= k <= max(live)]
        typer.echo(
            f"{ref.ws} {interval.value} {d}: compared={len(keys)} mismatched={bad} "
            f"max_diff={float(max_rel) * 100:.4f}% live_only={len(live_only)} "
            f"rest_only_in_window={len(rest_only)}"
        )
        ok = bad == 0 and len(keys) > 0
        typer.secho("PASS" if ok else "FAIL", fg=typer.colors.GREEN if ok else typer.colors.RED)
        if not ok:
            raise typer.Exit(1)

    _run(go)


# ------------------------------------------------------------------ paper


paper_app = typer.Typer(no_args_is_help=True, help="Paper trading (never touches the broker)")
app.add_typer(paper_app, name="paper")


def _load_spec(template: str | None, spec_file: str | None, lots: int | None) -> Any:
    from pathlib import Path

    from app.strategy.schema import StrategySpec
    from app.strategy.templates import TEMPLATES, template_spec

    if (template is None) == (spec_file is None):
        raise ValueError("pass exactly one of --template or --spec-file")
    if template is not None:
        if template not in TEMPLATES:
            raise ValueError(f"unknown template {template!r}; one of: {', '.join(TEMPLATES)}")
        spec = template_spec(template)
    else:
        assert spec_file is not None
        spec = StrategySpec.model_validate_json(Path(spec_file).read_text())
    return spec.model_copy(update={"lots": lots}) if lots else spec


@paper_app.command("replay")
def paper_replay(
    day: Annotated[str, typer.Argument(help="Session to replay, YYYY-MM-DD (IST)")],
    template: Annotated[str | None, typer.Option(help="Template id")] = None,
    spec_file: Annotated[str | None, typer.Option(help="Strategy spec JSON file")] = None,
    lots: Annotated[int | None, typer.Option(help="Override the strategy's lots")] = None,
    restart_at: Annotated[
        str | None, typer.Option(help="Simulate a worker crash/restart at HH:MM")
    ] = None,
    refresh: Annotated[bool, typer.Option(help="Re-download candles even if stored")] = False,
    slippage_ticks: Annotated[int, typer.Option(help="MARKET fill slippage")] = 1,
    verbose: Annotated[bool, typer.Option(help="Log every order and state transition")] = False,
    risk: Annotated[
        bool, typer.Option(help="Apply the risk limits (daily-loss kill, lot caps, sizing)")
    ] = False,
    daily_loss: Annotated[
        float | None,
        typer.Option(help="With --risk: daily loss limit in ₹ (account and deployment)"),
    ] = None,
) -> None:
    """Replay a recorded session through the paper stack (runtime → OMS → risk → PaperBroker).
    Uses stored 1-minute candles, backfilling from REST historical (read-only) when missing."""
    from app.broker.paper.fill_model import FillConfig
    from app.risk.limits import HardCaps, RiskLimits, clamp
    from app.strategy.paper_replay import CandleSource, PaperReplay

    d = _parse_day(day)
    spec = _load_spec(template, spec_file, lots)
    rs = time.fromisoformat(restart_at) if restart_at else None
    limits: RiskLimits | None = None
    if risk or daily_loss is not None:
        loss = {"account_daily_loss": daily_loss, "deployment_daily_loss": daily_loss}
        limits = RiskLimits.model_validate({k: v for k, v in loss.items() if v is not None})

    async def go(c: Container) -> None:
        store = CandleStore(c.settings.data_dir)
        candles = CandleSource(store, HistoryBackfiller(c.client, store), refresh=refresh)
        replay = PaperReplay(
            spec,
            d,
            contracts=PostgresInstrumentRepository(c.sessions),
            candles=candles,
            fill=FillConfig(slippage_ticks=slippage_ticks),
            hard_max_lots_per_order=c.settings.hard_max_lots_per_order,
            limits=clamp(limits, HardCaps.from_settings(c.settings))[0] if limits else None,
        )
        res = await replay.run(restart_at=rs)
        _print_replay(res)

    _run(go, log_level=None if verbose else "WARNING")


def _hms(dt: datetime | None) -> str:
    return "—" if dt is None else f"{to_ist(dt):%H:%M:%S}"


def _print_replay(res: Any) -> None:
    from app.strategy.paper_replay import ReplayResult

    assert isinstance(res, ReplayResult)
    typer.secho(
        f"PAPER replay {res.spec.name} on {res.day} — signal {res.signal_ref.ws}, "
        f"ATM ref {res.ref_price_ref.ws}, warm-up {res.warmup_minutes} min",
        bold=True,
    )
    if res.restart is not None:
        notes, report = res.restart
        state = "clean" if report.clean else f"{len(report.issues)} issue(s)"
        typer.echo(f"restart: reconcile {state}; recovery notes: {notes or 'none'}")
    total_net = total_gross = total_cost = Decimal(0)
    for t in res.trades:
        typer.echo(
            f"\n#{t.n} {t.direction or 'neutral'}  "
            f"{_hms(t.entry_at)} → {_hms(t.exit_at)}  exit: {t.exit_reason}"
        )
        for lg in t.legs:
            side = "BUY " if lg.side > 0 else "SELL"
            typer.echo(
                f"   {side} {lg.qty:>5} {lg.trading_symbol:<28} "
                f"in {lg.entry_price if lg.entry_price is not None else '—':>10}  "
                f"out {lg.exit_price if lg.exit_price is not None else '—':>10}  "
                f"{lg.exit_reason or ''}"
            )
        cost = t.entry_cost + t.exit_cost
        typer.echo(
            f"   gross {format_inr(t.gross)}  charges {format_inr(cost)}  net "
            + typer.style(
                format_inr(t.net), fg=typer.colors.GREEN if t.net >= 0 else typer.colors.RED
            )
        )
        total_net += t.net
        total_gross += t.gross
        total_cost += cost
    if not res.trades:
        typer.echo("no trades")
    for k in res.kills:
        if k.active:
            typer.secho(
                f"KILL {k.scope} at {_hms(k.at)} ({k.source}): {k.reason}", fg=typer.colors.RED
            )
    open_pos = {k: v for k, v in res.net_positions.items() if v}
    typer.echo(
        f"\nday: trades={len(res.trades)} orders={len(res.orders)} gross={format_inr(total_gross)} "
        f"charges={format_inr(total_cost)} net={format_inr(total_net)} final phase={res.phase}"
    )
    if open_pos:
        typer.secho(f"OPEN POSITIONS LEFT: {open_pos}", fg=typer.colors.RED)
        raise typer.Exit(1)


# ------------------------------------------------------------------ auth


auth_app = typer.Typer(no_args_is_help=True, help="Dashboard login")
app.add_typer(auth_app, name="auth")


@auth_app.command("setup")
def auth_setup(
    username: Annotated[str, typer.Option(prompt=True, help="Dashboard username")],
    env_file: Annotated[str, typer.Option(help="The .env to update")] = "../.env",
    rotate_secret: Annotated[bool, typer.Option(help="Replace an existing JWT_SECRET")] = False,
) -> None:
    """Set ADMIN_USERNAME, ADMIN_PASSWORD_HASH (argon2) and JWT_SECRET in .env. The password is
    read without echo and only its hash is written; nothing secret is printed."""
    import secrets

    from app.api.security import hash_password

    password = typer.prompt("Password", hide_input=True, confirmation_prompt=True)
    if len(password) < 10:
        typer.secho("use at least 10 characters", fg=typer.colors.RED)
        raise typer.Exit(1)
    path = Path(env_file)
    current = _read_env(path)
    # single quotes: the argon2 hash contains '$' (no variable expansion in dotenv/compose)
    values = {"ADMIN_USERNAME": username, "ADMIN_PASSWORD_HASH": f"'{hash_password(password)}'"}
    if rotate_secret or not current.get("JWT_SECRET", "").strip():
        values["JWT_SECRET"] = secrets.token_hex(32)
    _update_env(path, values)
    typer.echo(f"updated {', '.join(values)} in {path} (restart the API to apply)")


# ---------------------------------------------------------------- Phase 6: control surfaces

deploy_app = typer.Typer(no_args_is_help=True, help="Deployments (paper; live is UI-only)")
app.add_typer(deploy_app, name="deploy")
kill_app = typer.Typer(no_args_is_help=True, help="Kill switch")
app.add_typer(kill_app, name="kill")
alerts_app = typer.Typer(no_args_is_help=True, help="Stored alerts")
app.add_typer(alerts_app, name="alerts")
telegram_app = typer.Typer(no_args_is_help=True, help="Telegram bot setup")
app.add_typer(telegram_app, name="telegram")
mcp_app = typer.Typer(no_args_is_help=True, help="MCP server for Claude")
app.add_typer(mcp_app, name="mcp")


def _control[T](fn: Callable[[Any], Awaitable[T]]) -> T:
    """Run `fn(ApiState)`; control refusals print in red with exit code 1."""
    from app.api.deps import ApiState
    from app.control import ControlError
    from app.core.clock import SystemClock

    async def go(c: Container) -> T:
        st = ApiState.build(
            settings=c.settings,
            clock=SystemClock(),
            sessions=c.sessions,
            redis=c.redis,
            client=None,
            tokens=c.tokens,
        )
        try:
            return await fn(st)
        except ControlError as e:
            typer.secho(str(e), fg=typer.colors.RED, err=True)
            raise typer.Exit(1) from e

    return _run(go, log_level="WARNING")


@deploy_app.command("list")
def deploy_list() -> None:
    """Deployments with status and, if the worker runs, live phase and MTM."""
    from app import control

    async def go(st: Any) -> None:
        live = {d["id"]: d for d in ((await control.engine_state(st)) or {}).get("deployments", [])}
        names = {x.id: x.name for x in await st.strategies.list_strategies()}
        for d in await st.strategies.deployments():
            lv = live.get(d.id, {})
            extra = f"  {lv['phase']:<14} MTM {format_inr(Decimal(lv['mtm']))}" if lv else ""
            typer.echo(
                f"{d.id}  {d.mode.value:<5} {d.status.value:<8} v{d.strategy_version:<3} "
                f"{names.get(d.strategy_id, '?')}{extra}"
            )

    _control(go)


def _action(ref: str, action: str) -> None:
    from app import control

    async def go(st: Any) -> None:
        d = await control.deployment_action(st, ref, action)
        typer.echo(f"{action}: {d.id}")

    _control(go)


@deploy_app.command("start")
def deploy_start(dep: Annotated[str, typer.Argument(help="Deployment id or unique part")]) -> None:
    """Start a (paper) deployment."""
    _action(dep, "start")


@deploy_app.command("pause")
def deploy_pause(dep: Annotated[str, typer.Argument(help="Deployment id or unique part")]) -> None:
    """Pause: no new entries; open positions keep their exits."""
    _action(dep, "pause")


@deploy_app.command("resume")
def deploy_resume(dep: Annotated[str, typer.Argument(help="Deployment id or unique part")]) -> None:
    _action(dep, "resume")


@deploy_app.command("stop")
def deploy_stop(dep: Annotated[str, typer.Argument(help="Deployment id or unique part")]) -> None:
    """Stop: squares off open legs first, then stops."""
    if not typer.confirm(f"Square off and stop {dep}?"):
        raise typer.Exit(1)
    _action(dep, "stop")


@deploy_app.command("unhalt")
def deploy_unhalt(dep: Annotated[str, typer.Argument(help="Deployment id or unique part")]) -> None:
    """Un-halt a flat, halted deployment (refused while the kill switch is active)."""
    _action(dep, "unhalt")


@kill_app.command("now")
def kill_now(
    reason: Annotated[str, typer.Option(help="Why")] = "manual kill from the CLI",
    scope: Annotated[str, typer.Option(help="account or a deployment id")] = "account",
) -> None:
    """Trigger the kill switch (typed confirmation)."""
    from app import control

    if typer.prompt("Type KILL to confirm") != "KILL":
        raise typer.Exit(1)

    async def go(st: Any) -> None:
        out = await control.kill(st, reason, scope=scope)
        if out.queued:
            typer.secho("worker DOWN: kill stored, it will start killed", fg=typer.colors.YELLOW)
        else:
            typer.secho(f"kill switch triggered ({scope})", fg=typer.colors.RED)

    _control(go)


@kill_app.command("reset")
def kill_reset(
    reason: Annotated[str, typer.Option(help="Why")] = "manual reset from the CLI",
    scope: Annotated[str, typer.Option(help="account or a deployment id")] = "account",
) -> None:
    """Reset the kill switch (typed confirmation). Halted deployments stay halted."""
    from app import control

    if typer.prompt("Type RESET to confirm") != "RESET":
        raise typer.Exit(1)

    async def go(st: Any) -> None:
        done = await control.kill_reset(st, reason, scope=scope)
        typer.echo("reset" if done else "nothing to reset")

    _control(go)


@app.command("reconcile")
def reconcile() -> None:
    """Ask the worker to reconcile orders/positions now (never places orders)."""
    from app import control

    async def go(st: Any) -> None:
        r = await control.reconcile(st)
        typer.echo("clean" if r["clean"] else "ISSUES:")
        for i in r["issues"]:
            typer.secho(f"  {i}", fg=typer.colors.YELLOW)

    _control(go)


@alerts_app.command("list")
def alerts_list(
    limit: Annotated[int, typer.Option(help="How many")] = 30,
    category: Annotated[
        str | None, typer.Option(help="critical|fill|exit|deployment|report|info")
    ] = None,
) -> None:
    from app.notify.store import AlertStore

    async def go(c: Container) -> None:
        for a in reversed(await AlertStore(c.sessions).recent(limit, category=category)):
            sent = "sent" if a.sent_at else ("FAILED" if a.send_error else "stored")
            typer.echo(f"{_fmt_dt(a.at)}  {a.level:<8} {a.category:<10} {sent:<6} {a.title}")

    _run(go, log_level="WARNING")


@alerts_app.command("test")
def alerts_test() -> None:
    """Queue a test alert (stored, and sent to Telegram if the notifier runs with a bot)."""
    from app.notify.outbox import Outbox

    async def go(c: Container) -> None:
        await Outbox(c.redis).alert("info", "Test message from the IndAlgo CLI ✅")
        typer.echo("queued")

    _run(go, log_level="WARNING")


@telegram_app.command("setup")
def telegram_setup(
    env_file: Annotated[str, typer.Option(help="The .env to update")] = "../.env",
) -> None:
    """Store the bot token (hidden input, never printed) and allowed chat ids in .env."""
    token = typer.prompt("Bot token from @BotFather", hide_input=True).strip()
    if ":" not in token:
        typer.secho("that doesn't look like a bot token (123456:ABC…)", fg=typer.colors.RED)
        raise typer.Exit(1)
    chats = typer.prompt("Allowed chat ids (comma-separated; blank = set later)", default="")
    values = {"TELEGRAM_BOT_TOKEN": token}
    if chats.strip():
        values["TELEGRAM_ALLOWED_CHAT_IDS"] = chats.replace(" ", "")
    _update_env(Path(env_file), values)
    typer.echo(f"updated {', '.join(values)} in {env_file} (restart the notifier to apply)")


@telegram_app.command("whoami")
def telegram_whoami() -> None:
    """List chats that recently messaged the bot, to find your chat id. Stop the notifier first
    (Telegram allows one poller). Send any message to the bot, then run this."""
    import httpx

    token = get_settings().telegram_bot_token.get_secret_value()
    if not token:
        typer.secho(
            "TELEGRAM_BOT_TOKEN is empty: run `indalgo telegram setup`", fg=typer.colors.RED
        )
        raise typer.Exit(1)
    try:
        r = httpx.get(f"https://api.telegram.org/bot{token}/getUpdates", timeout=15)
        data = r.json()
    except Exception as e:  # never echo the URL: it carries the token
        typer.secho(f"request failed: {type(e).__name__}", fg=typer.colors.RED)
        raise typer.Exit(2) from e
    if not data.get("ok"):
        typer.secho(f"Telegram said: {data.get('description', 'error')}", fg=typer.colors.RED)
        raise typer.Exit(2)
    seen: dict[int, str] = {}
    for u in data.get("result", []):
        chat = (u.get("message") or u.get("edited_message") or {}).get("chat") or {}
        if "id" in chat:
            who = chat.get("username") or chat.get("title") or chat.get("first_name") or ""
            seen[int(chat["id"])] = f"{chat.get('type', '?')} {who}"
    if not seen:
        typer.echo("no messages yet: send /start to your bot, then run this again")
    for cid, who in seen.items():
        typer.echo(f"{cid}  {who}")


@mcp_app.command("key")
def mcp_key(
    env_file: Annotated[str, typer.Option(help="The .env to update")] = "../.env",
    rotate: Annotated[bool, typer.Option(help="Replace an existing key")] = False,
) -> None:
    """Create MCP_API_KEY in .env (not printed; read it from .env when adding the server)."""
    import secrets

    path = Path(env_file)
    if _read_env(path).get("MCP_API_KEY", "").strip() and not rotate:
        typer.echo("MCP_API_KEY already set (use --rotate to replace it)")
        return
    _update_env(path, {"MCP_API_KEY": secrets.token_urlsafe(32)})
    typer.echo(f"MCP_API_KEY written to {path} (restart the API to apply)")


if __name__ == "__main__":
    app()
