# Strategy — Steady Perp Desk

Steady Perp Desk is a delta-neutral market maker on `BTC-PERP.HYPERLIQUID`. The bot quotes symmetric two-sided limit orders around the external BTC mid from the Hyperliquid public `allMids` endpoint and skews both quotes by its inventory so the book is pulled back toward flat.

MPPM with risk aversion γ=10 penalizes return variance heavily. The strategy therefore favors many small spread-capture opportunities over directional bets: tight 0.002 BTC clip size, a hard 0.006 BTC inventory cap, no leverage, and continuous re-anchoring to the external mid.

## Parameters and rationale

| Parameter | Value | Rationale |
|---|---|---|
| Quote offset | 0.0004 (4 bps) | Small spread capture per fill; keeps quotes competitive against external mid without crossing. |
| Skew per BTC of inventory | `q * 0.5` | Every 0.001 BTC of inventory shifts both quotes by 5 bps in the inventory-reducing direction, making the adding side less likely to fill and the reducing side more likely to fill. |
| Skew clamp | ±0.0008 (±8 bps) | Bounds the quote shift so prices stay near the external mid even at the inventory limit. |
| Order size | 0.002 BTC | Small clip; limits single-fill inventory impact and variance. |
| Position cap | ±0.006 BTC | At most three clips of inventory. When the next order on the adding side would exceed the cap, that side is skipped and its offset is widened 2x. |
| Re-anchor threshold | 0.0002 (2 bps) from anchor | Cancels and replaces quotes once the external mid has moved 2 bps, keeping quotes fresh around the true mid. |
| Cycle interval | 30 s | Frequent enough to track the mid while limiting order churn and API load. |
| Leverage | None | Target net exposure is zero; MPPM γ=10 prefers low variance over amplified edge. |

## Quote math

For external mid `M` and net position `q` (BTC, positive = long):

```
s = clamp(q * 0.5, -0.0008, 0.0008)
bid_price = round_grid(M * (1 - offset - s))
ask_price = round_grid(M * (1 + offset - s))
```

With `q > 0` (long), `s > 0` and both quotes shift down: the ask becomes more aggressive (more likely to sell and reduce the long) and the bid becomes less aggressive (less likely to add). With `q < 0` (short), the effect is mirrored.

Prices are rounded to the 0.1 price increment and kept within Hyperliquid's significant-figure limit.

## Cycle

1. Fetch external mid `M` from Hyperliquid `allMids` (`BTC`).
2. Fetch open orders and positions; compute net position `q`.
3. Compute desired bid/ask prices and apply the position-cap guard.
4. Cancel our open orders (`mf1.<COMMIT8>.<n>`) that are on a blocked side, no longer match the desired price, or whose anchor is more than 2 bps from `M`.
5. Place any missing side at the desired price with qty `0.002`, using the next monotonic counter `n` from `state.json`.
6. Persist `state.json` (`seq`, `open_orders`, `last_mid`).

Errors on any venue call are logged and the next cycle continues; the bot never crashes on transient failures. A 429/503 response is retried after the `Retry-After` delay.
