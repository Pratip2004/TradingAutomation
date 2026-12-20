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
