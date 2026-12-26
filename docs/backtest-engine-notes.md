# Backtesting engine notes (reference only, never imported)

Source: `/root/pratip/BacktestingEngine` @ `21b07af` (read 2026-12-20). FastAPI + DuckDB, ICICI Breeze data,
`ENGINE_VERSION = 6`. Read-only: it never places orders.

## 1. Strategy representation: `StrategySpec` v1 (`app/strategy/spec.py`)
One Pydantic document, stored as JSON. The visual builder produces it, `run_strategy()` runs it, and saved
strategies (`/strategies`, PUT adds a version) and runs store it. `spec_version: 1`.

| Block | Fields (engine names) |
|---|---|
| top | `name`, `description`, `underlying` (**`NIFTY` \| `SENSEX` only**), `timeframe` (`1m 3m 5m 10m 15m 30m 60m 1d 1w`), `lots` (base, ≥1), `lot_size` (null = dated exchange lot size) |
| `schedule` | `weekdays` (0=Mon…4=Fri, null=all), `dte` (trading days to nearest weekly expiry, list), `entry`, `max_trades_per_day` (1–50), `reentry_after_stop` (0–10, time entries) |
| `schedule.entry` | `type` `time`\|`signal`; `time` / `times[]` (≤20); `prev_day` (enter previous day, hold overnight); `signal` (neutral) or `bullish`/`bearish` conditions; `filter` (gate for time entries); `window_start`, `last_entry`; `next_day_time` (swing, daily-TF signals) |
| `position` | `legs[]` (neutral) or `bullish[]` / `bearish[]`, `bearish_mirror` (CE↔PE, offsets negated; FUT buy↔sell) |
| leg | `id`, `action` buy\|sell, `instrument` CE\|PE\|FUT, `strike {by: atm_offset\|points\|pct_otm\|premium\|delta, value}`, `expiry {by: weekly\|monthly, n 0–3, skip_expiry_day, min_days}`, `lots` (× base), `exits {target, stop}` (per-leg override) |
| `exits` | `evaluation {mode: intrabar\|close, every}`, `pnl_basis` gross\|net, `combined {target, stop, trailing{activate, trail}}`, `per_leg {target, stop, on_stop: keep_others\|exit_all\|others_to_cost}`, `dte_overrides {dte: combined}`, `square_off` (HH:MM), `spot_move_points`, `exit_signal`, `exit_bullish`/`exit_bearish`, `exit_on_opposite_signal`, `underlying_stop {atr_mult, atr_period, tf, points, trail, target_mult}` |
| `Level` | `{unit: pct\|rupees\|points, value>0}`. pct = % of premium (position: net premium; leg: its own) |
| `risk` | `max_loss_per_day` (₹, no new entries after realised loss reaches it) |
| `costs` | `brokerage_per_order` (20), `slippage_points` (0.5), `fut_slippage_points` (1.0), `taxes` |
| `holding` | `mode` intraday\|swing, `max_days`, `exit_time`, `exit_before_expiry`, `check` (TF) |

`validate_spec()` adds semantic errors/warnings: unique leg ids, delta in (0,1), entry before square-off,
swing needs defined risk on short options and a stop on futures, daily-TF signals need swing, etc.

## 2. Condition / indicator vocabulary
- **Condition** = `Rule {left: Operand, op, right: Operand}` or `Group {all: [...]}` / `{any: [...], min?}`
  (nested; `any` + `min` = "at least N of"). Ops: `> < >= <= == != crosses_above crosses_below`.
- **Operand** = `{ind, params{}, field?, tf?, shift (bars ago, ≤500), mul, add}`. A constant is `ind: "value"`,
  `params.value`. `params.symbol` (e.g. `VIX`) on 1d/1w only. Value = indicator(shift) × mul + add.
- **Built-ins** (param names): `price` (field open/high/low/close), `ema/sma(period, source)`, `rsi(period)`,
  `atr(period)`, `macd(fast, slow, signal; field line|signal|hist)`, `bbands(period, std; upper|mid|lower)`,
  `supertrend(period, multiplier; field value|…)`, `vwap` (TWAP fallback for indices), `orb(start, end; high|low,
  known only after `end`)`, `prev_day(high|low|close)`, `day_open`, `gap_pct`, `chg_pct(prev_close|open)`,
  `adx(period; adx|plus|minus)`, `bb_width`, `rv`, `hv`, `prev_range_pct`, `weekday`, `dte`, `regime(model)`, `value`.
- **Extended registry** (44, TradingView-style, causal, future-perturbation tested): camarilla, cpr, pivots,
  alma, dema, hma, kama, tema, wma, zlema, awesome, cci, cmo, coppock, dpo, ppo, roc, stoch, stoch_rsi, trix,
  tsi, ultimate, williams_r, choppiness, efficiency_ratio, hv_percentile, pct_b, percent_rank, range_pct,
  squeeze, zscore, aroon, donchian, ema_slope, heikin_ashi, highest, lowest, ichimoku, keltner, linreg,
  ma_distance, psar, vortex, atr_pct. Catalogue: `GET /strategies/indicators`.
- **No candlestick patterns, PDH/PDL sweep (SFP), inside bar, W/M swings, IV/IV-rank, PCR or OI change.**
  `orb`, `prev_day`, `gap_pct`, `highest/lowest` and `donchian` cover breakouts.

## 3. Options-leg model, exits, re-entry (execution semantics, `engine.py`)
- ATM = underlying's 1-minute **open** at the entry minute, rounded to the step (NIFTY 50, SENSEX 100).
  Strikes/expiries are resolved per leg; fills at each leg's first 1-minute open at/after entry ± slippage.
- Signal entries are evaluated at **candle close** and entered at the **next minute's open**. One position at a
  time; max trades/day; re-entry after a stop (time entries); daily loss limit.
- Exit evaluation `intrabar` (every minute, high/low scenarios, targets = limit fills, stops = stop-market +
  slippage, stop wins a tie) or `close` (every N-min close). Square-off at `square_off`.
- Expiry rules are dated (NIFTY Thu → Tue from 1 Sep 2025, SENSEX …); lot sizes and statutory costs are dated tables.
- Swing (`holding.mode = swing`): multi-day holds, checks at `holding.check` closes, underlying stop every minute.
- Costs: ₹20/order brokerage (IndAlgo: INDstocks ₹10), STT/exchange/SEBI/stamp/GST dated.

## 4. Builder UI flow (`client/src/pages/BuilderPage.tsx`)
Single page with an AntD `Steps` header and sections: holding (Intraday / Multi-day), entry ("At a fixed time" /
"On an indicator signal"; "Same legs" vs "Bullish / bearish"), legs (tabs ▲ Bullish / ▼ Bearish), exits
(evaluation "Every minute"/"At candle close", "Before/After costs", per-leg on_stop, underlying stop ATR/Points),
then "In plain English", Payoff, Checks, Backtest period, Optimize (sweep). Templates: ATM straddle buy/sell,
09:20 straddle per-leg stop, short strangle (2% OTM), iron condor, iron fly, EMA 9/21 butterfly, ORB,
Supertrend vertical spread, RSI reversal.

## 5. HTTP API (default `http://localhost:8000`, Vite proxies `/api`)
| Purpose | Call | Shape |
|---|---|---|
| Health | `GET /` | `{"message": "server is on", "breeze_connected": bool}` |
| Validate | `POST /strategies/validate` `{spec}` | `{ok, errors[{path,message}], warnings[], spec}` |
| Submit backtest | `POST /strategies/run` `{spec, from_date, to_date, strategy_id?}` | `{job_id}` (422 if invalid) |
| Poll | `GET /options/jobs/{job_id}` | `{id, kind, status: running\|done\|error, done, total, message, result, error}`; jobs are in-memory (lost on restart) |
| Result | `job.result` (also saved as a run, `GET /runs/{id}`) | `{params{spec, from_date, to_date}, metrics{net_pnl, trades, win_rate, …}, equity[{t, equity}], daily[{d, pnl}], trades[…], run_id}` |
| Other | `GET /strategies/templates`, `GET /strategies/indicators`, `GET /strategies/data-check`, `POST /strategies/sweep` | |

**Ports:** the engine keeps its default `:8000`; IndAlgo's API runs on `:8001`
(`BACKTEST_ENGINE_URL=http://localhost:8000`). Used by `app/backtest_bridge/client.py` (Phase 7):
`GET /`, `POST /strategies/run`, `GET /options/jobs/{id}` (404 after an engine restart),
`GET /strategies/data-check`.

## 6. Gaps vs IndAlgo §7 (to resolve before finalising the schema)
1. Underlyings: the engine has NIFTY/SENSEX only. IndAlgo needs BANKNIFTY and others, stock futures and MCX (GOLDM…).
   Specs for those can be validated by IndAlgo but **can't be backtested** by the engine.
2. Instrument kinds: the engine has legs with CE/PE/FUT. IndAlgo §7 has `option_legs | future | commodity_future | equity`.
   Futures can be expressed as FUT legs; there's no commodity concept.
3. Per-leg trailing SL (§7 `trail`) and `on_sl: reenter_same | reenter_new_strike` aren't in the engine
   (the engine has combined trailing, per-leg `on_stop`, and `reentry_after_stop` at schedule level).
4. Live execution fields (`order_execution`, `exit_execution`, `product`, `sizing` modes, `price_source`)
   don't exist in the engine. They're IndAlgo-only and the translator drops them.
5. Price-action patterns (§7 `price_action`: SFP, inside bar, engulfing, W/M…) and chain-based indicators
   (IV, PCR, OI change) don't exist in the engine.
6. Naming differs everywhere (`left/right` vs `lhs/rhs`, `all/any` vs `logic`, `action/instrument` vs
   `side/option_type`, `strike.by` vs `strike.mode`, `Level.unit` vs `sl.type`, `5m` vs `5minute`).
