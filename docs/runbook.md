# Runbook

## Local stack
```bash
DOCKER_CONFIG=/path/to/empty-docker-config docker compose up -d postgres redis   # see note below
cd backend && uv sync && uv run alembic upgrade head
```
- Postgres runs on host port **5433** and Redis on **6380**, because 5432 and 6379 are already used by other
  local services on this machine.
- If `docker compose up` fails with `docker-credential-desktop.exe: executable file not found`, the
  WSL Docker config references Docker Desktop's credential helper. Either remove `"credsStore"` from
  `~/.docker/config.json`, or run compose with `DOCKER_CONFIG` pointing to a dir containing `{}`.

## Secrets (.env at repo root, never committed)
`INDSTOCKS_CLIENT_ID`, `INDSTOCKS_MPIN`, `INDSTOCKS_TOTP_SECRET`, `FERNET_KEY`. Changing `FERNET_KEY`
makes stored tokens unreadable. Just regenerate the token afterwards.

## Daily token
- Worker regenerates at 07:05 IST, and at startup if missing or expired.
- Manual: `uv run indalgo token status` / `uv run indalgo token generate` (`--force` invalidates the
  current token everywhere, including tokens copied from the dashboard).
- On "TOTP rejected twice": check the system clock (`timedatectl`) and the TOTP secret. Do **not** keep
  retrying: 5 bad codes in 15 min lock the account for 15 min.

## Read-only smoke checks
```bash
uv run indalgo account funds
uv run indalgo instruments refresh
uv run indalgo market quotes NIDX_40000001 MCX_<goldm_id>
uv run indalgo market expiries NIFTY --segment DERIVATIVE
uv run indalgo market option-chain 40000001 <YYYY-MM-DD> --strikes 5
uv run indalgo backfill NIDX_40000001 5minute 2026-12-15 2026-12-19
```

## Live feed (Phase 2)
- The worker subscribes `FEED_WATCHLIST` (full mode; indices auto-downgraded to quote) and builds
  1m bars from ticks, plus `CANDLE_INTERVALS` aggregates. Closed bars go to `data/candles/...`, the
  latest ticks to the Redis hash `ticks:latest`, and events to `stream:*` (relayed by the API at `/ws/stream`).
- Max 3 WebSocket connections per user. The worker uses ≤2, leaving one for `indalgo feed watch`.
- Acceptance check (market hours):
  ```bash
  uv run indalgo feed watch NIDX:40000001 NFO:<nifty option id> MCX:<goldm fut id> --minutes 30
  uv run indalgo feed compare NIDX:40000001 1minute <today>
  uv run indalgo feed compare NIDX:40000001 5minute <today>
  uv run indalgo feed compare NFO:<id> 1minute <today>
  uv run indalgo feed compare MCX:<id> 5minute <today>
  ```
  `feed watch` stores pure-live bars under `data/live_check/` (no REST gap-fill), so the comparison
  is a genuine live-vs-REST check. The first and last bar of the window are skipped (partial).

## Paper replay (Phase 3)

Replays one recorded session through the real paper stack: runtime, OMS, risk gate and PaperBroker.
It never calls an order endpoint. Candles come from `data/candles` (Parquet). A day that isn't stored
is backfilled from REST historical, which is read-only.

```bash
cd backend
uv run indalgo paper replay 2026-12-18 --template nifty_920_short_straddle
uv run indalgo paper replay 2026-12-18 --template goldm_supertrend --restart-at 15:00   # crash/restart
uv run indalgo paper replay 2026-12-18 --spec-file my_strategy.json --lots 2 --verbose
```

- `--restart-at HH:MM` simulates a worker crash at that minute. Broker, OMS and runtime are rebuilt
  from the stores in production order, then the day continues. The output shows the reconcile result
  and the recovery notes.
- Exit code 1 if any position is left open at the end of the day.
- Limit: contracts come from the current instruments master, so only days whose contracts are still
  listed (the current expiry cycle) can be replayed.
- Tick model: each 1-minute candle is walked O → L/H → H/L → C over 45 s, with 8 tick-aligned prices
  interpolated per leg. All instruments update together in each step, in a fixed order, so results
  are deterministic.
- `--risk` applies the account risk limits (§18 defaults, clamped to the env hard caps): lot caps,
  open-order/position caps, sizing modes and the daily-loss kill. `--daily-loss 2000` sets both the
  account and deployment limit (and implies `--risk`). A kill is printed as `KILL <scope> at …`.

## Kill switch (Phase 4)

A kill blocks new entries for its scope (the account, or one deployment) until it is **manually
reset**. The kill state is persisted (`kill_events`) and survives restarts.

- **Triggers:** manual (UI / Telegram / MCP / CLI, wired in Phases 5–6); daily loss (account
  ₹5,000, deployment ₹3,000 by default, realised + unrealised − charges, checked continuously);
  `max_consecutive_rejections` (3) broker rejections in a row (our own risk-gate refusals don't
  count); token failure while positions are open.
- **Policies** (`risk_limits.kill_policy`):
  - `square_off_all` (default): cancel working entry orders, halt the runtimes (each flattens its
    legs with KILL orders, short legs bought back before hedges are sold), then flatten any of our
    positions no runtime owns.
  - `flatten_strategy_only`: a deployment-scope kill flattens only that deployment.
  - `cancel_open_orders`: cancel entries and pause the runtimes. Positions stay open with their
    stops managed. Flatten them yourself.
- Working exit orders are never cancelled. Manual positions (no `IA:` tag) are never touched.
  `kill_include_manual` isn't supported until Phase 8.
- **Square-off ladder:** if exit orders fail, the runtime retries 3 times at once, then goes HALTED
  and keeps retrying with backoff (10 s, 20 s, 40 s, then every 60 s) until flat. It never gives up.
  Watch for `runtime.exit_failing` in the logs. The broker's own cutoff square-off is the last resort.
- **After a reset:** halted runtimes stay HALTED. Un-halt each one explicitly once it is flat
  (`StrategyRuntime.unhalt()`, which the UI exposes in Phase 5). A runtime with open legs refuses.

## API and dashboard login (Phase 5)

```bash
cd backend
uv run indalgo auth setup        # prompts for username + password (hidden); writes ADMIN_USERNAME,
                                 # ADMIN_PASSWORD_HASH (argon2) and JWT_SECRET into ../.env
uv run python -m app.worker      # trading worker (engine, feeds, kill switch)
uv run uvicorn app.main:app --host 127.0.0.1 --port 8001
```

- The API and the dashboard bind to **127.0.0.1 only**. From another device use an SSH tunnel:
  `ssh -L 5173:127.0.0.1:5173 -L 8001:127.0.0.1:8001 <host>`.
- The session is a JWT in an httpOnly, SameSite=Strict cookie, valid for 12 hours. Every write also
  needs the `X-CSRF-Token` header, which echoes the `ia_csrf` cookie (the UI does this). Five wrong
  passwords lock login for 60 s.
- The API never trades. Deployment and kill commands go to the worker over Redis (`cmd:worker`). If
  the worker is down they fail with 503, **except the kill**: a kill is then stored in `kill_events`
  and the worker comes up killed.
- `/api/state` is the worker's live snapshot (P&L, positions, deployments, kill). The UI gets the same
  snapshot about once a second on `/ws/stream`.

### Dashboard (web)

```bash
cd frontend
pnpm install
pnpm dev                          # http://127.0.0.1:5173, proxies /api and /ws to 127.0.0.1:8001
pnpm gen:api                      # after backend API changes: regenerates src/api/schema.d.ts
pnpm lint && pnpm typecheck && pnpm test && pnpm build
```

- Requires Node 20 (Vitest 3 and jsdom 26 are pinned to it).
- **Build a strategy:** Strategies → New (blank or a template), or Option chain → click LTPs → Open in
  builder. Every change is validated on the server; problems show on their step. Saving an existing
  strategy creates a new version. Deployments run a frozen version.
- **Token regeneration** (Settings): runs in the worker and needs the typed confirmation
  `REGENERATE`. It **invalidates every other token**, including one copied from the INDstocks
  dashboard. It's limited to once a minute, and if it doesn't complete within 2 s it continues in
  the background: watch the token status.
- **Risk** page: limits are clamped to the env hard caps. Kill all needs `KILL`; resetting a scope needs
  `RESET`. Halted deployments stay halted after a reset until you un-halt each one (only allowed when
  flat).

## Telegram & MCP (Phase 6)

### Telegram
1. In Telegram, ask @BotFather for `/newbot` and copy the bot token.
2. Run `cd backend && uv run indalgo telegram setup`. It asks for the token without echoing it and
   writes `TELEGRAM_BOT_TOKEN` to `.env`. Leave the chat ids empty for now.
3. Send `/start` to your bot, then run `uv run indalgo telegram whoami`. It prints the chat ids that
   have messaged the bot. Run this while the notifier is **not** running: it and polling compete
   for updates.
4. Run `uv run indalgo telegram setup` again with the chat id, or set `TELEGRAM_ALLOWED_CHAT_IDS`
   (comma-separated) in `.env`.
5. Start the notifier: `uv run python -m app.notifier`. Settings → Telegram & MCP should show
   "active". Use "Send test alert" or `uv run indalgo alerts test`.

Mute categories with `NOTIFY_FILLS`, `NOTIFY_EXITS`, `NOTIFY_DEPLOYMENTS` and `NOTIFY_REPORTS`
(set to `false`) and restart the API and notifier. Critical alerts are always sent. Muted alerts
are still stored and shown under Logs → Alerts.

If the notifier is down, events queue in Redis (`queue:notify`, up to 10,000) and are delivered
when it comes back.

### MCP (Claude)
1. Run `cd backend && uv run indalgo mcp key`. It writes a random `MCP_API_KEY` to `.env` and never
   prints it. `--rotate` replaces it. Restart the API.
2. Add the server to Claude Code, copying the key from `.env`:
   `claude mcp add --transport http indalgo http://127.0.0.1:8001/mcp/ --header "Authorization: Bearer <key>"`
3. Without a key the endpoint returns 503; with a wrong key, 401. MCP can only start **paper**
   deployments. Its kill tool needs `confirm="KILL"`.

### Control from the CLI
`uv run indalgo deploy list|start|pause|resume|stop|unhalt <id>` · `indalgo kill now` (type KILL)
· `indalgo kill reset` (type RESET) · `indalgo reconcile` · `indalgo alerts list`.
Deployment ids may be any unique fragment.

## Backtests (Phase 7)

1. Start your engine from its own repo (default `:8000`): `cd /root/pratip/BacktestingEngine &&
   make run`. Check that `.env` has `BACKTEST_ENGINE_URL=http://localhost:8000` and
   `BACKTEST_ENGINE_HEALTH_PATH=/`.
2. Settings → Backtest engine → **Test connection**. Backtest buttons enable within about 30 s.
3. Backtest from Strategies, a strategy page, or the builder's Review step (unsaved drafts work too).
   Pick a period. Days the engine hasn't cached are fetched from Breeze, so Breeze must be
   connected on the engine for those.
4. The run opens under **Backtests**. You can close the page: the API keeps polling and stores the
   result. If the engine restarts mid-run, the job is marked *lost*; use **Run again**.

Only NIFTY and SENSEX on spot, without per-leg trail or re-entry, can be backtested. The button
says why otherwise. Execution and sizing settings aren't sent; costs use the spec's ₹/order (₹10
for INDstocks).
