"""Gathers everything about one ticker from free sources.

Sources: Yahoo Finance (via yfinance), SEC EDGAR, and Reddit's official API
(optional, only when REDDIT_CLIENT_ID / REDDIT_CLIENT_SECRET are set).
Every section is fetched independently so one failing source never breaks the page.
"""
import json
import math
import os
import time
from datetime import datetime, timezone
from pathlib import Path

import httpx
import pandas as pd
import yfinance as yf

SEC_UA = os.getenv("SEC_USER_AGENT") or "PersonalStockDashboard contact@example.com"


def _clean(v):
    """Make values JSON-safe (NaN -> None, timestamps -> ISO strings)."""
    if v is None:
        return None
    if isinstance(v, float) and (math.isnan(v) or math.isinf(v)):
        return None
    if isinstance(v, (pd.Timestamp, datetime)):
        return v.isoformat()
    if hasattr(v, "isoformat"):  # date
        return v.isoformat()
    if hasattr(v, "item"):  # numpy scalar
        return _clean(v.item())
    return v


def _records(df, limit=None):
    if df is None or not isinstance(df, pd.DataFrame) or df.empty:
        return []
    df = df.reset_index()
    if limit:
        df = df.head(limit)
    return [{k: _clean(v) for k, v in row.items()} for row in df.to_dict("records")]


def _safe(fn, default=None):
    try:
        return fn()
    except Exception as e:  # one broken source must not break the rest
        return default if default is not None else {"error": str(e)}


# ---------- sections ----------

INFO_FIELDS = {
    "overview": ["longName", "symbol", "quoteType", "exchange", "currency", "sector", "industry",
                 "country", "website", "fullTimeEmployees", "longBusinessSummary", "category", "fundFamily"],
    "price": ["currentPrice", "regularMarketPrice", "previousClose", "open", "dayLow", "dayHigh",
              "regularMarketChangePercent", "fiftyTwoWeekLow", "fiftyTwoWeekHigh", "fiftyDayAverage",
              "twoHundredDayAverage", "volume", "averageVolume", "marketCap", "beta", "beta3Year", "allTimeHigh"],
    "valuation": ["trailingPE", "forwardPE", "pegRatio", "trailingPegRatio", "priceToSalesTrailing12Months",
                  "priceToBook", "enterpriseToEbitda", "enterpriseValue"],
    "financials": ["totalRevenue", "revenueGrowth", "earningsGrowth", "earningsQuarterlyGrowth",
                   "grossMargins", "operatingMargins", "profitMargins", "returnOnEquity", "returnOnAssets",
                   "freeCashflow", "operatingCashflow", "totalCash", "totalDebt", "debtToEquity",
                   "currentRatio", "trailingEps", "forwardEps"],
    "dividends": ["dividendRate", "dividendYield", "payoutRatio", "exDividendDate", "fiveYearAvgDividendYield",
                  "yield", "trailingAnnualDividendYield"],
    "fund": ["totalAssets", "netExpenseRatio", "ytdReturn", "threeYearAverageReturn", "fiveYearAverageReturn",
             "navPrice", "fundInceptionDate"],
    "ownership": ["heldPercentInsiders", "heldPercentInstitutions", "shortPercentOfFloat", "shortRatio",
                  "sharesOutstanding", "floatShares"],
    "analysts": ["recommendationKey", "recommendationMean", "numberOfAnalystOpinions", "targetMeanPrice",
                 "targetMedianPrice", "targetHighPrice", "targetLowPrice"],
}


def _info_sections(info):
    out = {}
    for section, keys in INFO_FIELDS.items():
        vals = {k: _clean(info.get(k)) for k in keys if info.get(k) is not None}
        if vals:
            out[section] = vals
    for k in ("exDividendDate", "fundInceptionDate"):  # epoch seconds -> date
        for s in out.values():
            if isinstance(s.get(k), (int, float)):
                s[k] = datetime.fromtimestamp(s[k], tz=timezone.utc).date().isoformat()
    return out


def _rsi(close, n=14):
    delta = close.diff()
    gain = delta.clip(lower=0).ewm(alpha=1 / n, adjust=False).mean()
    loss = (-delta.clip(upper=0)).ewm(alpha=1 / n, adjust=False).mean()
    return 100 - 100 / (1 + gain / loss)


def _technicals(t):
    hist = t.history(period="2y", auto_adjust=True)
    if hist.empty:
        return {}
    close = hist["Close"]
    last = float(close.iloc[-1])

    def ret(days):
        return round((last / float(close.iloc[-days - 1]) - 1) * 100, 2) if len(close) > days else None

    sma50 = float(close.rolling(50).mean().iloc[-1]) if len(close) >= 50 else None
    sma200 = float(close.rolling(200).mean().iloc[-1]) if len(close) >= 200 else None
    yr = close.tail(252)
    vol = float(close.pct_change().tail(252).std() * math.sqrt(252) * 100)

    spy = yf.Ticker("SPY").history(period="1y", auto_adjust=True)["Close"]
    spy_1y = round((float(spy.iloc[-1]) / float(spy.iloc[0]) - 1) * 100, 2) if len(spy) else None

    trend = "unclear"
    if sma50 and sma200:
        if last > sma50 > sma200:
            trend = "uptrend"
        elif last < sma50 < sma200:
            trend = "downtrend"
        else:
            trend = "mixed"

    return {
        "last_close": round(last, 2),
        "return_1w_pct": ret(5), "return_1m_pct": ret(21), "return_3m_pct": ret(63),
        "return_6m_pct": ret(126), "return_1y_pct": ret(252),
        "sp500_return_1y_pct": spy_1y,
        "sma50": round(sma50, 2) if sma50 else None,
        "sma200": round(sma200, 2) if sma200 else None,
        "trend": trend,
        "rsi14": round(float(_rsi(close).iloc[-1]), 1),
        "volatility_annual_pct": round(vol, 1),
        "max_drawdown_1y_pct": round(float((yr / yr.cummax() - 1).min() * 100), 1),
        "position_in_52w_range_pct": round(float((last - yr.min()) / (yr.max() - yr.min()) * 100), 1)
        if yr.max() > yr.min() else None,
    }


def _news(t):
    items = []
    for n in t.news or []:
        c = n.get("content", n)
        url = (c.get("clickThroughUrl") or c.get("canonicalUrl") or {}).get("url")
        items.append({
            "title": c.get("title"),
            "summary": c.get("summary") or c.get("description"),
            "publisher": (c.get("provider") or {}).get("displayName"),
            "published": c.get("pubDate"),
            "url": url,
        })
    return items


def _analysts(t):
    ud = t.upgrades_downgrades
    changes = _records(ud.sort_index(ascending=False), 15) if isinstance(ud, pd.DataFrame) else []
    return {
        "price_targets": {k: _clean(v) for k, v in (t.analyst_price_targets or {}).items()},
        "recommendation_trend": _records(t.recommendations_summary),
        "recent_rating_changes": changes,
        "earnings_estimates": _records(t.earnings_estimate),
    }


def _target_check(t, info):
    """How much to trust the analyst price targets: cross-checks, freshness, outliers, size of the call."""
    price = info.get("currentPrice") or info.get("regularMarketPrice")
    mean, median = info.get("targetMeanPrice"), info.get("targetMedianPrice")
    high, low, n = info.get("targetHighPrice"), info.get("targetLowPrice"), info.get("numberOfAnalystOpinions") or 0
    if not (price and median):
        return None
    ath = info.get("allTimeHigh") or info.get("fiftyTwoWeekHigh")
    checks = []

    def add(name, status, text):
        checks.append({"name": name, "status": status, "text": text})

    # individual targets published in the last 6 months, latest per firm, with the price on that day
    recent = []
    ud = t.upgrades_downgrades
    if isinstance(ud, pd.DataFrame) and not ud.empty and "currentPriceTarget" in ud:
        hist = t.history(period="1y", auto_adjust=False)["Close"]
        hist.index = hist.index.tz_localize(None)
        cutoff = pd.Timestamp.now() - pd.Timedelta(days=180)
        rows = ud[(ud.index > cutoff) & (ud["currentPriceTarget"] > 0)].sort_index(ascending=False)
        for firm, grp in rows.groupby("Firm", sort=False):
            date, r = grp.index[0], grp.iloc[0]
            before = hist[hist.index <= date]
            recent.append({"firm": firm, "date": date.date().isoformat(), "target": float(r["currentPriceTarget"]),
                           "rating": r.get("ToGrade"),
                           "price_then": round(float(before.iloc[-1]), 2) if len(before) else None})
        recent.sort(key=lambda x: x["date"], reverse=True)

    # 1. does the headline average match what firms actually published?
    if len(recent) >= 3:
        rmean = sum(x["target"] for x in recent) / len(recent)
        diff = (rmean / mean - 1) * 100 if mean else 0
        if abs(diff) < 10:
            add("Cross-check", "good", f"The {len(recent)} firms that published targets in the last 6 months average "
                f"${rmean:,.0f}, close to the headline average of ${mean:,.0f}. The number is consistent.")
        else:
            add("Cross-check", "ok", f"Recent published targets average ${rmean:,.0f} vs the headline ${mean:,.0f} "
                f"({diff:+.0f}%). The headline likely includes older targets.")
    else:
        add("Cross-check", "ok", f"Only {len(recent)} firm(s) published a target in the last 6 months, so there's little to cross-check against.")

    # 2. are the targets stale? (price moved a lot since they were set)
    if recent:
        days = (pd.Timestamp.now() - pd.Timestamp(recent[0]["date"])).days
        then = [x["price_then"] for x in recent if x["price_then"]]
        move = (price / (sum(then) / len(then)) - 1) * 100 if then else 0
        if abs(move) > 15:
            add("Freshness", "bad", f"When these targets were set the price averaged ${sum(then)/len(then):,.0f}; it's "
                f"{abs(move):.0f}% {'lower' if move < 0 else 'higher'} now. Analysts haven't caught up yet, so the targets "
                f"are probably stale. Latest update was {days} days ago.")
        elif abs(move) > 7:
            add("Freshness", "ok", f"When these targets were set the price averaged ${sum(then)/len(then):,.0f}; it's "
                f"{abs(move):.0f}% {'lower' if move < 0 else 'higher'} now, and the latest update was {days} days ago. "
                f"The targets are somewhat out of date; expect some to be {'cut' if move < 0 else 'raised'}.")
        elif days > 60:
            add("Freshness", "ok", f"No analyst has updated a target for {days} days.")
        else:
            add("Freshness", "good", f"Updated recently ({days} days ago) and the price is within {abs(move):.0f}% of where it was when targets were set.")
    else:
        add("Freshness", "ok", "No recent target updates on record, so the consensus may be old.")

    # 3. is one extreme target distorting the average?
    if high and high / median > 1.6:
        add("Outliers", "ok", f"The highest target (${high:,.0f}) is {high/median:.1f}× the middle one. "
            f"It drags the average up, so the median (${median:,.0f}) is the fairer number. Extreme values can also be data errors.")
    elif low and low / median < 0.6:
        add("Outliers", "ok", f"The lowest target (${low:,.0f}) is far below the rest and pulls the average down; use the median.")
    else:
        add("Outliers", "good", "No extreme targets distorting the average.")

    # 4. do analysts agree?
    if high and low:
        spread = (high - low) / median
        add("Agreement", "good" if spread < 0.4 else "ok" if spread < 0.8 else "bad",
            f"Targets range from ${low:,.0f} to ${high:,.0f}. " +
            ("Analysts broadly agree." if spread < 0.4 else "Some disagreement." if spread < 0.8 else "Wide disagreement: nobody really knows."))

    # 5. how big a call is it?
    up = (median / price - 1) * 100
    if up < 0:
        add("Size of the call", "ok", f"The median target is {abs(up):.0f}% below today's price: analysts think it has run ahead of itself.")
    else:
        add("Size of the call", "good" if up <= 25 else "ok" if up <= 50 else "bad",
            f"The median target implies {up:+.0f}% in a year. " +
            ("A normal-sized expectation." if up <= 25 else "A big expectation." if up <= 50 else
             "A very big expectation for one year. Gaps this large usually close partly by targets being cut, not only by the price rising."))

    # 6. would it need a new all-time high?
    if ath and median > ath:
        add("vs all-time high", "ok", f"Reaching the median target means a new all-time high, {(median/ath-1)*100:.0f}% above the "
            f"previous peak of ${ath:,.0f}. Possible if profits keep growing, but it has never traded there.")

    # 7. how many analysts?
    add("Coverage", "good" if n >= 10 else "ok" if n >= 5 else "bad",
        f"{n} analysts. " + ("Plenty of opinions." if n >= 10 else "A few opinions." if n >= 5 else "Very few opinions; one analyst can swing the average."))

    # 8. built-in optimism
    rs = t.recommendations_summary
    if isinstance(rs, pd.DataFrame) and not rs.empty:
        r0 = rs.iloc[0]
        total = sum(int(r0.get(k, 0)) for k in ("strongBuy", "buy", "hold", "sell", "strongSell"))
        sells = int(r0.get("sell", 0)) + int(r0.get("strongSell", 0))
        if total:
            add("Optimism bias", "ok" if sells == 0 else "good",
                f"{sells} of {total} analysts rate it a sell. " +
                ("Analysts rarely say sell (it can hurt their firm's relationship with the company), "
                 "so 'Strong Buy' is weaker evidence than it sounds." if sells == 0 else
                 "At least some analysts are willing to be negative, which makes the consensus a bit more balanced."))

    bad = sum(c["status"] == "bad" for c in checks)
    ok = sum(c["status"] == "ok" for c in checks)
    level = "Low" if bad >= 2 else "Medium" if bad == 1 or ok >= 3 else "High"
    return {"level": level, "checks": checks, "recent_targets": recent[:12],
            "median_upside_pct": round(up, 1), "price": price, "median": median}


def _calendar(t, fx=None):
    cal = t.calendar or {}
    out = {}
    for k, v in cal.items():
        out[k] = [_clean(x) for x in v] if isinstance(v, list) else _clean(v)
        if fx and k.startswith("Revenue") and isinstance(out[k], (int, float)):
            out[k] = out[k] * fx["rate"]
    return out


TOTAL_FIELDS = ("totalRevenue", "ebitda", "freeCashflow", "operatingCashflow", "totalCash", "totalDebt")


def _fix_currency(info):
    """Yahoo reports a foreign company's financial totals (revenue, cash, debt...) in its home currency
    while the share price is in USD, which breaks ratios like Price/Sales. Convert totals to the price currency
    and recompute the ratios that mix the two."""
    fin, cur = info.get("financialCurrency"), info.get("currency")
    if not fin or not cur or fin == cur:
        return None
    rate = yf.Ticker(f"{fin}{cur}=X").fast_info["last_price"]
    if not rate:
        return None
    for k in TOTAL_FIELDS:
        if isinstance(info.get(k), (int, float)):
            info[k] = info[k] * rate
    mc = info.get("marketCap")
    if mc and info.get("totalRevenue"):
        info["priceToSalesTrailing12Months"] = mc / info["totalRevenue"]
    if mc and info.get("totalDebt") is not None and info.get("totalCash") is not None:
        info["enterpriseValue"] = mc + info["totalDebt"] - info["totalCash"]
        if info.get("ebitda"):
            info["enterpriseToEbitda"] = info["enterpriseValue"] / info["ebitda"]
    info.pop("priceToBook", None)  # book value per share can't be reliably matched to the US share price
    # these mix home-currency or home-share counts with the US-listed shares, so they come out wrong
    for k in ("trailingAnnualDividendYield", "trailingAnnualDividendRate", "floatShares"):
        info.pop(k, None)
    info["_fx_rate"] = rate
    return {"rate": rate, "note": f"This company reports in {fin}. Revenue, cash, debt and cash flow were converted "
                                  f"to {cur} at today's rate (1 {fin} = {rate:.4f} {cur}), and Price/Sales and "
                                  f"EV/EBITDA were recalculated. Price/Book is hidden because it can't be matched reliably."}


def _insiders(t):
    rows = _records(t.insider_transactions, 15)
    return [{k: r.get(k) for k in ("Start Date", "Insider", "Position", "Text", "Shares", "Value")} for r in rows]


_cik_cache = {}
SEC_CACHE = Path(__file__).parent / "cache" / "sec"


def _sec_json(url, max_age_h):
    """Fetch SEC JSON with a disk cache and one retry (SEC briefly blocks clients that ask too often)."""
    SEC_CACHE.mkdir(parents=True, exist_ok=True)
    path = SEC_CACHE / (url.split("//", 1)[1].replace("/", "_"))
    if path.exists() and time.time() - path.stat().st_mtime < max_age_h * 3600:
        return json.loads(path.read_text())
    for attempt in range(2):
        r = httpx.get(url, headers={"User-Agent": SEC_UA}, timeout=30)
        if r.status_code == 200 and r.headers.get("content-type", "").startswith("application/json"):
            path.write_text(r.text)
            return r.json()
        time.sleep(1.5)
    if path.exists():  # fall back to an older copy rather than nothing
        return json.loads(path.read_text())
    raise RuntimeError(f"SEC didn't respond (HTTP {r.status_code}). Try again in a minute.")


SEC_CONCEPTS = {
    "revenue": [("us-gaap", "RevenueFromContractWithCustomerExcludingAssessedTax"), ("us-gaap", "Revenues"),
                ("us-gaap", "SalesRevenueNet"), ("ifrs-full", "Revenue")],
    "net_income": [("us-gaap", "NetIncomeLoss"), ("ifrs-full", "ProfitLossAttributableToOwnersOfParent"),
                   ("ifrs-full", "ProfitLoss")],
    "operating_cash_flow": [("us-gaap", "NetCashProvidedByUsedInOperatingActivities"),
                            ("ifrs-full", "CashFlowsFromUsedInOperatingActivities")],
    "eps_diluted": [("us-gaap", "EarningsPerShareDiluted"), ("ifrs-full", "DilutedEarningsLossPerShare")],
}


def _cik(symbol):
    if not _cik_cache:
        for row in _sec_json("https://www.sec.gov/files/company_tickers.json", 24 * 7).values():
            _cik_cache[row["ticker"].upper()] = int(row["cik_str"])
    return _cik_cache.get(symbol.upper().replace("-", ".")) or _cik_cache.get(symbol.upper())


def _sec_financials(symbol, info):
    """Official annual figures straight from the company's filed reports (SEC XBRL data), used to cross-check Yahoo."""
    cik = _cik(symbol)
    if not cik:
        return None
    facts = _sec_json(f"https://data.sec.gov/api/xbrl/companyfacts/CIK{cik:010d}.json", 24)["facts"]
    years, currency = {}, None
    for field, candidates in SEC_CONCEPTS.items():
        found = {}
        for tax, tag in candidates:
            units = facts.get(tax, {}).get(tag, {}).get("units", {})
            for unit, rows in units.items():
                for r in rows:
                    if r.get("form") not in ("10-K", "20-F", "40-F") or "start" not in r:
                        continue
                    days = (pd.Timestamp(r["end"]) - pd.Timestamp(r["start"])).days
                    if not 350 <= days <= 380:
                        continue  # annual figures only
                    prev = found.get(r["end"])
                    if prev is None or r["filed"] > prev["filed"]:
                        found[r["end"]] = {**r, "unit": unit}
        for end, r in found.items():
            y = years.setdefault(end, {"fiscal_year_end": end})
            y[field] = r["val"]
            if field == "revenue":
                currency = r["unit"]
                y["form"], y["filed"] = r["form"], r["filed"]
                y["url"] = f"https://www.sec.gov/Archives/edgar/data/{cik}/{r['accn'].replace('-', '')}/"
    rows = sorted((y for y in years.values() if "revenue" in y), key=lambda y: y["fiscal_year_end"])[-4:]
    if not rows:
        return None
    for prev, cur in zip(rows, rows[1:]):
        cur["revenue_growth_pct"] = round((cur["revenue"] / prev["revenue"] - 1) * 100, 1)

    # cross-check against Yahoo's last-12-months revenue (both in the reporting currency)
    yahoo_rev, check = info.get("totalRevenue"), None
    fx_rate = info.get("_fx_rate")
    if yahoo_rev and fx_rate:
        yahoo_rev = yahoo_rev / fx_rate  # back to reporting currency
    if yahoo_rev:
        latest = rows[-1]
        diff = (yahoo_rev / latest["revenue"] - 1) * 100
        age = (pd.Timestamp.now() - pd.Timestamp(latest["fiscal_year_end"])).days
        if age > 460:
            status, text = "ok", (f"can't be cross-checked: the latest annual figures filed with the SEC are for the year to "
                                  f"{latest['fiscal_year_end'][:7]}, which is too old to compare")
        elif -3 <= diff <= 3:
            status, text = "good", "matches the last annual report"
        elif -10 <= diff <= max(40, (info.get("revenueGrowth") or 0) * 125) and age > 60:  # allow for fast growers
            status, text = "good", (f"is {diff:+.0f}% vs the last annual report ({latest['fiscal_year_end'][:7]}), "
                                    "consistent with the company having grown (or shrunk) since then")
        else:
            status, text = "bad", f"differs by {diff:+.0f}% from the last annual report. Treat Yahoo's figures with care"
        check = {"status": status, "text": f"Yahoo's 12-month revenue {text}."}
    return {"currency": currency, "rows": rows, "check": check,
            "source": f"https://www.sec.gov/cgi-bin/browse-edgar?action=getcompany&CIK={cik}"}


def _sec_filings(symbol):
    headers = {"User-Agent": SEC_UA}
    cik = _cik(symbol)
    if not cik:
        return []
    recent = _sec_json(f"https://data.sec.gov/submissions/CIK{cik:010d}.json", 6)["filings"]["recent"]
    wanted = {"10-K", "10-Q", "8-K", "DEF 14A", "S-1", "SC 13D", "SC 13G", "20-F", "6-K", "40-F"}
    out = []
    for form, date, acc, doc, desc in zip(recent["form"], recent["filingDate"], recent["accessionNumber"],
                                          recent["primaryDocument"], recent["primaryDocDescription"]):
        if form not in wanted:  # Form 4 (insider trades) is covered in its own section
            continue
        out.append({
            "form": form, "date": date, "description": desc,
            "url": f"https://www.sec.gov/Archives/edgar/data/{cik}/{acc.replace('-', '')}/{doc}",
        })
        if len(out) >= 12:
            break
    return out


def _reddit(symbol, name):
    cid, secret = os.getenv("REDDIT_CLIENT_ID"), os.getenv("REDDIT_CLIENT_SECRET")
    if not (cid and secret):
        return {"enabled": False, "posts": []}
    ua = "personal-stock-dashboard/0.1"
    tok = httpx.post("https://www.reddit.com/api/v1/access_token", auth=(cid, secret),
                     data={"grant_type": "client_credentials"}, headers={"User-Agent": ua}, timeout=15).json()
    q = f'"${symbol}" OR "{name}"' if name else f'"${symbol}"'
    r = httpx.get("https://oauth.reddit.com/r/stocks+investing+wallstreetbets+StockMarket+ValueInvesting/search",
                  params={"q": q, "restrict_sr": 1, "sort": "new", "t": "month", "limit": 25},
                  headers={"Authorization": f"Bearer {tok['access_token']}", "User-Agent": ua}, timeout=15)
    posts = []
    for c in r.json()["data"]["children"]:
        d = c["data"]
        posts.append({
            "title": d["title"], "subreddit": d["subreddit"], "score": d["score"],
            "comments": d["num_comments"], "text": (d.get("selftext") or "")[:400],
            "created": datetime.fromtimestamp(d["created_utc"], tz=timezone.utc).isoformat(),
            "url": "https://www.reddit.com" + d["permalink"],
        })
    return {"enabled": True, "posts": posts}


# ---------- public ----------

def get_stock(symbol: str) -> dict:
    symbol = symbol.strip().upper()
    t = yf.Ticker(symbol)
    info = _safe(lambda: t.info, {})
    if not info or (info.get("regularMarketPrice") is None and info.get("currentPrice") is None):
        raise ValueError(f"Couldn't find a stock or ETF with ticker '{symbol}'.")

    is_fund = info.get("quoteType") in ("ETF", "MUTUALFUND")
    fx = _safe(lambda: _fix_currency(info), None)  # foreign companies report totals in their home currency
    data = {
        "symbol": symbol,
        "fetched_at": datetime.now(timezone.utc).isoformat(),
        "is_fund": is_fund,
        **_info_sections(info),
        "technicals": _safe(lambda: _technicals(t)),
        "news": _safe(lambda: _news(t), []),
        "calendar": _safe(lambda: _calendar(t, fx)),
        "currency_note": fx and fx["note"],
    }
    if not is_fund:
        data["analyst_detail"] = _safe(lambda: _analysts(t))
        if isinstance(data["analyst_detail"], dict):
            data["analyst_detail"]["target_check"] = _safe(lambda: _target_check(t, info), None)
        data["insider_trades"] = _safe(lambda: _insiders(t), [])
        data["sec_filings"] = _safe(lambda: _sec_filings(symbol), [])
        data["official_financials"] = _safe(lambda: _sec_financials(symbol, info), None)
    data["reddit"] = _safe(lambda: _reddit(symbol, info.get("shortName")), {"enabled": False, "posts": []})
    return data


def get_history(symbol: str, period: str) -> list:
    interval = {"1d": "5m", "5d": "30m"}.get(period, "1d")
    hist = yf.Ticker(symbol.upper()).history(period=period, interval=interval, auto_adjust=True)
    return [{"t": int(ts.timestamp()), "c": round(float(c), 2)} for ts, c in hist["Close"].items()]


US_EXCHANGES = {"NMS", "NGM", "NCM", "NAS", "NYQ", "ASE", "PCX", "BTS", "NYS", "PNK"}
RISKY_WORDS = ("2x", "3x", "leveraged", "inverse", "short", "bear", "bull", "ultra")


def _search_once(q):
    quotes = yf.Search(q, max_results=15, news_count=0, lists_count=0, enable_fuzzy_query=True).quotes
    out = []
    for x in quotes:
        sym = x.get("symbol", "")
        if x.get("quoteType") not in ("EQUITY", "ETF") or x.get("exchange") not in US_EXCHANGES:
            continue
        if any(c in sym for c in ".=^"):
            continue
        name = x.get("longname") or x.get("shortname") or sym
        out.append({
            "symbol": sym, "name": name, "type": "ETF" if x["quoteType"] == "ETF" else "Stock",
            "exchange": x.get("exchDisp") or x.get("exchange"),
            "risky": x["quoteType"] == "ETF" and any(w in name.lower() for w in RISKY_WORDS),
        })
    return out


def search(q: str) -> list:
    """Ticker/company search that tolerates typos (Yahoo's fuzzy search, plus per-word fallback)."""
    q = q.strip()
    if not q:
        return []
    results = _search_once(q)
    if len(results) < 3 and " " in q:  # multi-word typos: try each meaningful word
        for word in [w for w in q.split() if len(w) >= 3]:
            results += _search_once(word)
    seen, unique = set(), []
    for r in results:
        if r["symbol"] not in seen:
            seen.add(r["symbol"])
            unique.append(r)
    exact = [r for r in unique if r["symbol"] == q.upper()]
    return (exact + [r for r in unique if r["symbol"] != q.upper()])[:8]
