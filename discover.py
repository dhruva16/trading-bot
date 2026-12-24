"""New stocks: find stocks in the industries you pick, and optionally build a pie.

Flow (one background job per run):
  1. Linkage  - how closely each industry moves with your portfolio (2 years of weekly returns, no AI)
  2. Scan     - every S&P 1500 stock (large, mid and small US companies) in the industries you picked, scored in code
                (no AI): analysts, upside to target, quality, valuation
  The linkage numbers are shown to you only; the agents judge the stocks on their own merits and never see them,
  nor your holdings.
  3. Notes    - Haiku reads the top ~25 and picks ~8 finalists across industries
  4. Analysis - the full "Should I buy?" analysis (deep.py) on each finalist, everything on Sonnet, two at a time
  5. Pie      - (pie mode) three Opus brokers take a second look at the unanimous (3-0) Buys, pick and split;
                the consensus is computed in code
The app never trades: you build the pie in Trading 212 yourself.
"""
import hashlib
import io
import json
import math
import threading
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime
from pathlib import Path

import httpx
import pandas as pd
import yfinance as yf

import ai
import data
import deep
import portfolio as t212

DIR = ai.CACHE_DIR / "discover"
INDEX_URLS = {"S&P 500": "https://en.wikipedia.org/wiki/List_of_S%26P_500_companies",
              "S&P 400": "https://en.wikipedia.org/wiki/List_of_S%26P_400_companies",
              "S&P 600": "https://en.wikipedia.org/wiki/List_of_S%26P_600_companies"}
UA = {"User-Agent": "stock-dashboard/1.0 (personal research tool)"}
WEB = "WebSearch,WebFetch"
MIN_CAP = 2e9           # skip the tiniest companies
MIN_ANALYSTS = 4
SHORTLIST = 25
PER_INDUSTRY = 3
MIN_SLICE = 150         # smallest pie slice worth having, in the account currency
# term "short": money that comes back out in 1-3 months, so big established names only, steady prices, and momentum
SHORT_MIN_CAP = 20e9
SHORT_MAX_VOL = 0.38    # annualised volatility; above this the bad case by the withdrawal passes about 30%
SHORT_WEEKS = 12        # roughly until the withdrawal

# id, label, proxy ETF (for the linkage number), GICS sector, sub-industries to include (substring), to exclude
INDUSTRIES = [
    ("semis", "Semiconductors & chips", "SMH", "Information Technology", ["Semiconductor"], []),
    ("software", "Software & IT services", "IGV", "Information Technology", [], ["Semiconductor"]),
    ("internet", "Internet, media & telecom", "XLC", "Communication Services", [], []),
    ("grid", "Power & grid equipment", "GRID", "Industrials", ["Electrical", "Construction & Engineering"], []),
    ("utilities", "Utilities", "XLU", "Utilities", [], []),
    ("defence", "Aerospace & defence", "ITA", "Industrials", ["Aerospace"], []),
    ("industrials", "Industrials & transport", "XLI", "Industrials", [], ["Electrical", "Construction & Engineering", "Aerospace"]),
    ("banks", "Banks", "KBE", "Financials", ["Banks"], []),
    ("insurance", "Insurance", "KIE", "Financials", ["Insurance", "Reinsurance"], []),
    ("finserv", "Payments & financial services", "XLF", "Financials", [], ["Banks", "Insurance", "Reinsurance"]),
    ("pharma", "Pharma & biotech", "IBB", "Health Care", ["Pharmaceutical", "Biotechnology"], []),
    ("medtech", "Medical devices & health services", "IHI", "Health Care", [], ["Pharmaceutical", "Biotechnology"]),
    ("staples", "Consumer staples", "XLP", "Consumer Staples", [], []),
    ("discretionary", "Retail & consumer brands", "XLY", "Consumer Discretionary", [], []),
    ("energy", "Energy (oil & gas)", "XLE", "Energy", [], []),
    ("materials", "Materials & mining", "XLB", "Materials", [], []),
    ("realestate", "Real estate", "XLRE", "Real Estate", [], []),
]
BROAD_ETFS = {"VXUS": "Stocks outside the US", "RSP": "S&P 500, equal weight", "SCHD": "US dividend stocks",
              "IJR": "US small companies", "VEA": "Developed markets outside the US"}
TECH_SECTORS = {"Technology", "Communication Services"}
ADVENTURE_ETFS = {"RSP": "S&P 500, equal weight", "IWM": "US small companies (Russell 2000)", "MTUM": "US momentum stocks",
                  "QUAL": "US quality stocks", "XLF": "US financials", "XLI": "US industrials", "XLV": "US health care",
                  "XLE": "US energy", "EFA": "Developed markets outside the US", "EEM": "Emerging markets",
                  "GLD": "Gold", "SCHD": "US dividend stocks", "QQQ": "Nasdaq-100 (big US tech-led companies)",
                  "XLK": "US technology", "SMH": "Semiconductors (chip makers)", "VGT": "US information technology"}
STEADY_ETFS = {"USMV": "US stocks, minimum volatility", "SPLV": "S&P 500 low-volatility stocks", "SCHD": "US dividend stocks",
               "VIG": "US dividend growers", "AOR": "Ready-made mix, about 60% shares / 40% bonds",
               "AOM": "Ready-made mix, about 40% shares / 60% bonds", "BND": "US bonds, all types", "GLD": "Gold",
               "VTI": "Whole US stock market", "VXUS": "Stocks outside the US", "RSP": "S&P 500, equal weight"}


# ---------- small disk cache ----------
def _disk(name, max_age_h, make):
    DIR.mkdir(parents=True, exist_ok=True)
    p = DIR / name
    if p.exists() and time.time() - p.stat().st_mtime < max_age_h * 3600:
        return json.loads(p.read_text())
    val = make()
    p.write_text(json.dumps(val, default=str))
    return val


def _num(v):
    try:
        v = float(v)
        return v if math.isfinite(v) else None
    except (TypeError, ValueError):
        return None


# ---------- universe ----------
def universe():
    """S&P 500 + 400 + 600 (the S&P 1500) with GICS sector and sub-industry (Wikipedia lists, cached for a week)."""
    def make():
        rows, seen = [], set()
        for index, url in INDEX_URLS.items():
            html = httpx.get(url, headers=UA, timeout=30, follow_redirects=True).text
            tables = pd.read_html(io.StringIO(html))
            df = next(t for t in tables if {"GICS Sector", "GICS Sub-Industry"} <= set(map(str, t.columns)))
            sym_col = next(c for c in df.columns if str(c) in ("Symbol", "Ticker symbol", "Ticker"))
            name_col = next(c for c in df.columns if str(c) in ("Security", "Company"))
            for _, r in df.iterrows():
                sym = str(r[sym_col]).strip().replace(".", "-")
                if sym and sym not in seen:
                    seen.add(sym)
                    rows.append({"symbol": sym, "name": r[name_col], "sector": r["GICS Sector"],
                                 "sub": r["GICS Sub-Industry"], "index": index})
        return rows
    return _disk("sp1500.json", 24 * 7, make)


def industry_of(row):
    for iid, _, _, sector, inc, exc in INDUSTRIES:
        if row["sector"] != sector:
            continue
        if inc and not any(s in row["sub"] for s in inc):
            continue
        if any(s in row["sub"] for s in exc):
            continue
        return iid
    return None


LABEL = {i[0]: i[1] for i in INDUSTRIES}


# ---------- returns and linkage ----------
def _weekly(symbols):
    """Weekly returns for 2 years. Weekly, not daily, so different market hours (London, Frankfurt) line up."""
    symbols = sorted(set(s for s in symbols if s))
    key = hashlib.sha1(",".join(symbols).encode()).hexdigest()[:12]
    p = DIR / f"weekly-{key}.pkl"
    DIR.mkdir(parents=True, exist_ok=True)
    if p.exists() and time.time() - p.stat().st_mtime < 12 * 3600:
        return pd.read_pickle(p)
    px = yf.download(symbols, period="2y", interval="1wk", auto_adjust=True, progress=False, threads=True)["Close"]
    if isinstance(px, pd.Series):
        px = px.to_frame(symbols[0])
    r = px.pct_change(fill_method=None).iloc[1:]
    r.to_pickle(p)
    return r


def _port_returns(r, weights):
    w = pd.Series({s: v for s, v in weights.items() if s in r.columns})
    if w.empty:
        return None
    sub = r[w.index]
    return sub.mul(w).sum(axis=1, min_count=1) / sub.notna().mul(w).sum(axis=1)


def _link(series, port):
    both = pd.concat([series, port], axis=1).dropna()
    if len(both) < 40:
        return None, None
    a, b = both.iloc[:, 0], both.iloc[:, 1]
    return float(a.corr(b)), float(a.cov(b) / b.var())


def _total(pf):
    return sum(h["value"] for h in pf["positions"])


def _holding_weights(pf):
    w = {}
    for h in pf["positions"]:
        if h.get("symbol"):
            w[h["symbol"]] = w.get(h["symbol"], 0) + h["weight"]
    return w


def linkage(pf):
    """Per industry: correlation with your portfolio (0-100%) and how far it typically moved when your portfolio fell 10%."""
    w = _holding_weights(pf)
    etfs = [i[2] for i in INDUSTRIES]
    r = _weekly(list(w) + etfs)
    port = _port_returns(r, w)
    rows = universe()
    counts = {}
    for row in rows:
        iid = industry_of(row)
        if iid:
            counts[iid] = counts.get(iid, 0) + 1
    out = []
    for iid, label, etf, *_ in INDUSTRIES:
        c, beta = _link(r[etf], port) if etf in r.columns and port is not None else (None, None)
        out.append({"id": iid, "label": label, "etf": etf, "stocks": counts.get(iid, 0),
                    "link_pct": round(c * 100) if c is not None else None,
                    "move_if_down10": round(-10 * beta, 1) if beta is not None else None})
    return out


# ---------- scan ----------
INFO_KEYS = ("longName", "shortName", "marketCap", "currentPrice", "regularMarketPrice", "recommendationMean", "recommendationKey",
             "numberOfAnalystOpinions", "targetMedianPrice", "forwardPE", "trailingPE", "trailingPegRatio", "profitMargins",
             "returnOnEquity", "debtToEquity", "revenueGrowth", "earningsGrowth", "dividendYield", "beta", "sector", "industry",
             "longBusinessSummary", "netExpenseRatio", "category", "totalAssets", "quoteType")


def _info(sym):
    try:
        i = yf.Ticker(sym).info or {}
    except Exception:
        return None
    out = {k: i.get(k) for k in INFO_KEYS}
    if out.get("longBusinessSummary"):
        out["longBusinessSummary"] = out["longBusinessSummary"][:300]
    return out


def _infos(symbols):
    """yfinance info for many tickers, cached on disk for a day per ticker."""
    DIR.mkdir(parents=True, exist_ok=True)
    p = DIR / "info.json"
    cache = json.loads(p.read_text()) if p.exists() else {}
    now = time.time()
    todo = [s for s in symbols if s not in cache or now - cache[s]["t"] > 86400]
    with ThreadPoolExecutor(12) as ex:
        for s, v in zip(todo, ex.map(_info, todo)):
            if v:
                cache[s] = {"t": now, "v": v}
    p.write_text(json.dumps(cache))
    return {s: cache[s]["v"] for s in symbols if s in cache}


def _tradable():
    """Base tickers of US shares and ETFs available in Trading 212 (None if the list can't be read)."""
    try:
        types = t212._instrument_types()
    except Exception:
        return None
    return {t[:-6].replace(".", "-").upper() for t in types if t.endswith("_US_EQ")}


def _rank(vals, higher_better=True):
    """Percentile 0-1 within the candidate set; missing values get the middle."""
    s = pd.Series(vals, dtype=float)
    r = s.rank(pct=True, ascending=higher_better)
    return r.fillna(0.5).tolist()


SHARE_CLASSES = [("GOOGL", "GOOG"), ("GOOG", "GOOGL"), ("BRK-B", "BRK-A"), ("BRK-A", "BRK-B"), ("FOXA", "FOX"), ("FOX", "FOXA"),
                 ("NWSA", "NWS"), ("NWS", "NWSA")]


def _risk_numbers(r):
    """Volatility, 13-week momentum and a rough bad-case fall over SHORT_WEEKS (1.65 standard deviations), from weekly returns."""
    r = r.dropna().iloc[-52:]
    if len(r) < 26:
        return None, None, None
    vol = float(r.std() * 52 ** 0.5)
    mom = float((1 + r.iloc[-13:]).prod() - 1)
    return vol, mom, round(-165 * vol * (SHORT_WEEKS / 52) ** 0.5, 1)


CYBER = {"PANW": "Palo Alto Networks", "CRWD": "CrowdStrike", "FTNT": "Fortinet", "ZS": "Zscaler", "NET": "Cloudflare",
         "OKTA": "Okta", "CYBR": "CyberArk", "CHKP": "Check Point Software", "S": "SentinelOne", "QLYS": "Qualys",
         "TENB": "Tenable", "RPD": "Rapid7", "VRNS": "Varonis", "GEN": "Gen Digital", "AKAM": "Akamai"}


def scan(pf, industries, include_etfs, term="long", exclude=(), sub=None, only=None, etf_pool=None):
    short_term = term == "short"
    owned = {h["symbol"] for h in pf["positions"] if h.get("symbol")}
    owned |= {b for a, b in SHARE_CLASSES if a in owned}  # another class of a company already owned is the same company
    owned |= {x.upper() for x in exclude}  # e.g. stocks just picked for another bucket
    w = _holding_weights(pf)
    rows = [dict(r, industry=industry_of(r)) for r in universe()]
    if etf_pool:  # ETFs only
        rows = []
    elif only:  # a hand-made theme list (e.g. cybersecurity) that GICS industries don't separate
        known = {r["symbol"]: r for r in rows}
        rows = [known.get(sym) or {"symbol": sym, "name": name, "sector": "Information Technology", "sub": "Software",
                                    "index": "not in the S&P 1500", "industry": "software"} for sym, name in only.items()]
        rows = [dict(r, industry="software") for r in rows if r["symbol"] not in owned]
    else:
        rows = [r for r in rows if r["industry"] in industries and r["symbol"] not in owned and (not sub or sub in r["sub"])]
    infos = _infos([r["symbol"] for r in rows])
    tradable = _tradable()
    cands = []
    for r in rows:
        i = infos.get(r["symbol"])
        if not i or (_num(i.get("marketCap")) or 0) < (SHORT_MIN_CAP if short_term else MIN_CAP) or (_num(i.get("numberOfAnalystOpinions")) or 0) < MIN_ANALYSTS:
            continue
        if tradable is not None and r["symbol"].upper() not in tradable:
            continue
        price = _num(i.get("currentPrice")) or _num(i.get("regularMarketPrice"))
        tgt = _num(i.get("targetMedianPrice"))
        cands.append({**r, "info": i, "price": price, "upside_pct": round((tgt / price - 1) * 100, 1) if price and tgt else None})
    rets = _weekly([c["symbol"] for c in cands] + list(w))
    port = _port_returns(rets, w)
    for c in cands:
        corr, beta = _link(rets[c["symbol"]], port) if c["symbol"] in rets.columns and port is not None else (None, None)
        c["link_pct"] = round(corr * 100) if corr is not None else None
        c["move_if_down10"] = round(-10 * beta, 1) if beta is not None else None
        c["vol"], c["mom_13w"], c["bad_case_pct"] = _risk_numbers(rets[c["symbol"]]) if c["symbol"] in rets.columns else (None, None, None)
    if short_term:
        cands = [c for c in cands if c["vol"] is not None and c["vol"] <= SHORT_MAX_VOL]
    if cands:
        g = lambda k: [_num(c["info"].get(k)) for c in cands]
        pe = [v if v and v > 0 else None for v in g("forwardPE")]
        parts = {
            "analysts": _rank(g("recommendationMean"), higher_better=False),   # 1 = strong buy
            "upside": _rank([min(c["upside_pct"], 50) if c["upside_pct"] is not None else None for c in cands]),
            "quality": [(a + b) / 2 for a, b in zip(_rank(g("profitMargins")), _rank(g("returnOnEquity")))],
            "valuation": _rank(pe, higher_better=False),
            "size": _rank(g("marketCap")),  # a gentle tilt towards established companies
        }
        wts = {"analysts": .25, "upside": .15, "quality": .25, "valuation": .2, "size": .15}
        if short_term:
            parts["momentum"] = _rank([c["mom_13w"] for c in cands])
            parts["steadiness"] = _rank([c["vol"] for c in cands], higher_better=False)
            wts = {"analysts": .2, "upside": .15, "momentum": .2, "steadiness": .2, "quality": .15, "size": .1}
        for n, c in enumerate(cands):
            c["score"] = round(100 * sum(wts[k] * parts[k][n] for k in wts))
            c["score_parts"] = {k: round(100 * parts[k][n]) for k in wts}
    cands.sort(key=lambda c: -c["score"])
    short, seen = [], {}
    for c in cands:  # the best few from each industry first, so every pick gets a look
        if seen.get(c["industry"], 0) < PER_INDUSTRY:
            short.append(c)
            seen[c["industry"]] = seen.get(c["industry"], 0) + 1
    short += [c for c in cands if c not in short][:max(0, SHORTLIST - len(short))]
    short = sorted(short[:max(SHORTLIST, len(seen) * PER_INDUSTRY)], key=lambda c: -c["score"])

    etfs = []
    if include_etfs:
        pool = {e: f"{LABEL[iid]} (sector ETF)" for iid, _, e, *_ in INDUSTRIES if iid in industries}
        pool.update(BROAD_ETFS)
        if etf_pool:
            pool = dict(etf_pool)
        einfo = _infos(list(pool))
        er = _weekly(list(pool) + list(w))
        for e, desc in pool.items():
            if e in owned or (tradable is not None and e not in tradable):
                continue
            corr, beta = _link(er[e], _port_returns(er, w)) if e in er.columns else (None, None)
            i = einfo.get(e) or {}
            vol, mom, bad = _risk_numbers(er[e]) if e in er.columns else (None, None, None)
            etfs.append({"vol": vol, "mom_13w": mom, "bad_case_pct": bad,"symbol": e, "name": i.get("longName") or i.get("shortName") or e, "industry": "etf", "desc": desc,
                         "info": i, "price": _num(i.get("regularMarketPrice")),
                         "link_pct": round(corr * 100) if corr is not None else None,
                         "move_if_down10": round(-10 * beta, 1) if beta is not None else None})
    return {"screened": len(rows) or len(etfs), "passed": len(cands) or len(etfs), "shortlist": short, "etfs": etfs[:len(etf_pool) if etf_pool else 10],
            "tradable_checked": tradable is not None}


def _brief(c):
    i = c["info"]
    keep = ("marketCap", "recommendationMean", "numberOfAnalystOpinions", "forwardPE", "trailingPegRatio", "profitMargins",
            "returnOnEquity", "debtToEquity", "revenueGrowth", "dividendYield", "beta", "netExpenseRatio", "category")
    out = {"symbol": c["symbol"], "name": c.get("name"), "industry": LABEL.get(c["industry"], c.get("desc", "ETF")),
           "sub_industry": c.get("sub"), "price_usd": c.get("price"), "upside_to_median_target_pct": c.get("upside_pct"),
           "moves_with_portfolio_pct": c.get("link_pct"), "move_when_portfolio_falls_10pct": c.get("move_if_down10"),
           "index": c.get("index"), "score": c.get("score"), **{k: i.get(k) for k in keep if i.get(k) is not None}}
    if c.get("vol") is not None:
        out.update(volatility_pct_a_year=round(c["vol"] * 100), return_13w_pct=round(c["mom_13w"] * 100, 1),
                   bad_case_fall_by_withdrawal_pct=c["bad_case_pct"])
    if i.get("longBusinessSummary"):
        out["business"] = i["longBusinessSummary"]
    return out


def _for_agents(c):
    """What the agents see: the stock itself, nothing about the investor's portfolio."""
    b = _brief(c)
    for k in ("moves_with_portfolio_pct", "move_when_portfolio_falls_10pct"):
        b.pop(k, None)
    return b


# ---------- agents ----------
obj, arr, enum, S, N = deep.obj, deep.arr, deep.enum, deep.S, deep.N

BASE = """Today is {today}. You are helping a beginner investor in Australia who buys mostly US stocks and ETFs on a
Trading 212 Invest account (real shares, no leverage), {term}. Judge each stock on its own merits as an
investment. Write in plain English. Be honest and specific; use only the data given or sources you
check. Every point must rest on a number from the data or a dated fact with a source; "strong moat" or
"tailwinds" on their own are not evidence. Leave tax out entirely. This is opinion for the investor to judge, not financial advice."""

NOTES_SCHEMA = obj(
    notes=arr(obj(symbol=S, note={**S, "description": "One sentence: what it is and why it might or might not fit."},
                  red_flag={**S, "description": "A real concern (falling sales, heavy debt, lawsuit, accounting questions...), or empty."},
                  keep={"type": "boolean"})),
    finalists=arr(S, "6 to 8 symbols for deeper research: the most promising, spread across the industries given."),
    why_these=S,
)
SHORT_TERM = ("short-term: this money will be sold and withdrawn in February or March 2027, about 6-14 weeks from now. "
              "The investor wants a high return, and a fall of more than about {drop}% by then is not acceptable")
NOTES_SHORT = """
You are the screener for SHORT-TERM money (sold in February or March 2027). Below is a shortlist scored in code on analyst
views, upside, 13-week momentum, price steadiness, quality and size; bad_case_fall_by_withdrawal_pct is a rough bad-case
fall by then from past volatility. Write a one-line note on each, flag real concerns (results or other big events before
March that could gap the price, falling estimates, heavy debt), and pick 6 to 8 finalists that could give a good return in
the next 6-14 weeks while staying within a {drop}% fall in a bad case. Well-known, established companies are fine. Spread them
across industries; an ETF is allowed if it fits."""
NOTES = """
You are the screener. Below is a shortlist scored in code on analyst views, upside to target, quality and valuation.
Write a one-line note on each, flag real concerns, and pick 6 to 8 finalists across the industries given.
Prefer sound businesses with a real edge over speculation."""

PIE_SCHEMA = obj(
    pie=arr(obj(symbol=S, pct={**N, "description": "Whole-number percent of the new money."}, why=S),
            "1 to 8 slices summing to 100."),
    left_out=arr(obj(symbol=S, why=S), "Candidates you chose not to include, and why. Empty if you used them all."),
    summary={**S, "description": "2-3 sentences: the idea behind your pie."},
    risks=S,
)
BROKERS = {
    "Value": "You are a value-minded broker: you want good businesses at sensible prices and dislike paying up for hype.",
    "Growth": "You are a growth-minded broker: you want businesses that can keep growing for years.",
    "Risk": "You are a risk-focused broker: your first job is protecting this money from big losses.",
}
PIE = """
{style}
{who} from a full analysis (two bulls, two bears, a neutral analyst, a fact-check
and three brokers); each candidate's broker votes are in its analysis. Take a second look, comparing them side by side: decide which belong in a pie (a set of
investments bought together, by percentage) for {amount} of new money, and how to split it. You may leave a candidate
out if it is clearly weaker than the rest; say why. Rules: whole percents summing to 100; no slice under {min_slice}
(so at most {max_slices} slices); with 3 or more slices, none over 35%; spread across different industries.{extra}"""
PIE_SHORT = (" This money is sold and withdrawn in February or March 2027: favour slices that can give a good return by then, "
             "and keep the whole pie's realistic bad-case fall within about {drop}%, using each candidate's "
             "bad_case_fall_by_withdrawal_pct and the analyses' worst-fall figures. Say in risks what the pie could fall in a bad case.")

_jobs: dict = {}
_guard = threading.Lock()


def steps(mode):
    if mode == "split":
        return [("pie", "Opus brokers pick from the 3–0 Buys and split")]
    s = [("link", "Measure how each industry moves with your portfolio"), ("scan", "Score every stock in your industries"),
         ("notes", "Screener picks finalists"), ("analysis", "Full Should I buy? on each finalist (Sonnet)")]
    return s + ([("pie", "Opus brokers pick from the 3–0 Buys and split")] if mode == "pie" else [])


def start(pf, params):
    jid = uuid.uuid4().hex[:12]
    with _guard:
        _jobs[jid] = {"id": jid, "status": "running", "started": time.time(), "params": params, "error": None,
                      "steps": [{"id": i, "label": l, "status": "pending"} for i, l in steps(params["mode"])]}
    threading.Thread(target=_run_split if params["mode"] == "split" else _run, args=(jid, pf, params), daemon=True).start()
    return job(jid)


def job(jid):
    j = _jobs.get(jid)
    return {**j, "elapsed": round(time.time() - j["started"])} if j else None


def _step(jid, sid, status, **extra):
    for s in _jobs[jid]["steps"]:
        if s["id"] == sid:
            s.update(status=status, **extra)


def _call(usage, prompt, schema, system, tools, model):
    meta = {}
    out = ai._claude(prompt, schema, system, tools=tools, model=model, timeout=900, meta=meta)
    usage.append(meta)
    return out


BUY_CALLS = {"Buy", "Buy gradually"}
FULL_MODEL = "sonnet"   # researchers and brokers of each finalist's full analysis


def _analyse(sym, p, per_stock, stop):
    """The full "Should I buy?" analysis (deep.py), with every agent on FULL_MODEL and without the portfolio.
    Reuses a saved analysis from the last 24 hours. Saved to the track record like any other analysis."""
    if stop.is_set():
        return {"error": "Skipped: Claude plan usage limit reached."}
    short_term = p.get("term") == "short"
    params = {"amount": per_stock, "currency": p["currency"], "horizon": "short" if short_term else p.get("horizon", "long"),
              "drop": p.get("drop", 25), "lump_sum": bool(p.get("lump_sum")),
              "mode": "buy", "research_model": FULL_MODEL, "broker_model": FULL_MODEL}
    try:
        j = deep.start(sym, params, data.get_stock(sym), False, None, None)
        while j and j["status"] == "running":
            time.sleep(5)
            j = deep.job(j["id"])
    except Exception as e:
        return {"error": str(e)[:300]}
    if j and j["status"] == "done" and "result" not in j:  # status is set a moment before the result
        time.sleep(1)
        j = deep.job(j["id"]) or j
    if not j or j["status"] != "done" or "result" not in j:
        err = (j or {}).get("error") or "The analysis didn't finish."
        if "limit" in err.lower():
            stop.set()
        return {"error": err[:300]}
    return _summary(j["result"], deep._key(sym, params) + ".json", j.get("cached", False))


def _summary(r, file, cached):
    """The parts of a full analysis this page shows and the Opus brokers read."""
    b = r["brokers"]
    votes = [x["verdict"] for x in b.values()]
    brief = r.get("brief") or {}
    neutral = (r.get("research") or {}).get("neutral") or {}
    return {"call": r["verdict"]["call"], "score": r["verdict"]["score"], "file": file, "cached": cached,
            "unanimous_buy": len(votes) == 3 and all(v in BUY_CALLS for v in votes),
            "buy_votes": sum(v in BUY_CALLS for v in votes),
            "brokers": {k: {f: x.get(f) for f in ("style", "verdict", "confidence", "headline", "reasoning", "strongest_counterargument",
                                                 "fair_value_view")} for k, x in b.items()},
            "valuation": brief.get("valuation"), "risk": brief.get("risk"),
            "worst_fall_pct": neutral.get("realistic_worst_fall_pct"),
            "cost_usd": (r.get("usage") or {}).get("cost_usd", 0)}


def _analyse_all(jid, finals, p):
    per_stock = max(100, round(p["amount"] / max(1, len(finals)) / 50) * 50) if p["amount"] else 500
    stop, done, out = threading.Event(), [0], {}

    def one(sym):
        out[sym] = _analyse(sym, p, per_stock, stop)
        done[0] += 1
        _step(jid, "analysis", "running", detail=f"{done[0]} of {len(finals)} done")
    _step(jid, "analysis", "running", detail=f"0 of {len(finals)} done")
    with ThreadPoolExecutor(2) as ex:  # two at a time: each analysis already runs five agents in parallel
        list(ex.map(one, finals))
    if all("error" in v for v in out.values()):
        raise ai.AIUnavailable(next(iter(out.values()))["error"])
    _step(jid, "analysis", "done", detail=f"{sum(1 for v in out.values() if v.get('unanimous_buy'))} of {len(finals)} got a 3–0 Buy")
    return {s: out[s] for s in finals}


def _sector_tech(sym, info):
    """Share of a holding that is tech / AI-ish: 1 or 0 for a stock, the fund's tech + communication weighting for an ETF."""
    if (info or {}).get("quoteType") == "ETF":
        try:
            sw = yf.Ticker(sym).funds_data.sector_weightings or {}
            return float(sw.get("technology", 0)) + float(sw.get("communication_services", 0))
        except Exception:
            return 0.3
    return 1.0 if (info or {}).get("sector") in TECH_SECTORS else 0.0


def _consensus(pies, amount, max_slices):
    """Keep what at least two brokers chose; average their percentages; round; drop slices too small to bother with."""
    picks = {}
    for p in pies:
        for s in p["pie"]:
            picks.setdefault(s["symbol"].upper(), []).append(max(0.0, float(s["pct"])))
    keep = {k: sum(v) / len(pies) for k, v in picks.items() if len(v) >= 2}
    if len(keep) < min(3, len(picks)):  # brokers disagree too much: fall back to the average of everything
        keep = {k: sum(v) / len(pies) for k, v in picks.items()}
    keep = dict(sorted(keep.items(), key=lambda x: -x[1])[:max_slices])
    while True:
        tot = sum(keep.values())
        small = [k for k, v in keep.items() if v / tot * amount < MIN_SLICE]
        if not small or len(keep) <= 3:
            break
        keep.pop(min(small, key=keep.get))
    tot = sum(keep.values())
    pct = {k: round(v / tot * 100) for k, v in keep.items()}
    top = max(pct, key=pct.get)
    pct[top] += 100 - sum(pct.values())  # rounding remainder goes to the biggest slice
    return [{"symbol": k, "pct": v, "amount": round(amount * v / 100, 2),
             "brokers": sum(1 for p in pies if any(s["symbol"].upper() == k for s in p["pie"]))}
            for k, v in sorted(pct.items(), key=lambda x: -x[1])]


def _impact(pf, slices, amount):
    """Before/after: tech & AI share, largest holding, and how the new money moves with the current portfolio."""
    w = _holding_weights(pf)
    total = _total(pf)
    infos = _infos(list(w) + [s["symbol"] for s in slices])
    tech_before = sum(v / 100 * _sector_tech(s, infos.get(s)) for s, v in w.items())
    new_tech = sum(s["amount"] * _sector_tech(s["symbol"], infos.get(s["symbol"])) for s in slices)
    tech_after = (tech_before * total + new_tech) / (total + amount)
    top_sym = max(w, key=w.get)
    r = _weekly(list(w) + [s["symbol"] for s in slices])
    port = _port_returns(r, w)
    pie_r = _port_returns(r, {s["symbol"]: s["pct"] for s in slices})
    corr, beta = _link(pie_r, port) if pie_r is not None and port is not None else (None, None)
    return {"tech_before_pct": round(tech_before * 100, 1), "tech_after_pct": round(tech_after * 100, 1),
            "top_symbol": top_sym, "top_before_pct": round(w[top_sym], 1), "top_after_pct": round(w[top_sym] * total / (total + amount), 1),
            "pie_link_pct": round(corr * 100) if corr is not None else None,
            "pie_move_if_down10": round(-10 * beta, 1) if beta is not None else None}


def _run(jid, pf, p):
    usage = []
    t0 = time.time()
    try:
        _step(jid, "link", "running")
        links = linkage(pf)
        _step(jid, "link", "done")

        _step(jid, "scan", "running")
        short_term = p.get("term") == "short"
        tag = "-short" if short_term else ""
        sc = scan(pf, set(p["industries"]), p["etfs"], p.get("term", "long"), p.get("exclude", ()), p.get("sub"),
                  CYBER if p.get("theme") == "cyber" else None, {"steady_etfs": STEADY_ETFS, "adventure_etfs": ADVENTURE_ETFS}.get(p.get("theme")))
        _step(jid, "scan", "done", detail=f"{sc['passed']} of {sc['screened']} passed")
        if not sc["shortlist"] and not sc["etfs"]:
            raise ai.AIUnavailable("No stocks passed the screen in those industries. Pick more industries.")

        system = BASE.format(today=date.today().isoformat(), term=SHORT_TERM.format(drop=p.get("drop", 25)) if short_term else "long-term")
        _step(jid, "notes", "running")
        pool = sc["shortlist"] + sc["etfs"]
        by = {c["symbol"]: c for c in pool}
        if p.get("analyse_all"):  # every candidate gets the full team; the screener is skipped
            notes = {"notes": [], "why_these": f"All {len(pool)} candidates were analysed in full (no screener)."}
            finals = [c["symbol"] for c in pool][:15]
        else:
            notes = _call(usage, f"Shortlist:\n{deep._j([_for_agents(c) for c in pool])}",
                          NOTES_SCHEMA, system + (NOTES_SHORT.format(drop=p.get("drop", 25)) if short_term else NOTES), "", p.get("picker") or ("sonnet" if short_term else "haiku"))
            finals = [s.upper() for s in notes["finalists"] if s.upper() in by][:8] or [c["symbol"] for c in pool[:6]]
        _step(jid, "notes", "done", detail=f"{len(finals)} finalists")

        res = _analyse_all(jid, finals, p)

        result = {"mode": p["mode"], "params": p, "date": datetime.now().astimezone().isoformat(timespec="seconds"),
                  "currency": pf["currency"], "linkage": links, "screened": sc["screened"], "passed": sc["passed"],
                  "tradable_checked": sc["tradable_checked"],
                  "candidates": [{**_brief(c), "note": next((n for n in notes["notes"] if n["symbol"].upper() == c["symbol"]), None)}
                                 for c in pool],
                  "why_these": notes["why_these"],
                  "finalists": [{**_brief(by[s]), "analysis": res[s]} for s in finals]}

        DIR.mkdir(parents=True, exist_ok=True)  # keep the finalists even if the pie step fails
        (DIR / f"last-find{tag}.json").write_text(json.dumps({**result, "mode": "find"}, default=str))
        if p["mode"] == "pie":
            _step(jid, "pie", "running")
            result.update(_pie(usage, system, p, pf, result["finalists"]))
            _step(jid, "pie", "done")

        fresh = sum(v.get("cost_usd", 0) for v in res.values() if not v.get("cached"))
        result["usage"] = {"calls": len(usage) + 11 * sum(1 for v in res.values() if "error" not in v and not v.get("cached")),
                           "cost_usd": round(sum(u.get("cost_usd", 0) for u in usage) + fresh, 2), "seconds": round(time.time() - t0)}
        DIR.mkdir(parents=True, exist_ok=True)
        (DIR / f"last-{p['mode']}{tag}.json").write_text(json.dumps(result, default=str))
        _jobs[jid].update(status="done", result=result)
    except Exception as e:  # show the reason on the page rather than a stuck spinner
        for s in _jobs[jid]["steps"]:
            if s["status"] == "running":
                s["status"] = "failed"
        _jobs[jid].update(status="failed", error=str(e)[:400])


def _pie(usage, system, p, pf, finalists):
    """Opus brokers take a second look at the unanimous Buys, each proposes a split; the consensus is computed in code."""
    need = p.get("min_buy_votes", 3)   # 3 = unanimous; 2 = ruled out only if two of the three brokers say don't buy
    votes = lambda f: (f.get("analysis") or {}).get("buy_votes", 3 if (f.get("analysis") or {}).get("unanimous_buy") else 0)
    eligible = [f for f in finalists if votes(f) >= need]
    if not eligible:
        return {"pie": None, "no_pie": f"No finalist got at least {need} of 3 broker Buy votes, so there's nothing to put in a pie."}
    show = lambda f: {"name": f.get("name"), "industry": f.get("industry"), "link_pct": f.get("moves_with_portfolio_pct")}
    if len(eligible) == 1:  # nothing to compare or split
        f = eligible[0]
        slices = [{"symbol": f["symbol"], "pct": 100, "amount": p["amount"], "brokers": 0, **show(f),
                   "why": [f"The only finalist with at least {need} of 3 Buy votes."]}]
        return {"pie": slices, "brokers": {}, "impact": _impact(pf, slices, p["amount"]),
                "note": f"Only one finalist got at least {need} of 3 Buy votes, so the brokers had nothing to compare."}
    strip = lambda f: {k: v for k, v in f.items() if k not in ("moves_with_portfolio_pct", "move_when_portfolio_falls_10pct", "note")}
    menu = [{**strip(f), "analysis": {k: v for k, v in f["analysis"].items() if k not in ("file", "cached", "cost_usd")}} for f in eligible]
    amt = f"{p['currency']} {p['amount']:,.0f}"
    max_slices = max(1, min(p.get("max_slices", 8), len(eligible), int(p["amount"] // MIN_SLICE)))
    with ThreadPoolExecutor(3) as ex:
        futs = {k: ex.submit(_call, usage, f"Candidates:\n{deep._j(menu)}", PIE_SCHEMA,
                             system + PIE.format(style=v, who=("Every candidate below got a unanimous Buy" if need >= 3 else f"Every candidate below got at least {need} of 3 broker Buy votes (a 2-1 means one broker disagreed: weigh why)"), amount=amt, min_slice=f"{p['currency']} {MIN_SLICE}", max_slices=max_slices,
                                                 extra=(PIE_SHORT.format(drop=p.get("drop", 25)) if p.get("term") == "short" else "")
                                                 + (" The investor will buy the whole pie in one go today, not in parts: do not "
                                                    "suggest staging it; if today is a poor entry for a slice, cut or drop it and say so."
                                                    if p.get("lump_sum") else ""))
                             .replace("; spread across different industries.", "." if p.get("sub") or len(p.get("industries") or []) == 1
                                      else "; spread across different industries."),
                             "", deep.BROKER_MODEL) for k, v in BROKERS.items()}
        pies = {k: r for k, f in futs.items() if (r := f.result())}
    allowed = {f["symbol"] for f in eligible}
    for v in pies.values():
        v["pie"] = [x for x in (v.get("pie") or []) if x["symbol"].upper() in allowed]
    good = [v for v in pies.values() if v.get("pie")]
    if not good:
        return {"pie": None, "no_pie": "The brokers didn't return a usable pie. Try Split into a pie again."}
    slices = _consensus(good, p["amount"], max_slices)
    by = {f["symbol"]: f for f in eligible}
    for x in slices:
        x.update(**show(by[x["symbol"]]), why=[y["why"] for v in pies.values() for y in v["pie"] if y["symbol"].upper() == x["symbol"]][:1])
    return {"pie": slices, "brokers": pies, "impact": _impact(pf, slices, p["amount"])}


def _run_split(jid, pf, p):
    """Split the last "Find stocks" result into a pie: only the Opus step, no new scan or analysis."""
    usage, t0 = [], time.time()
    try:
        base = last("find")
        if not base or not any("analysis" in f for f in base["finalists"]):
            raise ai.AIUnavailable("Run Find stocks first.")
        _step(jid, "pie", "running")
        out = _pie(usage, BASE.format(today=date.today().isoformat(), term="long-term"), p, pf, base["finalists"])
        _step(jid, "pie", "done")
        result = {**base, **out, "mode": "pie", "params": {**base["params"], **p, "mode": "pie"},
                  "date": datetime.now().astimezone().isoformat(timespec="seconds"),
                  "usage": {"calls": len(usage), "cost_usd": round(sum(u.get("cost_usd", 0) for u in usage), 2), "seconds": round(time.time() - t0),
                            "note": "pie step only"}}
        (DIR / "last-pie.json").write_text(json.dumps(result, default=str))
        _jobs[jid].update(status="done", result=result)
    except Exception as e:
        for x in _jobs[jid]["steps"]:
            if x["status"] == "running":
                x["status"] = "failed"
        _jobs[jid].update(status="failed", error=str(e)[:400])


def last(mode):
    p = DIR / f"last-{mode}.json"
    return json.loads(p.read_text()) if p.exists() else None
