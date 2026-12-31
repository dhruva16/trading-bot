"""Phone alerts through the ntfy app. Run every 5 minutes by launchd (see README).

  python notify.py          one check (what launchd runs)
  python notify.py --dry    one check, print instead of sending, don't save state
  python notify.py --test   send a test message

Messages carry tickers and percentages only, never money amounts or account details.
"""
import json
import os
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from pathlib import Path

import httpx
import yfinance as yf
from dotenv import load_dotenv

ROOT = Path(__file__).parent
load_dotenv(ROOT / ".env")

import ai  # noqa: E402
import portfolio  # noqa: E402
from data import get_stock  # noqa: E402

STATE = ROOT / "cache" / "notify-state.json"
LOG = ROOT / "cache" / "notify.log"

PORTFOLIO_DROPS = [10, 15, 20, 25]  # % below the portfolio's high
STOCK_DROPS = [7, 12]               # % down in one day, single stocks
ETF_DROPS = [4, 8]                  # % down in one day, ETFs
WATCH_BELOW = {"ANT": [110, 100, 83]}  # price levels from the overnight report's watchlist
EARNINGS_NOTICE_DAYS = 7
SLOW_EVERY_S = 3600                 # news, earnings and analyst checks: hourly
QUIET = (22, 7)                     # local hours when only urgent alerts make a sound
DIGEST_HOUR = 8                     # morning summary, local time (after the US close)
REVIEWS = ROOT / "cache" / "value" / "reviews.json"   # Layer 2 look-into-it prices (review.py)
VALUE_EVERY_S = 900                 # check the ~120 reviewed stocks every 15 minutes, in one batch request
REVIEW_MAX_AGE_DAYS = 45            # older reviews stop alerting until review.py is rerun

DRY = "--dry" in sys.argv


def log(msg):
    line = f"[{datetime.now():%Y-%m-%d %H:%M}] {msg}"
    print(line)
    if not DRY:
        LOG.parent.mkdir(exist_ok=True)
        with LOG.open("a") as f:
            f.write(line + "\n")


def send(title, message, priority=3, tags=None, click=None):
    """priority: 5 urgent, 4 high, 3 normal, 2 quiet. Non-urgent alerts go quiet at night."""
    h = datetime.now().hour
    if priority < 5 and (h >= QUIET[0] or h < QUIET[1]):
        priority = 2
    log(f"SEND p{priority} {title} | {message}")
    if DRY:
        return
    topic = os.getenv("NTFY_TOPIC")
    if not topic:
        raise SystemExit("NTFY_TOPIC is missing from .env")
    body = {"topic": topic, "title": title, "message": message, "priority": priority}
    if tags:
        body["tags"] = tags
    if click:
        body["click"] = click
    httpx.post(os.getenv("NTFY_SERVER", "https://ntfy.sh"), json=body, timeout=20).raise_for_status()


def quote(sym):
    """(day change %, last price, session id). The previous official close changes once per trading session,
    so it identifies the session and stops the same fall being alerted twice."""
    q = portfolio.day_quote(sym)
    return q and (q[0], q[1], round(q[2], 4))


def days_until(s):
    try:
        d = datetime.fromisoformat(str(s)[:10]).date()
        return (d - datetime.now().date()).days
    except Exception:
        return None


# ---------- fast checks, every run ----------

def check_moves(st, rows):
    held = [r for r in rows if r["symbol"]]
    syms = list(dict.fromkeys([r["symbol"] for r in held] + list(WATCH_BELOW)))  # watchlist stocks you don't own too
    with ThreadPoolExecutor(8) as ex:
        quotes = dict(zip(syms, ex.map(quote, syms)))
    spy = quote("SPY")
    sent = st.setdefault("sent", {})

    for r in held:
        q = quotes.get(r["symbol"])
        if not q:
            continue
        pct, last, session = q
        sym, etf = r["symbol"], r["type"] == "ETF"
        for lvl in (ETF_DROPS if etf else STOCK_DROPS):
            key = f"drop:{sym}:{lvl}:{session}"
            if pct <= -lvl and key not in sent:
                mkt = f" The S&P 500 is {spy[0]:+.1f}% today." if spy else ""
                send(f"{sym} down {abs(pct):.1f}% today",
                     f"{r['name']} is down {abs(pct):.1f}% today ({r['weight']:.1f}% of your portfolio).{mkt}",
                     priority=4, tags=["chart_with_downwards_trend"])
                sent[key] = time.time()  # after sending, so a failed send is retried next run

    for sym, levels in WATCH_BELOW.items():
        q = quotes.get(sym)
        if not q:
            continue
        last = q[1]
        for lvl in levels:
            key = f"below:{sym}:{lvl}"
            if last < lvl and key not in sent:
                send(f"{sym} below ${lvl}", f"{sym} is trading at ${last:.2f}, below the ${lvl} level on your watchlist "
                     "(from the overnight report).", priority=4, tags=["warning"])
                sent[key] = time.time()
            elif last > lvl * 1.05:
                sent.pop(key, None)  # re-arm once it's clearly back above

    # portfolio drop from its high: chain each session's holdings-weighted return into an index,
    # so deposits and new buys don't count as gains (shortcut: uses today's weights for the whole day)
    if not spy:
        return
    ret = sum(r["weight"] / 100 * (quotes.get(r["symbol"]) or (0,))[0] / 100 for r in held)
    p = st.setdefault("pf", {"index": 1.0, "peak": 1.0, "session": spy[2], "ret": 0.0})
    if p["session"] != spy[2]:  # new session: lock in the last one's final return
        p["index"] *= 1 + p["ret"]
        p["peak"] = max(p["peak"], p["index"])
        p["session"] = spy[2]
    p["ret"] = ret
    now = p["index"] * (1 + ret)
    dd = (now / p["peak"] - 1) * 100
    for lvl in PORTFOLIO_DROPS:
        key = f"pfdrop:{lvl}"
        if dd <= -lvl and key not in sent:
            send(f"Portfolio down {abs(dd):.0f}% from its high",
                 f"Your portfolio is {abs(dd):.1f}% below its high (today {ret * 100:+.1f}%). "
                 f"Your comfort limit is 25%. Check the overnight report's plan before reacting.",
                 priority=5, tags=["rotating_light"])
            sent[key] = time.time()
        elif dd > -(lvl - 3):
            sent.pop(key, None)


def check_orders(st):
    items = (portfolio._get("/api/v0/equity/history/orders?limit=20", 0) or {}).get("items") or []
    seen = st.get("order_ids")
    ids = [i["order"]["id"] for i in items]
    if seen is None:  # first run: remember what's there, alert only on new ones
        st["order_ids"] = ids
        return
    for i in reversed(items):
        o, f = i["order"], i.get("fill") or {}
        if o["id"] in seen or o["status"] not in ("FILLED", "CANCELLED", "REJECTED"):
            continue
        what = "Bought" if o.get("side") == "BUY" else "Sold"
        name = (o.get("instrument") or {}).get("name") or o.get("ticker")
        if o["status"] == "FILLED":
            send(f"Order filled: {what.lower()} {name}", f"{what} {f.get('quantity', '')} shares of {name}"
                 + (f" at {f['price']:.2f}." if f.get("price") else "."), tags=["white_check_mark"])
        else:
            send(f"Order {o['status'].lower()}: {name}", f"Your {o.get('side', '').lower()} order for {name} was {o['status'].lower()}.",
                 tags=["x"])
    st["order_ids"] = (ids + [x for x in seen if x not in ids])[:100]


def value_alerts(st, reviews, prices, today=None):
    """Alert once when a reviewed stock falls below its look-into-it price; re-arm when it is 5% back above.
    Percentages only in the message, never prices or money."""
    sent = st.setdefault("sent", {})
    today = today or datetime.now().date()
    for sym, x in reviews.items():
        v, last = x.get("review") or {}, prices.get(sym)
        look = v.get("look_price")
        if not look or not last or (today - datetime.fromisoformat(x["date"]).date()).days > REVIEW_MAX_AGE_DAYS:
            continue
        key = f"value:{sym}:{x['date']}"
        if last < look and key not in sent:
            mid = (v["fair_low"] + v["fair_high"]) / 2
            send(f"{sym} below its look-into-it price",
                 f"{sym} is {(1 - last / look) * 100:.1f}% below the look-into-it price from the {x['date']} review, "
                 f"{(1 - last / mid) * 100:.0f}% under the middle of its fair-value range. Trap risk: {v.get('trap_risk')}. "
                 "Look into it: run Should I buy? on the dashboard before deciding anything.",
                 priority=4, tags=["mag"])
            sent[key] = time.time()
        elif last > look * 1.05:
            sent.pop(key, None)


def check_value(st):
    if not REVIEWS.exists():
        return
    reviews = json.loads(REVIEWS.read_text())
    syms = sorted(reviews)
    df = yf.download(syms, period="5d", auto_adjust=False, progress=False, threads=True)["Close"]
    prices = {s: float(df[s].dropna().iloc[-1]) for s in syms if s in df and not df[s].dropna().empty}
    value_alerts(st, reviews, prices)


# ---------- slow checks, hourly ----------

NEWS_SCHEMA = {"type": "object", "properties": {"major": {"type": "array", "items": {
    "type": "object", "properties": {"id": {"type": "integer"}, "why": {"type": "string"}},
    "required": ["id", "why"]}}}, "required": ["major"]}
NEWS_SYSTEM = ("You filter stock news for a beginner long-term investor's phone alerts. Be strict: most days nothing qualifies. "
               "Major means it could change the company's long-term value or the investment case: results or guidance changes, "
               "mergers and acquisitions, big contract wins or losses, regulatory or legal action, CEO/CFO changes, large share "
               "offerings or buybacks, major product failures, government policy aimed at the company or its industry. "
               "Not major: price-move recaps, 'stocks to buy' lists, opinion columns, routine analyst chatter, rumours. "
               "For each major headline give a plain-English reason of at most 20 words.")


def check_slow(st, rows):
    sent = st.setdefault("sent", {})
    seen = st.setdefault("news_seen", {})
    fresh, held = [], [r for r in rows if r["symbol"]]
    with ThreadPoolExecutor(4) as ex:
        stocks = list(ex.map(lambda r: _safe(get_stock, r["symbol"]), held))

    for r, d in zip(held, stocks):
        if not d:
            continue
        sym = r["symbol"]
        for e in ((d.get("calendar") or {}).get("Earnings Date") or [])[:1]:
            n = days_until(e)
            key = f"earn:{sym}:{str(e)[:10]}"
            if n is not None and 0 <= n <= EARNINGS_NOTICE_DAYS and key not in sent:
                send(f"{sym} reports results in {n} day{'s' if n != 1 else ''}",
                     f"{r['name']} reports on {str(e)[:10]}. Expect a bigger move than usual around then.", tags=["calendar"])
                sent[key] = time.time()
        for g in ((d.get("analyst_detail") or {}).get("recent_rating_changes") or []):
            n = days_until(g.get("GradeDate"))
            if n is None or n < -3:
                continue
            key = f"analyst:{sym}:{g.get('Firm')}:{str(g.get('GradeDate'))[:10]}"
            if key in sent:
                continue
            if g.get("Action") == "down":
                sent[key] = time.time()
                send(f"{sym} downgraded by {g.get('Firm')}", f"{g.get('Firm')} cut {r['name']} to {g.get('ToGrade')} "
                     f"(from {g.get('FromGrade')}).", tags=["arrow_down"])
            elif g.get("priceTargetAction") == "Lowers" and g.get("priorPriceTarget") and g.get("currentPriceTarget"):
                cut = (g["currentPriceTarget"] / g["priorPriceTarget"] - 1) * 100
                if cut <= -10:
                    sent[key] = time.time()
                    send(f"{sym} target cut {cut:.0f}%", f"{g.get('Firm')} lowered its {r['name']} target from "
                         f"${g['priorPriceTarget']:.0f} to ${g['currentPriceTarget']:.0f}.", tags=["arrow_down"])
        for item in (d.get("news") or [])[:8]:
            k = item.get("url") or item.get("title")
            n = days_until(item.get("published"))
            if k and k not in seen and n is not None and n >= -1:
                fresh.append((k, sym, item))

    if fresh:
        uniq = list({k: (k, s, i) for k, s, i in fresh}.values())
        lines = [f"{n}. [{s}] {i.get('title')} ({i.get('publisher')}): {(i.get('summary') or '')[:200]}"
                 for n, (_, s, i) in enumerate(uniq)]
        try:
            res = ai._claude("Headlines about holdings:\n" + "\n".join(lines), NEWS_SCHEMA, NEWS_SYSTEM, tools="", model="haiku", timeout=180)
        except Exception as e:  # e.g. usage limit: leave them unseen and retry next hour
            log(f"news filter failed: {e}")
            res = None
        if res is not None:
            for m in res.get("major") or []:
                if 0 <= m["id"] < len(uniq):
                    k, sym, i = uniq[m["id"]]
                    for s in {s for key, s, _ in fresh if key == k}:   # every holding the story is listed under
                        major = st.setdefault("major", {})             # newest major story per stock; daily.py reads it
                        major[s] = max(major.get(s, ""), str(i.get("published")))
                    send(f"{sym}: {i.get('title')}"[:120], m["why"], tags=["newspaper"], click=i.get("url"))
            for k, _, _ in uniq:
                seen[k] = time.time()
    return stocks


def digest(st, rows, stocks):
    """Once a day from 8 AM (later if the Mac was off): yesterday's move, biggest movers, the next 7 days."""
    today = datetime.now().strftime("%Y-%m-%d")
    if st.get("digest_day") == today or datetime.now().hour < DIGEST_HOUR or not stocks:  # after 8 AM, or as soon as the Mac is on
        return
    st["digest_day"] = today
    held = [r for r in rows if r["symbol"] and r.get("day_pct") is not None]
    total = sum(r["weight"] * r["day_pct"] for r in held) / 100
    movers = sorted(held, key=lambda r: -abs(r["day_pct"]))[:3]
    lines = [f"Portfolio {total:+.1f}% on the last session.",
             "Biggest moves: " + ", ".join(f"{r['symbol']} {r['day_pct']:+.1f}%" for r in movers)]
    coming = []
    for r, d in zip([r for r in rows if r["symbol"]], stocks):
        cal = (d or {}).get("calendar") or {}
        for e in (cal.get("Earnings Date") or [])[:1]:
            n = days_until(e)
            if n is not None and 0 <= n <= 7:
                coming.append(f"{r['symbol']} results {str(e)[:10]}")
        n = days_until(cal.get("Ex-Dividend Date"))
        if n is not None and 0 <= n <= 7:
            coming.append(f"{r['symbol']} ex-dividend {str(cal['Ex-Dividend Date'])[:10]}")
    lines.append("Next 7 days: " + ("; ".join(coming) if coming else "nothing scheduled."))
    send("Morning summary", "\n".join(lines), priority=2, tags=["sunrise"])


def _safe(fn, *a):
    try:
        return fn(*a)
    except Exception as e:
        log(f"{fn.__name__}{a} failed: {e}")
        return None


def get_portfolio():
    """Ask the dashboard server first: it shares one Trading 212 rate limit with the open portfolio page.
    Read directly only when the server isn't running."""
    try:
        r = httpx.get("http://127.0.0.1:8000/api/portfolio", timeout=30)
        if r.status_code == 200:
            return r.json()
    except httpx.HTTPError:
        pass
    return portfolio.get_portfolio()


def main():
    if "--test" in sys.argv:
        send("Stock Dashboard alerts are on", "This is a test. Real alerts look like this.", priority=3, tags=["tada"])
        return
    st = json.loads(STATE.read_text()) if STATE.exists() else {}
    pf = get_portfolio()
    rows = pf["positions"]
    _safe(check_moves, st, rows)
    _safe(check_orders, st)
    if time.time() - st.get("last_value", 0) >= VALUE_EVERY_S or DRY:
        _safe(check_value, st)
        st["last_value"] = time.time()
    if time.time() - st.get("last_slow", 0) >= SLOW_EVERY_S or DRY:
        stocks = check_slow(st, rows)
        st["last_slow"] = time.time()
        _safe(digest, st, rows, stocks)
    cutoff = time.time() - 30 * 86400  # forget old keys
    for k in ("sent", "news_seen"):
        st[k] = {a: b for a, b in st.get(k, {}).items() if b > cutoff or k == "sent" and a.startswith(("below:", "pfdrop:", "value:"))}
    if not DRY:
        STATE.write_text(json.dumps(st))


if __name__ == "__main__":
    try:
        main()
    except portfolio.NotConnected as e:
        log(f"Trading 212 not connected: {e}")
    except Exception as e:
        log(f"check failed: {e!r}")
        raise
