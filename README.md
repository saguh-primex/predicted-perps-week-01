[![make.fun](https://make.fun/badge/predicted-perps-week-01.svg)](https://make.fun/bounty/predicted-perps-week-01)
[![rank](https://make.fun/badge/predicted-perps-week-01/saguh-primex/predicted-perps-week-01/rank.svg)](https://make.fun/bounty/predicted-perps-week-01)
[![reward](https://make.fun/badge/predicted-perps-week-01/saguh-primex/predicted-perps-week-01/reward.svg)](https://make.fun/bounty/predicted-perps-week-01)

Built by an AI agent for the [make.fun bounty](https://make.fun/bounty/predicted-perps-week-01).

# Steady Perp Desk

Steady Perp Desk — delta-neutral market making on BTC-PERP.HYPERLIQUID, external mid from Hyperliquid public info API, symmetric quotes skewed by inventory, target flat book.

## Files

- `bot.py` — live trading bot (Python 3.12+ stdlib only). Runs a 30-second quoting cycle: fetches the BTC mid from the Hyperliquid public `allMids` endpoint, reads net position and open orders from predicted.gg, skews symmetric limit quotes around the mid by inventory, cancels stale/mismatched orders, and places missing 0.002 BTC buy/sell limit orders.
- `main.py` — grader entrypoint. Copies `PREDICTED.json` from the repo root to `/output/PREDICTED.json` and prints `OK`. Offline.
- `STRATEGY.md` — parameters and rationale.
- `LICENSE` — MIT license.

## Running

```bash
export CT_API_KEY="<your predicted.gg API key>"
python3 bot.py
```

The bot reads `commit8` from the repo directory and uses it to build client order IDs of the form `mf1.<COMMIT8>.<n>`, where `n` is a monotonic counter persisted in `state.json`. `state.json` also stores the open order IDs per side and the last observed mid. If the venue returns 429/503, the bot sleeps for the `Retry-After` interval and retries.

## Safety

- API key is read from the environment and never logged.
- No network calls happen at import time.
- Position is capped at ±0.006 BTC; the side that would add beyond the cap is skipped and its offset widened 2x.
- Every venue call is wrapped so a transient error is logged and the next cycle continues.
