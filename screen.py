"""Every S&P 500 stock on one page: price now, fair value, phone-alert price and why, from the saved scan (value.py) and AI reviews
(review.py). AI-reviewed stocks have a checked fair-value range and an alert; the rest only have the formula's rough estimate."""
import json
import re
import threading
import time
from datetime import date

import yfinance as yf

import notify
import value

PRICE_TTL = 900
_prices = {"at": 0, "px": {}}
_lock = threading.Lock()
RATING = {"Likely underpriced": "Underpriced", "Likely overpriced": "Overpriced"}   # anything else: Fair
# metric: (kind, words when it helps, words when it hurts). Only measures a beginner can follow are explained.
PLAIN = {
    "fwd_pe": ("x", "Low price for next year's expected profit", "High price for next year's expected profit"),
    "ttm_pe": ("x", "Low price for the last year's profit", "High price for the last year's profit"),
    "ev_ebitda": ("x", "Low price for its operating profit, debt included", "High price for its operating profit, debt included"),
    "ps": ("x", "Low price for its sales", "High price for its sales"),
    "pb": ("x", "Low price for its net assets", "High price for its net assets"),
    "fcf_yield": ("%", "Makes a lot of spare cash for its price", "Makes little spare cash for its price"),
    "roe": ("%", "High profit on shareholders' money", "Low profit on shareholders' money"),
    "op_margin": ("%", "Keeps a lot of each sale as profit", "Keeps little of each sale as profit"),
    "rev_cagr3": ("%", "Sales growing faster than its sector, per year", "Sales growing slower than its sector, per year"),
    "eps_trend_90d": ("%", "Profit forecasts rising over 90 days", "Weaker profit forecasts than its sector over 90 days"),
    "short_pct": ("%", "Few of its shares are bet against", "Many of its shares are bet against"),
}
FLAGS = [   # the scan's warnings in plain words
    (r"weak Piotroski F-score (\d)/9", r"Weak financial health: passes \1 of 9 checks"),
    (r"Altman Z (\S+) \(distress zone\)", r"Debt and cash figures like companies that get into trouble (Altman Z \1)"),
    (r"net debt (\S+) EBITDA", r"Heavy debt: \1 its yearly operating profit"),
    (r"interest cover (\S+)", r"Profit covers its interest only \1"),
    (r"current ratio (\S+)", r"Bills due within a year are larger than its cash and other short-term assets (ratio \1)"),
    (r"short interest (\S+)", r"\1 of its shares are bet against"),
    (r"share count up (\S+)", r"Issued \1 more shares, so each one owns less"),
    (r"stock pay (\S+) of revenue", r"Pays staff in shares worth \1 of sales"),
    (r"losing money.*", "Losing money"),
]
HIGHER_IS_BETTER = {k: hb for mets in value.PILLARS.values() for k, hb in mets.items()}


def _plain(flag):
    return next((re.sub(a, b, flag) for a, b in FLAGS if re.fullmatch(a, flag)), flag)


def _why_formula(r):
    """Plain reasons from the numbers: what helped the score most, what hurt it most, and any red flags."""
    f = lambda v, kind: f"{round(v * 100, 1) + 0.0:.1f}%" if kind == "%" else f"{v:.1f}x"
    got = [(k, d) for k, d in r["detail"].items() if k in PLAIN and d["value"] is not None]
    # a score also counts the stock's own past, so only say "low" or "high" when the comparison with its sector agrees
    better = lambda k, d: (d["value"] - d["sector_median"]) * (1 if HIGHER_IS_BETTER[k] else -1)
    line = lambda k, d, i: f"{PLAIN[k][i]}: {f(d['value'], PLAIN[k][0])}, sector {f(d['sector_median'], PLAIN[k][0])}"
    good = sorted((x for x in got if x[1]["score"] >= 65 and better(*x) > 0), key=lambda x: -x[1]["score"])[:3]
    bad = sorted((x for x in got if x[1]["score"] <= 35 and better(*x) < 0), key=lambda x: x[1]["score"])[:3]
    return {"for": [line(k, d, 1) for k, d in good], "against": [line(k, d, 2) for k, d in bad],
            "flags": [_plain(f) for f in r["m"]["vetoes"] + r["m"]["warnings"]
                      if not (f.startswith("short interest") and "short_pct" in dict(bad))]}


def _reviews():
    old = lambda x: (date.today() - date.fromisoformat(x["date"])).days > notify.REVIEW_MAX_AGE_DAYS   # its alert has stopped too
    all_ = json.loads(notify.REVIEWS.read_text()) if notify.REVIEWS.exists() else {}
    return {s: x for s, x in all_.items() if x.get("review") and not old(x)}


def rows(scan, reviews, prices):
    out = []
    for r in scan["rows"]:
        s = r["symbol"]
        x = reviews.get(s)
        price = prices.get(s) or r["m"]["price"]
        row = {"symbol": s, "name": r["name"], "sector": r["sector"], "score": r["score"], "price": price, "live": s in prices, "reviewed": bool(x)}
        if x:
            v = x["review"]
            lo, hi = v["fair_low"], v["fair_high"]
            row |= {"rating": RATING.get(v["real_bucket"], "Fair"), "fair_low": lo, "fair_high": hi, "alert": v["look_price"],
                    "to_alert_pct": (price / v["look_price"] - 1) * 100 if v["look_price"] else None,
                    "why": {"reason": v["verdict_reason"], "risk": v["trap_reason"], "alert": v["look_reason"], "date": x["date"]}}
        else:
            lo = hi = r["fair_value"]
            row |= {"rating": RATING.get(r["bucket"], "Fair"), "fair_low": lo, "fair_high": hi, "alert": None, "to_alert_pct": None,
                    "why": _why_formula(r)}
        # how far the price is outside the range: minus = below it, 0 = inside
        row["vs_fair_pct"] = None if not lo else (price / lo - 1) * 100 if price < lo else (price / hi - 1) * 100 if price > hi else 0
        out.append(row)
    return out


def _live(symbols):
    """Prices for all of them in one batch, at most every 15 minutes. Any that are missing fall back to the scan-day price."""
    with _lock:
        if time.time() - _prices["at"] > PRICE_TTL:
            try:
                df = yf.download(symbols, period="5d", auto_adjust=False, progress=False, threads=True)["Close"]
                px = {s: float(df[s].dropna().iloc[-1]) for s in symbols if s in df and not df[s].dropna().empty}
            except Exception:
                px = {}
            if px:
                _prices.update(at=time.time(), px=px)
        return _prices["px"], _prices["at"]


def table():
    p = value.DIR / "scores.json"
    if not p.exists():
        return None
    scan, reviews = json.loads(p.read_text()), _reviews()
    px, at = _live([r["symbol"] for r in scan["rows"]])
    return {"scanned": scan["date"], "reviewed": max((x["date"] for x in reviews.values()), default=None), "priced_at": at or None,
            "rows": rows(scan, reviews, px)}


def for_chat(symbol):
    """One stock with its reasons, or the short list of AI-reviewed underpriced ones."""
    t = table()
    if not t:
        return {"error": "The S&P 500 scan hasn't been run yet."}
    slim = lambda r: {k: round(v, 2) if isinstance(v, float) else v for k, v in r.items() if k != "why"}
    head = {"scanned": t["scanned"], "note": ("price is the latest one (about 15 minutes late), not from the scan day; US$. vs_fair_pct 0 = inside the fair range. Estimates, not advice. reviewed = an AI checked the fair value and a phone alert is set "
                                              "at 'alert'; otherwise it's only the formula's rough estimate.")}
    if symbol:
        r = next((r for r in t["rows"] if r["symbol"] == symbol), None)
        return head | {"stock": slim(r) | {"why": r["why"]}} if r else {"error": f"{symbol} isn't in the S&P 500 scan."}
    gap = lambda r: r["symbol"] + (" no fair value" if r["vs_fair_pct"] is None else f" {r['vs_fair_pct']:+.0f}%" if r["vs_fair_pct"] else " in range") + (" ai" if r["reviewed"] else "")
    count = lambda rated, rev: sum(r["rating"] == rated and (r["reviewed"] or not rev) for r in t["rows"])
    under = sorted((r for r in t["rows"] if r["reviewed"] and r["rating"] == "Underpriced"), key=lambda r: r["to_alert_pct"] or 0)
    return head | {"counts_all": {k: count(k, False) for k in ("Underpriced", "Fair", "Overpriced")},
                   "every_stock_by_rating": {k: ", ".join(gap(r) for r in t["rows"] if r["rating"] == k) for k in ("Underpriced", "Fair", "Overpriced")},
                   "how_to_read_every_stock": "price against its fair value; 'ai' = AI-checked range, otherwise the formula's rough estimate. A rating also counts quality and debt, so it can differ from the gap.",
                   "ai_reviewed_and_underpriced_closest_to_alert_first": [slim(r) for r in under]}
