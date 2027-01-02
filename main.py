#!/usr/bin/env python3
"""predicted.gg paper-trading bot for Feng's make.fun bounties.

Strategy (unchanged): SMA10/30 trend following; max 5% equity per
position, max 3 positions, -3% stop-loss, -8% daily halt on new entries.
Prediction markets: only 0.35-0.65 price with 24h momentum
+0.03..+0.10 (floor added 2026-12-28: a +0.010 candidate would have
paid a limit 0.015 above signal -- momentum smaller than the
concession; ceiling added 2026-12-28 21:14 review: both filled
entries chased +0.128/+0.165 one-day spikes and collapsed to
0.227/0.018 marks -- a >10pp one-day binary repricing is a spike
already priced in, not a trend to chase), 2% size, max 0
concurrent positions, i.e. new entries paused (tightened 3 -> 2
on 2026-12-28 for expiry concentration, 2 -> 1 on 2027-01-02,
then 1 -> 0 on 2027-01-02 09:14 review: all three prediction
fills lost -- Hasina settled -100%, the Israel-Iran ceasefire
position left the positions list with no cash credit, i.e.
settled at 0 against 0.56 cost, and Taiz marks 0.006 vs 0.7398
cost -- the sleeve is -6.2% with no stop-loss or exit rule, and
no candidate (e.g. JD Vance 2028 nomination) can resolve before
the 2027-01-03 contest end, so a fresh 2% binary would be pure
mark-to-market variance with no resolution payoff. A cap of 1
only blocked entries while a position was held; with the
ceasefire gone, Taiz settling before the contest end would free
the slot and let the bot chase one more binary in the final
day, so the cap is 0 for the remainder), limit
orders capped at signal+0.01 (<=0.65; the cap was signal+0.02 after
a +16% market-order slippage fill on 2026-12-27, tightened
2027-01-01: the Israel-Iran ceasefire entry filled exactly at the
+0.02 cap, 0.56 vs 0.54 signal, and marked 0.494 within hours --
paying 3.7% over signal for a binary that cannot resolve before
the contest ends is concession without compensation; all three
prediction fills to date are losing), floored to the venue's
0.01 price step (price_increment refusals, 2026-12-28). Stocks: no
orders outside the US regular session -- the account domain's
in_session flag turns True in extended hours (premarket from 04:00
ET) but market orders there are refused extended_hours_limit_only
(QQQ, 2026-12-28 17:09 CST, burning an order tag number), so the
flag is ANDed with a weekday 09:30-16:00 America/New_York window.
Dry-run consumes no order tag numbers. Perps entries additionally
require SMA10 >= SMA30 * 1.001 (added 2026-12-30): the three
2026-12-29 hourly entries crossed with only 0.01-0.09% SMA
separation -- less than the ~0.09% round-trip fees -- and BTC/ETH
were flipped back out the same day at a loss; a sub-0.10% hourly
crossover is noise, not a trend. Exits still trigger on the plain
flip (risk-reducing, never delayed); stocks use daily bars, where
the same separation is not hourly noise, so they are unchanged.

Market data (verified reachable 2026-12-27; Hyperliquid/Stooq timed out,
api.binance.com returns 451 from this location):
- crypto perps: Binance public data mirror data-api.binance.vision klines
- stocks: Yahoo Finance query2 chart API (query1 rate-limits); the
  daily series can lag meta.regularMarketPrice by a session (seen
  2026-12-29: last bar 12-24, meta the 12-28 close), so stock_closes
  splices the meta price in when dated on/after the last bar
- prediction: Polymarket gamma API, matched to predicted.gg instruments
  by question text
predicted.gg itself serves no quotes (instruments carry no price).

News overlay (added 2026-12-27, Feng's request): free RSS only, no keys
(CoinTelegraph + Decrypt for crypto, Yahoo Finance for stocks; CoinDesk
429s from here). Lexicon sentiment on headlines matching symbol keywords.
News is auxiliary only: base size 4% of equity; score>=+2 with a long
trend signal and >=3 matched headlines -> 5% (the cap; the matched>=3
floor was added 2026-12-28 after SOL was boosted to 5% on 2 headlines);
score<=-3 blocks new entries and tightens the stop to -1.5%; score -2
-> 2.5% size. Entry block/shrink also require >=3 matched headlines
(added 2026-12-29: the boost side got that floor on 2026-12-28, but
a single headline could still block/halve an entry -- QQQ scored
-2 on 1 matched headline; one headline's lexicon hit is noise either
way). The stop tightening stays single-headline: it only reduces
risk on an open position. Exits on trend flip are never blocked. No
matching news -> base size, strategy unchanged. Prediction markets get
no news overlay (no reliable keyword mapping), but do get the -8%
daily halt on new entries and, like trend symbols, skip symbols with
a pending order (both added 2026-12-28). The trend pending-order
guard is side-aware (2026-12-28 05:14 review): a pending buy must
not block a stop-loss/trend-flip sell; only a pending sell does.

Default DRY-RUN. --live places paper orders only (virtual funds).
Keys from ../../hidden_files/predicted-agents.json, never printed.
"""
import argparse, datetime, json, math, os, pathlib, re, shutil, subprocess, time, uuid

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


def us_regular_session(now=None):
    """Weekday 09:30-16:00 America/New_York. The venue's in_session
    flag also covers extended hours, where market orders are refused,
    so stocks require both (see module docstring). Holidays still
    rely on in_session being False."""
    from zoneinfo import ZoneInfo
    now = now or datetime.datetime.now(datetime.timezone.utc)
    et = now.astimezone(ZoneInfo("America/New_York"))
    return (et.weekday() < 5
            and datetime.time(9, 30) <= et.time() < datetime.time(16, 0))


def crypto_closes(symbol):
    coin = symbol.split("-")[0]
    url = (f"https://data-api.binance.vision/api/v3/klines"
           f"?symbol={coin}USDT&interval=1h&limit=60")
    # Binance intermittently returns an error object instead of a kline
    # list (seen 2026-12-27 15:10/17:15 CST, "string index out of
    # range"), which silently skipped that symbol's stop-loss/exit
    # check for the hour. Validate the payload and retry.
    last = None
    for attempt in range(3):
        data = http("GET", url)
        if isinstance(data, list) and data:
            return [float(k[4]) for k in data]
        last = data
        time.sleep(2 * (attempt + 1))
    raise RuntimeError(f"bad klines response for {coin}: {str(last)[:120]}")


def stock_closes(symbol):
    url = (f"https://query2.finance.yahoo.com/v8/finance/chart/{symbol}"
           f"?interval=1d&range=6mo")
    res = http("GET", url)["chart"]["result"][0]
    closes = res["indicators"]["quote"][0]["close"]
    stamps = res.get("timestamp") or []
    pairs = [(t, float(c)) for t, c in zip(stamps, closes) if c is not None]
    if not pairs:
        raise RuntimeError(f"no daily bars for {symbol}")
    # Yahoo's daily series can lag its own meta block: on 2026-12-29
    # 09:09 CST the last bar was still 2026-12-24 while meta carried
    # the 2026-12-28 close (QQQ 678.67 vs stale bar 680.84), so the
    # stop-loss/sizing price and SMA were a session stale. Splice the
    # meta regular-market price in when it is dated on/after the last
    # bar (append if a newer session, replace if the same session --
    # intraday it is the fresher print). An older meta (weekend/
    # holiday) leaves the series untouched.
    from zoneinfo import ZoneInfo
    meta = res.get("meta") or {}
    mprice, mtime = meta.get("regularMarketPrice"), meta.get("regularMarketTime")
    if mprice and mtime:
        et = ZoneInfo("America/New_York")
        mdate = datetime.datetime.fromtimestamp(mtime, et).date()
        bdate = datetime.datetime.fromtimestamp(pairs[-1][0], et).date()
        if mdate > bdate:
            pairs.append((mtime, float(mprice)))
        elif mdate == bdate:
            pairs[-1] = (pairs[-1][0], float(mprice))
    return [c for _, c in pairs][-60:]


def norm(s): return re.sub(r"[^a-z0-9]", "", s.lower())


# --- news overlay -------------------------------------------------------
NEWS_FEEDS = {
    "perps": ["https://cointelegraph.com/rss", "https://decrypt.co/feed"],
    "stocks": ["https://feeds.finance.yahoo.com/rss/2.0/headline"
               "?s=SPY,QQQ,AAPL,MSFT,NVDA&region=US&lang=en-US"],
}
NEWS_KEYWORDS = {
    "BTC-PERP.HYPERLIQUID": ["bitcoin", "btc"],
    "ETH-PERP.HYPERLIQUID": ["ethereum", "eth ", "ether"],
    "SOL-PERP.HYPERLIQUID": ["solana", "sol "],
    "SPY": ["s&p 500", "s&p500", "spy", "stock market", "wall street"],
    "QQQ": ["nasdaq", "qqq", "tech stocks"],
    "AAPL": ["apple", "iphone", "aapl"],
    "MSFT": ["microsoft", "msft", "azure"],
    "NVDA": ["nvidia", "nvda", "jensen huang"],
}
POS_WORDS = ["surge", "soar", "rally", "jump", "gain", "rise", "rises",
             "record high", "all-time high", "breakout", "bullish",
             "approval", "approved", "adoption", "partnership", "upgrade",
             "beat", "beats", "strong", "growth", "buyback", "dividend",
             "inflow", "accumulate", "milestone", "launch"]
NEG_WORDS = ["crash", "plunge", "drop", "fall", "falls", "slump", "selloff",
             "sell-off", "bearish", "hack", "exploit", "breach", "lawsuit",
             "ban", "banned", "crackdown", "investigation", "fraud",
             "bankrupt", "outflow", "downgrade", "miss", "misses", "weak",
             "layoff", "recall", "halt", "liquidation", "fear", "warning"]


def fetch_news(kind):
    """Headlines (title+summary, lowercased) from free RSS, 30-min cache.
    Any failure returns [] so the base strategy runs untouched."""
    cache = ROOT / "hidden_files" / "news-cache.json"
    try:
        data = json.loads(cache.read_text()) if cache.exists() else {}
    except Exception:
        data = {}
    rec = data.get(kind, {})
    if time.time() - rec.get("ts", 0) < 1800 and rec.get("items") is not None:
        return rec["items"]
    import xml.etree.ElementTree as ET
    items = []
    for url in NEWS_FEEDS.get(kind, []):
        try:
            out = subprocess.run(
                ["curl", "-s", "-m", "20", "-H",
                 f"User-Agent: {UA['User-Agent']}", url],
                capture_output=True, text=True).stdout
            root = ET.fromstring(out)
            for it in root.iter("item"):
                title = it.findtext("title") or ""
                desc = re.sub(r"<[^>]+>", " ", it.findtext("description") or "")
                items.append(f"{title} {desc}".lower())
        except Exception as e:
            print(f"  news feed error {url}: {e}")
    try:
        data[kind] = {"ts": time.time(), "items": items}
        cache.parent.mkdir(parents=True, exist_ok=True)
        cache.write_text(json.dumps(data))
    except Exception:
        pass
    return items


def news_score(kind, symbol, headlines):
    """Lexicon sentiment over headlines mentioning the symbol.
    Returns (score, matched_count)."""
    kws = NEWS_KEYWORDS.get(symbol, [])
    score, matched = 0, 0
    for h in headlines:
        if not any(k in h for k in kws):
            continue
        matched += 1
        score += sum(1 for w in POS_WORDS if w in h)
        score -= sum(1 for w in NEG_WORDS if w in h)
    return score, matched


class Bot:
    def __init__(self, kind, live=False):
        self.kind, self.live = kind, live
        self.cfg = json.loads(CFG.read_text())[kind]
        self.key = self.cfg["api_key"]

    def account(self): return http("GET", f"{BASE}/v1/account", self.key)
    def positions(self):
        d = http("GET", f"{BASE}/v1/positions", self.key)
        return d.get("items") or d.get("positions") or []

    def open_order_sides(self):
        """symbol -> set of sides with a working order."""
        d = http("GET", f"{BASE}/v1/orders?limit=50", self.key)
        sides = {}
        for o in d.get("items", []):
            if o.get("status") in ("accepted", "open", "pending",
                                   "partially_filled"):
                sides.setdefault(o["symbol"], set()).add(o.get("side"))
        return sides

    def open_order_symbols(self):
        return set(self.open_order_sides())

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
        pending = self.open_order_sides()
        headlines = fetch_news(self.kind)
        print(f"  news: {len(headlines)} headlines from "
              f"{len(NEWS_FEEDS.get(self.kind, []))} feeds")
        for sym in UNIVERSE[self.kind]:
            try:
                closes = (crypto_closes(sym) if self.kind == "perps"
                          else stock_closes(sym))
            except Exception as e:
                print(f"  {sym}: quote error {e}"); continue
            sig, price = trend_signal(closes), closes[-1] if closes else 0
            nscore, nmatch = news_score(self.kind, sym, headlines)
            print(f"  {sym}: price={price:.4f} sma10={sma(closes,10):.4f} "
                  f"sma30={sma(closes,30):.4f} signal={sig} held={sym in held} "
                  f"news_score={nscore:+d} news_matched={nmatch}")
            if self.kind == "stocks" and not getattr(self, "session_open", True):
                print("  stock session closed; signal only, no order")
                continue
            pos = held.get(sym)
            pending_sides = pending.get(sym, set())
            if pos:  # stop-loss; strong negative news tightens it to -1.5%
                entry = float(pos.get("avg_cost") or pos.get("avg_entry_price") or
                              pos.get("entry_price") or 0)
                stop = 0.985 if nscore <= -3 else 0.97
                if entry and price < entry * stop:
                    if "sell" in pending_sides:
                        print(f"  {sym}: stop-loss triggered but a sell "
                              f"order is already pending; skip")
                    else:
                        # a pending buy must not block the exit
                        print(f"  {sym}: stop-loss entry={entry} price={price} "
                              f"stop={stop} news_score={nscore:+d}")
                        self.order(sym, "sell",
                                   pos.get("qty") or pos.get("quantity"))
                    continue
            if sig == 1 and not pos and len(held) < 3 and price > 0 and not halt:
                if self.kind == "perps" and sma(closes, 10) < sma(closes, 30) * 1.001:
                    # hourly crossover with <0.10% SMA separation is
                    # noise below round-trip fees (see docstring);
                    # exits are unaffected
                    print(f"  {sym}: SMA gap "
                          f"{(sma(closes,10)/sma(closes,30)-1)*100:.3f}% "
                          f"< 0.10%; skip entry")
                    continue
                if pending_sides:
                    # a working order already covers this symbol; a
                    # second entry could double the position
                    print(f"  {sym}: pending order exists; skip entry")
                    continue
                # news overlay sizing: base 4%, cap 5%; both the boost
                # and the block/shrink need >=3 matched headlines so
                # one headline cannot move size either way
                if nscore <= -3 and nmatch >= 3:
                    print(f"  {sym}: new entry blocked by news "
                          f"score={nscore:+d} matched={nmatch}")
                    continue
                frac = (0.05 if nscore >= 2 and nmatch >= 3
                        else 0.025 if nscore <= -2 and nmatch >= 3
                        else 0.04)
                dec = QTY_DECIMALS.get(sym, 6)
                qty = int(equity * frac / price * 10**dec) / 10**dec
                print(f"  {sym}: entry size {frac:.1%} of equity "
                      f"(news_score={nscore:+d})")
                self.order(sym, "buy", qty)
                held[sym] = {"qty": qty}
            elif sig == -1 and pos:
                if "sell" in pending_sides:
                    print(f"  {sym}: trend-flip exit already pending; skip")
                else:
                    self.order(sym, "sell",
                               pos.get("qty") or pos.get("quantity"))

    def run_prediction(self, equity, held):
        halt = self.daily_halt(equity)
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
            # momentum band +0.03..+0.10: below the floor the 24h
            # move is smaller than the up-to-+0.01 limit concession
            # over signal price, i.e. noise; above the ceiling it is
            # a one-day spike already repriced (both filled entries
            # chased +0.128/+0.165 and collapsed, 2026-12-28 review)
            if 0.35 <= price <= 0.65 and 0.03 <= mom <= 0.10:
                cands.append((mom, sym, price, m.get("question", "")[:60]))
        cands.sort(reverse=True)
        print(f"  matched candidates: {len(cands)}")
        for mom, sym, price, q in cands[:5]:
            print(f"  {sym}: price={price:.3f} mom24h={mom:+.3f} {q}")
        pending = self.open_order_symbols()
        if halt:
            print("  daily halt (-8%): no new prediction entries")
        for mom, sym, price, q in cands:
            # max 0 concurrent prediction positions (2027-01-02
            # 09:14, see module docstring): 0/3 fills profitable,
            # sleeve -6.2%, no exit rule, and no candidate can
            # resolve before the 2027-01-03 contest end -- new
            # binary entries paused outright, since a cap of 1
            # stops blocking once the last held position settles
            if halt or sym in held or sym in pending or len(held) >= 0: continue
            # Limit order only: 2026-12-27 market fill was 0.7398 vs
            # 0.638 signal price (+16% spread/slippage). Cap at signal
            # +0.01 (tightened from +0.02 on 2027-01-01, see module
            # docstring) and never above the 0.65 strategy ceiling;
            # size on the limit price so max cost stays 2% of equity.
            # predicted.gg prices prediction markets in 0.01 steps
            # (order_refused/price_increment, 2026-12-28): floor the
            # cap to the step -- a buy must never round up past it.
            # The 1e-9 keeps an exact step (e.g. 0.41) from flooring
            # down on float representation. Skip if flooring drops
            # the limit below the 0.35 strategy floor.
            cap = round(min(0.65, price + 0.01), 4)
            limit_price = math.floor(cap * 100 + 1e-9) / 100
            if limit_price < 0.35 or limit_price > 0.65:
                print(f"  {sym}: limit {limit_price:.2f} outside "
                      f"0.35-0.65 after 0.01 flooring; skip entry")
                continue
            qty = round(equity * 0.02 / limit_price, 2)
            self.order(sym, "buy", qty, limit_price=limit_price)
            held[sym] = {"qty": qty}

    def run_once(self):
        acct = self.account()
        equity = float(acct.get("equity") or acct.get("cash") or 100000)
        self.session_open = next(
            (d.get("in_session", True) for d in acct.get("domains", [])
             if d.get("domain") == "equities_options"), True) \
            and us_regular_session()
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
