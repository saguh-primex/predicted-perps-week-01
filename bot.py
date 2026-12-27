#!/usr/bin/env python3
"""Steady Perp Desk — delta-neutral market making on BTC-PERP.HYPERLIQUID.

Quotes symmetrically around the external Hyperliquid mid, skews prices by
inventory to pull the net position back toward flat, and re-anchors on a
fixed 30s cycle. Standard library only.
"""

import json
import os
import re
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timezone
from decimal import Decimal, ROUND_HALF_UP
from pathlib import Path

BASE_URL = "https://api.predicted.gg"
HL_INFO_URL = "https://api.hyperliquid.xyz/info"
SYMBOL = "BTC-PERP.HYPERLIQUID"
ASSET_CLASS = "crypto"
QTY = "0.002"
QTY_F = 0.002
OFFSET = 0.0004
STALE_THRESHOLD = 0.0002
SKEW_PER_BTC = 0.5
SKEW_MAX = 0.0008
POSITION_CAP = 0.006
CYCLE_SECONDS = 30
HTTP_TIMEOUT = 15
MAX_RETRIES = 3
EQUITY_LOG_EVERY = 10

REPO_DIR = Path(__file__).resolve().parent
STATE_PATH = REPO_DIR / "state.json"
COMMIT8_PATH = REPO_DIR / "commit8"

ANCHORS = {}
INSTRUMENT_TICK = Decimal("0.1")


class VenueError(Exception):
    def __init__(self, status, message):
        super().__init__(f"status={status} {message}")
        self.status = status
        self.message = message


def log(message):
    stamp = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%f")[:-3] + "Z"
    print(f"{stamp} {message}", flush=True)


def clamp(value, low, high):
    return max(low, min(high, value))


def round_price(price):
    """Round to the instrument tick, respecting Hyperliquid's 5-sig-fig limit."""
    d = Decimal(str(price))
    q = d.quantize(INSTRUMENT_TICK, rounding=ROUND_HALF_UP)
    # Hyperliquid 5-sig-fig rule: step up to the coarsest grid that keeps
    # at most 5 significant figures.
    if q != 0:
        step = Decimal(1).scaleb(q.adjusted() - 4)
        if step > INSTRUMENT_TICK:
            q = q.quantize(step, rounding=ROUND_HALF_UP)
    return q


def format_price(price):
    return format(price, "f")


def read_commit8():
    raw = COMMIT8_PATH.read_text(encoding="utf-8").strip().lower()
    if not re.fullmatch(r"[0-9a-f]{8}", raw):
        raise ValueError("commit8 must be 8 lowercase hex chars")
    return raw


def load_state():
    state = {"seq": 0, "open_orders": {}, "last_mid": None}
    try:
        with open(STATE_PATH, "r", encoding="utf-8") as fh:
            loaded = json.load(fh)
    except FileNotFoundError:
        return state
    except Exception as exc:
        log(f"state load failed: {type(exc).__name__}; starting fresh")
        return state
    if isinstance(loaded, dict):
        seq = loaded.get("seq")
        if isinstance(seq, int) and seq >= 0:
            state["seq"] = seq
        orders = loaded.get("open_orders")
        if isinstance(orders, dict):
            state["open_orders"] = {
                str(k): str(v) for k, v in orders.items() if v
            }
        mid = loaded.get("last_mid")
        if isinstance(mid, (int, float)):
            state["last_mid"] = float(mid)
    return state


def save_state(state):
    tmp = STATE_PATH.with_suffix(".json.tmp")
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump(state, fh, indent=2, sort_keys=True)
        fh.write("\n")
    os.replace(tmp, STATE_PATH)


def venue_request(method, path, body=None):
    api_key = os.environ.get("CT_API_KEY", "")
    headers = {
        "Authorization": f"Bearer {api_key}",
        "Accept": "application/json",
    }
    data = None
    if body is not None:
        data = json.dumps(body).encode("utf-8")
        headers["Content-Type"] = "application/json"
    url = BASE_URL + path
    last_err = None
    for attempt in range(MAX_RETRIES + 1):
        req = urllib.request.Request(url, data=data, headers=headers, method=method)
        try:
            with urllib.request.urlopen(req, timeout=HTTP_TIMEOUT) as resp:
                raw = resp.read().decode("utf-8", errors="replace")
                return json.loads(raw) if raw.strip() else {}
        except urllib.error.HTTPError as exc:
            status = exc.code
            try:
                detail = exc.read().decode("utf-8", errors="replace")[:300]
            except Exception:
                detail = ""
            last_err = VenueError(status, detail)
            if status in (429, 503) and attempt < MAX_RETRIES:
                retry_after = exc.headers.get("Retry-After") if exc.headers else None
                try:
                    delay = float(retry_after)
                except (TypeError, ValueError):
                    delay = 2.0 ** attempt
                delay = clamp(delay, 0.2, 30.0)
                log(f"venue {method} {path} -> {status}; sleeping {delay:.1f}s")
                time.sleep(delay)
                continue
            raise last_err
        except Exception as exc:
            raise VenueError(0, f"{type(exc).__name__}: {str(exc)[:200]}")
    raise last_err or VenueError(0, "request failed")


def fetch_mid():
    data = json.dumps({"type": "allMids"}).encode("utf-8")
    req = urllib.request.Request(
        HL_INFO_URL,
        data=data,
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=HTTP_TIMEOUT) as resp:
        payload = json.loads(resp.read().decode("utf-8"))
    mid = float(payload["BTC"])
    if not mid > 0:
        raise ValueError("non-positive BTC mid")
    return mid


def _extract_items(payload):
    if isinstance(payload, list):
        return payload
    if isinstance(payload, dict):
        for key in ("items", "positions", "data", "results"):
            value = payload.get(key)
            if isinstance(value, list):
                return value
    return []


def fetch_position():
    payload = venue_request("GET", "/v1/positions")
    total = 0.0
    for item in _extract_items(payload):
        if not isinstance(item, dict):
            continue
        sym = item.get("symbol") or item.get("instrument") or item.get("market")
        if sym and sym != SYMBOL:
            continue
        value = None
        for key in ("net_qty", "signed_qty", "position_qty", "position", "qty", "size", "quantity"):
            if key in item and item[key] not in (None, ""):
                try:
                    value = float(item[key])
                    break
                except (TypeError, ValueError):
                    continue
        if value is None:
            continue
        side = str(item.get("side", "")).lower()
        if side == "sell" and value > 0:
            value = -value
        total += value
    return total


def fetch_open_orders():
    payload = venue_request("GET", "/v1/orders?status=open")
    return [o for o in _extract_items(payload) if isinstance(o, dict)]

def fetch_price_increment():
    payload = venue_request("GET", f"/v1/instruments?asset_class={ASSET_CLASS}")
    for item in _extract_items(payload):
        if not isinstance(item, dict):
            continue
        sym = item.get("symbol") or item.get("instrument") or item.get("market")
        if sym and sym != SYMBOL:
            continue
        raw = item.get("price_increment")
        if raw in (None, ""):
            continue
        try:
            tick = Decimal(str(raw))
        except Exception:
            continue
        if tick > 0:
            return tick
    raise ValueError(f"price_increment missing for {SYMBOL}")

def fetch_equity():
    payload = venue_request("GET", "/v1/account")
    containers = [payload]
    if isinstance(payload, dict) and isinstance(payload.get("account"), dict):
        containers.append(payload["account"])
    for container in containers:
        if not isinstance(container, dict):
            continue
        for key in ("equity", "account_value", "net_liquidation", "total_equity", "balance"):
            if key in container and container[key] not in (None, ""):
                try:
                    return float(container[key])
                except (TypeError, ValueError):
                    continue
    return None


def place_order(commit8, n, side, price):
    cid = f"mf1.{commit8}.{n}"
    body = {
        "client_order_id": cid,
        "symbol": SYMBOL,
        "asset_class": ASSET_CLASS,
        "side": side,
        "qty": QTY,
        "type": "limit",
        "limit_price": format_price(price),
        "time_in_force": "gtc",
    }
    resp = venue_request("POST", "/v1/orders", body)
    order_id = None
    if isinstance(resp, dict):
        order_id = resp.get("id")
        if not order_id and isinstance(resp.get("order"), dict):
            order_id = resp["order"].get("id")
        if not order_id and isinstance(resp.get("items"), list) and resp["items"]:
            first = resp["items"][0]
            if isinstance(first, dict):
                order_id = first.get("id")
    if not order_id:
        order_id = cid
    return cid, str(order_id)


def cancel_order(order_id):
    encoded = urllib.parse.quote(str(order_id), safe="")
    venue_request("DELETE", f"/v1/orders/{encoded}")


def implied_anchor(side, price):
    if side == "buy" and price > 0:
        return price / (1.0 - OFFSET)
    if side == "sell" and price > 0:
        return price / (1.0 + OFFSET)
    return price


def run_cycle(state, commit8):
    prefix = f"mf1.{commit8}."

    try:
        mid = fetch_mid()
    except Exception as exc:
        log(f"mid fetch failed: {type(exc).__name__}: {str(exc)[:200]}")
        return
    log(f"mid BTC={mid:.2f}")

    try:
        q = fetch_position()
    except Exception as exc:
        log(f"positions fetch failed: {type(exc).__name__}: {str(exc)[:200]}")
        return
    log(f"position q={q:.6f}")

    skew = clamp(q * SKEW_PER_BTC, -SKEW_MAX, SKEW_MAX)
    bid_offset = OFFSET
    ask_offset = OFFSET
    block_buy = q + QTY_F > POSITION_CAP + 1e-9
    block_sell = q - QTY_F < -POSITION_CAP - 1e-9
    if block_buy:
        bid_offset *= 2
        log(f"position cap guard: skip buy side (q={q:.6f})")
    if block_sell:
        ask_offset *= 2
        log(f"position cap guard: skip sell side (q={q:.6f})")

    bid_price = round_price(mid * (1.0 - bid_offset - skew))
    ask_price = round_price(mid * (1.0 + ask_offset - skew))
    desired = {}
    if not block_buy:
        desired["buy"] = bid_price
    if not block_sell:
        desired["sell"] = ask_price
    log(
        "quotes "
        f"bid={format_price(bid_price) if not block_buy else 'skip'} "
        f"ask={format_price(ask_price) if not block_sell else 'skip'} "
        f"skew={skew:.6f}"
    )

    try:
        open_orders = fetch_open_orders()
    except Exception as exc:
        log(f"open orders fetch failed: {type(exc).__name__}: {str(exc)[:200]}")
        return

    kept = {}
    for order in open_orders:
        cid = str(order.get("client_order_id", ""))
        if not cid.startswith(prefix):
            continue
        oid = str(order.get("id", ""))
        side = str(order.get("side", "")).lower()
        try:
            order_price = float(order.get("limit_price"))
        except (TypeError, ValueError):
            order_price = None

        cancel_reason = None
        if side not in desired:
            cancel_reason = "side blocked"
        elif order_price is None:
            cancel_reason = "bad price"
        elif abs(order_price - float(desired[side])) > 1e-9:
            cancel_reason = "price mismatch"
        else:
            anchor = ANCHORS.get(cid) or implied_anchor(side, order_price)
            if anchor > 0 and abs(mid - anchor) / anchor > STALE_THRESHOLD:
                cancel_reason = "stale anchor"

        if cancel_reason:
            try:
                cancel_order(oid)
                log(f"cancel {side} order_id={oid} cid={cid} reason={cancel_reason}")
                ANCHORS.pop(cid, None)
            except Exception as exc:
                log(
                    f"cancel failed order_id={oid}: "
                    f"{type(exc).__name__}: {str(exc)[:200]}"
                )
                # Unknown state; leave it out of the kept map so it is retried.
        elif side in kept:
            # Duplicate order on the same side; cancel the extra.
            try:
                cancel_order(oid)
                log(f"cancel duplicate {side} order_id={oid} cid={cid}")
                ANCHORS.pop(cid, None)
            except Exception as exc:
                log(
                    f"cancel duplicate failed order_id={oid}: "
                    f"{type(exc).__name__}: {str(exc)[:200]}"
                )
        else:
            kept[side] = oid

    for side in ("buy", "sell"):
        if side not in desired or side in kept:
            continue
        n = state["seq"] + 1
        try:
            cid, oid = place_order(commit8, n, side, desired[side])
        except Exception as exc:
            log(
                f"place {side} failed price={format_price(desired[side])}: "
                f"{type(exc).__name__}: {str(exc)[:200]}"
            )
            continue
        state["seq"] = n
        kept[side] = oid
        ANCHORS[cid] = mid
        log(
            f"place {side} qty={QTY} price={format_price(desired[side])} "
            f"cid={cid} order_id={oid}"
        )
        try:
            save_state(state)
        except Exception as exc:
            log(f"state save failed: {type(exc).__name__}: {str(exc)[:200]}")

    state["open_orders"] = kept
    state["last_mid"] = mid
    try:
        save_state(state)
        log(
            f"state saved seq={state['seq']} open_orders={kept} "
            f"last_mid={mid:.2f}"
        )
    except Exception as exc:
        log(f"state save failed: {type(exc).__name__}: {str(exc)[:200]}")


def main():
    global INSTRUMENT_TICK
    if not os.environ.get("CT_API_KEY"):
        log("warning: CT_API_KEY is not set")
    try:
        commit8 = read_commit8()
    except Exception as exc:
        log(f"fatal: cannot read commit8: {type(exc).__name__}: {exc}")
        return
    try:
        INSTRUMENT_TICK = fetch_price_increment()
        log(f"instrument tick={INSTRUMENT_TICK}")
    except Exception as exc:
        log(
            f"instrument fetch failed, using default tick={INSTRUMENT_TICK}: "
            f"{type(exc).__name__}: {str(exc)[:200]}"
        )
    state = load_state()
    log(f"starting steady-perp-desk commit8={commit8} seq={state['seq']}")
    cycle = 0
    while True:
        cycle += 1
        started = time.monotonic()
        try:
            run_cycle(state, commit8)
        except KeyboardInterrupt:
            log("shutdown requested")
            return
        except Exception as exc:
            log(f"cycle error: {type(exc).__name__}: {str(exc)[:200]}")
        if cycle % EQUITY_LOG_EVERY == 0:
            try:
                equity = fetch_equity()
                if equity is None:
                    log(f"account equity unavailable cycle={cycle}")
                else:
                    log(f"account equity={equity:.2f} cycle={cycle}")
            except Exception as exc:
                log(
                    f"equity fetch failed: {type(exc).__name__}: {str(exc)[:200]}"
                )
        elapsed = time.monotonic() - started
        time.sleep(max(0.0, CYCLE_SECONDS - elapsed))


if __name__ == "__main__":
    main()
