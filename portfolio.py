"""Read-only connection to your Trading 212 account (Public API, beta).

Only GET requests are ever sent. The key needs read permissions only: leave "Orders: execute" and
"Pies: write" off. Keys live in .env as T212_API_KEY and T212_API_SECRET.
Docs: https://docs.trading212.com/api
"""
import json
import os
import re
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from pathlib import Path

import httpx
import yfinance as yf

BASE = "https://live.trading212.com"
CACHE = Path(__file__).parent / "cache"
MAP_FILE = CACHE / "t212-symbols.json"
_mem: dict = {}
_lock = threading.Lock()


class NotConnected(Exception):
    pass


def _auth():
    k, s = os.getenv("T212_API_KEY"), os.getenv("T212_API_SECRET")
    if not k:
        raise NotConnected("No Trading 212 key found. Add T212_API_KEY (and T212_API_SECRET) to .env and restart.")
    return (k, s or "")


def _get(path, ttl):
    """GET with a small cache, respecting Trading 212's per-endpoint rate limits."""
    hit = _mem.get(path)
    if hit and time.time() - hit[0] < ttl:
        return hit[1]
    with _lock:
        hit = _mem.get(path)
        if hit and time.time() - hit[0] < ttl:
            return hit[1]
        for attempt in range(3):
            r = httpx.get(BASE + path, auth=_auth(), timeout=30)
            if r.status_code == 429:  # rate limited: wait until the window resets
                reset = float(r.headers.get("x-ratelimit-reset") or time.time() + 5)
                time.sleep(min(max(reset - time.time(), 1), 15))
                continue
            if r.status_code >= 500 and attempt < 2:  # Trading 212 hiccup: these usually clear in seconds
                time.sleep(2)
                continue
            break
        if r.status_code == 401:
            raise NotConnected("Trading 212 rejected the key. Check T212_API_KEY and T212_API_SECRET in .env.")
        if r.status_code == 403:
            raise NotConnected(f"The key is missing a permission needed for {path.split('/v0/')[-1]}.")
        if (r.status_code == 429 or r.status_code >= 500) and hit:
            return hit[1]  # still limited or down: show the last copy
        r.raise_for_status()
        val = r.json()
        _mem[path] = (time.time(), val)
        return val


def _pages(path, ttl, max_pages=20):
    """Follow nextPagePath for the paginated history endpoints."""
    items, nxt, n = [], path, 0
    while nxt and n < max_pages:
        page = _get(nxt, ttl)
        items += page.get("items", [])
        nxt, n = page.get("nextPagePath"), n + 1
    return items


# ---------- Trading 212 code -> Yahoo ticker ----------
def _load_map():
    return json.loads(MAP_FILE.read_text()) if MAP_FILE.exists() else {}


def _yahoo_symbol(inst, mapping):
    t = inst["ticker"]
    if t in mapping:
        return mapping[t]
    base = t.split("_")[0]
    suffix = {"l": ".L", "d": ".DE", "p": ".PA", "a": ".AS", "m": ".MI", "e": ".MC", "s": ".SW"}
    sym = None
    try:
        quotes = yf.Search(inst["isin"], max_results=8, news_count=0, lists_count=0).quotes
    except Exception:
        quotes = []
    if t.endswith("_US_EQ"):
        us = [q for q in quotes if q.get("exchange") in ("NMS", "NGM", "NCM", "NYQ", "PCX", "ASE", "BTS", "NAS")]
        sym = us[0]["symbol"] if us else base  # ISIN search can miss some ADRs; the T212 code is the US ticker
    else:
        m = re.match(r"^([A-Z0-9.]+?)([a-z])?_EQ$", t)
        want = suffix.get(m.group(2)) if m and m.group(2) else None
        match = [q for q in quotes if want and q.get("symbol", "").endswith(want)]
        sym = (match or quotes or [{}])[0].get("symbol")
    mapping[t] = sym
    return sym


# ---------- portfolio ----------
def _fund_key(name):
    return re.sub(r"\s*\((dist|acc|usd|gbp|eur)[^)]*\)", "", (name or "").lower()).strip()


_dc: dict = {}


def _day_change(sym):
    hit = _dc.get(sym)
    if hit and time.time() - hit[0] < 60:
        return hit[1]
    val = _day_change_fetch(sym)
    _dc[sym] = (time.time(), val)
    return val


def day_quote(sym):
    """(change %, last price, the official close before it). Yahoo's plain previous_close is the last AFTER-HOURS price,
    which hides overnight falls, so it must not be used here."""
    try:
        fi = yf.Ticker(sym).fast_info
        last, prev = fi["last_price"], fi["regular_market_previous_close"]
        return ((last / prev - 1) * 100, last, prev) if last > 0 and prev > 0 else None   # False for missing (nan) prices too
    except Exception:
        return None


def _day_change_fetch(sym):
    q = day_quote(sym)
    return q and q[0]


def _instrument_types():
    """Trading 212's instrument list (type: STOCK/ETF...), cached on disk for a day (endpoint allows 1 call/50s)."""
    path = CACHE / "t212-instruments.json"
    if path.exists() and time.time() - path.stat().st_mtime < 86400:
        return json.loads(path.read_text())
    items = _get("/api/v0/equity/metadata/instruments", 3600)
    types = {i["ticker"]: i.get("type") for i in items}
    CACHE.mkdir(exist_ok=True)
    path.write_text(json.dumps(types))
    return types


_th: dict = {}


def _top_holdings(sym):
    hit = _th.get(sym)
    if hit and time.time() - hit[0] < 6 * 3600:
        return hit[1]
    val = _top_holdings_fetch(sym)
    _th[sym] = (time.time(), val)
    return val


def _top_holdings_fetch(sym):
    try:
        th = yf.Ticker(sym).funds_data.top_holdings
        return {str(i): float(r["Holding Percent"]) for i, r in th.iterrows()}
    except Exception:
        return {}


def get_portfolio():
    summary = _get("/api/v0/equity/account/summary", 5)
    positions = _get("/api/v0/equity/positions", 5)
    pending = _get("/api/v0/equity/orders", 15)
    mapping = _load_map()
    try:
        types = _instrument_types()
    except Exception:
        types = {}
    rows = []
    for p in positions:
        inst, w = p["instrument"], p["walletImpact"]
        cost, value = w.get("totalCost") or 0, w.get("currentValue") or 0
        rows.append({
            "t212": inst["ticker"], "name": inst["name"], "isin": inst["isin"], "listing_currency": inst["currency"],
            "symbol": _yahoo_symbol(inst, mapping), "type": types.get(inst["ticker"]) or "",
            "quantity": p["quantity"], "in_pies": p.get("quantityInPies") or 0,
            "avg_price": p["averagePricePaid"], "price": p["currentPrice"], "since": p.get("createdAt"),
            "value": value, "cost": cost, "pl": w.get("unrealizedProfitLoss") or 0, "fx": w.get("fxImpact"),
            "pl_pct": ((w.get("unrealizedProfitLoss") or 0) / cost * 100) if cost else None,
        })
    CACHE.mkdir(exist_ok=True)
    MAP_FILE.write_text(json.dumps(mapping))
    invested = sum(r["value"] for r in rows) or 1
    with ThreadPoolExecutor(8) as ex:
        changes = list(ex.map(lambda r: _day_change(r["symbol"]) if r["symbol"] else None, rows))
    for r, c in zip(rows, changes):
        r["weight"] = r["value"] / invested * 100
        r["day_pct"] = c
        r["day_pl"] = r["value"] - r["value"] / (1 + c / 100) if c is not None else None
    rows.sort(key=lambda r: -r["value"])

    # same fund bought twice (e.g. a US and a London listing of the same index)
    groups = {}
    for r in rows:
        if r["type"] == "ETF":
            groups.setdefault(_fund_key(r["name"]), []).append(r)
    duplicates = [{"fund": g[0]["name"], "holdings": [x["symbol"] or x["t212"] for x in g],
                   "weight": sum(x["weight"] for x in g)} for g in groups.values() if len(g) > 1]

    return {"currency": summary.get("currency"), "account": summary, "positions": rows,
            "pending_orders": [{"ticker": o.get("ticker"), "side": o.get("side"), "type": o.get("type"),
                                "quantity": o.get("quantity"), "limit": o.get("limitPrice"), "stop": o.get("stopPrice"),
                                "status": o.get("status"), "created": o.get("createdAt")} for o in pending],
            "duplicates": duplicates, "exposure": _exposure(rows),
            "day_pl": sum(r["day_pl"] or 0 for r in rows),
            "fetched_at": datetime.now(timezone.utc).isoformat()}


def _exposure(rows):
    """What you really own: direct shares plus your share of each ETF's top 10 holdings."""
    etfs = [r for r in rows if r["type"] == "ETF" and r["symbol"]]
    with ThreadPoolExecutor(6) as ex:
        holdings = dict(zip([r["symbol"] for r in etfs], ex.map(lambda r: _top_holdings(r["symbol"]), etfs)))
    by_key = {}
    for r in etfs:  # a London listing may have no data: borrow it from the same fund's US listing
        if holdings.get(r["symbol"]):
            by_key.setdefault(_fund_key(r["name"]), holdings[r["symbol"]])
    total = sum(r["value"] for r in rows) or 1
    expo = {}
    for r in rows:
        if r["type"] == "ETF":
            h = holdings.get(r["symbol"]) or by_key.get(_fund_key(r["name"]), {})
            for sym, w in h.items():
                e = expo.setdefault(sym, {"direct": 0, "via_funds": 0, "funds": []})
                e["via_funds"] += r["value"] * w
                e["funds"].append(r["symbol"])
        elif r["symbol"]:
            expo.setdefault(r["symbol"], {"direct": 0, "via_funds": 0, "funds": []})["direct"] += r["value"]
    out = [{"symbol": s, **e, "total": e["direct"] + e["via_funds"], "pct": (e["direct"] + e["via_funds"]) / total * 100,
            "funds": sorted(set(e["funds"]))} for s, e in expo.items()]
    return sorted(out, key=lambda x: -x["total"])[:12]


def money_in(txs):
    """(paid in, taken out). A transfer from another Trading 212 account is your own money too, not a gain."""
    moves = [-abs(t["amount"]) if t["type"] == "WITHDRAW" else t["amount"] for t in txs
             if t.get("type") in ("DEPOSIT", "WITHDRAW", "TRANSFER")]
    return sum(a for a in moves if a > 0), -sum(a for a in moves if a < 0)


def get_income():
    """Dividends and deposits, for real return. Slower (paginated, 20 calls/min), so loaded separately."""
    divs = _pages("/api/v0/equity/history/dividends?limit=50", 3600)
    txs = _pages("/api/v0/equity/history/transactions?limit=50", 3600)
    year_ago = datetime.now(timezone.utc) - timedelta(days=365)
    def when(s):
        try:
            return datetime.fromisoformat(s.replace("Z", "+00:00"))
        except Exception:
            return None
    by_ticker = {}
    for d in divs:
        t = (d.get("instrument") or {}).get("name") or d.get("ticker")
        by_ticker[t] = by_ticker.get(t, 0) + (d.get("amount") or 0)
    deposits, withdrawals = money_in(txs)
    interest = sum(t["amount"] for t in txs if t.get("type") in ("INTEREST_ON_FREE_CASH", "LENDING_INTEREST"))
    fees = sum(t["amount"] for t in txs if t.get("type") == "FEE")
    return {
        "dividends_total": sum(d.get("amount") or 0 for d in divs),
        "dividends_12m": sum(d.get("amount") or 0 for d in divs if (w := when(d.get("paidOn") or "")) and w >= year_ago),
        "dividends_by_holding": sorted(by_ticker.items(), key=lambda x: -x[1]),
        "recent_dividends": [{"name": (d.get("instrument") or {}).get("name"), "amount": d.get("amount"),
                              "paid": d.get("paidOn")} for d in divs[:8]],
        "deposits": deposits, "withdrawals": withdrawals, "interest": interest, "fees": abs(fees),
        "first_deposit": min((t["dateTime"] for t in txs if t.get("type") == "DEPOSIT"), default=None),
        "complete": len(divs) < 50 * 20 and len(txs) < 50 * 20,
    }


# ---------- alerts: important news on what you own ----------
def alerts(holdings, get_stock):
    now = datetime.now(timezone.utc)
    market = _day_change("SPY") or 0  # S&P 500 today, so market-wide moves aren't flagged as news

    def days_ago(s):
        try:
            d = datetime.fromisoformat(str(s).replace("Z", "+00:00"))
            d = d if d.tzinfo else d.replace(tzinfo=timezone.utc)
            return (now - d).total_seconds() / 86400
        except Exception:
            return None

    def check(h):
        out, sym = [], h["symbol"]
        if not sym:
            return out
        try:
            d = get_stock(sym)
        except Exception:
            return out
        is_fund, name = d.get("is_fund"), h["name"]
        add = lambda level, kind, text, link=None: out.append(
            {"symbol": sym, "name": name, "level": level, "kind": kind, "text": text, "link": link, "weight": h["weight"]})
        chg = (d.get("price") or {}).get("regularMarketChangePercent")
        big = 2 if is_fund else 4
        if chg is not None and abs(chg) >= big:
            excess = chg - market
            level = "high" if abs(excess) >= big * 2 else "medium" if abs(excess) >= big else "info"
            context = (f" The whole market (S&P 500) is {'up' if market >= 0 else 'down'} {abs(market):.1f}%, so this is mostly a market-wide move."
                       if level == "info" else
                       f" That's {abs(excess):.1f} points {'more' if (excess > 0) == (chg > 0) else 'less'} than the market ({market:+.1f}%), so something specific is going on.")
            add(level, "Big move", f"{'Up' if chg > 0 else 'Down'} {abs(chg):.1f}% today, about "
                f"{abs(h['value'] - h['value'] / (1 + chg / 100)):,.0f} {h.get('ccy', '')} on your holding.{context}")
        cal = d.get("calendar") or {}
        for e in (cal.get("Earnings Date") or [])[:1]:
            a = days_ago(e)
            if a is not None and -14 <= a <= 0:
                n = round(-a)
                add("medium" if n <= 3 else "info", "Earnings soon",
                    f"Reports results {'today' if n == 0 else f'in {n} day' + ('s' if n != 1 else '')} ({e}). Expect a bigger move than usual.")
        ex = cal.get("Ex-Dividend Date")
        a = days_ago(ex) if ex else None
        if a is not None and -7 <= a <= 0:
            add("info", "Dividend", f"Ex-dividend date {ex}: you need to own it the day before to get the next dividend.")
        for g in ((d.get("analyst_detail") or {}).get("recent_rating_changes") or []):
            a = days_ago(g.get("GradeDate"))
            if a is None or a > 7:
                continue
            act = g.get("Action")
            if act in ("up", "down"):
                add("medium", "Analyst " + ("upgrade" if act == "up" else "downgrade"),
                    f"{g.get('Firm')} {'upgraded' if act == 'up' else 'downgraded'} it to {g.get('ToGrade')} (from {g.get('FromGrade')}).")
            elif g.get("priceTargetAction") in ("Lowers", "Raises") and g.get("priorPriceTarget"):
                cut = (g["currentPriceTarget"] / g["priorPriceTarget"] - 1) * 100
                if abs(cut) >= 10:
                    add("info", "Target " + ("cut" if cut < 0 else "raised"),
                        f"{g.get('Firm')} moved its target from ${g['priorPriceTarget']:.0f} to ${g['currentPriceTarget']:.0f} ({cut:+.0f}%).")
        for f in (d.get("sec_filings") or []):
            a = days_ago(f.get("date"))
            if a is not None and a <= 3 and f.get("form") in ("8-K", "6-K", "SC 13D"):
                add("info", "New filing", f"Filed a {f['form']} with the SEC on {f['date']} (often a material announcement).", f.get("url"))
        sold = [t for t in (d.get("insider_trades") or []) if (days_ago(t.get("Start Date")) or 99) <= 14
                and "Sale" in str(t.get("Text")) and (t.get("Value") or 0) >= 1_000_000]
        if sold:
            total = sum(t.get("Value") or 0 for t in sold)
            add("info", "Insider selling", f"{len(sold)} insider sale{'s' if len(sold) > 1 else ''} worth ${total / 1e6:.1f}M in the last 2 weeks "
                "(often routine, pre-planned sales).")
        t = d.get("technicals") or {}
        p = d.get("price") or {}
        hi, last = p.get("fiftyTwoWeekHigh"), t.get("last_close")
        if hi and last and last / hi - 1 <= -0.25:
            add("info", "Well off its high", f"{(1 - last / hi) * 100:.0f}% below its 52-week high.")
        for n in (d.get("news") or [])[:2]:
            a = days_ago(n.get("published"))
            if a is not None and a <= 1:
                add("news", "In the news", n.get("title"), n.get("url"))
        return out

    with ThreadPoolExecutor(4) as ex:
        res = [a for lst in ex.map(check, holdings) for a in lst]
    order = {"high": 0, "medium": 1, "info": 2, "news": 3}
    return sorted(res, key=lambda a: (order[a["level"]], -a["weight"]))
