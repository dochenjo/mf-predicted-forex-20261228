#!/usr/bin/env python3
"""Carry Compass — low-variance forex bot for predicted-forex-week-01.

Race maths first: five daily splits (17:00 New York cuts), ranked by
annualized MPPM at gamma=10, paid only above the cash par floor, any
liquidation scored at -100. Gamma=10 taxes variance about five-fold, so
this bot trades small, diversified and defined-risk rather than leveraged
and directional:

  * Mean reversion on the five Kraken major pairs predicted.gg lists
    (EUR-USD, GBP-USD, AUD-USD, USD-CAD, USD-CHF): fade a deviation of
    >= 12bp from the 32-hour EMA, exit as price returns to the mean.
    The race week is the thin, range-bound Christmas/New Year stretch;
    a 10-day hourly backtest on Kraken closes had this rule modestly
    positive while plain EMA trend-following lost money.
  * Trend veto: never fade a deviation that a strong 5-day move
    (> 60bp the same way) says is a real trend, not noise.
  * Sizing: ~0.55x equity notional per pair at full signal, scaled by
    realised volatility, gross capped at 2.0x equity and net USD delta
    capped at 1.2x, so a correlated dollar shock is bounded. Orders are
    tranched to <= 0.20x equity (the venue caps one order at 25%).
  * Stops: -35bp adverse price move per pair; a +30bp favourable move
    also banks the trade. Equity guards halve size below -2% and
    flatten/halt below -3.5%; a +1.5% week is locked in on the last day.
  * Calendar: flat before the New Year close (31 Dec 16:00 ET), no
    orders in the 16:55-17:15 ET rollover pause or while the market is
    shut, everything flattened on 4 Jan from 15:30 ET, well before the
    17:00 ET deadline cut.
  * Fill gate: >= 10 window fills are a hard gate, so if the pace of
    fills falls behind schedule the bot runs a tiny EUR-USD probe
    round-trip (open one cycle, close the next) instead of hoping a
    signal arrives. Every race order is tagged mf1.<commit8>.<n> with
    a persistent counter; the only crypto order ever placed is the
    never-filling $1 BTC-USD bind receipt in PREDICTED.json.

predicted.gg serves no quotes: prices and hourly closes come from
Kraken's public API, positions/equity from predicted.gg, and fills
happen at the venue touch server-side.

Env: CT_API_KEY, RACE_COMMIT8 (required); PREDICTED_API_URL / CT_API_URL,
DRY_RUN=1, ONCE=1, POLL_INTERVAL_SEC, BOT_STATE_FILE (optional).
"""

from __future__ import annotations

import json
import math
import os
import re
import shutil
import subprocess
import sys
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

USER_AGENT = "carry-compass-forex-bot"
COMMIT8_RE = re.compile(r"^[0-9a-f]{8}$")

# symbol -> Kraken pair name
PAIRS = {
    "EUR-USD.KRAKEN": "EURUSD",
    "GBP-USD.KRAKEN": "GBPUSD",
    "AUD-USD.KRAKEN": "AUDUSD",
    "USD-CAD.KRAKEN": "USDCAD",
    "USD-CHF.KRAKEN": "USDCHF",
}
# sign of USD delta for a long position in the pair
USD_DELTA_SIGN = {
    "EUR-USD.KRAKEN": -1, "GBP-USD.KRAKEN": -1, "AUD-USD.KRAKEN": -1,
    "USD-CAD.KRAKEN": +1, "USD-CHF.KRAKEN": +1,
}
ENTRY_DEV = 0.0012        # fade a >=12bp deviation from the 32h EMA
EXIT_DEV = 0.0003         # bank it back near the mean
TREND_VETO = 0.0060       # 5-day move that makes fading it a bad idea
STOP_MOVE = 0.0035        # -35bp adverse from entry price
TAKE_MOVE = 0.0030        # +30bp favourable banks the trade
BASE_FRAC = 0.55          # notional per pair at full signal, x equity
MAX_GROSS = 2.0           # sum |notional| cap, x equity
MAX_USD_DELTA = 1.2       # |net USD exposure| cap, x equity
TRANCHE_FRAC = 0.20       # max one order, x equity (venue cap is 0.25)
MIN_DELTA_FRAC = 0.03     # ignore dust rebalances
MAX_SPREAD_BP = 6.0       # skip entries when the touch is this wide
PROBE_FRAC = 0.06         # fill-gate probe size, x equity
# (checkpoint UTC, minimum fills by then) — hard gate is 10 by deadline
FILL_PACE = [
    (datetime(2026, 12, 29, 16, tzinfo=timezone.utc), 4),
    (datetime(2026, 12, 30, 16, tzinfo=timezone.utc), 7),
    (datetime(2026, 12, 31, 15, tzinfo=timezone.utc), 10),
    (datetime(2027, 1, 4, 18, tzinfo=timezone.utc), 12),
]
NEW_YEAR_FLAT = datetime(2026, 12, 31, 21, 0, tzinfo=timezone.utc)   # 16:00 ET
MARKET_REOPEN = datetime(2027, 1, 3, 22, 5, tzinfo=timezone.utc)     # 17:05 ET Sun
FINAL_FLAT = datetime(2027, 1, 4, 20, 30, tzinfo=timezone.utc)       # 15:30 ET
DEADLINE = datetime(2027, 1, 4, 22, 0, tzinfo=timezone.utc)          # 17:00 ET


# ---------------------------------------------------------------- transport
def http_json(url: str, api_key: str = "", payload: Any = None,
              timeout: int = 30) -> tuple[int, Any]:
    """JSON over curl when available (whole-body reads), else urllib.

    A single attempt only: order POSTs are never silently retried here.
    """
    headers = {"Accept": "application/json", "User-Agent": USER_AGENT}
    if api_key:
        headers["Authorization"] = f"Bearer {api_key}"
    data = None if payload is None else json.dumps(payload).encode()
    if data is not None:
        headers["Content-Type"] = "application/json"
    if shutil.which("curl"):
        cmd = ["curl", "-sS", "--max-time", str(timeout), "-w", "\n%{http_code}"]
        for name, value in headers.items():
            cmd += ["-H", f"{name}: {value}"]
        if data is not None:
            cmd += ["-X", "POST", "--data-binary", "@-"]
        proc = subprocess.run(cmd + [url], input=data, capture_output=True,
                              timeout=timeout + 15)
        if proc.returncode != 0:
            raise URLError(f"curl rc={proc.returncode}: "
                           f"{proc.stderr.decode(errors='replace')[:200]}")
        body, _, code = proc.stdout.rpartition(b"\n")
        return int(code or 0), _parse(body)
    req = Request(url, data=data, headers=headers,
                  method="POST" if data is not None else "GET")
    try:
        with urlopen(req, timeout=timeout) as resp:
            return resp.status, _parse(resp.read())
    except HTTPError as exc:
        return exc.code, _parse(exc.read())


def _parse(body: bytes) -> Any:
    try:
        return json.loads(body.decode("utf-8", errors="replace"))
    except (ValueError, UnicodeDecodeError):
        return {"raw": body.decode("utf-8", errors="replace")[:400]}


class Api:
    def __init__(self, base_url: str, api_key: str) -> None:
        self.base = base_url.rstrip("/")
        self.key = api_key

    def get(self, path: str) -> Any:
        code, doc = http_json(self.base + path, self.key)
        if code >= 400:
            raise RuntimeError(f"GET {path} -> {code}: {str(doc)[:200]}")
        return doc

    def post_order(self, payload: dict[str, Any]) -> tuple[int, Any]:
        return http_json(self.base + "/v1/orders", self.key, payload)


# ------------------------------------------------------------------- prices
def kraken_ticker() -> dict[str, dict[str, float]]:
    """Mid and spread (bp) per predicted.gg symbol, one Kraken call."""
    query = ",".join(PAIRS.values())
    code, doc = http_json(
        f"https://api.kraken.com/0/public/Ticker?assetVersion=1&pair={query}",
        timeout=20)
    if code >= 400 or not isinstance(doc, dict) or not doc.get("result"):
        raise RuntimeError(f"Kraken ticker -> {code}: {str(doc)[:160]}")
    out: dict[str, dict[str, float]] = {}
    for symbol, pair in PAIRS.items():
        row = doc["result"].get(f"{pair[:3]}/{pair[3:]}")
        if not row:
            continue
        bid, ask = float(row["b"][0]), float(row["a"][0])
        if bid > 0 and ask >= bid:
            mid = (bid + ask) / 2.0
            out[symbol] = {"mid": mid, "spread_bp": (ask - bid) / mid * 1e4}
    return out


def kraken_closes(pair: str, keep: int = 140) -> list[float]:
    """Recent hourly closes for one Kraken pair (oldest first)."""
    code, doc = http_json(
        "https://api.kraken.com/0/public/OHLC"
        f"?assetVersion=1&pair={pair}&interval=60", timeout=25)
    if code >= 400 or not isinstance(doc, dict) or not doc.get("result"):
        raise RuntimeError(f"Kraken OHLC {pair} -> {code}")
    rows = next(v for k, v in doc["result"].items() if k != "last")
    closes = [float(r[4]) for r in rows if float(r[4]) > 0]
    return closes[-keep:]


def ema(values: list[float], span: int) -> float:
    k = 2.0 / (span + 1)
    acc = values[0]
    for v in values[1:]:
        acc = v * k + acc * (1 - k)
    return acc


def unit_value_usd(symbol: str, price: float) -> float:
    """USD value of one unit of base currency in this pair."""
    base, _, quote = symbol.split(".")[0].partition("-")
    if quote == "USD":
        return price
    if base == "USD":
        return 1.0
    raise RuntimeError(f"{symbol} has no USD side")


def fnum(item: dict[str, Any], *names: str) -> float | None:
    for name in names:
        raw = item.get(name)
        if raw is not None:
            try:
                value = float(raw)
            except (TypeError, ValueError):
                continue
            if math.isfinite(value):
                return value
    return None


def market_open(now: datetime) -> bool:
    """Forex hours for this race, in UTC (ET is UTC-5 all week)."""
    if NEW_YEAR_FLAT + timedelta(hours=1) <= now < MARKET_REOPEN:
        return False  # New Year + weekend closure (31 Dec 17:00 ET .. 3 Jan 17:00 ET)
    et = now - timedelta(hours=5)
    if et.weekday() == 5:
        return False
    if et.weekday() == 6 and et.hour < 17:
        return False
    minutes = et.hour * 60 + et.minute
    if 16 * 60 + 55 <= minutes < 17 * 60 + 15:
        return False  # daily rollover pause
    if now >= DEADLINE - timedelta(minutes=5):
        return False
    return True


# ---------------------------------------------------------------------- bot
class Bot:
    def __init__(self) -> None:
        self.api = Api(os.environ.get("PREDICTED_API_URL")
                       or os.environ.get("CT_API_URL")
                       or "https://api.predicted.gg",
                       os.environ.get("CT_API_KEY", "").strip())
        if not self.api.key:
            raise RuntimeError("CT_API_KEY is required")
        self.commit8 = os.environ.get("RACE_COMMIT8", "").strip().lower()
        if not COMMIT8_RE.match(self.commit8):
            raise RuntimeError("RACE_COMMIT8 must be exactly 8 hex chars")
        self.dry_run = os.environ.get("DRY_RUN", "") == "1"
        self.state_path = Path(os.environ.get("BOT_STATE_FILE",
                                              ".bot_state.json"))
        self.state = self._load_state()

    def _load_state(self) -> dict[str, Any]:
        try:
            state = json.loads(self.state_path.read_text())
            if isinstance(state, dict):
                return state
        except (OSError, ValueError):
            pass
        return {"seq": int(time.time()), "fills_est": 0, "entries": {},
                "last_order_ts": {}, "probe_open": False,
                "start_equity": None, "halted": False}

    def save(self) -> None:
        self.state_path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.state_path.with_suffix(".tmp")
        tmp.write_text(json.dumps(self.state, indent=2))
        tmp.replace(self.state_path)

    def log(self, msg: str) -> None:
        stamp = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        print(f"[{stamp}] {msg}", flush=True)

    # ------------------------------------------------------------- orders
    def place_delta(self, symbol: str, delta_notional: float,
                    price: float, exact_close_qty: float | None = None) -> bool:
        """One market order moving signed notional by delta_notional USD."""
        unit = unit_value_usd(symbol, price)
        if exact_close_qty is not None:
            qty = abs(exact_close_qty)
        else:
            qty = abs(delta_notional) / unit
        qty = math.floor(qty * 100) / 100.0
        if qty <= 0:
            return False
        side = "buy" if delta_notional > 0 else "sell"
        self.state["seq"] += 1
        client_id = f"mf1.{self.commit8}.{self.state['seq']}"
        payload = {
            "client_order_id": client_id,
            "symbol": symbol,
            "asset_class": "fx",
            "side": side,
            "type": "market",
            "qty": f"{qty:.2f}",
            "time_in_force": "gtc",
        }
        if self.dry_run:
            self.log(f"DRY_RUN would {side} {qty:.2f} {symbol} "
                     f"(~${abs(delta_notional):,.0f}) id={client_id}")
            return True
        code, doc = self.api.post_order(payload)
        order = doc.get("order", {}) if isinstance(doc, dict) else {}
        filled = fnum(order, "filled_qty") or 0.0
        self.log(f"{side} {qty:.2f} {symbol} id={client_id} http={code} "
                 f"status={order.get('status')} filled={filled}")
        if code >= 400:
            self.log(f"  refused: {str(doc)[:220]}")
            return False
        if filled > 0:
            self.state["fills_est"] = int(self.state.get("fills_est", 0)) + 1
        self.state.setdefault("last_order_ts", {})[symbol] = time.time()
        self.save()
        return filled > 0

    # ------------------------------------------------------------ signals
    def signal(self, symbol: str, mid: float) -> dict[str, float]:
        closes = kraken_closes(PAIRS[symbol])
        if len(closes) < 60:
            raise RuntimeError(f"{symbol}: only {len(closes)} hourly closes")
        dev = mid / ema(closes, 32) - 1.0
        trend5d = closes[-1] / closes[-121] - 1.0 if len(closes) > 121 else 0.0
        rets = [closes[i] / closes[i - 1] - 1.0
                for i in range(max(1, len(closes) - 48), len(closes))]
        hourly_vol = math.sqrt(sum(r * r for r in rets) / max(1, len(rets)))
        daily_vol = hourly_vol * math.sqrt(24)
        vol_factor = min(1.3, max(0.6, 0.0035 / daily_vol)) if daily_vol else 1.0
        return {"dev": dev, "trend5d": trend5d, "vol_factor": vol_factor,
                "daily_vol": daily_vol}

    def desired_targets(self, equity: float, scale: float,
                        tick: dict[str, dict[str, float]],
                        positions: dict[str, dict[str, Any]],
                        allow_new: bool) -> dict[str, float]:
        """Signed target notional (USD) per pair for this cycle."""
        targets: dict[str, float] = {}
        for symbol in PAIRS:
            pos = positions.get(symbol)
            cur_qty = fnum(pos, "qty") if pos else 0.0
            cur_qty = cur_qty or 0.0
            price = tick.get(symbol, {}).get("mid")
            if not price:
                targets[symbol] = cur_qty  # no quote: hold (notional approx)
                continue
            try:
                sig = self.signal(symbol, price)
            except Exception as exc:
                self.log(f"{symbol} signal unavailable ({exc}); holding")
                targets[symbol] = cur_qty * unit_value_usd(symbol, price)
                continue
            dev, trend = sig["dev"], sig["trend5d"]
            entry = self.state.get("entries", {}).get(symbol)
            target = 0.0
            if cur_qty != 0 and entry:
                move = (price / entry["price"] - 1.0) * (1 if cur_qty > 0 else -1)
                if move <= -STOP_MOVE:
                    self.log(f"{symbol} stop hit ({move*1e4:.0f}bp); closing")
                elif move >= TAKE_MOVE:
                    self.log(f"{symbol} take-profit ({move*1e4:.0f}bp); closing")
                elif abs(dev) <= EXIT_DEV:
                    self.log(f"{symbol} back at mean (dev {dev*1e4:.0f}bp); closing")
                else:
                    # keep the position, sized as opened (no pyramiding)
                    target = entry["notional"]
            elif allow_new and abs(dev) >= ENTRY_DEV:
                fade = -1 if dev > 0 else 1
                if trend * dev > 0 and abs(trend) > TREND_VETO:
                    self.log(f"{symbol} dev {dev*1e4:.0f}bp but 5d trend "
                             f"{trend*1e4:.0f}bp vetoes the fade")
                elif tick[symbol]["spread_bp"] > MAX_SPREAD_BP:
                    self.log(f"{symbol} spread {tick[symbol]['spread_bp']:.1f}bp "
                             "too wide; skipping entry")
                else:
                    strength = min(1.25, abs(dev) / (2 * ENTRY_DEV))
                    frac = BASE_FRAC * strength * sig["vol_factor"] * scale
                    target = fade * frac * equity
                    self.log(f"{symbol} dev {dev*1e4:.0f}bp trend5d "
                             f"{trend*1e4:.0f}bp -> target ${target:,.0f}")
            targets[symbol] = target
        # portfolio caps: gross, then net USD delta
        gross = sum(abs(v) for v in targets.values())
        if gross > MAX_GROSS * equity:
            k = MAX_GROSS * equity / gross
            targets = {s: v * k for s, v in targets.items()}
        usd_delta = sum(USD_DELTA_SIGN[s] * v for s, v in targets.items())
        if abs(usd_delta) > MAX_USD_DELTA * equity:
            k = MAX_USD_DELTA * equity / abs(usd_delta)
            targets = {s: v * k for s, v in targets.items()}
        return targets

    # -------------------------------------------------------------- cycle
    def cycle(self) -> None:
        now = datetime.now(timezone.utc)
        account = self.api.get("/v1/account")
        equity = fnum(account, "equity") or 0.0
        if equity <= 0:
            raise RuntimeError("equity unavailable")
        if not self.state.get("start_equity"):
            self.state["start_equity"] = equity
            self.save()
        start = float(self.state["start_equity"])
        pnl_frac = equity / start - 1.0
        pos_doc = self.api.get("/v1/positions")
        positions = {str(p["symbol"]): p for p in pos_doc.get("items", [])
                     if p.get("asset_class") == "fx"}
        self.log(f"equity ${equity:,.2f} ({pnl_frac*100:+.2f}% vs start) "
                 f"positions={len(positions)} fills_est="
                 f"{self.state.get('fills_est', 0)} dry={self.dry_run}")

        if now >= DEADLINE:
            self.log("deadline passed; nothing to do")
            return
        if not market_open(now):
            self.log("market closed / rollover pause; holding")
            return

        flatten = (NEW_YEAR_FLAT <= now < MARKET_REOPEN) or now >= FINAL_FLAT
        scale = 1.0
        if pnl_frac <= -0.02:
            scale = 0.5
        if pnl_frac >= 0.025:
            scale = 0.5
        halt_new = bool(self.state.get("halted")) or flatten
        if pnl_frac <= -0.035 and not self.state.get("halted"):
            self.state["halted"] = True
            halt_new = True
            flatten = True
            self.log("drawdown guard: flattening and halting new entries")
            self.save()
        if now >= FINAL_FLAT and pnl_frac >= 0.015:
            flatten = True
            self.log("profit lock on final day: flattening")

        tick = kraken_ticker()
        if flatten:
            targets = {s: 0.0 for s in PAIRS}
        else:
            targets = self.desired_targets(equity, scale, tick, positions,
                                           allow_new=not halt_new)

        # fill-gate probe: tiny round-trip if the pace is behind
        probe_symbol = "EUR-USD.KRAKEN"
        behind = any(now >= when and int(self.state.get("fills_est", 0)) < need
                     for when, need in FILL_PACE)
        if behind and not flatten and not self.state.get("probe_open"):
            cur = fnum(positions.get(probe_symbol, {}), "qty") or 0.0
            if cur == 0 and targets.get(probe_symbol, 0.0) == 0.0:
                targets[probe_symbol] = PROBE_FRAC * equity
                self.state["probe_open"] = True
                self.log("fill pace behind: opening probe position")
                self.save()
        elif self.state.get("probe_open") and not flatten:
            # close the probe this cycle unless a real signal wants the pair
            if (abs(targets.get(probe_symbol, 0.0)) <= PROBE_FRAC * equity * 1.01
                    and probe_symbol not in self.state.get("entries", {})):
                targets[probe_symbol] = 0.0
                self.state["probe_open"] = False
                self.log("closing probe position")
                self.save()

        for symbol in PAIRS:
            pos = positions.get(symbol)
            cur_qty = (fnum(pos, "qty") if pos else 0.0) or 0.0
            price = tick.get(symbol, {}).get("mid")
            if not price:
                if cur_qty:
                    self.log(f"{symbol}: no quote, cannot manage position")
                continue
            unit = unit_value_usd(symbol, price)
            current = cur_qty * unit
            target = targets.get(symbol, 0.0)
            delta = target - current
            closing = target == 0.0 and cur_qty != 0
            if not closing and abs(delta) < MIN_DELTA_FRAC * equity:
                continue
            if closing and abs(delta) < 100:
                continue
            # adds are tranched and spaced; exits go in one order
            if not closing:
                last = float(self.state.get("last_order_ts", {}).get(symbol, 0))
                if time.time() - last < 480 and cur_qty != 0:
                    continue
                cap = TRANCHE_FRAC * equity
                delta = max(-cap, min(cap, delta))
            filled = self.place_delta(
                symbol, delta, price,
                exact_close_qty=cur_qty if closing else None)
            entries = self.state.setdefault("entries", {})
            if closing:
                entries.pop(symbol, None)
            elif cur_qty == 0 and filled:
                entries[symbol] = {"price": price, "notional": target,
                                   "opened_at": now.isoformat()}
            elif symbol in entries and filled:
                entries[symbol]["notional"] = target
            self.save()


def main() -> int:
    bot = Bot()
    poll = max(60, int(os.environ.get("POLL_INTERVAL_SEC", "600")))
    once = os.environ.get("ONCE", "") == "1" or bot.dry_run
    bot.log(f"Carry Compass starting (commit8={bot.commit8}, poll={poll}s, "
            f"dry_run={bot.dry_run})")
    while True:
        try:
            bot.cycle()
        except Exception as exc:
            bot.log(f"cycle error: {exc}")
            if once:
                raise
        if once:
            break
        time.sleep(poll)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
