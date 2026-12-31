#!/usr/bin/env python3
"""Caldera Trend Desk - risk-controlled crypto perp momentum bot (stdlib only).

Paper trading on predicted.gg. Prices from Kraken public OHLC (60m).
Every order is tagged mf1.<commit8>.<n> with a persistent monotonic counter.
Objective context: MPPM(gamma=10) punishes variance heavily and scores a
liquidation at the floor, so gross exposure is capped near 120% of equity,
per-symbol near 25%, a single order near 20%, with daily loss/profit guards
and per-position stops. No leverage is requested beyond the venue default;
notional caps keep effective leverage ~1.2x.
"""
import json
import os
import sys
import time
import urllib.error
import urllib.request
from datetime import datetime, timezone
from pathlib import Path

API = os.environ.get("PREDICTED_API_URL", "https://api.predicted.gg").rstrip("/")
KEY_FILE = Path(os.environ.get("PREDICTED_KEY_FILE", "~/.private/predicted-crypto-week02.json")).expanduser()
STATE_FILE = Path(os.environ.get("PREDICTED_STATE_FILE", "~/.private/predicted-crypto-week02-state.json")).expanduser()
LOG_FILE = Path(os.environ.get(
    "BOT_LOG",
    "~/workspace/goals/make-fun/predicted-crypto-week-02-submit/bot.log")).expanduser()
COMMIT8 = os.environ.get("MF_COMMIT8", "").strip()
DRY = os.environ.get("BOT_DRY", "") == "1"

# LINK-PERP.HYPERLIQUID is not listed on predicted.gg (spot only), so the
# perp universe is the five listed majors below.
UNIVERSE = [
    ("BTC-PERP.HYPERLIQUID", "XBTUSD"),
    ("ETH-PERP.HYPERLIQUID", "ETHUSD"),
    ("SOL-PERP.HYPERLIQUID", "SOLUSD"),
    ("XRP-PERP.HYPERLIQUID", "XRPUSD"),
    ("DOGE-PERP.HYPERLIQUID", "DOGEUSD"),
]
POLL_SECONDS = 300
REBALANCE_SECONDS = 1800
TRANCHE2_AFTER = 900
MIN_NOTIONAL = 500.0
MAX_GROSS = 1.20
WEAK_GROSS = 0.40
MAX_PER_SYMBOL = 0.25
MAX_ORDER_FRAC = 0.20
FLATTEN_AT = datetime(2027, 1, 4, 21, 20, tzinfo=timezone.utc)
NO_NEW_AFTER = datetime(2027, 1, 4, 21, 0, tzinfo=timezone.utc)


def log(msg):
    line = f"{datetime.now(timezone.utc).isoformat()} {msg}"
    print(line, flush=True)
    try:
        LOG_FILE.parent.mkdir(parents=True, exist_ok=True)
        with LOG_FILE.open("a") as f:
            f.write(line + "\n")
    except OSError:
        pass


def load_key():
    data = json.loads(KEY_FILE.read_text())
    return data["api_key"]


def load_state():
    if STATE_FILE.exists():
        try:
            return json.loads(STATE_FILE.read_text())
        except Exception:
            pass
    return {"n": 0, "start_ts": time.time(), "last_rebalance": 0,
            "day": None, "day_start_equity": None, "halted_day": None,
            "locked_day": None, "tranche": 0}


def save_state(st):
    STATE_FILE.parent.mkdir(parents=True, exist_ok=True)
    tmp = STATE_FILE.with_suffix(".tmp")
    tmp.write_text(json.dumps(st))
    os.chmod(tmp, 0o600)
    tmp.replace(STATE_FILE)


def http_json(url, key=None, payload=None, method=None):
    last = None
    for attempt in range(4):
        headers = {"Accept": "application/json", "User-Agent": "caldera-trend-desk"}
        if key:
            headers["Authorization"] = f"Bearer {key}"
        data = None
        if payload is not None:
            data = json.dumps(payload).encode()
            headers["Content-Type"] = "application/json"
        req = urllib.request.Request(url, data=data, headers=headers,
                                     method=method or ("POST" if payload is not None else "GET"))
        try:
            with urllib.request.urlopen(req, timeout=30) as r:
                raw = r.read()
            return json.loads(raw.decode())
        except Exception as exc:  # retry with backoff, honour Retry-After
            last = exc
            wait = 2 ** attempt * 2
            hdrs = getattr(exc, "headers", None)
            if hdrs is not None:
                ra = hdrs.get("Retry-After")
                if ra:
                    try:
                        wait = max(wait, float(ra))
                    except ValueError:
                        pass
            body = ""
            if hasattr(exc, "read"):
                try:
                    body = exc.read().decode(errors="replace")[:300]
                except Exception:
                    pass
            # 4xx (except 429) will not heal by retrying the same order.
            code = getattr(exc, "code", None)
            if code and 400 <= code < 500 and code != 429:
                raise RuntimeError(f"HTTP {code} {url}: {body}") from exc
            log(f"http retry {attempt} {url} err={exc} {body} wait={wait}")
            time.sleep(wait)
    raise RuntimeError(f"http failed {url}: {last}")


def kraken_closes(pair):
    url = f"https://api.kraken.com/0/public/OHLC?pair={pair}&interval=60"
    v = http_json(url)
    if v.get("error"):
        raise RuntimeError(f"kraken {pair} {v['error']}")
    result = v["result"]
    key = [k for k in result if k != "last"][0]
    rows = result[key]
    return [float(r[4]) for r in rows]


def momentum(closes):
    if len(closes) < 26:
        return 0.0, closes[-1]
    r6 = closes[-1] / closes[-7] - 1.0
    r24 = closes[-1] / closes[-25] - 1.0
    return 0.6 * r6 + 0.4 * r24, closes[-1]


QTY_INCREMENT = {
    "BTC-PERP.HYPERLIQUID": 0.00001,
    "ETH-PERP.HYPERLIQUID": 0.0001,
    "SOL-PERP.HYPERLIQUID": 0.01,
    "XRP-PERP.HYPERLIQUID": 1.0,
    "DOGE-PERP.HYPERLIQUID": 1.0,
}


def fmt_qty(q, symbol=None):
    q = abs(q)
    inc = QTY_INCREMENT.get(symbol or "")
    if inc:
        q = int(q / inc) * inc
    s = f"{q:.8f}".rstrip("0").rstrip(".")
    return s if s else "0"


def positions_by_symbol(key):
    v = http_json(f"{API}/v1/positions", key=key)
    items = v.get("items") or v.get("positions") or []
    out = {}
    for it in items:
        sym = it.get("symbol")
        if sym:
            out[sym] = it
    return out


def pos_qty(it):
    for k in ("qty", "quantity", "position_qty", "net_qty", "size"):
        if it.get(k) is not None:
            try:
                return float(it[k])
            except (TypeError, ValueError):
                pass
    return 0.0


def pos_avg(it):
    for k in ("avg_cost", "average_cost", "avg_entry_price", "entry_price", "cost_basis_per_share"):
        if it.get(k) is not None:
            try:
                return float(it[k])
            except (TypeError, ValueError):
                pass
    return None


def place_order(key, st, symbol, side, qty_str):
    st["n"] += 1
    save_state(st)  # counter persisted before sending: never reuse a tag
    coid = f"mf1.{COMMIT8}.{st['n']}"
    payload = {
        "client_order_id": coid,
        "symbol": symbol,
        "asset_class": "crypto",
        "side": side,
        "type": "market",
        "qty": qty_str,
        "time_in_force": "gtc",
    }
    if DRY:
        log(f"DRY order {payload}")
        return {"dry": True}
    try:
        resp = http_json(f"{API}/v1/orders", key=key, payload=payload)
    except Exception as exc:
        log(f"order {coid} {side} {qty_str} {symbol} REFUSED: {exc}")
        return {"refused": True}
    order = resp.get("order", resp) if isinstance(resp, dict) else {}
    log(f"order {coid} {side} {qty_str} {symbol} -> status={order.get('status')} "
        f"id={order.get('id') or order.get('order_id')} filled={order.get('filled_qty')}")
    return resp


def cycle(key, st):
    now = datetime.now(timezone.utc)
    acct = http_json(f"{API}/v1/account", key=key)
    equity = float(acct.get("equity") or 0)
    if equity <= 0:
        log(f"bad equity {acct.get('equity')}")
        return
    today = now.date().isoformat()
    if st.get("day") != today:
        st["day"] = today
        st["day_start_equity"] = equity
        save_state(st)
    day_ret = equity / float(st["day_start_equity"]) - 1.0 if st.get("day_start_equity") else 0.0

    scores, prices = {}, {}
    for sym, pair in UNIVERSE:
        closes = kraken_closes(pair)
        scores[sym], prices[sym] = momentum(closes)
    pos = positions_by_symbol(key)

    flatten = now >= FLATTEN_AT
    no_new = now >= NO_NEW_AFTER
    halted = st.get("halted_day") == today or day_ret <= -0.02
    locked = st.get("locked_day") == today or day_ret >= 0.025
    if day_ret <= -0.02 and st.get("halted_day") != today:
        st["halted_day"] = today
        save_state(st)
    if day_ret >= 0.025 and st.get("locked_day") != today:
        st["locked_day"] = today
        save_state(st)

    # Target weights (signed fraction of equity).
    weights = {sym: 0.0 for sym, _ in UNIVERSE}
    if not (flatten or halted or locked):
        strength = sum(abs(s) for s in scores.values()) / len(scores)
        gross = MAX_GROSS if strength >= 0.004 else WEAK_GROSS
        if day_ret <= -0.012:
            gross *= 0.5
        total_abs = sum(abs(s) for s in scores.values()) or 1.0
        for sym, _ in UNIVERSE:
            w = gross * abs(scores[sym]) / total_abs
            w = min(w, MAX_PER_SYMBOL)
            weights[sym] = w if scores[sym] >= 0 else -w
        # Tranche entry: half size first, full size ~15 minutes later.
        elapsed = time.time() - float(st.get("start_ts") or time.time())
        if elapsed < TRANCHE2_AFTER and st.get("tranche", 0) < 2:
            weights = {k: v * 0.5 for k, v in weights.items()}
            tranche = 1
        else:
            tranche = 2
    else:
        tranche = st.get("tranche", 0)

    log(f"cycle equity={equity:.2f} day_ret={day_ret:.4%} flatten={flatten} "
        f"halted={halted} locked={locked} tranche={tranche} "
        f"scores=" + ",".join(f"{s.split('-')[0]}:{scores[s]:.4%}" for s, _ in UNIVERSE) +
        " weights=" + ",".join(f"{s.split('-')[0]}:{weights[s]:.3f}" for s, _ in UNIVERSE) +
        " pos=" + ",".join(f"{s}:{pos_qty(pos[s])}" for s in pos))

    # Per-position stop: adverse move >2.5% from average cost closes it.
    stopped = set()
    for sym, it in pos.items():
        q, avg = pos_qty(it), pos_avg(it)
        price = prices.get(sym)
        if q and avg and price:
            adverse = (avg - price) / avg if q > 0 else (price - avg) / avg
            if adverse > 0.025:
                stopped.add(sym)
                weights[sym] = 0.0
                log(f"stop {sym} qty={q} avg={avg} price={price} adverse={adverse:.3%}")

    due = (time.time() - float(st.get("last_rebalance") or 0) >= REBALANCE_SECONDS
           or st.get("tranche", 0) < tranche
           or flatten or halted or locked or stopped)
    if not due and not DRY:
        log("not due for rebalance")
        return

    orders = 0
    for sym, _ in UNIVERSE:
        price = prices[sym]
        cur_qty = pos_qty(pos[sym]) if sym in pos else 0.0
        cur_notional = cur_qty * price
        target_notional = weights[sym] * equity
        delta = target_notional - cur_notional
        closing = abs(target_notional) < 1.0 and cur_qty != 0
        if closing:
            if no_new and not flatten and not (halted or locked or sym in stopped):
                continue
            qty_str = fmt_qty(cur_qty)  # exact position qty from /v1/positions
            side = "sell" if cur_qty > 0 else "buy"
            place_order(key, st, sym, side, qty_str)
            orders += 1
            continue
        if abs(delta) < MIN_NOTIONAL:
            continue
        if no_new and not flatten:
            # After the cutoff only risk-reducing orders are allowed.
            if abs(target_notional) >= abs(cur_notional):
                continue
        capped = max(-MAX_ORDER_FRAC * equity, min(MAX_ORDER_FRAC * equity, delta))
        qty = capped / price
        side = "buy" if qty > 0 else "sell"
        place_order(key, st, sym, side, fmt_qty(qty, sym))
        orders += 1

    st["last_rebalance"] = time.time()
    if tranche:
        st["tranche"] = max(st.get("tranche", 0), tranche)
    save_state(st)
    log(f"cycle done orders={orders} n={st['n']}")


def main():
    if not COMMIT8:
        print("MF_COMMIT8 is required", file=sys.stderr)
        return 2
    key = load_key()
    st = load_state()
    log(f"start commit8={COMMIT8} dry={DRY} n={st['n']} tranche={st.get('tranche')}")
    if DRY:
        cycle(key, st)
        return 0
    while True:
        try:
            cycle(key, st)
        except Exception as exc:
            log(f"cycle error: {exc}")
        time.sleep(POLL_SECONDS)


if __name__ == "__main__":
    raise SystemExit(main())
