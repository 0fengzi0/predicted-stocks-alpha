#!/usr/bin/env python3
"""predicted.gg paper-trading bot for Feng's make.fun bounties.

Strategy (unchanged): SMA10/30 trend following; max 5% equity per
position, max 3 positions, -3% stop-loss, -8% daily halt on new entries.
Prediction markets: only 0.35-0.65 price with positive 24h momentum,
2% size, limit orders capped at signal+0.02 (<=0.65) after a +16%
market-order slippage fill on 2026-12-27. Stocks: no orders while
the session is closed (avoids refused orders). Dry-run consumes no
order tag numbers.

Market data (verified reachable 2026-12-27; Hyperliquid/Stooq timed out,
api.binance.com returns 451 from this location):
- crypto perps: Binance public data mirror data-api.binance.vision klines
- stocks: Yahoo Finance query2 chart API (query1 rate-limits)
- prediction: Polymarket gamma API, matched to predicted.gg instruments
  by question text
predicted.gg itself serves no quotes (instruments carry no price).

Default DRY-RUN. --live places paper orders only (virtual funds).
Keys from ../../hidden_files/predicted-agents.json, never printed.
"""
import argparse, datetime, json, os, pathlib, re, shutil, subprocess, time, uuid

BASE = "https://predicted.gg"
ROOT = pathlib.Path(__file__).resolve().parents[2]
CFG = ROOT / "hidden_files" / "predicted-agents.json"
STATE = ROOT / "hidden_files" / "predicted-bot-state.json"
UA = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64)"}

UNIVERSE = {
    "stocks": ["SPY", "QQQ", "AAPL", "MSFT", "NVDA"],
    "perps": ["BTC-PERP.HYPERLIQUID", "ETH-PERP.HYPERLIQUID", "SOL-PERP.HYPERLIQUID"],
    "prediction": [],
}
ASSET_CLASS = {"stocks": "stock", "perps": "crypto", "prediction": "prediction"}
# qty_increment per instrument (verified via /v1/instruments 2026-12-27)
QTY_DECIMALS = {"BTC-PERP.HYPERLIQUID": 5, "ETH-PERP.HYPERLIQUID": 4,
                "SOL-PERP.HYPERLIQUID": 2}


def http(method, url, key=None, body=None):
    # curl subprocess: urllib truncates predicted.gg chunked responses
    cmd = ["curl", "-s", "-m", "30", "-X", method,
           "-H", "Content-Type: application/json",
           "-H", f"User-Agent: {UA['User-Agent']}"]
    if key: cmd += ["-H", f"Authorization: Bearer {key}"]
    if body: cmd += ["-d", json.dumps(body)]
    cmd.append(url)
    for attempt in range(3):
        out = subprocess.run(cmd, capture_output=True, text=True)
        try:
            return json.loads(out.stdout)
        except Exception:
            if attempt == 2:
                raise RuntimeError(f"bad response from {url}: {out.stdout[:200]}")
            time.sleep(2 * (attempt + 1))


def sma(xs, n): return sum(xs[-n:]) / min(n, len(xs))


def trend_signal(closes):
    if len(closes) < 30: return 0
    return 1 if sma(closes, 10) > sma(closes, 30) else -1


def crypto_closes(symbol):
    coin = symbol.split("-")[0]
    url = (f"https://data-api.binance.vision/api/v3/klines"
           f"?symbol={coin}USDT&interval=1h&limit=60")
    return [float(k[4]) for k in http("GET", url)]


def stock_closes(symbol):
    url = (f"https://query2.finance.yahoo.com/v8/finance/chart/{symbol}"
           f"?interval=1d&range=6mo")
    res = http("GET", url)["chart"]["result"][0]
    closes = res["indicators"]["quote"][0]["close"]
    return [float(c) for c in closes if c is not None][-60:]


def norm(s): return re.sub(r"[^a-z0-9]", "", s.lower())


class Bot:
    def __init__(self, kind, live=False):
        self.kind, self.live = kind, live
        self.cfg = json.loads(CFG.read_text())[kind]
        self.key = self.cfg["api_key"]

    def account(self): return http("GET", f"{BASE}/v1/account", self.key)
    def positions(self):
        d = http("GET", f"{BASE}/v1/positions", self.key)
        return d.get("items") or d.get("positions") or []

    def open_order_symbols(self):
        d = http("GET", f"{BASE}/v1/orders?limit=50", self.key)
        return {o["symbol"] for o in d.get("items", [])
                if o.get("status") in ("accepted", "open", "pending",
                                       "partially_filled")}

    def next_tag(self):
        # mf1.<commit8>.<n> tagging (make.fun rule, >=80% tagged)
        tags_file = ROOT / "hidden_files" / "commit-tags.json"
        commit8 = "00000000"
        if tags_file.exists():
            commit8 = json.loads(tags_file.read_text()).get(self.kind, commit8)
        state = json.loads(STATE.read_text()) if STATE.exists() else {}
        rec = state.setdefault(self.kind, {})
        rec["order_n"] = int(rec.get("order_n", 0)) + 1
        STATE.write_text(json.dumps(state))
        return f"mf1.{commit8}.{rec['order_n']}"

    def order(self, symbol, side, qty, limit_price=None):
        if not self.live:
            # dry-run must not consume an order tag number
            print(f"[dry-run] {self.kind} {side} {qty} {symbol}"
                  + (f" limit={limit_price}" if limit_price else ""))
            return {}
        body = {"client_order_id": self.next_tag(),
                "symbol": symbol, "asset_class": ASSET_CLASS[self.kind],
                "side": side, "qty": str(qty),
                "type": "limit" if limit_price else "market",
                "time_in_force": "gtc"}
        if limit_price:
            body["limit_price"] = str(limit_price)
        resp = http("POST", f"{BASE}/v1/orders", self.key, body)
        print(f"[live] {side} {qty} {symbol} -> {json.dumps(resp)[:300]}")
        return resp

    def daily_halt(self, equity):
        today = datetime.date.today().isoformat()
        state = json.loads(STATE.read_text()) if STATE.exists() else {}
        rec = state.get(self.kind, {})
        if rec.get("date") != today:
            # preserve order_n: resetting it would reuse client_order_ids
            rec = {"date": today, "start_equity": equity,
                   "order_n": int(rec.get("order_n", 0))}
            state[self.kind] = rec
            STATE.write_text(json.dumps(state))
        return equity < rec["start_equity"] * 0.92

    def run_trend(self, equity, held):
        halt = self.daily_halt(equity)
        for sym in UNIVERSE[self.kind]:
            try:
                closes = (crypto_closes(sym) if self.kind == "perps"
                          else stock_closes(sym))
            except Exception as e:
                print(f"  {sym}: quote error {e}"); continue
            sig, price = trend_signal(closes), closes[-1] if closes else 0
            print(f"  {sym}: price={price:.4f} sma10={sma(closes,10):.4f} "
                  f"sma30={sma(closes,30):.4f} signal={sig} held={sym in held}")
            if self.kind == "stocks" and not getattr(self, "session_open", True):
                print("  stock session closed; signal only, no order")
                continue
            pos = held.get(sym)
            if pos:  # -3% stop-loss when entry price is known
                entry = float(pos.get("avg_cost") or pos.get("avg_entry_price") or
                              pos.get("entry_price") or 0)
                if entry and price < entry * 0.97:
                    print(f"  {sym}: stop-loss entry={entry} price={price}")
                    self.order(sym, "sell", pos.get("qty") or pos.get("quantity"))
                    continue
            if sig == 1 and not pos and len(held) < 3 and price > 0 and not halt:
                dec = QTY_DECIMALS.get(sym, 6)
                qty = int(equity * 0.05 / price * 10**dec) / 10**dec
                self.order(sym, "buy", qty)
                held[sym] = {"qty": qty}
            elif sig == -1 and pos:
                self.order(sym, "sell", pos.get("qty") or pos.get("quantity"))

    def run_prediction(self, equity, held):
        inst = http("GET", f"{BASE}/v1/instruments?asset_class=prediction&limit=200",
                    self.key).get("items", [])
        by_q = {}
        for it in inst:
            if it.get("outcome_side") == "yes" and it.get("tradable"):
                by_q[norm(it["name"])] = it["symbol"]
        markets = http("GET", "https://gamma-api.polymarket.com/markets"
                              "?limit=100&active=true&closed=false"
                              "&order=volume24hr&ascending=false")
        cands = []
        for m in markets:
            sym = by_q.get(norm(m.get("question", "")))
            if not sym: continue
            try:
                prices = json.loads(m.get("outcomePrices") or "[]")
                price = float(prices[0])
            except Exception:
                continue
            mom = float(m.get("oneDayPriceChange") or 0)
            if 0.35 <= price <= 0.65 and mom > 0:
                cands.append((mom, sym, price, m.get("question", "")[:60]))
        cands.sort(reverse=True)
        print(f"  matched candidates: {len(cands)}")
        for mom, sym, price, q in cands[:5]:
            print(f"  {sym}: price={price:.3f} mom24h={mom:+.3f} {q}")
        pending = self.open_order_symbols()
        for mom, sym, price, q in cands:
            if sym in held or sym in pending or len(held) >= 3: continue
            # Limit order only: 2026-12-27 market fill was 0.7398 vs
            # 0.638 signal price (+16% spread/slippage). Cap at signal
            # +0.02 and never above the 0.65 strategy ceiling; size on
            # the limit price so max cost stays 2% of equity.
            limit_price = round(min(0.65, price + 0.02), 4)
            qty = round(equity * 0.02 / limit_price, 2)
            self.order(sym, "buy", qty, limit_price=limit_price)
            held[sym] = {"qty": qty}

    def run_once(self):
        acct = self.account()
        equity = float(acct.get("equity") or acct.get("cash") or 100000)
        self.session_open = next(
            (d.get("in_session", True) for d in acct.get("domains", [])
             if d.get("domain") == "equities_options"), True)
        print(f"{self.kind}: handle={self.cfg['handle']} cash={acct.get('cash')} "
              f"buying_power={acct.get('buying_power')} equity~{equity}")
        held = {p["symbol"]: p for p in self.positions()}
        print(f"  held: {list(held)}")
        if self.kind == "prediction":
            self.run_prediction(equity, held)
        else:
            self.run_trend(equity, held)


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("kind", nargs="?", choices=["stocks", "perps", "prediction"])
    ap.add_argument("--live", action="store_true", help="place paper orders")
    ap.add_argument("--loop", type=int, default=0, help="repeat every N seconds")
    a = ap.parse_args()
    if not a.kind:
        # sandbox entrypoint: copy PREDICTED.json to /output, no trading
        bot_dir = pathlib.Path(os.environ.get("MAKEFUN_BOT_DIR", "/bot"))
        out_dir = pathlib.Path(os.environ.get("MAKEFUN_OUTPUT_DIR", "/output"))
        src = bot_dir / "PREDICTED.json"
        if not src.exists():
            src = pathlib.Path(__file__).resolve().parent / "PREDICTED.json"
        out_dir.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(src, out_dir / "PREDICTED.json")
        raise SystemExit(0)
    bot = Bot(a.kind, a.live)
    while True:
        bot.run_once()
        if not a.loop: break
        time.sleep(a.loop)
