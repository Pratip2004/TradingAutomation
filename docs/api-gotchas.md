# INDstocks API gotchas

Running list of quirks. Source: docs (llms-full.txt dated 2026-12-15, checked 2026-12-20) unless
marked *observed*. Add live observations here with a date.

## Auth
- `Authorization: <token>`: **no** `Bearer`.
- Token URL moved to `https://api.indmoney.com/generate/token` (changelog 2026-11-26; old host still works for now).
- One token is shared by the Indian and Global APIs. Generating one invalidates the previous one everywhere.
- `expires_in` is an **absolute** unix timestamp (seconds). The code also tolerates a relative value, just in case.
- Expiry: 07:00 IST. A token generated **before 03:00 IST** expires 07:00 the *same* day.
- Token-gen errors are `{"message": ...}` only; `error_type` is not confirmed. We match on HTTP status + message text:
  `Invalid TOTP code.`, `Invalid PIN.`, `Please wait a minute before requesting another token.`,
  403 `Invalid client or TOTP not enabled.`
- **Unverified:** whether a *failed* TOTP attempt counts toward the 1/min throttle. The TokenManager
  waits ≥60s *and* for a new TOTP window before its single retry.
- `TokenException` is usually 403, sometimes 401. Both are treated as token errors.
- The Cloudflare in front of api-docs.indstocks.com blocks curl. Use a browser or the web-fetch tool.

## Errors
- Standard envelope: `{"status":"error","message","error_type"}`. The key is **`error_type`**, not `error_code`.
  (`error_code` appears only in per-item `errors` maps, e.g. `QUOTE_NOT_AVAILABLE`, `DATA_NOT_AVAILABLE`.)
- Other shapes: `{"message","success":false}` (market/*), `{"message":"Bad Request","debug_info"}`
  (option chain, contracts), `{"error":"Rate limit exceeded","success":false}` (429).
- `/margin` with invalid JSON → **HTTP 499** `{"status":"Failure"}`.
- `GET /order` for an unknown order → **512** InternalServerException (not 404).

## Market data
- REST ids `NSE_2885`; WS ids `NSE:2885`; orders bare `security_id`. Use `instruments/ids.py` for all conversions.
- Quotes: partial misses return 200 with a top-level `errors` map. Zero/unavailable fields are omitted.
- Depth (`/quotes/mkt`): quantities and prices are **strings with Indian commas** (`"1,20,000"`).
- Historical: request `start_time`/`end_time` in epoch **ms** (end exclusive). Response `ts` is epoch **s** (open time).
  Over-range requests silently return the latest max window. `candles` may be `null`. The envelope uses `success`, not `status`.
- Instruments CSV: `TICK_SIZE` in **paise**. MCX `EXPIRY_DATE` is `MM/DD/YYYY HH:MM`, and the fno format is undocumented
  (the parser tries several formats). MCX `UPPER/LOWER_LIMIT` are **percentages**. The index CSV's 2nd column is labelled
  `SEGMENT` but holds the index name.
- Option chain: `strikes` is an **object keyed by strike string** (sort it yourself). There is no OI-change field
  (compute `oi - previous_oi`), `iv` is a percentage, and there is no rho. `underlying-scrip` is the *underlying's*
  SECURITY_ID (NIFTY 50 = 40000001).
- Contracts endpoints: `segment=EQUITY` → 400 "Not Supported".
- Positions: `product` without `segment` → 400.
- GET with JSON body: `/margin` (camelCase keys), `/order`, `/order/trades`.

## Observed against the live API (2026-12-20)
- Token generation: 200 on first attempt; `expires_in` was absolute (07:00 IST next day) as documented.
- Instruments master sizes: equity 23,270 · fno 93,344 · index 92 · mcx 13,257 rows (~21 MB total).
- **equity CSV contains duplicate (exchange, security_id) rows** (5 on this day). The repository dedupes (last wins).
- **fno `EXPIRY_DATE` is `MM/DD/YYYY HH:MM`** (e.g. `02/23/2027 14:00`), the same as mcx. `EXPIRY_CODE` holds `23 Feb 2027`.
- Futures rows carry dummy option fields: `STRIKE_PRICE` `-0.01` or `0`, `OPTION_TYPE` `XX` or blank. These are stored as NULL.
- fno `SYMBOL_NAME` is blank. The underlying is in `UNDERLYING_SCRIP_NAME`: `NIFTY` for index options, but the
  **full company name** (e.g. `ADANI GREEN ENERGY LTD`) for stock options. The trading symbol format is
  `NIFTY-Dec2026-28700-CE` (BSE: `SENSEX-28Jan2027-FUT`).
- MCX `SEGMENT` column is `COMMODITY`. GOLDM: `LOT_UNITS=100`, `GENERAL_FACTOR=0.1`, `DELIVERY_UNIT=GRMS`
  (price quoted per 10 g). **P&L must apply GENERAL_FACTOR**: verify the qty/lot semantics before Phase 3.
- `UPPER_LIMIT/LOWER_LIMIT` are inconsistent: MCX futures show `3,3` (%), MCX options show large integers, and
  equity bonds show odd values. **Don't use them for price sanity**; use `upper_circuit`/`lower_circuit` from quotes.
- `FREEZE_QTY` is `-1` on BSE equity (no freeze). NIFTY options: lot 65, freeze 1801.
- Index ids: NIFTY 50 = `40000001`, BANK NIFTY = `40000003` (CSV name `BANK NIFTY`), SENSEX = `40000006`.
- Index quotes have no `volume`. Depth L1 quantity can be `0.00` with a price present (MCX, market closed).
- Historical: NIFTY 5minute bars run 09:15–15:25 IST (75 bars/day). MCX GOLDM 1minute bars run 09:00–23:53 IST.
