"""Your Trading 212 history as plain figures: every trade, deposit, fee and dividend, and what each holding did over any period.
All sums are done here, in code, so the chat (chat.py) quotes figures instead of working them out."""
import re
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timedelta, timezone

import yfinance as yf

import portfolio as t212

TTL = 300
SYMBOL = re.compile(r"^[A-Z0-9][A-Z0-9.\-]{0,11}$")
_px: dict = {}


def _when(s):
    return datetime.fromisoformat(s.replace("Z", "+00:00"))


def _utc_day(s):
    return _when(s).astimezone(timezone.utc).date().isoformat()   # matches the US trading day


def _day(s):
    return _when(s).astimezone().date().isoformat()   # this Mac's calendar day


def load():
    """Everything from Trading 212's history, oldest first."""
    orders = t212._pages("/api/v0/equity/history/orders?limit=50", TTL, 60)
    txs = t212._pages("/api/v0/equity/history/transactions?limit=50", TTL, 60)
    divs = t212._pages("/api/v0/equity/history/dividends?limit=50", TTL, 60)
    mapping = t212._load_map()
    sym = lambda inst: t212._yahoo_symbol(inst, mapping) or inst["ticker"].split("_")[0]
    trades = []
    for o in orders:
        f, od = o.get("fill"), o["order"]
        if not f or f.get("type") != "TRADE":
            continue
        w = f["walletImpact"]
        trades.append({"date": _day(f["filledAt"]), "utc_day": _utc_day(f["filledAt"]),
                       "symbol": sym(od["instrument"]), "name": od["instrument"]["name"], "side": od["side"],
                       "shares": abs(f["quantity"]), "price": f["price"], "currency": od["instrument"]["currency"],
                       "amount": abs(w["netValue"]), "fees": -sum(t.get("quantity") or 0 for t in w.get("taxes") or []),
                       "profit": w.get("realisedProfitLoss"), "auto": od.get("initiatedFrom") == "AUTOINVEST"})
    return {"trades": sorted(trades, key=lambda t: t["date"]),
            "cash": sorted(({"date": _day(t["dateTime"]), "utc_day": _utc_day(t["dateTime"]), "type": t["type"], "amount": t["amount"]} for t in txs), key=lambda t: t["date"]),
            "dividends": sorted(({"date": _day(d["paidOn"]), "utc_day": _utc_day(d["paidOn"]), "symbol": sym(d["instrument"]), "amount": d["amount"]} for d in divs),
                                key=lambda d: d["date"])}


def totals(led, start=None, end=None, symbol=None):
    """Sums over a period (both days included), optionally for one stock."""
    ok = lambda x: (not start or x["date"] >= start) and (not end or x["date"] <= end) and (not symbol or x.get("symbol") == symbol)
    tr = [t for t in led["trades"] if ok(t)]
    buys, sells = [t for t in tr if t["side"] == "BUY"], [t for t in tr if t["side"] == "SELL"]
    s = lambda rows, k="amount": round(sum(r[k] or 0 for r in rows), 2)
    out = {"shares_bought_for": s(buys), "buy_trades": len(buys), "shares_sold_for": s(sells), "sell_trades": len(sells),
           "bought_minus_sold": round(s(buys) - s(sells), 2), "profit_on_sales": s(sells, "profit"),
           "currency_fees_already_in_trades": s(tr, "fees"), "dividends": s([d for d in led["dividends"] if ok(d)])}
    auto = [t for t in buys if t["auto"]]
    if auto:
        out |= {"of_which_bought_by_autoinvest": s(auto), "autoinvest_trades": len(auto)}
    if not symbol:   # cash movements belong to the account, not to one stock
        cash = [c for c in led["cash"] if ok(c)]
        paid, taken = t212.money_in(cash)
        out |= {"money_put_in": round(paid, 2), "money_taken_out": round(taken, 2), "net_money_put_in": round(paid - taken, 2),
                "account_fees": -s([c for c in cash if c["type"] == "FEE"]) or 0,
                "interest": s([c for c in cash if "INTEREST" in c["type"]])}
    return out


def by_period(led, n):
    """Totals per month (n=7) or per year (n=4)."""
    days = {x["date"][:n] for k in led for x in led[k]}
    return {p: totals(led, p, p + "~") for p in sorted(days)}   # "~" sorts after every digit and dash


def by_stock(led, pf):
    """Every stock ever owned, sold ones too: total_gain = worth now + sold - bought + dividends."""
    now = {}
    for p in pf["positions"]:
        now[p["symbol"]] = now.get(p["symbol"], 0) + p["value"]
    out = []
    for s in {t["symbol"] for t in led["trades"]}:
        t = totals(led, symbol=s)
        out.append({"symbol": s, "bought": t["shares_bought_for"], "sold": t["shares_sold_for"], "dividends": t["dividends"],
                    "worth_now": round(now.get(s, 0), 2),
                    "total_gain": round(now.get(s, 0) + t["shares_sold_for"] - t["shares_bought_for"] + t["dividends"], 2)})
    return sorted(out, key=lambda r: -r["total_gain"])


# ---------- prices ----------
def _closes(sym, start):
    """{day: close} since start, plus the currency (pence turned into pounds). Split-adjusted, not dividend-adjusted."""
    hit = _px.get(sym)
    if hit and time.time() - hit[0] < 900 and hit[1] <= start:
        return hit[2], hit[3]
    try:
        t = yf.Ticker(sym)
        h = t.history(start=start, auto_adjust=False)["Close"].dropna()
        cur = t.fast_info["currency"] if len(h) else None
    except Exception:
        return {}, None
    k, cur = (0.01, "GBP") if cur == "GBp" else (1, cur)
    px = {ts.date().isoformat(): float(c) * k for ts, c in h.items()}
    if px:
        _px[sym] = (time.time(), start, px, cur)
    return px, cur


def _at(px, day):
    """The last close on or before a day."""
    d = max((x for x in px if x <= day), default=None)
    return px[d] if d else None


def _before(day, n=1):
    return (date.fromisoformat(day) - timedelta(days=n)).isoformat()


def price_history(symbol, start, end):
    """What one stock's price did over a period, in its own currency."""
    px, cur = _closes(symbol, _before(start, 10))
    days = sorted(d for d in px if start <= d <= end)
    if not days:
        return {"error": f"No prices for {symbol} between {start} and {end}."}
    b_day = max((d for d in px if d < start), default=days[0])   # the close the period starts from
    base = px[b_day]
    seq = [base] + [px[d] for d in days]
    moves = sorted(((round((b / a - 1) * 100, 2), d) for a, b, d in zip(seq, seq[1:], days)))
    hi, lo = max(days, key=px.get), min(days, key=px.get)
    r = lambda v: round(v, 2)
    return {"symbol": symbol, "currency": cur, "start_close": [b_day, r(base)], "last_close": [days[-1], r(px[days[-1]])],
            "change_pct": r((px[days[-1]] / base - 1) * 100), "highest_close": [hi, r(px[hi])], "lowest_close": [lo, r(px[lo])],
            "worst_days_pct": [m for m in moves[:3] if m[0] < 0], "best_days_pct": [m for m in moves[::-1][:3] if m[0] > 0],
            "closes": {d: r(px[d]) for d in days[::max(1, len(days) // 25)]}}


def performance(led, pf, start, end, closes=_closes):
    """Gain or loss of every holding owned during a period, in the account's currency, including currency moves and dividends.
    gain = value at the end - value at the start - bought + sold + dividends."""
    acct, first = pf["currency"], _before(start, 10)
    today = end >= date.today().isoformat()
    trades = [t for t in led["trades"] if t["utc_day"] <= end]
    held = lambda sym, day: sum(t["shares"] * (1 if t["side"] == "BUY" else -1) for t in trades if t["symbol"] == sym and t["utc_day"] <= day)
    syms = sorted({t["symbol"] for t in trades})
    syms = [s for s in syms if held(s, _before(start)) > 1e-6 or any(t["symbol"] == s and t["utc_day"] >= start for t in trades)]
    live = {}
    for p in pf["positions"]:
        live[p["symbol"]] = live.get(p["symbol"], 0) + p["value"]
    with ThreadPoolExecutor(6) as ex:
        prices = dict(zip(syms, ex.map(lambda s: closes(s, first), syms)))
    fx = {c: closes(f"{c}{acct}=X", first)[0] for c in {cur for _, cur in prices.values() if cur} if c != acct}

    def value(sym, day):
        n = held(sym, day)
        if n < 1e-6:
            return 0
        px, cur = prices[sym]
        p, rate = _at(px, day), 1 if cur == acct else _at(fx.get(cur) or {}, day)
        return n * p * rate if p and rate else None

    rows, missing = [], []
    for s in syms:
        a, b = value(s, _before(start)), live.get(s, 0) if today else value(s, end)
        if a is None or b is None:
            missing.append(s)
            continue
        t = [x for x in trades if x["symbol"] == s and x["utc_day"] >= start]
        buy, sell = (sum(x["amount"] for x in t if x["side"] == side) for side in ("BUY", "SELL"))
        div = sum(d["amount"] for d in led["dividends"] if d["symbol"] == s and start <= d["date"] <= end)
        gain = b - a - buy + sell + div
        rows.append({"symbol": s, "value_at_start": a, "bought": buy, "sold": sell, "dividends": div, "value_at_end": b, "gain": gain,
                     "gain_pct": gain / (a + buy) * 100 if a + buy else None})
    keys = ("value_at_start", "bought", "sold", "dividends", "value_at_end", "gain")
    tot = {k: sum(r[k] for r in rows) for k in keys}
    tot["gain_pct"] = tot["gain"] / (tot["value_at_start"] + tot["bought"]) * 100 if tot["value_at_start"] + tot["bought"] else None
    rnd = lambda r: {k: round(v, 2) if isinstance(v, float) else v for k, v in r.items()}
    return {"value_at_start_is_at_close_of": _before(start), "value_at_end_is": "now" if today else f"at close of {end}", "currency": acct, "holdings": [rnd(r) for r in sorted(rows, key=lambda r: -r["gain"])],
            "all_holdings": rnd(tot), "no_price_data_so_left_out": missing,
            "note": "gain_pct = gain / (value at start + bought). Includes currency moves. Past values use daily closing prices, so they are close estimates. Shares only: cash in the account is not included."}


def value_history(led, pf, closes=_closes):
    """Account value and money put in at the close of every weekday since the first deposit: shares at that day's price plus cash."""
    acct, trades = pf["currency"], led["trades"]
    start = min((x["utc_day"] for k in ("cash", "trades") for x in led[k]), default=None)
    if not start or not trades:
        return {"points": [], "left_out": []}
    syms, first = sorted({t["symbol"] for t in trades}), _before(start, 10)
    with ThreadPoolExecutor(6) as ex:
        prices = dict(zip(syms, ex.map(lambda s: closes(s, first), syms)))
    fx = {c: closes(f"{c}{acct}=X", first)[0] for c in {cur for _, cur in prices.values() if cur} if c != acct}
    left_out = [s for s in syms if not prices[s][0] or (prices[s][1] != acct and not fx.get(prices[s][1]))]
    # everything that changed the share counts, the cash or the money put in, by day
    events = {}
    for t in trades:
        buy = t["side"] == "BUY"
        events.setdefault(t["utc_day"], []).append((t["symbol"], t["shares"] if buy else -t["shares"], -t["amount"] if buy else t["amount"], 0))
    for c in led["cash"]:
        paid, taken = t212.money_in([c])
        events.setdefault(c["utc_day"], []).append((None, 0, c["amount"], paid - taken))
    for d in led["dividends"]:
        events.setdefault(d["utc_day"], []).append((None, 0, d["amount"], 0))
    held, last, cash, put_in, points = dict.fromkeys(syms, 0), {}, 0, 0, []
    day, end = date.fromisoformat(first), date.today()
    while day < end:   # today is added live by the page
        d = day.isoformat()
        for s, n, money, paid in events.get(d, []):
            cash, put_in = cash + money, put_in + paid
            if s:
                held[s] += n
        for k, px in [*((s, prices[s][0]) for s in syms), *((c + "=X", fx[c]) for c in fx)]:
            if d in px:
                last[k] = px[d]   # carried forward over holidays
        if d >= start and day.weekday() < 5:
            worth = sum(n * last.get(s, 0) * (1 if prices[s][1] == acct else last.get(f"{prices[s][1]}=X", 0))
                        for s, n in held.items() if n > 1e-6 and s not in left_out)
            points.append({"t": d, "value": round(worth + cash, 2), "put_in": round(put_in, 2)})
        day += timedelta(days=1)
    return {"points": points, "left_out": left_out}
