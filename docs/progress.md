# Progress

## Phase 1: Foundation & broker connectivity (read-only), 2026-12-20

**Built**
- Repo scaffold, `docker-compose.yml` (Postgres 16 on :5433, Redis 7 on :6380), `.env.example`.
- `config.py` (pydantic-settings), `core/` (IST clock, structlog JSON logging with secret scrubbing,
  Decimal money helpers + ₹ Indian formatting, enums, Fernet cipher, ULID ids, DI container).
- `TokenManager`: TOTP generation, 60s cooldown, fresh-window wait (<5s), single invalid-TOTP retry
  (next window and ≥60s), local stop after 3 TOTP failures/15 min, no retry on bad MPIN, adopts a newer
  token from the store before regenerating on `TokenException`. Token stored Fernet-encrypted in
  Postgres, with a Redis mirror (TTL = expiry).
- `IndstocksClient` (read-only): profile, funds, quotes ltp/full/mkt, historical, instruments CSV,
  contract search, expiries, option chain, positions, holdings, order book, trade book, margin.
  Per-category token buckets + Redis daily counters (warns at 80%), 429 backoff with jitter, one token
  refresh on 401/403, typed error hierarchy covering every documented error shape. Order write paths
  are refused structurally.
- Instruments: CSV parser (paise → ₹ tick, MCX date/limit quirks, index-by-position), Postgres upsert +
  prune per source, raw CSV archived under `data/instruments/YYYY-MM-DD/`. `instruments/ids.py` is the
  only place that builds REST, WS or order IDs.
- Historical backfill: window chunking per interval, ≤5 codes/call, over-range guard, Parquet store
  (hive partitions, decimal128 prices, merge by IST date, idempotent).
- CLI: `token status|generate`, `instruments refresh|find`, `account profile|funds|positions|holdings|orders`,
  `market quotes|expiries|option-chain`, `backfill`.
- Worker: token + instruments at startup, then 07:05 / 08:00 IST cron jobs. API: `/api/health` (DB + Redis).
- Alembic migration for `tokens`, `instruments`.

**Gate**: `ruff check` ✔ · `ruff format --check` ✔ · `mypy --strict app` ✔ · `pytest` 114 passed
(unit tests on respx mocks + Postgres integration on a separate `indalgo_test` DB). Zero broker calls in tests.

**Acceptance status: ✅ met (2026-12-20, read-only, against the live API)**
- Token auto-generated on the first attempt (expires 07:00 IST); `token status` shows it masked.
- `account profile|funds|positions|holdings|orders` all parse.
- Instruments loaded: equity 23,265 (5 duplicates dropped) · fno 93,344 · index 92 · mcx 13,257.
- Quotes (ltp/full/mkt+depth) for NIFTY 50, GOLDM fut, RELIANCE and a NIFTY option. NIFTY/GOLDM expiries work.
  NIFTY option chain (OI/IV/delta/PCR) prints.
- Backfill: NIFTY 50 5m, 1–18 Dec → 1,050 bars (14 days × 75); GOLDM 1m, 18 Dec → 894 bars; readable via DuckDB.
- Zero order endpoints called.
- Fixes from real data: dedupe of instrument ids, NULLed dummy strike/option type on futures, new
  `general_factor`/`delivery_unit` columns (migration `8e7a99ce1572`). See `api-gotchas.md` for observations.

## Phase 2: Market data, 2026-12-20 (built; live acceptance pending market open)

**Built**
- `ws_prices`: connection (auth header, double-decode, bare-token resolution, protocol ping, reconnect
  with backoff, resubscribe from desired state, gap callback, 401/403/513 → token rejection hook) and a
  pool (≤3 connections with 1 reserved, ≤3000 per connection, bare-token collision sharding, owner-refcounted
  subscriptions, mode merging, index full→quote, depth `level` always sent).
- `ws_orders`: order-update listener (subscribe once, double-decode, typed `OrderUpdate`, WS/REST status →
  `OrderStatus` mappers, reconnect → "reconcile needed" event). Log + publish only.
- `MinuteBarBuilder` (ltt-bucketed, cumulative-volume deltas, clock close for illiquid instruments,
  session filter, late-tick drop) and `BarAggregator` (N-min anchored at 09:15 NSE / 09:00 MCX, as REST).
- Buffered Parquet persistence, REST `GapFiller` (start-up warm-up + reconnect gaps), `FeedHealth`
  (session-aware ok/stale/disconnected/idle), `TickBus` (drop-oldest queues) + throttled Redis publisher
  (≤4/s per instrument), `MarketCalendar` (NSE hours, MCX 23:30/23:55 by US DST, holidays injectable).
- `/ws/stream` skeleton (topic subscriptions, relays `stream:*`). Worker runs the pipeline.
- CLI: `feed watch` (pure-live capture to `data/live_check`), `feed compare` (live vs REST, tolerance %).

**Gate**: ruff ✔ · mypy --strict ✔ · pytest 158 passed (incl. a fake WS server replaying double-encoded
frames, disconnects and 513 auth rejections; Redis stream relay integration).

**Smoke (markets closed)**: real feed connects and subscribes (index → quote, others full), and health shows `idle`.

**Acceptance (pending, needs market hours)**: run the commands in runbook "Live feed" for NIFTY spot, a
NIFTY option and GOLDM futures. Expect `PASS` for 1m and 5m.
