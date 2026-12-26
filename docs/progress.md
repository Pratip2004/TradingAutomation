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

## Phase 3 — Strategy schema, compiler & paper runtime

Steps 1–6a are committed: schema + templates, engine indicators (golden parity), conditions/compiler,
contract/strike resolvers, PaperBroker + charges + OMS + reconciler, runtime + replay harness.

**Step 6b, persistence and restart resume**
- Tables `strategies`, `strategy_versions` (append-only), `deployments`, `runtime_state`, `orders`,
  `order_events`, `fills` (migration `8218401e58e9`).
- `PostgresOrderStore`, `PostgresRuntimeStateStore` (a save never overwrites a newer version), and
  `StrategyRepository`.
- Write-ahead order ids: the runtime saves a leg's order id before the order reaches the broker.
- `StrategyRuntime.recover()` settles orders in flight:
  - entry → complete it, unwind it or drop it;
  - exit → re-issue it;
  - close-mode checks resume.
- `oms.recovery.restore_paper_book` rebuilds the paper book from stored fills.
- Startup order: broker → OMS → restore (paper) → reconcile → load state → `start_day` → `recover`.
- Write volume: trade-progress saves are throttled to one per 5 s; heartbeats no longer write unchanged state.
- OMS re-reads the stored order after each broker call, so a synchronous event isn't overwritten.

**Tests**: a crash at several points in a replay day gives the same trades as an uninterrupted run. This
was tested for the straddle (in position, before the re-entry after a stop, and with leg re-entry) and
for EMA futures. Covered crash points:
- mid-entry: the filled leg is unwound;
- after an order was written but before it was sent;
- mid-exit: the exit is re-issued.

The full crash/restart case also runs on Postgres.

**Open for Phase 8 (live)**: on a live restart, an order cancelled during `recover()` can still fill
before the cancel lands. The leg is then treated as unfilled. The reconciler flags the position
mismatch and pauses the deployment, so nothing is auto-fixed. Phase 8 should wait for the terminal
status before deciding that leg.

**Step 7: paper replay and acceptance**
- `indalgo paper replay <date>` (`app/strategy/paper_replay.py`) takes a template or spec file, plus
  `--restart-at`, `--refresh` and `--slippage-ticks`.
- Fixes found by replaying real data:
  - **Contract value multiplier.** The MCX `GENERAL_FACTOR` (GOLDM 0.1, GOLD 100, CRUDEOIL 1; F&O 0 means 1)
    now applies to leg P&L, premium, ₹ levels, charges and paper P&L. GOLDM P&L had been 10× too large.
  - **Stop-and-reverse parity.** In close mode the signal that triggers an `opposite_signal` exit now
    opens the next trade on the same candle, as the engine does (`free_at = exit_at`).
  - **Replay determinism.** Each tick step is a snapshot in a fixed order. The order used to depend on
    Python's hash seed, which changed fills.
  - **Replay tick model.** Prices are interpolated along each candle leg, so stops fill near their
    level rather than at the candle extreme.
  - **Replay seeding.** A leg with no candle in its entry minute starts from its last close, the way
    a live feed sends the last traded price.

**Acceptance (real NSE/MCX data, 2026-12-17 and 2026-12-18)**
- All six templates complete full paper days: NIFTY straddle, strangle, iron condor, ORB futures,
  EMA-cross futures and GOLDM Supertrend.
- Entries, exits, square-offs (NSE 15:10, MCX 23:15) and charges are correct. The book is flat at the
  end of every run.
- Restart mid-trade resumes correctly: 36 crash points (6 templates × 2 days × 3 times) give trades
  identical to an uninterrupted run, with a clean reconcile and a flat book.
- Results are identical under different `PYTHONHASHSEED` values.

| Day | Template | Trades | Net |
|---|---|---|---|
| 12-18 | NIFTY 09:20 short straddle | 1 (CE leg stop, PE to 15:10) | ₹4,200.44 |
| 12-18 | NIFTY EMA 9/21 futures | 2 | ₹6,570.14 |
| 12-18 | GOLDM Supertrend | 1 (bearish, to 23:15) | ₹2,751.43 |
| 12-17 | NIFTY EMA 9/21 futures | 4 (stop-and-reverse) | −₹8,165.80 |
| 12-17 | GOLDM Supertrend | 2 | −₹8,207.08 |

Phase 3 gate: ruff ✔ · mypy --strict ✔ · pytest 573 passed.

**Carried forward**
- Phase 4: order-value caps must use the contract multiplier (done in Phase 4).
- Expired-contract replays need the expired-contracts endpoints.
- Phase 8: the live-cancel race during `recover()` (see above).

## Phase 4: Risk manager & kill switch, 2026-12-21

**Built**
- **Limits:** `risk/limits.py` holds the account limits (the user's numbers, §18) and the
  per-deployment overrides, which can only tighten. Everything is clamped to the env hard caps,
  stored in `risk_limits`.
- **Pre-trade checks** (`risk/manager.py`), every §6.6 rule in order:
  - kill switch, pause, market session, stale feed;
  - daily loss for the account and the deployment (live MTM from the P&L ledger);
  - lots per order and freeze quantity;
  - open positions and open orders (account and per deployment);
  - margin;
  - order-value caps (₹1 cr NSE/BSE, ₹3.5 cr MCX, contract multiplier applied);
  - tick size and price band.

  Exits and kills skip the new-risk rules.
- **Margin:** multi-leg entries are approved as one hedge-aware basket before the first order:
  - live uses `/margin` against `/funds`;
  - paper blocks margin against virtual funds;
  - a covered short is capped at strike width × qty.
- **Sizing** (`risk/sizing.py`):
  - `fixed_lots`;
  - `risk_pct`: capital × min(pct, the per-trade ceiling) ÷ the ₹ at the stop per strategy lot;
  - `capital_pct`: budget ÷ the basket margin per strategy lot.

  Results are capped by lots per order, and 0 lots means no entry. `risk_pct` needs a stop that
  scales with size (pct or points), checked at compile time.
- **Kill switch** (`risk/kill.py`, `risk/killswitch.py`):
  - persistent kill events, account or deployment scope;
  - policies `square_off_all`, `flatten_strategy_only` and `cancel_open_orders`;
  - orphan flattening, shorts first;
  - triggers: manual, the daily-loss watch, consecutive broker rejections and token failure;
  - manual reset; un-halting is manual and only allowed when flat.
- **Square-off ladder:** failing exits are retried with backoff until flat and are never abandoned.
- **Paper replay:** `--risk` and `--daily-loss` run a day with the limits and the daily-loss kill.

**Acceptance: simulated daily-loss breaches kill and flatten in paper**

| Day | Template | Without risk | With `--risk` (₹3,000 per deployment) |
|---|---|---|---|
| 12-17 | NIFTY EMA 9/21 futures | 4 trades, −₹8,165.80 | killed 11:25, flat, HALTED, −₹3,776.18 |
| 12-17 | GOLDM Supertrend | 2 trades, −₹8,207.08 | killed 19:51, flat, HALTED, −₹3,316.86 |
| 12-17 | EMA, restart at 13:00 | | same result, reconcile clean, stays HALTED |
| 12-18 | NIFTY straddle | ₹4,200.44 | ₹4,200.44 (no breach, unchanged) |

The loss lands a little past the limit. The check runs on net P&L including charges, so an entry's
own charges can trip it, and the exit fills at market after the breach.

Unit tests cover every rule, each policy and trigger, persistence, sizing, the ladder backoff, and a
synthetic paper day (a rally against a short straddle → kill → flat).

Phase 4 gate: ruff ✔ · mypy --strict ✔ · pytest 615 passed.

**Known gaps / carried forward**
- No circuit-limit price check: contracts don't carry the day's circuit bands yet. Add it once
  quotes or instruments expose them.
- `kill_include_manual` isn't supported. It needs broker-side flattening of non-IA positions
  (Phase 8, live).
- The live worker must call `KillSwitch.watch()` on every tick or heartbeat, subscribe
  `KillSwitch.on_order` to the OMS, and call `on_token_failure` from the TokenManager. The worker
  assembly comes with the Phase 5/6 control surfaces.
- Phase 8: the live-cancel race during `recover()`.

## Phase 5: Frontend v1, 2026-12-21 (built; acceptance needs market hours)

**Decisions** (asked up front):
- auth is an httpOnly cookie JWT plus double-submit CSRF;
- backend first;
- live updates during market hours only;
- everything binds to localhost.

**Built**
- **Worker engine** (`trading/engine.py`, `wiring.py`): one paper stack, with QuoteBook →
  PaperBroker ← OMS ← RiskManager + KillSwitch, and one StrategyRuntime per deployment. It is fed
  ticks, 1-minute bars and the clock under a single lock. Kill watch every 2 s, plus the
  consecutive-rejection trigger. New legs are seeded from REST LTP. On restart it restores the kill
  state, the paper book and the ledger.
- **Redis command channel** (`trading/bus.py`): `cmd:worker` → `cmd:reply:<id>`, with a 15 s TTL, a
  heartbeat, a state snapshot and event streams.
  - `token.regenerate` runs in the background, so the sequential channel never blocks a kill behind
    a ~30 s TOTP wait.
- **REST API** (§9): auth, strategies (catalog, templates, validate, versions, duplicate),
  deployments (create/start/pause/resume/stop/unhalt; LIVE → 403), state, positions, orders,
  trades, P&L, risk limits and kill, instruments, underlyings, expiries, option chain, market
  status, broker status and token regeneration. `/ws/stream` is authenticated with the same cookie.
- **Web** (React 18 + AntD 5 + Tailwind + TanStack Query): an app shell with the mode badge, market
  pills, a live dot and the kill banner, plus these pages:
  - Dashboard;
  - Strategies, Strategy detail and the 7-step **Strategy builder**:
    - nested AND/OR conditions over the 70-indicator catalog;
    - an AlgoTest-style legs table, including per-leg trail and re-entry, directional legs and
      mirror;
    - server validation mapped to each step;
    - JSON drawer, Save / new version, Deploy to paper;
  - Deployments, Positions, Orders & trades;
  - **Option chain** (ATM/ITM shading; click an LTP to add the strike to a new strategy);
  - **Risk** (limits clamped to the hard caps, kill history, Kill all / Reset);
  - **Settings** (token status and regeneration, worker, feed, mode, static IP, sessions);
  - **Logs** (kill events; live alerts and order events).

**Tests:**
- backend: `test_engine.py`, `test_api.py` (10) and `test_worker_token.py`;
- web, 54 Vitest tests:
  - builder round-trips for every template and step: rendering never rewrites the spec, and one
    edit changes exactly one field;
  - model helpers and the option chain → builder link;
  - smoke renders of the step-5 pages against a mocked API.

**Acceptance (with the user, during market hours):** build each template purely from the UI, deploy
to paper, watch it live on the dashboard, then kill from the UI.

**Known gaps / carried forward**
- "Preview today" (resolved strikes, quantity and margin before saving) isn't built yet. The runtime
  resolves them at entry.
- Stored alert history comes with Telegram (Phase 6), and the broker audit view with live
  enablement (Phase 8).
- Static-IP verification is Phase 8. The holiday editor and charges table are a later phase.
- Swing holding and `prev_day` / `next_day_time` entries are kept in the spec but can't be edited
  (intraday only). Per-DTE exit overrides are kept and edited only through the JSON.

## Phase 6: Notifications & control surfaces (2026-12-21)

**Decisions** (with the user): a separate notifier process; MCP over HTTP on the API behind a key;
alerts persisted; every fill, SL/target hit, pre-market/EOD report and deployment state change is
sent.

**Built**
- **Outbox**: the worker pushes alert, order, trade, deployment-state, kill, feed-status and report
  events to the Redis list `queue:notify` (capped at 10,000). Token alerts use it too. A Telegram
  outage never blocks trading.
- **Notifier** (`uv run python -m app.notifier`): BLPOP → format → store in `alerts` → send to
  Telegram if the category is enabled. A failed store puts the item back; a failed send is recorded
  as `send_error`. Heartbeat `notifier:heartbeat`.
- **Runtime trade events**: exit triggered (combined/leg stop, target, trail, signal, time, kill),
  trade closed (gross/net and the day's realised P&L), phase changes (entry filled, DONE, PAUSED,
  HALTED).
- **Engine reconcile** every 60 s and on command; it alerts only when the mismatch set changes.
- **Scheduled reports** (Mon–Fri IST): pre-market at 08:45 (token, read-only funds call, feed,
  kill), NSE close at 15:35, EOD at 23:59.
- **Telegram commands** (allowed chats only): `/status /pnl /positions /orders /deployments /pause
  /resume /kill [all|id] /squareoff id /confirm code /token`. Kill and square-off need a
  single-use 6-character code bound to the chat, valid for 60 s.
- **MCP** (FastMCP, `/mcp/` on the API, `Authorization: Bearer <MCP_API_KEY>`; it returns 503 if no
  key is set and 401 for a wrong key):
  - read tools: status, positions, orders, P&L, alerts, strategies, option chain, quotes, candles;
  - write tools: validate, create version, start a **paper** deployment, pause, and kill (needs
    `confirm="KILL"`).
  - No tool can start a live deployment or place an order.
- **Shared control layer** `app/control.py`, used by Telegram, MCP and the CLI.
- **CLI**: `deploy list|start|pause|resume|stop|unhalt`, `kill now|reset`, `reconcile`,
  `alerts list|test`, `telegram setup|whoami`, `mcp key [--rotate]`.
- **Web**:
  - Settings has a "Telegram & MCP" section (notifier and bot status, queue, muted categories, MCP
    URL, test alert).
  - Logs shows stored alerts (category filter, delivery status), kill events and live order events.

**Tests:**
- backend: 652 passing, including `test_notify.py`, `test_mcp.py`, `test_notify_format.py` and
  `test_reports.py`, plus engine trade-event assertions;
- web: 54 passing.

**Acceptance (needs the user):**
1. Create the bot and run `indalgo telegram setup` / `whoami`.
2. Run `indalgo mcp key` and add the server to Claude.
3. Run a paper day controlled from Telegram during market hours.

## Phase 7: Backtest bridge (2026-12-26)

**Decisions** (with the user): the API watches submitted jobs and keeps the **full** engine result
in Postgres; saved versions and unsaved builder drafts can both be backtested; parameter sweeps and
walk-forward are left for later.

**Built**
- `backtest_bridge/client.py`: HTTP client for the engine (`GET /`, `POST /strategies/run`,
  `GET /options/jobs/{id}`, `GET /strategies/data-check`). Errors map to unreachable, rejected
  (the engine's 422 detail) or job lost (404 after an engine restart). Engine code is never
  imported.
- `backtest_bridge/service.py`: backtestability check → date checks (to ≤ today, ≤ 3 years) →
  translate → submit → store. The watcher in the API lifespan polls active rows from Postgres every
  3 s, so it resumes after an API restart:
  - running → progress;
  - done → full result plus a headline summary;
  - engine error → `error`; job unknown → `lost`;
  - engine down → keeps waiting (gives up after 6 h).
  - Done, failed and lost runs send an alert through the Phase 6 outbox.
- `backtest_requests` table (migration `4088cff033ec`): IndAlgo spec snapshot, the exact engine
  spec sent, job and run ids, progress, summary and result.
- API:
  - `GET /api/backtest/health` (2 s timeout, cached 10 s; `?fresh=true`);
  - `POST /api/backtest/run` (`strategy_id` [+ version] or `spec`);
  - `GET /api/backtest`, `GET`/`DELETE /api/backtest/{id}`, `GET /api/backtest/data-check`;
  - `StrategyOut.backtest_blockers`.
- Web:
  - **Backtest button** on the Strategies list, strategy detail and builder Review step. It is
    disabled with the reason when the engine is unreachable (polled every 30 s) or the spec can't
    be backtested (GOLDM/MCX, futures-priced ATM, per-leg trail or re-entry). It opens a period
    picker with presets and a cache check that shows how many days the engine fetches from Breeze.
  - **Backtests** page: list with progress and headline numbers.
  - **Run** page: metrics, equity curve, exit reasons, monthly and weekday breakdowns, trades with
    legs, the spec drawer (sent vs snapshot) and "Run again".
  - Strategy detail shows its backtests.
  - Settings → Backtest engine: reachability, Breeze status, URL, "Test connection".

**Tests:**
- translator golden test: every NIFTY template's engine spec matches a fixture validated by the
  engine's own `StrategySpec` + `validate_spec`, run in its own venv with no errors, warnings or
  dropped fields;
- client error mapping, date checks and summary;
- a fake-engine integration round trip (draft and saved version, running → done / lost / error,
  engine down, refusals, alert pushed);
- web: button states, list and run page (60 Vitest tests).

**Acceptance (with the engine running):** with the engine stopped, Backtest is disabled with the
reason. With it running, build a strategy in the builder, Backtest it, and see the result here.
