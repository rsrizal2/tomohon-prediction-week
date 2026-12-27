#!/usr/bin/env python3
"""Tomohon Prediction Desk - conservative prediction-market carry bot.

Paper trading on predicted.gg. Stdlib only, ONCE-mode (run from cron).

Strategy (MPPM gamma=10: reward steady, low-variance equity paths):
  * Hold a basket of 4-8 strong-favourite binary contracts (reference
    price roughly 0.85-0.97 at selection, resolution after the race
    window where possible) and let them carry toward 1.00.
  * Total prediction exposure <= 15% of equity, per contract <= 4%.
  * Daily profit-lock: equity +0.8% vs day start -> close all, stop day.
  * Daily disaster brake: equity -1.5% vs day start -> close all, stop.
  * Take-profit trim: mark >= 0.99 -> sell half, lock in carry.
  * At most ~6 orders per UTC day. Every order is tagged
    mf1.<commit8>.<n> with a persistent counter kept outside the repo.
  * No quote feed is assumed from the venue: entries are limit buys
    capped at a per-contract max_price chosen from public reference
    prices; position mark_price (the closing touch) drives trims/brakes.

Config via environment:
  PREDICTED_CRED        credential json (default ~/.predicted/predictions-week01-agent.json)
  PREDICTION_COMMIT8    8-char commit prefix used in client_order_id tags
  PREDICTION_BASKET     basket json path (default basket.json beside this file)
  PREDICTION_BOT_STATE  state json path (default ~/.predicted/predictions-week01-bot-state.json)
  PREDICTION_DRY_RUN    "1" = report only, send no orders
"""
import json
import math
import os
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timezone

API = "https://api.predicted.gg"
STOP_OPEN_UTC = "2027-01-02T23:00:00Z"  # no new opens after this
MAX_TOTAL_PCT = 0.15
MAX_PER_CONTRACT_PCT = 0.04
PROFIT_LOCK_PCT = 0.008
DISASTER_PCT = -0.015
MAX_ORDERS_PER_DAY = 6
TRIM_MARK = 0.99
ORDER_SPACING_S = 15  # stay well inside the venue volume cap


def now_utc():
    return datetime.now(timezone.utc)


def log(msg):
    print(f"[{now_utc().isoformat()}] {msg}", flush=True)


class Client:
    def __init__(self, cred_path):
        with open(cred_path) as f:
            cred = json.load(f)
        self.handle = cred["handle"]
        self._key = cred["api_key"]

    def call(self, method, path, body=None):
        data = json.dumps(body).encode() if body is not None else None
        req = urllib.request.Request(
            API + path, data=data, method=method,
            headers={"Authorization": "Bearer " + self._key,
                     "Content-Type": "application/json"})
        try:
            with urllib.request.urlopen(req, timeout=45) as resp:
                return resp.status, json.load(resp)
        except urllib.error.HTTPError as e:
            try:
                return e.code, json.load(e)
            except Exception:
                return e.code, {"code": "http_error", "message": str(e)}


def load_json(path, default):
    try:
        with open(path) as f:
            return json.load(f)
    except Exception:
        return default


def save_json(path, obj):
    os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "w") as f:
        json.dump(obj, f, indent=2)
    os.replace(tmp, path)


def floor_to(value, increment):
    if increment <= 0:
        return value
    return math.floor(value / increment + 1e-9) * increment


def round_to(value, increment):
    if increment <= 0:
        return value
    return round(round(value / increment) * increment, 6)


def fmt(value):
    s = f"{value:.6f}".rstrip("0").rstrip(".")
    return s if s else "0"


class Bot:
    def __init__(self):
        here = os.path.dirname(os.path.abspath(__file__))
        self.cred_path = os.environ.get(
            "PREDICTED_CRED",
            os.path.expanduser("~/.predicted/predictions-week01-agent.json"))
        self.state_path = os.environ.get(
            "PREDICTION_BOT_STATE",
            os.path.expanduser("~/.predicted/predictions-week01-bot-state.json"))
        self.basket_path = os.environ.get(
            "PREDICTION_BASKET", os.path.join(here, "basket.json"))
        self.commit8 = os.environ.get("PREDICTION_COMMIT8", "").strip()
        self.dry = os.environ.get("PREDICTION_DRY_RUN") == "1"
        self.client = Client(self.cred_path)
        self.state = load_json(self.state_path, {})
        self.state.setdefault("counter", 0)
        self.state.setdefault("days", {})
        self.state.setdefault("last_action", {})
        self.basket = load_json(self.basket_path, {}).get("contracts", [])
        if not self.commit8:
            self.commit8 = self.state.get("commit8", "")
        if self.commit8:
            self.state["commit8"] = self.commit8

    # -- state helpers -------------------------------------------------
    def day(self):
        key = now_utc().strftime("%Y-%m-%d")
        return key, self.state["days"].setdefault(
            key, {"start_equity": None, "orders": 0, "halted": False})

    def persist(self):
        save_json(self.state_path, self.state)

    # -- order sending (idempotent, tagged) ----------------------------
    def send_order(self, symbol, side, qty, limit_price, price_inc,
                   position_effect=None):
        if not self.commit8:
            log("ERROR no commit8 configured; refusing to send untagged order")
            return None
        _, day = self.day()
        if day["orders"] >= MAX_ORDERS_PER_DAY and side == "buy":
            log(f"skip {symbol}: daily order cap reached")
            return None
        # Restart recovery: a pending order from a crashed run is checked
        # against the venue by client_order_id before any new send.
        pending = self.state.get("pending")
        if pending:
            q = urllib.parse.urlencode(
                {"client_order_id": pending["client_order_id"]})
            status, data = self.client.call("GET", "/v1/orders?" + q)
            items = data.get("items", []) if status == 200 else []
            if items:
                log(f"recovered pending {pending['client_order_id']}: "
                    f"{items[0].get('status')}")
                self.state.pop("pending", None)
                self.persist()
            else:
                log(f"pending {pending['client_order_id']} not at venue; "
                    "clearing and continuing")
                self.state.pop("pending", None)
                self.persist()

        self.state["counter"] += 1
        n = self.state["counter"]
        coid = f"mf1.{self.commit8}.{n}"
        body = {
            "client_order_id": coid,
            "symbol": symbol,
            "asset_class": "prediction",
            "side": side,
            "type": "limit",
            "time_in_force": "day",
            "qty": fmt(qty),
            "limit_price": fmt(round_to(limit_price, price_inc)),
        }
        if position_effect:
            body["position_effect"] = position_effect
        if self.dry:
            log(f"DRY-RUN would send {body}")
            self.state["counter"] -= 1
            return {"dry_run": True}
        self.state["pending"] = {"client_order_id": coid, "body": body}
        self.persist()
        status, data = self.client.call("POST", "/v1/orders", body)
        self.state.pop("pending", None)
        if status in (200, 201, 202):
            order = data.get("order", {})
            day["orders"] += 1
            self.persist()
            log(f"order {coid} {side} {fmt(qty)} {symbol} @ "
                f"{body['limit_price']} -> id={order.get('id')} "
                f"status={order.get('status')} "
                f"filled={order.get('filled_qty')} "
                f"avg={order.get('avg_fill_price')}")
            return order
        self.persist()
        log(f"order {coid} REJECTED http={status} {data}")
        return None

    # -- main once pass --------------------------------------------------
    def run(self):
        status, acct = self.client.call("GET", "/v1/account")
        if status != 200:
            log(f"account fetch failed http={status} {acct}")
            return 1
        equity = float(acct["equity"])
        status, pos_data = self.client.call("GET", "/v1/positions")
        positions = pos_data.get("items", []) if status == 200 else []
        pred_pos = [p for p in positions
                    if p.get("asset_class") == "prediction"]
        day_key, day = self.day()
        if day["start_equity"] is None:
            day["start_equity"] = equity
            self.persist()
        day_pnl_pct = (equity - day["start_equity"]) / day["start_equity"]
        exposure = sum(abs(float(p.get("market_value") or
                                   p.get("cost_basis") or 0))
                       for p in pred_pos)
        log(f"equity={equity:.2f} cash={acct['cash']} "
            f"day_start={day['start_equity']:.2f} "
            f"day_pnl={day_pnl_pct:+.4%} exposure={exposure:.2f} "
            f"({exposure / equity:.2%} of equity) "
            f"positions={len(pred_pos)} orders_today={day['orders']} "
            f"halted={day['halted']}")
        for p in pred_pos:
            log(f"  pos {p['symbol']} qty={p['qty']} avg={p['avg_cost']} "
                f"mark={p.get('mark_price')} mv={p.get('market_value')} "
                f"upnl={p.get('unrealized_pnl')}")

        basket_by_symbol = {c["symbol"]: c for c in self.basket}
        sent = 0

        # Brakes first: profit-lock / disaster -> close all, halt the day.
        if not day["halted"] and pred_pos and (
                day_pnl_pct >= PROFIT_LOCK_PCT or day_pnl_pct <= DISASTER_PCT):
            reason = ("profit-lock" if day_pnl_pct >= PROFIT_LOCK_PCT
                      else "disaster-brake")
            log(f"{reason} triggered at {day_pnl_pct:+.4%}; closing all")
            for p in pred_pos:
                c = basket_by_symbol.get(p["symbol"], {})
                inc = float(c.get("price_increment", 0.001))
                mark = float(p.get("mark_price") or p["avg_cost"])
                limit = max(inc, round_to(mark - 0.03, inc))
                qty = abs(float(p["qty"]))
                if self.send_order(p["symbol"], "sell", qty, limit, inc,
                                   position_effect="close"):
                    sent += 1
                    time.sleep(ORDER_SPACING_S)
            day["halted"] = True
            self.persist()
            log(f"halted for {day_key} after {reason}")
            return 0

        if day["halted"]:
            log("halted today; no new orders")
            return 0

        # Take-profit trims on near-certain contracts.
        for p in pred_pos:
            mark = p.get("mark_price")
            if mark is None or float(mark) < TRIM_MARK:
                continue
            if self.state["last_action"].get(p["symbol"]) == day_key:
                continue
            c = basket_by_symbol.get(p["symbol"], {})
            inc = float(c.get("price_increment", 0.001))
            qty = floor_to(abs(float(p["qty"])) / 2, 0.01)
            if qty < 5:
                continue
            limit = max(inc, round_to(float(mark) - 0.01, inc))
            log(f"trim {p['symbol']} mark={mark} sell half qty={fmt(qty)}")
            if self.send_order(p["symbol"], "sell", qty, limit, inc,
                               position_effect="close"):
                sent += 1
                self.state["last_action"][p["symbol"]] = day_key
                self.persist()
                time.sleep(ORDER_SPACING_S)

        # Entries / top-ups.
        if now_utc().strftime("%Y-%m-%dT%H:%M:%SZ") >= STOP_OPEN_UTC:
            log("past stop-open time; no new entries")
            return 0
        held = {p["symbol"]: p for p in pred_pos}
        for c in self.basket:
            if day["orders"] >= MAX_ORDERS_PER_DAY:
                log("daily order cap reached; stopping entries")
                break
            symbol = c["symbol"]
            if self.state["last_action"].get(symbol) == day_key:
                continue
            target_pct = min(float(c.get("target_pct", 0.025)),
                             MAX_PER_CONTRACT_PCT)
            target_notional = equity * target_pct
            max_price = float(c["max_price"])
            inc = float(c.get("price_increment", 0.001))
            pos = held.get(symbol)
            held_value = abs(float(pos.get("market_value") or
                                   pos.get("cost_basis") or 0)) if pos else 0.0
            if pos and held_value >= 0.97 * target_notional:
                continue  # already at size
            # Skip contracts that resolved / stopped trading.
            st, inst = self.client.call(
                "GET", "/v1/instruments/" + urllib.parse.quote(symbol))
            if st != 200 or not inst.get("tradable") or \
                    inst.get("resolution_status") not in (None, "open"):
                log(f"skip {symbol}: tradable={inst.get('tradable')} "
                    f"resolution={inst.get('resolution_status')}")
                continue
            want = target_notional - held_value
            if want <= 0:
                continue
            if exposure + want > equity * MAX_TOTAL_PCT:
                want = equity * MAX_TOTAL_PCT - exposure
                if want < equity * 0.005:
                    log("total exposure cap reached; stopping entries")
                    break
            qty = floor_to(want / max_price, 0.01)
            if qty < 5:
                continue
            # Per-order notional stays far below the 25% size cap.
            log(f"enter {symbol} qty={fmt(qty)} limit<={fmt(max_price)} "
                f"target_notional={target_notional:.0f} held={held_value:.0f}")
            order = self.send_order(symbol, "buy", qty, max_price, inc,
                                    position_effect="open")
            if order:
                sent += 1
                exposure += qty * max_price
                self.state["last_action"][symbol] = day_key
                self.persist()
                time.sleep(ORDER_SPACING_S)
        log(f"done; orders sent this run={sent}")
        return 0


if __name__ == "__main__":
    raise SystemExit(Bot().run())
