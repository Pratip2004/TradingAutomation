# CLAUDE.md — IndAlgo: Automated Trading Platform on INDstocks (INDmoney) API

> This file is the source of truth for building this project with Claude Code.
> Read it fully before writing code. When something here conflicts with the live
> INDstocks docs, **the docs win**: update this file and flag the change to the user.

---

## 0. Project in one paragraph

IndAlgo is a single-user, self-hosted platform for automating Pratip's own rule-based trading strategies on the **INDstocks Trading API v1** (INDmoney's broker API, Indian markets only). Strategies are built in a **no-code UI strategy builder**, modelled on the user's existing backtesting engine and on tools like AlgoTest. They run through a **paper → live** lifecycle on one code path, behind **hard-coded risk guardrails**. The platform covers **index options (NIFTY/BANKNIFTY and others), stock/index futures, and MCX commodities (e.g. GOLDM)**. It supports intraday, positional, option-selling/spread and option-buying styles. Monitoring and control happen through a **React + Ant Design dashboard**, **Telegram**, a **FastMCP server**, and **CLI/logs**. Backtesting is **optional**: the UI can send a strategy to the user's separate backtesting server when that server is up.

---

## 1. Non-negotiable rules (read before every task)

1. **There is no sandbox.** Every INDstocks call hits the user's live account. Do not call any order endpoint (`/order*`, `/smart/order*`) from tests, scripts or dev runs unless the user explicitly asks in that session. All tests use mocks or recorded fixtures.
2. **Live trading needs two switches:** the env flag `LIVE_TRADING_ENABLED=true` *and* the deployment's mode set to `LIVE` in the UI, confirmed with a typed confirmation. The default everywhere is `PAPER`.
3. **Paper and live share one code path.** Strategy → Risk → OMS → `BrokerAdapter`. The only difference is the adapter (`PaperBroker` vs `IndstocksBroker`). Never write "paper-only" shortcuts in strategy or risk code.
4. **Every order passes the Risk Manager.** No code path may call `BrokerAdapter.place_order` directly. Enforce this structurally: only `oms.OrderManager` holds the adapter.
5. **Never blindly retry an order placement.** On timeout, 5xx or 512, reconcile first. Look up by our client tag in `remarks`, then the order book. A 512 carrying an `order_id` means the order *was* saved.
6. **Global order-rate ceiling: 8 orders/sec across place + modify + cancel.** This stays below SEBI's 10 OPS retail threshold, which counts all three. It is a hard token bucket in the OMS, separate from per-endpoint API limiters.
7. **Kill switch beats everything.** Once triggered (manually, on daily loss, or on a fault), no new entries are allowed. Open orders are cancelled and positions squared off according to the kill policy. The kill state persists across restarts until manually reset.
8. **Secrets never touch git, logs, the UI or MCP output.** That covers MPIN, the TOTP secret, the API key and access tokens. Mask them in logs (`****last4`).
9. **All timestamps are timezone-aware.** Store UTC; display and schedule in `Asia/Kolkata`. Never use naive `datetime`.
10. **Don't hardcode market facts** such as lot sizes, freeze quantities, tick sizes, expiry weekdays or security IDs. Always derive them from the instruments master or the contracts/expiries endpoints.
11. **Money is `Decimal`** in the domain and storage layers (`NUMERIC` in Postgres). Floats are only acceptable in indicator math and charts.
12. **The backtesting engine is reference-only.** Read it, don't import it. See §3.

---

## 2. User preferences for working in this repo

- Python is primary. The user is an experienced developer (FastAPI, async, LangGraph, pandas), so skip beginner explanations.
- Prefer **minimal targeted fixes** over rewrites when changing existing code.
- When showing changes, prefer **complete file output** over diffs.
- For any architectural decision not covered here, **ask structured questions first** (grill-me style) before implementing.
- Build in the phases in §15. Finish a phase's acceptance criteria before moving on.

---

## 3. Reference sources

| Source | Use |
|---|---|
| https://api-docs.indstocks.com/introduction/ | Official docs home |
| https://api-docs.indstocks.com/llms-full.txt | **Full docs as one markdown file.** Fetch it when implementing any endpoint and check field names against it. |
| https://api-docs.indstocks.com/changelog/ | Check before each phase. The API is young and changes. |
| https://api-docs.indstocks.com/errors/ | Error catalog |
| https://api-docs.indstocks.com/glossary/ | Constants, ID prefixes, session times |
| `/root/pratip/BacktestingEngine` | The user's own backtesting engine. **Reference only, not a dependency.** |

### How to use the backtesting engine at `/root/pratip/BacktestingEngine`
Before Phase 3 (strategy schema + builder UI), **read this repo** and write a short note at `docs/backtest-engine-notes.md` covering:
- how it represents a strategy (schema, file or DB format, field names)
- its condition/indicator vocabulary, options-leg model, exit rules and re-entry logic
- its UI flow for building a strategy, if it has one
- its HTTP API: base URL, health endpoint, submit-backtest endpoint, result shape

Then:
- Design IndAlgo's strategy JSON (§7) to be **as close to the engine's model as practical**, so translation is trivial.
- Implement `backend/app/backtest_bridge/` as a thin HTTP client plus a `translator.py` (IndAlgo spec → engine spec).
- Do **not** import engine code, share its DB, or modify anything in that directory.
- If the engine's model is unclear or conflicts with §7, stop and ask the user.

---

## 4. Tech stack

**Backend**
- Python 3.12, `uv` for env and deps, `ruff` (lint + format), `mypy --strict` on `app/`, `pytest` + `pytest-asyncio`
- FastAPI + Uvicorn; Pydantic v2 + pydantic-settings
- `httpx.AsyncClient` (HTTP/2 off unless verified), `websockets` for the broker feeds
- PostgreSQL 16 via SQLAlchemy 2.0 async + asyncpg; Alembic migrations
- Redis for live state (latest ticks, positions cache, pub/sub to UI, rate-limit buckets, kill flag mirror)
- Parquet + DuckDB for candle history (partitioned `exchange/symbol/interval/date`)
- APScheduler (AsyncIO scheduler, `Asia/Kolkata`) for daily jobs
- `pyotp` for TOTP; `structlog` for JSON logs
- Indicators: `pandas` + `numpy`, own implementations, or `pandas-ta` if it's maintained and passes tests. Greeks/IV: use the API's option-chain values first; `py_vollib` as fallback.
- Telegram: `python-telegram-bot` v21+ (async)
- MCP: `fastmcp`

**Frontend**
- React 18 + TypeScript + Vite
- Ant Design v5 + Tailwind CSS (Tailwind preflight disabled or scoped so it doesn't fight AntD). Light mode.
- TanStack Query for server state; Zustand for small UI state
- `lightweight-charts` for price charts; `@ant-design/plots` (or Recharts) for P&L/equity curves
- React Router; `react-hook-form` is **not** used. Use AntD `Form`.
- Live updates over a WebSocket from our backend (`/ws/stream`)

**Infra**
- Docker Compose: `api`, `worker` (trading runtime), `postgres`, `redis`, `web`
- v1 runs on the user's **local machine with a static IP** (whitelisted in the INDstocks dashboard). Prod hosting comes later (VM with a static public IP). Keep everything env-driven so moving hosts is config-only.

---

## 5. Repository layout

```
indalgo/
├── CLAUDE.md
├── docker-compose.yml
├── .env.example                 # every env var, no real values
├── docs/
│   ├── backtest-engine-notes.md # written in Phase 3 (see §3)
│   ├── api-gotchas.md           # running list of INDstocks quirks found in practice
│   └── runbook.md               # daily ops, token issues, kill switch, IP change
├── backend/
│   ├── pyproject.toml
│   ├── alembic/
│   ├── app/
│   │   ├── main.py              # FastAPI app factory (API process)
│   │   ├── worker.py            # trading runtime entrypoint (separate process)
│   │   ├── config.py            # pydantic-settings
│   │   ├── core/                # logging, clock (IST), errors, ids, decimal utils
│   │   ├── broker/
│   │   │   ├── base.py          # BrokerAdapter protocol + domain models
│   │   │   ├── indstocks/
│   │   │   │   ├── client.py    # raw async REST client (1:1 with endpoints)
│   │   │   │   ├── auth.py      # TokenManager (TOTP generation, lockout guards)
│   │   │   │   ├── ratelimit.py # per-category token buckets
│   │   │   │   ├── ws_prices.py # price feed (ltp/quote/depth/full)
│   │   │   │   ├── ws_orders.py # order-update feed
│   │   │   │   ├── mappers.py   # API JSON ⇄ domain models
│   │   │   │   └── adapter.py   # IndstocksBroker(BrokerAdapter)
│   │   │   └── paper/
│   │   │       ├── adapter.py   # PaperBroker(BrokerAdapter)
│   │   │       ├── fill_model.py
│   │   │       └── charges.py   # brokerage, STT, exch, GST, stamp, SEBI fees
│   │   ├── instruments/         # master download, cache, resolver (ATM±n, premium, delta)
│   │   ├── marketdata/          # tick bus, candle builder, history backfill, option chain
│   │   ├── indicators/          # pure functions, vectorised + incremental
│   │   ├── strategy/
│   │   │   ├── schema.py        # Pydantic models for strategy JSON (§7)
│   │   │   ├── compiler.py      # JSON → executable condition graph
│   │   │   ├── conditions.py    # indicator / price-action / time evaluators
│   │   │   ├── legs.py          # options leg builder + strike selection
│   │   │   ├── runtime.py       # per-deployment state machine
│   │   │   └── registry.py
│   │   ├── risk/                # RiskManager, limits, kill switch
│   │   ├── oms/                 # OrderManager, order state machine, reconciler
│   │   ├── portfolio/           # positions, MTM, P&L, funds sync
│   │   ├── scheduler/           # daily jobs (token, instruments, square-off, reports)
│   │   ├── backtest_bridge/     # client + translator for the external engine
│   │   ├── notify/telegram/     # alerts + commands
│   │   ├── mcp/                 # FastMCP server
│   │   ├── api/                 # FastAPI routers + /ws/stream
│   │   ├── db/                  # SQLAlchemy models, repositories
│   │   └── cli.py               # Typer CLI
│   └── tests/
│       ├── fixtures/indstocks/  # recorded/sanitised JSON responses + WS frames
│       ├── unit/
│       └── integration/         # against mocks, never live orders
└── frontend/
    ├── package.json
    └── src/
        ├── app/                 # router, providers, AntD ConfigProvider theme
        ├── api/                 # typed client + query hooks
        ├── components/shared/   # SectionCard, PageTitle, StatTile, PnLText, QueryBoundary
        ├── features/
        │   ├── dashboard/
        │   ├── strategies/      # list, builder (stepper), detail
        │   ├── positions/
        │   ├── orders/
        │   ├── option-chain/
        │   ├── risk/
        │   ├── backtest/
        │   └── settings/
        └── lib/                 # ws client, formatters (₹, IST time), types
```

The **API process** and **worker process** are separate. The worker owns broker WebSockets, strategy runtimes and the OMS. The API reads from DB/Redis and sends commands to the worker over a Redis command channel (`cmd:*`) with request/response correlation IDs. A crash or restart of the API must never interrupt trading.

---

## 6. Architecture & components

```
TokenManager ──► IndstocksClient ──► InstrumentsService
                    │                     │
             ws_prices / ws_orders        ▼
                    │              StrikeResolver / ContractResolver
                    ▼
               TickBus (Redis pub/sub + in-proc) ──► CandleBuilder (1m→Nm)
                    │                                     │
                    ▼                                     ▼
            StrategyRuntime(s) ── signals ──► RiskManager ──► OrderManager ──► BrokerAdapter
                    ▲                                            │      (Paper | Indstocks)
                    │                                            ▼
                    └───────────── fills / order events ◄── ws_orders + Reconciler
                                                                 │
                                    Portfolio (positions, MTM) ◄─┘
                                                                 │
                       API /ws/stream ◄── Redis ──► Telegram / MCP / CLI
```

### 6.1 TokenManager (`broker/indstocks/auth.py`)
- Generates the token via `POST https://api.indmoney.com/generate/token`, with header `x-api-key: <CLIENT_ID>` and body `{"mpin": ..., "totp": pyotp.TOTP(secret).now()}`. Response: `{"token", "expires_in"}`, where `expires_in` is an **absolute Unix timestamp**.
- Tokens **expire at 07:00 IST** daily (a token generated before 03:00 IST expires 07:00 the *same* day). One token is shared by the Indian and Global APIs. Scheduled regeneration runs at **07:05 IST**, plus on-demand at worker startup if the stored token is missing or expired.
- Guards:
  - at most 1 generation per 60s (API limit)
  - wait for a fresh TOTP window if fewer than 5s remain in the current one
  - on a TOTP rejection, retry **once** in the next window, then stop and alert. 5 bad TOTPs locks the account for 15 min; 3 lockouts in an hour means a 1-hour lock.
  - never loop
- **Only one token is valid at a time.** Generating a new one invalidates the old one, including any token the user copied from the dashboard. Warn in the UI before a manual "Regenerate".
- Any `TokenException` (403) → regenerate once (subject to guards) → if it still fails, **pause all strategies** and alert. This is not a kill: positions are left alone, but no new orders go out.
- Store the current token encrypted at rest (Fernet key from env) in Postgres plus a Redis mirror.
- The API header is `Authorization: <token>` (**no** `Bearer` prefix).

### 6.2 IndstocksClient (`broker/indstocks/client.py`)
- Thin 1:1 wrapper, one method per endpoint (§13), returning typed Pydantic models.
- Base URL `https://api.indstocks.com`.
- Per-category token buckets (§13.3). On 429 → exponential backoff with jitter. **Never retry order writes automatically**; hand them back to the OMS for reconciliation.
- Parse the standard error envelope `{"status":"error","message","error_type"}` (docs 2026-12: key is `error_type`; `error_code` only appears in per-item `errors` maps) plus the alternative shapes (token generation, option chain, contracts, 429 `{"error"}`, `/margin` 499) into a typed `IndstocksError` hierarchy: `TokenError`, `ValidationError`, `RateLimitError`, `ServerError(order_id: str | None)`.
- Log every request/response at DEBUG with secrets masked. Persist order writes and responses to the `broker_audit` table, since SEBI requires audit trails.

### 6.3 Instruments (`instruments/`)
- Daily at 08:00 IST plus at startup: download `GET /market/instruments?source=equity|fno|index|mcx` (CSV), normalise, and upsert into `instruments`. Keep the raw CSV in `data/instruments/YYYY-MM-DD/`.
- `TICK_SIZE` is in **paise**; convert. Lot size, freeze qty and expiry all come from here.
- Resolvers:
  - `ContractResolver`: underlying + expiry rule (`current_week`, `next_week`, `current_month`, `next_month`, `nth`) → expiry date. Uses `/market/instruments/expiries`, never weekday math.
  - `StrikeResolver`: ATM±n, closest premium to X, closest delta to D, or fixed strike, with CE/PE → `security_id`. ATM comes from the underlying LTP (spot or futures, configurable) rounded to the strike step derived from the chain. Premium/delta selection uses `GET /market/option-chain` (has OI, IV, Greeks).
- Three ID formats exist:
  - REST quotes use `SEGMENT_TOKEN` (e.g. `NSE_2885`)
  - WS uses `SEGMENT:TOKEN` (e.g. `NSE:2885`)
  - orders use the bare `security_id`

  Centralise conversions in `instruments/ids.py`. Never build these strings ad hoc.

### 6.4 Market data (`marketdata/`)
- `ws_prices`: `wss://ws-prices.indstocks.com/api/v1/ws/prices` (**verify the URL against the changelog**), with `Authorization` header on the handshake.
  - Subscribe: `{"action":"subscribe","mode":"ltp|quote|depth|full","instruments":["NFO:12345"]}`. `depth` needs an integer `level > 0` or it's **silently ignored**. Indices support only `ltp`/`quote`. Prefixes: `NSE: BSE: NFO: BFO: NIDX: BIDX: MCX:`.
  - Payload is **JSON inside a JSON string**: parse twice. In `full` mode, `ltt` is exchange time; the envelope `timestamp` is server send time. Use `ltt` for candles. Indices have no `full` mode, so their candles fall back to the server timestamp.
  - The envelope `instrument` is the **bare token with no segment** (`"2885"`). A connection must never hold two instruments with the same bare token (e.g. `NSE:500325` and `BSE:500325`); the pool shards them apart.
  - In `quote` mode, `close` is the **last traded price** (use `prev_close` for the previous close).
  - Verified 2026-12-20: a bad token fails the handshake with **HTTP 513**. There's no subscribe ack, and no heartbeats arrive while markets are closed; protocol ping/pong works.
  - Limits: max 3 connections per user, 3,000 instruments per connection. Use a connection pool that shards subscriptions and keep one slot spare. Ignore heartbeats; send a ping every 30s.
  - Auto-reconnect with backoff and resubscribe from a desired-subscriptions set. Emit `feed_stale` if no tick arrives for N seconds during market hours. Strategies must not enter on stale data.
- `CandleBuilder`: builds 1-minute candles from ticks (by `ltt`), aggregates to 3/5/15/30/60m etc., and persists closed candles to Parquet. At startup and for gaps, backfill from `GET /market/historical/{interval}`.
  - Max range per call: 1–30 minute intervals = 7 days; 60–240 minute = 15 days; day/week/month = 1 year.
  - Up to 5 scrip codes per call. Times are **epoch ms in, epoch seconds out**. Over-range requests silently return the max window, so chunk the requests yourself.
- Warm-up: each strategy declares the bars it needs (e.g. EMA200 on 15m → 200+ bars). The runtime backfills before arming.
- Expired contracts history: `GET /market/historical/expired/{interval}` (only for analytics; not needed live).

### 6.5 Strategy engine (`strategy/`)
- `schema.py`: the strategy JSON spec (§7), validated by Pydantic v2 with discriminated unions.
- `compiler.py`: turns the spec into an executable graph of condition evaluators and order intents. Validates timeframes, indicator params and instrument resolvability at save time, not at runtime.
- `runtime.py` holds one runtime per **deployment** (a strategy + params + mode + capital allocation). State machine:
  `IDLE → WAITING_ENTRY → ENTERING → IN_POSITION → EXITING → DONE | (re-entry → WAITING_ENTRY)`
  plus `PAUSED` and `HALTED` (kill).
- Runtime state (legs, entry prices, trailing levels, re-entry count, MTM high-water mark) is **persisted on every transition**, so a worker restart resumes correctly after reconciliation (§6.8).
- Evaluation is triggered by candle close (for bar-based conditions) and by ticks (for SL/target/trailing/MTM checks). Never evaluate entry on an unclosed bar unless the condition explicitly says `on: tick`.
- Trailing SL is implemented **in our runtime**. The INDstocks GTT `is_tsl` is accepted but ignored per the docs, so don't rely on it.
- Protective orders: for positional trades, optionally place SL legs at the broker using Smart Orders (GTT) so protection survives if our process dies. Make this configurable per strategy (`exit_execution: "engine" | "broker_gtt"`). GTT `EXPIRY` validity isn't available for commodities yet; fall back to the engine for MCX.

### 6.6 RiskManager (`risk/`): mandatory guardrails
Pre-trade checks, in order. Any failure → reject the intent, log, alert.
1. Kill switch not active; deployment not paused; market session open for that exchange; feed not stale.
2. **Daily loss limit**: realised + unrealised P&L for the day (account level and per deployment) vs limits. A breach **triggers the kill switch** for that scope.
3. **Per-trade risk / position sizing**: qty from the strategy's sizing rule (fixed lots, % of capital at risk given SL distance, or fixed premium), capped by max lots per order and freeze qty. If sizing produces 0 lots → reject.
4. **Max open positions** (account and per deployment) and **max open orders**.
5. **Margin check**: call `GET /margin` (segment, exchange, securityID, txnType, quantity, price, product) and compare with `GET /funds`. Require `available ≥ required × (1 + MARGIN_BUFFER_PCT)`. For multi-leg option selling, check the combined basket (hedge legs first, then short legs) and **always place buy (hedge) legs before sell legs**.
6. **Order value caps**: ₹1 cr per order for equity/derivatives, ₹3.5 cr for commodity; qty < freeze qty, otherwise use `slice_order` via smart orders or split ourselves.
7. **Price sanity**: limit price within X% of LTP and inside circuit limits; tick-size rounding.
8. **Orders/sec**: the global 8 OPS bucket (rule 6) plus max 25 modifications per order.

Kill-switch policies (configurable): `cancel_open_orders`, `square_off_all` (MARKET-converted-to-LIMIT with protection band, hedges closed last), `flatten_strategy_only`. Triggers: manual (UI / Telegram `/kill` / MCP / CLI), daily-loss breach, N consecutive order rejections, reconciliation mismatch that can't be resolved, token failure during an open intraday position (alert, then square off before cutoff via a retry ladder).

### 6.7 OrderManager / OMS (`oms/`)
- Internal order ID `io_<ulid>`. Send `remarks = "IA:<short-id>:<deployment-short>"` (≤100 chars; silently truncated beyond that) so every broker order maps back to us.
- Order state machine: map broker REST statuses (`QUEUED, O-PENDING, SL-PENDING, PROCESSING, ABORTED, INITIATED, SUCCESS, CANCELLED, MODIFIED, PENDING, EXPIRED, FAILED, REJECTED, PARTIALLY FILLED, PARTIALLY FILLED - CANCELLED, PARTIALLY FILLED - EXPIRED`) and WS codes (`R, P, S, F, C, RJ, PF, PFC`) to our enum: `NEW, SUBMITTED, OPEN, PARTIAL, FILLED, CANCELLED, REJECTED, EXPIRED, UNKNOWN`.
- Source of truth for fills: the **order-update WebSocket** `wss://ws-order-updates.indstocks.com/api/v1/ws/trades` (`{"action":"subscribe","mode":"order_update"}`, lowercase, case-sensitive). Frames are double-encoded; sequence by envelope `timestamp`. Fallback: poll `GET /order-book` every few seconds while any order is non-terminal, and `GET /trade-book?segment=` for fills.
- Order ID prefixes are `EQ-`, `DRV-`, `COM-`; `GTT-` IDs go only to `/smart/order/*`.
- **MARKET orders are converted to LIMIT with a protection band** by the broker and read back as LIMIT. Don't treat that as a mismatch.
- Unfilled LIMIT handling (configurable per strategy): chase to LTP ± n ticks up to K modifications, then convert to MARKET or cancel.
- Validity is `DAY` only (IOC is rejected). AMO via `is_amo=true`. Orders outside hours on MCX queue as `O-PENDING`.
- `algo_id`: send from config (`ALGO_ID_NSE=99999`, `ALGO_ID_BSE=9999999999999999`, `ALGO_ID_MCX=99999`, the documented generic defaults). If INDmoney later assigns a specific algo ID, it's a config change. **The docs are inconsistent on whether `algo_id` is mandatory on modify**, so always send it on modify too.

### 6.8 Reconciler
Runs at worker startup, every 60s during market hours, and after any ambiguous order error:
- Pull the order book, positions (`GET /portfolio/positions`), holdings and funds. Diff against our DB.
- Orders with our `IA:` remark unknown locally → adopt. Local orders missing at broker after T seconds → mark `UNKNOWN` → alert.
- Position qty mismatch per instrument → **pause affected deployments and alert**. Never auto-"fix" by placing orders.
- Manual positions (no `IA:` remark) are shown in the UI as `MANUAL` and never touched by strategies or the kill switch, unless the kill policy is `square_off_all` with "include manual" explicitly enabled.

### 6.9 PaperBroker (`broker/paper/`)
- Same `BrokerAdapter` interface. Uses **live market data** (read-only endpoints need no static IP, so paper mode works anywhere).
- Fill model: MARKET fills at best opposite price from depth if subscribed, else LTP ± configurable slippage ticks. LIMIT fills when LTP crosses (optionally requires trade-through by 1 tick). Partial fills are optional (off by default).
- Simulates the MARKET → LIMIT protection band, freeze qty, lot multiples, session cut-offs and broker rejections (insufficient margin, using the real `/margin` + a virtual funds balance).
- Charges: ₹10 flat brokerage per executed order + STT/CTT + exchange txn + SEBI fee + stamp duty + 18% GST. Keep the rates in `charges.py` as a dated table, flagged "verify annually".
- Emits the same order-event stream as live, so UI, Telegram and P&L behave identically.

### 6.10 Scheduler jobs (IST)
| Time | Job |
|---|---|
| 07:05 | Token regeneration |
| 08:00 | Instruments master refresh; expiries cache |
| 08:45 | Pre-market checks (token valid, static-IP order-path test **without placing an order**, i.e. a profile/funds call, feeds connect, kill flag state) → Telegram "ready/blocked" |
| 09:00 | MCX session open: arm MCX deployments |
| 09:15 | NSE open: arm NSE/NFO deployments |
| per strategy | Entry windows / time-based exits |
| 15:10 | **Default intraday square-off for NSE/NFO** (broker cutoff 15:20; stock-derivative expiry day 14:15, so use 14:05) |
| 15:35 | NSE EOD: snapshot positions, P&L report |
| MCX | Square-off 23:30 by default (broker cutoff 23:45, or **23:20 during US-DST season**, or **16:50 on days without an evening session**). Compute from the exchange calendar; never one fixed time. |
| 23:59 | EOD report (Telegram), daily P&L row, archive logs |

Holidays come from a maintained exchange-holiday table (seeded yearly; editable in Settings). If a holiday table entry is missing, the system logs a warning and relies on the API returning closed-market errors.

---

## 7. Strategy specification (JSON), built by the UI, run by the engine

Design goal: one JSON document fully describes a strategy, is versioned and immutable once deployed (edits create a new version), and maps cleanly onto the backtesting engine's model (§3). Draft shape below; **refine it after reading the engine**.

```jsonc
{
  "id": "stg_01J...", "version": 3, "name": "NIFTY 920 Short Straddle",
  "description": "...", "tags": ["options", "intraday", "selling"],
  "style": "intraday",                    // intraday | positional
  "underlying": {
    "symbol": "NIFTY", "exchange": "NSE", "segment": "INDEX",
    "price_source": "spot"                // spot | futures
  },
  "timeframe": "5minute",                 // base bar for conditions
  "schedule": {
    "days": ["MON","TUE","WED","THU","FRI"],
    "expiry_filter": "any",               // any | expiry_day_only | non_expiry
    "entry_window": {"start": "09:20", "end": "14:30"},
    "square_off_time": "15:10"            // intraday only; capped by broker cutoff
  },
  "entry": {
    "logic": "ALL",                       // ALL | ANY, nested groups allowed
    "conditions": [
      {"type": "time", "at": "09:20"},
      {"type": "indicator", "lhs": {"ind": "ema", "params": {"length": 20}, "tf": "5minute"},
       "op": "crosses_above", "rhs": {"ind": "ema", "params": {"length": 50}, "tf": "5minute"}},
      {"type": "price_action", "pattern": "orb_breakout", "params": {"range_minutes": 15, "side": "up"}},
      {"type": "group", "logic": "ANY", "conditions": [ ... ]}
    ]
  },
  "instruments": {                        // one of: option_legs | future | commodity_future | equity
    "kind": "option_legs",
    "legs": [
      {"id": "L1", "side": "SELL", "option_type": "CE",
       "expiry": "current_week",
       "strike": {"mode": "atm_offset", "offset": 0},   // atm_offset | premium_near | delta_near | fixed
       "lots": 1,
       "sl": {"type": "pct", "value": 25},               // pct | points | premium | none
       "target": {"type": "none"},
       "trail": {"type": "pct", "trigger": 10, "step": 5},
       "on_sl": "reenter_same"}                          // none | reenter_same | reenter_new_strike | exit_all
    ],
    "hedge_first": true
  },
  "exit": {
    "conditions": [ /* same grammar as entry, optional */ ],
    "mtm": {"sl": {"type": "amount", "value": 3000}, "target": {"type": "amount", "value": 5000},
            "trail": {"lock_at": 2000, "lock_profit": 1000, "step": 500}},
    "time_exit": "15:10"
  },
  "reentry": {"max": 2, "cooldown_minutes": 5},
  "sizing": {"mode": "fixed_lots", "lots": 1},          // fixed_lots | risk_pct | capital_pct
  "order_execution": {
    "entry_order": "LIMIT_CHASE",                       // MARKET | LIMIT | LIMIT_CHASE
    "chase": {"ticks": 2, "max_modifications": 5, "then": "MARKET"},
    "exit_execution": "engine"                          // engine | broker_gtt
  },
  "product": "INTRADAY"                                 // INTRADAY | MARGIN | CNC
}
```

**Condition vocabulary for v1**
- `time`: at, between, after N minutes from open, day of week, expiry day.
- `indicator`: EMA, SMA, WMA, VWAP, RSI, MACD (line/signal/hist), Supertrend, Bollinger Bands, ATR, ADX/DI, Stochastic, CCI, OBV, Pivot (classic/camarilla), previous day OHLC, IV/IV-rank (from chain), PCR (from chain), OI change.
  - Operators: `>`, `<`, `>=`, `<=`, `crosses_above`, `crosses_below`, `between`, `rising_for N`, `falling_for N`.
  - Operands: indicator, price field (open/high/low/close/ltp), constant, or `indicator × k`. Multi-timeframe is allowed per operand.
- `price_action`: ORB breakout/breakdown, PDH/PDL break, PDH/PDL sweep + reclaim (SFP), inside bar, engulfing, marubozu, doji, hammer/shooting star, gap up/down %, N-bar high/low break, W/M double bottom/top (parameterised swing detection, confirmed swings only, **no look-ahead**).
- `position` (exit only): leg P&L, MTM, time in trade.

**Instrument kinds**
- `option_legs`: 1–4 legs (straddle, strangle, iron condor, spreads, single buy). Per-leg + combined MTM rules.
- `future`: index/stock futures, direction from conditions (LONG/SHORT/BOTH), SL/target in points/%/ATR multiple; rollover rule for positional (N days before expiry).
- `commodity_future`: MCX (e.g. GOLDM, GOLDPETAL, CRUDEOIL), same as `future` plus MCX sessions/cutoffs; product `MARGIN` or `INTRADAY`.
- `equity`: kept in the schema for completeness; UI support can wait until after v1.

Indicators must be computed identically in live and in backtest-translation terms. Write golden tests that compare our indicator outputs against a reference (TA-Lib or a known dataset) to 1e-6.

---

## 8. Data model (Postgres, main tables)

`strategies` (id, name, latest_version) · `strategy_versions` (strategy_id, version, spec JSONB, created_at, immutable) · `deployments` (id, strategy_version_id, mode PAPER|LIVE, status, capital, risk_overrides JSONB, created_by, started_at, stopped_at) · `runtime_state` (deployment_id, state JSONB, updated_at) · `orders` (internal_id, broker_order_id, deployment_id, leg_id, security_id, exchange, segment, product, side, qty, price, order_type, status, remarks, timestamps, raw JSONB) · `order_events` (order_id, status, payload JSONB, ts) · `fills` · `positions_snapshots` · `daily_pnl` (date, deployment_id, realised, unrealised, charges) · `risk_limits` (scope, key, value) · `kill_events` · `instruments` · `broker_audit` (request/response for every write, 5-year retention) · `alerts` · `settings` · `tokens` (encrypted) · `exchange_holidays` · `backtest_requests` (spec snapshot, engine job id, status, result JSONB).

Paper and live records share tables, distinguished by `mode`. The UI must make the mode unmistakable everywhere (badge + colour).

---

## 9. Backend API (FastAPI) & live stream

REST (all under `/api`, JWT-protected, single user):
- `auth/login`, `auth/me`
- `broker/status` (token expiry, feeds health, static-IP check result, last reconcile), `broker/token/regenerate`
- `instruments/search`, `instruments/expiries`, `option-chain`
- `strategies` CRUD + `strategies/{id}/versions`, `strategies/validate` (compile without saving), `strategies/{id}/preview` (resolve today's strikes/qty/margin without ordering)
- `deployments` CRUD + `start | pause | resume | stop | promote-to-live` (typed confirmation)
- `positions`, `orders`, `trades`, `funds`, `pnl/daily`, `pnl/equity-curve`
- `risk/limits` GET/PUT, `risk/kill` POST (scope), `risk/kill/reset`
- `backtest/health` → proxies the engine health endpoint with a timeout (2s) and returns `{reachable, latency_ms, engine_version?}`
- `backtest/run` (translate + submit), `backtest/{id}` (status/result)
- `health` (our own liveness/readiness: DB, Redis, worker heartbeat, feeds)

WebSocket `/ws/stream`: server → UI events `tick`, `position`, `order`, `pnl`, `deployment_state`, `alert`, `feed_status`, `kill`. The UI subscribes per page; the backend throttles ticks to ≤4 updates/sec per instrument for the UI.

---

## 10. Frontend: pages & UX

Visual standard: a clean, professional **Ant Design admin** look similar to the user's Risk+ product. Light mode, zinc neutrals, generous whitespace, dense but readable tables. Follow the **admin-ui-patterns** conventions (if that skill is available in this environment, load it before writing any page):
- Tailwind first for layout/spacing; inline `style` only for specific hex colours or JetBrains Mono.
- Two page shapes: **Settings** (`max-w-4xl mx-auto px-4 py-8 space-y-6` with `SectionCard`s, danger zone last) and **Overview** (`padding: 24`, 4-column stat grid, then content).
- All text via AntD `Typography` (`Text`, `Title`), not raw divs.
- One file per page; private sub-components in the same file; shared ones (`SectionCard`, `PageTitle`, `StatTile`, `QueryBoundary`) in `components/shared/`.
- `Form layout="vertical"`, primary action bottom-left, `mb-0` on the last `Form.Item`.
- IDs, security IDs and order IDs in JetBrains Mono, `#3F3F46`, 12px.
- Typography scale: page title 18–22/600; section title 15/600; stat value 28/600; body 13; secondary 12 `#71717A`; tertiary 12 `#A1A1AA`.
- Domain additions: P&L green `#16A34A` / red `#DC2626` with sign and ₹ formatting (`₹1,23,456.78`, Indian grouping); a **mode badge** (PAPER = blue, LIVE = red, always visible in the header); market-status pill per exchange (Pre-open / Open / Closed / MCX evening).

**Pages**
1. **Dashboard** (overview): stat tiles (Day P&L, Realised, Unrealised, Margin used/available); a big **Kill switch** button (confirm modal); running deployments table (status, MTM, legs, next action); open positions; recent order events feed; feed and token health.
2. **Strategies**: list with search/tags; actions: New, Duplicate, Versions, Backtest, Deploy.
3. **Strategy Builder**: AntD `Steps` wizard, with a **live JSON preview drawer** and **validation on every step**:
   1. Basics (name, style, underlying, timeframe)
   2. Schedule (days, entry window, square-off, expiry filter)
   3. Entry conditions (visual nested AND/OR group editor; each row: type → indicator/pattern picker → params → operator → operand)
   4. Instruments (options leg builder table like AlgoTest: add leg, BUY/SELL, CE/PE, expiry, strike mode, lots, per-leg SL/TGT/trail/re-entry; or futures/MCX direction panel)
   5. Exits & risk (MTM SL/TGT/trail, exit conditions, re-entry, sizing)
   6. Execution (order type, chase, engine vs GTT exits, product)
   7. Review: human-readable summary, "Preview today" (resolved strikes, qty, estimated margin via `/margin`), then **Save** / **Backtest** / **Deploy to Paper**

   Templates: Short straddle, Short strangle, Iron condor, ORB futures, EMA crossover futures, MCX GOLDM trend.
4. **Strategy detail**: versions, deployments, trade log, equity curve, per-leg breakdown, runtime state viewer, logs.
5. **Positions** and **Orders & Trades**: filterable tables, row actions (exit position, cancel/modify order) with confirm modals.
6. **Option Chain**: underlying + expiry picker, strikes ± N, LTP/OI/ΔOI/IV/Greeks, PCR, click a strike to add it to a builder leg.
7. **Backtest**: runs list. The **Backtest** button is shown everywhere but **disabled with a tooltip when `/api/backtest/health` is unreachable** (polled every 30s, cached). Shows submitted spec, status and results from the engine.
8. **Risk** (settings shape): daily loss limits (account and default per deployment), max positions/orders, per-trade risk %, margin buffer %, kill policy, OPS cap (read-only display), consecutive-rejection threshold. Danger zone: Kill all / Reset kill.
9. **Settings** (settings shape): broker connection (client ID masked, token expiry, Regenerate with warning), static IP checklist (shows the current public IP vs configured whitelisted IP), Telegram (bot token masked, chat ID, test message), backtest engine URL + test, holidays editor, charges table.
10. **Logs / Audit**: alert history, kill events, broker audit (read-only).

UX rules: optimistic UI only for non-trading actions; anything that places, modifies or cancels orders shows a confirm modal with exact instrument, qty, price and mode. Empty states with a next action. Skeletons, not spinners, for tables. Toasts for order events. Responsive down to 1280px wide; a mobile layout is not required.

---

## 11. Telegram, MCP, CLI

**Telegram bot**: only responds to `TELEGRAM_ALLOWED_CHAT_IDS`.
- Alerts: token generated or failed, pre-market ready/blocked, entries/exits/fills, SL hits, rejections, risk breaches, kill, reconcile mismatch, feed stale, EOD report.
- Commands: `/status`, `/pnl`, `/positions`, `/orders`, `/deployments`, `/pause <id>`, `/resume <id>`, `/kill [all|<id>]` (asks for `/confirm <code>`), `/squareoff <id>` (confirm), `/token` (expiry only).

**FastMCP server** (`app/mcp/`, runs alongside the API, auth via a local API key):
- Read tools: `get_status`, `get_positions`, `get_orders`, `get_pnl`, `list_strategies`, `get_strategy`, `get_option_chain`, `get_quotes`, `get_candles`.
- Write tools: `validate_strategy`, `create_strategy_version`, `start_paper_deployment`, `pause_deployment`, `kill`.
- **No MCP tool can start a LIVE deployment or place a live order.** Promotion to live is UI-only.

**CLI** (`uv run indalgo ...`, Typer): `token generate|status`, `instruments refresh`, `backfill <symbol> <interval> <from> <to>`, `deploy list|start|pause|stop`, `kill`, `reconcile`, `paper replay <date>` (replay recorded ticks through a strategy for debugging).

---

## 12. Configuration (`.env.example`)

```
APP_ENV=local
LIVE_TRADING_ENABLED=false
TZ=Asia/Kolkata

INDSTOCKS_BASE_URL=https://api.indstocks.com
INDSTOCKS_TOKEN_URL=https://api.indmoney.com/generate/token
INDSTOCKS_WS_PRICES_URL=wss://ws-prices.indstocks.com/api/v1/ws/prices
INDSTOCKS_WS_ORDERS_URL=wss://ws-order-updates.indstocks.com/api/v1/ws/trades
INDSTOCKS_CLIENT_ID=
INDSTOCKS_MPIN=
INDSTOCKS_TOTP_SECRET=
ALGO_ID_NSE=99999
ALGO_ID_BSE=9999999999999999
ALGO_ID_MCX=99999
WHITELISTED_STATIC_IP=

DATABASE_URL=postgresql+asyncpg://indalgo:indalgo@localhost:5433/indalgo   # host ports 5433/6380: 5432/6379 are taken locally
REDIS_URL=redis://localhost:6380/0
DATA_DIR=./data
FERNET_KEY=

JWT_SECRET=
ADMIN_USERNAME=
ADMIN_PASSWORD_HASH=

TELEGRAM_BOT_TOKEN=
TELEGRAM_ALLOWED_CHAT_IDS=

BACKTEST_ENGINE_URL=http://localhost:8100
BACKTEST_ENGINE_HEALTH_PATH=/health        # confirm from the engine repo

MCP_API_KEY=

# Risk defaults (overridable in UI, but UI cannot exceed these hard caps)
HARD_MAX_DAILY_LOSS_INR=10000
HARD_MAX_OPEN_POSITIONS=10
HARD_MAX_LOTS_PER_ORDER=10
GLOBAL_MAX_OPS=8
MARGIN_BUFFER_PCT=10
```

Hard caps in env are **ceilings**: UI values are clamped to them, and raising a hard cap requires editing env and restarting. Ask the user for their real numbers before Phase 5.

---

## 13. INDstocks API cheat-sheet (verify against `llms-full.txt` when implementing)

### 13.1 Endpoints (Indian markets, base `https://api.indstocks.com`)
| Area | Method & path | Notes |
|---|---|---|
| User | `GET /user/profile`, `GET /funds` | Funds include `eq_mtf` etc. |
| Quotes | `GET /market/quotes/full`, `/ltp`, `/mkt` (depth) | ≤1,000 `scrip-codes` (`SEGMENT_TOKEN`); missing quotes appear under `errors` with `QUOTE_NOT_AVAILABLE` |
| Historical | `GET /market/historical/{interval}` | ≤5 scrip codes; `start_time`/`end_time` epoch **ms**; response `ts` epoch **s** |
| Expired hist. | `GET /market/historical/expired/{interval}` | 1–50 `trading-symbols`; `segment` NFO/BFO/MCX |
| Instruments | `GET /market/instruments?source=equity\|fno\|index\|mcx` | CSV; `TICK_SIZE` in paise |
| Contracts | `GET /market/instruments/search`, `/expiries`, `/expired/search`, `/expired/expiries`, `/expired/contracts` | `search`: `underlying`+`segment` required, paginated (≤100) |
| Option chain | `GET /market/option-chain` | `exchange`, `segment` (INDEX/EQUITY/COMMODITY), `underlying-scrip` (SECURITY_ID), `expiry` YYYY-MM-DD, `strike_count` ≤50/side. **Own error shape.** |
| Orders | `POST /order`, `POST /order/modify`, `POST /order/cancel` | Static IP required |
| Order read | `GET /order` (**JSON body** with `order_id`, `segment`), `GET /order-book`, `GET /order/trades` (JSON body), `GET /trade-book?segment=` | GET-with-body: httpx needs `client.request("GET", url, json=...)` |
| Smart (GTT) | `POST /smart/order`, `/smart/order/modify`, `/smart/order/cancel` | `order_type` TRIGGER; SL/TGT legs as pairs; `slice_order` for DERIVATIVE/COMMODITY (≤10 slices) |
| Portfolio | `GET /portfolio/holdings`, `GET /portfolio/positions` | positions: optional `segment`+`product`; `product` alone → 400 |
| Margin | `GET /margin` | `segment, exchange, securityID, txnType, quantity, price, product`; MCX → `charges: null` |

### 13.2 Order fields
- Required: `txn_type` BUY|SELL · `exchange` NSE|BSE|MCX · `segment` EQUITY|DERIVATIVE|COMMODITY · `product` (EQUITY: CNC|INTRADAY; DERIVATIVE/COMMODITY: MARGIN|INTRADAY) · `order_type` LIMIT|MARKET · `validity` DAY · `security_id` · `qty` (units; lot multiple for F&O/MCX)
- Optional: `limit_price` (LIMIT only) · `algo_id` · `is_amo` · `remarks` (≤100 chars)
- Response: `order_id`, `order_status` = INITIATED
- Modify: `order_id`, `segment`, `qty`, `limit_price` (+ `algo_id`); `remarks` can't be modified; max 25 modifications per order. Cancel: `order_id`, `segment`.
- Limits: equity ≤75,000 shares/order; value ≤₹1 cr (eq/deriv), ≤₹3.5 cr (commodity); qty ≤ freeze qty.

### 13.3 Rate limits
Orders 10/s (we cap at 8/s globally) · Quotes 5/s, 100k/day · Data (instruments, historical, option chain) 5/s, 100k/day · Non-trading (profile, funds, order history) 15/s, 100k/day · Token generation 1/min · WS 3 connections × 3,000 instruments · 429 body `{"error":"Rate limit exceeded","success":false}`. Track daily counts in Redis and warn at 80%.

### 13.4 Errors
`TokenException` 403, sometimes 401 (expired/replaced/revoked) · `RequestValidationException` 400 (also RMS rejections: margin, lot size, circuit, tick size, freeze) · `InvalidRequestException` 400 · `TooManyRequestsException` 429 · `InternalServerException` **512** (may carry `order_id` → order saved; also returned by `GET /order` for unknown orders) · `DataException` (bad instrument) · HTTP **499** on `/margin` for invalid JSON.

### 13.5 Static IP & compliance
- Orders/modify/cancel only from the whitelisted IP (NSE/INVG/67858). Two slots (primary/secondary); each can be changed **at most once per calendar week** and can't be cleared. Plan the local → prod move: put the prod IP in the secondary slot ahead of time.
- SEBI retail algo framework (in force since 1 Apr 2026): self-built algos under **10 orders/sec per exchange** (place + modify + cancel combined) use the broker's generic Algo ID with no separate exchange registration; static IP, daily auth, and kill-switch capability are expected. Our 8 OPS global cap keeps us under the threshold. Keep a full audit trail (`broker_audit`, 5-year retention).
- Personal use only: this platform must never trade for anyone else's account.

### 13.6 Known quirks (keep `docs/api-gotchas.md` updated)
- Auth header has **no** `Bearer`.
- WS payloads are double-encoded JSON; price-tick `instrument` is the bare token (no segment); WS handshake auth failure = HTTP 513.
- `depth` mode without `level` is silently ignored.
- Historical over-range returns the max window silently.
- MARKET reads back as LIMIT.
- Trailing SL in GTT is not live (`is_tsl` ignored).
- GTT `EXPIRY` validity isn't available for commodities.
- Option-chain and contracts endpoints use a different error shape.
- `GET` endpoints that take a JSON body.
- Error envelope key is `error_type` (not `error_code`); TokenException may be 401 or 403.
- Depth quotes return quantities/prices as strings with Indian commas.
- Historical responses use `success` (not `status`); `candles` may be `null`.

---

## 14. Testing

- **No live order calls in tests, ever.** `IndstocksClient` is tested against `respx` mocks built from fixtures in `tests/fixtures/indstocks/` (sanitised real responses captured with read-only endpoints, plus doc examples for order endpoints).
- WS: a fake WS server replaying recorded frames (double-encoded), including disconnects and heartbeats.
- Unit: indicators (golden values), condition evaluators (crossovers on bar boundaries, no look-ahead), strike resolver, sizing, every risk rule, the OMS state machine (all broker statuses → our enum), reconciler diff cases, charges, IST scheduling across MCX DST transitions.
- Integration: a full day replay through `PaperBroker` for the template strategies. Assert entries, exits, square-off times, P&L and charges.
- Property tests (`hypothesis`) for qty/lot/tick rounding and risk clamping.
- Frontend: Vitest + Testing Library for the builder (spec round-trips: UI → JSON → UI is lossless). Playwright smoke for main pages against a mocked API.
- CI-style local gate: `ruff check`, `ruff format --check`, `mypy`, `pytest -q`, `pnpm lint`, `pnpm typecheck`, `pnpm test`.

---

## 15. Build phases (do them in order; each ends with green tests + a short demo note in `docs/progress.md`)

**Phase 1: Foundation & broker connectivity (read-only)**
Repo scaffold, Docker Compose (Postgres, Redis), config, logging, IST clock. `TokenManager` with all guards. `IndstocksClient` for user/funds/quotes/historical/instruments/contracts/option-chain/positions/holdings/order-book/trade-book/margin. Rate limiters. CLI `token`, `instruments refresh`, `backfill`.
✅ Token auto-generates; instruments load; quotes and option chain print via CLI; zero order endpoints called.

**Phase 2: Market data**
Price WS pool, order-update WS listener (log only), candle builder + Parquet store + backfill-on-gap, feed health, Redis tick bus, `/ws/stream` skeleton.
✅ Live 1m/5m candles for NIFTY spot, a NIFTY option and GOLDM future match REST historical within tolerance.

**Phase 3: Strategy schema, compiler & paper runtime**
Read the backtesting engine and write `docs/backtest-engine-notes.md`. Finalise §7 schema, compiler, indicators, price-action detectors, strike/contract resolvers, runtime state machine with persistence. `PaperBroker` + charges. OMS (paper path) + reconciler skeleton. Templates.
✅ Full-day paper runs of short straddle (NIFTY), EMA-crossover futures and MCX GOLDM trend produce correct trades; restart mid-trade resumes correctly.

**Phase 4: Risk manager & kill switch**
All §6.6 checks, margin checks via `/margin`, kill policies, persistent kill state, consecutive-rejection trigger, square-off ladders.
✅ Tests for every rule; simulated daily-loss breach kills and flattens in paper.

**Phase 5: Frontend v1**
App shell (AntD theme, header with mode badge, market pills), Dashboard, Strategies list, **Strategy Builder wizard**, Strategy detail, Positions, Orders & Trades, Option Chain, Risk, Settings, Logs. JWT login.
✅ Build every template strategy purely from the UI, deploy to paper, watch it live on the dashboard, kill from UI.

**Phase 6: Notifications & control surfaces**
Telegram alerts + commands, FastMCP server, full CLI.
✅ End-to-end paper day fully controllable from Telegram; MCP read tools work from Claude.

**Phase 7: Backtest bridge**
`/api/backtest/health`, translator, run/submit/result endpoints, UI Backtest page and disabled-state handling.
✅ When the engine is down, the button is disabled with a reason; when it's up, a builder strategy round-trips to the engine and results display.

**Phase 8: Live enablement (only with the user present)**
`IndstocksBroker` order paths, static-IP verification, live reconciler, promote-to-live flow with typed confirmation, `broker_audit`. First live test = **1 lot, far-OTM option BUY with a LIMIT price far from market, then cancel**, run manually with the user watching. Then a 1-lot live deployment of one simple strategy for several days with low hard caps.
✅ Live order/modify/cancel round-trip verified; reconciler clean for 3 sessions; runbook written.

**Phase 9: Production hardening (later)**
Move to a cloud VM with static IP (secondary IP slot), systemd/Compose restart policies, backups (pg_dump + Parquet), log rotation, uptime ping, Telegram heartbeat, secret storage via a secret manager.

---

## 16. Coding conventions

- Async everywhere in the backend; no blocking I/O in the event loop. CPU-heavy indicator backfills go through `asyncio.to_thread`.
- Pydantic models at every boundary; no raw dicts past `mappers.py`.
- Domain enums for Exchange, Segment, Product, Side, OrderType, OrderStatus, Mode. Never pass raw strings around.
- Small modules, explicit dependency injection (pass clients/repos into constructors), no global singletons except settings.
- Structured logs with `deployment_id`, `order_id`, `security_id` bound. Log at INFO every state transition and every order intent with its risk decision.
- Type hints everywhere; `mypy --strict` clean.
- Frontend: strict TS, no `any`; API types generated from FastAPI OpenAPI (`openapi-typescript`); feature-folder structure; follow §10 UI rules.
- Commit messages: Conventional Commits. Don't commit `.env`, data, or fixtures containing account identifiers.

---

## 17. Common commands

```bash
# backend
cd backend && uv sync
uv run alembic upgrade head
uv run uvicorn app.main:app --reload --port 8000
uv run python -m app.worker
uv run indalgo token status
uv run pytest -q && uv run ruff check . && uv run mypy app

# frontend
cd frontend && pnpm install && pnpm dev        # http://localhost:5173
pnpm lint && pnpm typecheck && pnpm test

# everything
docker compose up -d postgres redis
```

---

## 18. Open items to confirm with the user (ask before the phase that needs them)

- [ ] Real risk numbers: daily loss limit, per-trade risk %, max lots, capital per deployment (Phase 4/5).
- [ ] Backtesting engine's health path, submit API and strategy format (Phase 3/7: read the repo first).
- [ ] Static IP currently whitelisted (local) and the planned prod host (Phase 8/9).
- [ ] Telegram bot token and chat ID (Phase 6).
- [ ] Which instruments to enable first for live (suggest: NIFTY options + GOLDM).
- [ ] Whether INDmoney has assigned a specific algo ID, or the generic default applies.