# SPEC: predicted-perps-week-01 race bot (steady-perp-desk-zzdc)

Write ALL files in this repo (current dir). Python 3.12+ stdlib ONLY (urllib, json, time, hashlib, base64 — no pip deps).

## Files to write
1. `bot.py` — the live trading bot (main deliverable)
2. `main.py` — grader entrypoint: copies PREDICTED.json from repo root to /output/PREDICTED.json (create dir if needed), prints OK, exits 0. Must work offline with no network.
3. `README.md` — strategy description: "Steady Perp Desk — delta-neutral market making on BTC-PERP.HYPERLIQUID, external mid from Hyperliquid public info API, symmetric quotes skewed by inventory, target flat book."
4. `LICENSE` — MIT license.
5. `STRATEGY.md` — parameters and rationale (MPPM γ=10 favors low variance: small spread capture, inventory cap, no leverage).

## Venue API (predicted.gg, auth: `Authorization: Bearer $CT_API_KEY`, base https://api.predicted.gg)
- POST /v1/orders  body: {"client_order_id":"...","symbol":"BTC-PERP.HYPERLIQUID","asset_class":"crypto","side":"buy|sell","qty":"0.002","type":"limit","limit_price":"96123.5","time_in_force":"gtc"}  (all numbers as strings)
- DELETE /v1/orders/<order_id>  (cancel)
- GET  /v1/orders?status=open  (list open orders; response JSON has items list, each with id, client_order_id, limit_price, side)
- GET  /v1/positions
- GET  /v1/account
- Errors are {code,message,details}; on 429/503 sleep per Retry-After header.
- A limit price must be a multiple of price_increment 0.1 AND on Hyperliquid ≤5 significant figures (e.g. 96123.5 ok, 96123.45 NOT ok). Round computed prices to 0.1 grid and to ≤5 sig figs.

## External market data
POST https://api.hyperliquid.xyz/info  body {"type":"allMids"}  → JSON map, key "BTC" → mid price string. This is the reference mid.

## Strategy (quote around external mid, inventory-skewed)
- State file `state.json` in repo dir: {seq, open_orders:{side:order_id}, last_mid}.
- Every 30s cycle:
  1. Fetch external mid M.
  2. Fetch open orders + positions; net position q (BTC, positive=long). Target q=0.
  3. Offset = 0.0004 (4 bps). Skew s = clamp(q * 0.5, -0.0008, 0.0008) added to the side you want filled LESS:
     bid_price = round_grid(M * (1 - offset + s)), ask_price = round_grid(M * (1 + offset + s))
  4. Cancel any of our open orders whose price is stale (mid moved > 0.0002 from their anchor) or that no longer match desired prices; then place missing side orders:
     buy limit at bid_price, sell limit at ask_price, qty "0.002".
  5. client_order_id MUST be exactly `mf1.<COMMIT8>.<n>` where COMMIT8 is read from file `commit8` in repo dir (8 lowercase hex chars, already created) and n is a per-repo monotonic counter persisted in state.json (format: n as decimal integer string, increments on EVERY accepted order, starting 1).
  6. Persist state after each cycle. Wrap every venue call in try/except; on unexpected error log and continue next cycle. Never crash.
- Position cap: never let |q| exceed 0.006 BTC; if exceeded, skip the side that adds and widen that side's offset by 2x.
- Logging: one line per action to stdout with UTC timestamp.
- total exposure cap: none needed (25% equity cap enforced by venue).

## Hard requirements
- Never print the API key. Read CT_API_KEY from environment.
- No network calls at import time; main() guarded by `if __name__ == "__main__":`.
- Run `python3 -m py_compile bot.py main.py` at the end and report the result.
