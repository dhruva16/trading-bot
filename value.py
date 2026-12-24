"""Layer 1 valuation: scores every S&P 500 stock 0-100 in code, with no AI and no analyst price targets.

Four pillars, each scored against the stock's GICS sector peers (and, for multiples, its own last few years):
  valuation 35%  forward/trailing P/E, EV/EBITDA, EV/gross profit, FCF yield, PEG, P/B (asset-heavy sectors), shareholder yield
  intrinsic 25%  2-stage DCF margin of safety, reverse-DCF implied growth vs real growth, earnings yield minus the 10-year rate
  quality   25%  ROIC minus WACC, ROE, operating margin and its trend, gross-margin trend, revenue and FCF growth, FCF/net income
  sentiment 15%  estimate trend and revisions, insider open-market buying, stock-based pay, dilution, short interest
Veto checks (Piotroski F-score, Altman Z, net debt/EBITDA, interest cover) cap a stock below "Likely underpriced".
Analysts' EARNINGS forecasts are used only for forward P/E, PEG, growth caps and the revision trend.

Run: python value.py            all S&P 500 (cached statements are reused for a week)
     python value.py AAPL MSFT  just these, scored against the cached rest
Writes cache/value/scores.json, results/value/scores.csv and results/value/REPORT.md.
"""
import csv
import json
import math
import sys
import time
from datetime import date, datetime, timedelta
from pathlib import Path
from statistics import median

import yfinance as yf

ROOT = Path(__file__).resolve().parent
DIR = ROOT / "cache" / "value"
OUT = ROOT / "results" / "value"
WEIGHTS = {"valuation": .35, "intrinsic": .25, "quality": .25, "sentiment": .15}
ERP, TAX, TERMINAL_G = 0.05, 0.21, 0.025
LOOK_BELOW = 0.15            # "look into it" price = fair value minus 15%
VETO_CAP = 69                # a vetoed stock can't reach "Likely underpriced" (70+)
FINANCIAL_SUBS = ("Bank", "Insurance", "Reinsurance", "Consumer Finance", "Investment Banking", "Asset Management",
                  "Mortgage", "Multi-Sector Holdings")   # FCF, EV, ROIC and leverage ratios mean little for these
ASSET_HEAVY = {"Financials", "Real Estate", "Utilities", "Industrials", "Materials"}
LEVERED_OK = {"Utilities", "Real Estate", "Financials"}
LOW, HIGH = False, True      # whether a higher value is better (cheaper / healthier)
PILLARS = {
    "valuation": {"fwd_pe": LOW, "ttm_pe": LOW, "ev_ebitda": LOW, "ev_gp": LOW, "ps": LOW, "fcf_yield": HIGH,
                  "peg": LOW, "pb": LOW, "sh_yield": HIGH},
    "intrinsic": {"mos": HIGH, "growth_gap": HIGH, "ey_spread": HIGH},
    "quality": {"roic_spread": HIGH, "roe": HIGH, "op_margin": HIGH, "op_margin_trend": HIGH, "gm_trend": HIGH,
                "rev_cagr3": HIGH, "fcf_cagr3": HIGH, "fcf_conv": HIGH},
    "sentiment": {"eps_trend_90d": HIGH, "revisions_net": HIGH, "insider_net": HIGH, "sbc_pct": LOW,
                  "dilution": LOW, "short_pct": LOW},
}
OWN_HISTORY = {"ttm_pe", "ev_ebitda", "ev_gp", "fcf_yield"}   # also ranked against the stock's own past fiscal years


# ---------- fetching ----------

def _frame(df):
    """Statement DataFrame -> {line: {YYYY-MM-DD: value}}."""
    out = {}
    if df is None or getattr(df, "empty", True):
        return out
    for line in df.index:
        row = {}
        for col in df.columns:
            try:
                v = float(df.at[line, col])
            except (TypeError, ValueError):
                continue
            if math.isfinite(v):
                row[str(col)[:10]] = v
        if row:
            out[str(line)] = row
    return out


def _insiders(t):
    """Open-market buys and sells by insiders in the last 6 months (grants, gifts and option exercises ignored)."""
    it = t.insider_transactions
    buy = sell = 0.0
    if it is None or it.empty:
        return {"buy": 0.0, "sell": 0.0}
    cutoff = datetime.now() - timedelta(days=183)
    for _, r in it.iterrows():
        try:
            when = r["Start Date"].to_pydatetime().replace(tzinfo=None)
            value = float(r["Value"] or 0)
        except Exception:
            continue
        text = str(r["Text"] or "")
        if when >= cutoff and value > 0:
            if text.startswith("Purchase"):
                buy += value
            elif text.startswith("Sale"):
                sell += value
    return {"buy": buy, "sell": sell}


def _download(sym):
    t = yf.Ticker(sym)
    info = t.info
    if not info.get("sharesOutstanding") and not info.get("impliedSharesOutstanding"):
        raise RuntimeError("Yahoo returned no share count (often a rate limit)")
    d = {"info": {k: v for k, v in info.items() if isinstance(v, (int, float, str, type(None)))},
         "inc": _frame(t.income_stmt), "bs": _frame(t.balance_sheet), "cf": _frame(t.cashflow)}
    h = t.history(period="6y", interval="1mo", auto_adjust=False)["Close"]
    d["monthly"] = {str(k)[:10]: float(v) for k, v in h.items() if math.isfinite(v)}
    for name in ("eps_revisions", "eps_trend", "growth_estimates"):
        try:
            d[name] = json.loads(getattr(t, name).to_json(orient="index"))
        except Exception:
            d[name] = {}
    try:
        d["insiders"] = _insiders(t)
    except Exception:
        d["insiders"] = None
    return d


def fetch(sym, max_age_h=24 * 7):
    """Statements and estimates for one symbol, cached a week (they only change each quarter)."""
    DIR.mkdir(parents=True, exist_ok=True)
    p = DIR / f"{sym}.json"
    if p.exists() and time.time() - p.stat().st_mtime < max_age_h * 3600:
        return json.loads(p.read_text())
    for attempt in range(4):
        try:
            d = _download(sym)
            p.write_text(json.dumps(d, default=str))
            return d
        except Exception as e:
            limited = any(s in str(e) for s in ("Too Many", "429", "Rate", "rate limit", "share count"))
            if not limited or attempt == 3:
                raise
            time.sleep(60 * (attempt + 1))


def prices(symbols):
    """Latest close for every symbol in one batch request."""
    df = yf.download(symbols, period="5d", auto_adjust=False, progress=False, threads=True)["Close"]
    return {s: float(df[s].dropna().iloc[-1]) for s in symbols if s in df and not df[s].dropna().empty}


def risk_free():
    return yf.Ticker("^TNX").fast_info["last_price"] / 100


# ---------- statement helpers ----------

def _row(d, sec, *lines):
    """Newest-first values of the first line that exists, with their dates."""
    for line in lines:
        row = d.get(sec, {}).get(line)
        if row:
            keys = sorted(row, reverse=True)
            return [(k, row[k]) for k in keys]
    return []


def _at(d, sec, i, *lines):
    r = _row(d, sec, *lines)
    return r[i][1] if len(r) > i else None


def _div(a, b):
    return a / b if a is not None and b not in (None, 0) else None


def _cagr(new, old, years):
    return (new / old) ** (1 / years) - 1 if new and old and new > 0 and old > 0 else None


def _clamp(x, lo, hi):
    return None if x is None else max(lo, min(hi, x))


def dcf_ev(fcf0, g1, wacc, tg=TERMINAL_G):
    """2-stage DCF: g1 for 5 years, fading in a straight line to tg by year 10, then a terminal value."""
    pv, f = 0.0, fcf0
    for y in range(1, 11):
        g = g1 if y <= 5 else g1 + (tg - g1) * (y - 5) / 5
        f *= 1 + g
        pv += f / (1 + wacc) ** y
    return pv + f * (1 + tg) / (wacc - tg) / (1 + wacc) ** 10


def implied_growth(fcf0, ev, wacc):
    """Reverse DCF: the first-5-year growth rate the current enterprise value is pricing in."""
    lo, hi = -0.3, 1.0
    if dcf_ev(fcf0, lo, wacc) >= ev:
        return lo
    if dcf_ev(fcf0, hi, wacc) <= ev:
        return hi
    for _ in range(60):
        mid = (lo + hi) / 2
        lo, hi = (mid, hi) if dcf_ev(fcf0, mid, wacc) < ev else (lo, mid)
    return (lo + hi) / 2


def _price_on(monthly, day):
    keys = [k for k in monthly if k <= day]
    return monthly[max(keys)] if keys else None


# ---------- per-stock raw metrics ----------

def is_financial(row):
    """Banks, insurers, lenders and asset managers; not payment networks or data providers like Visa or S&P Global."""
    return row["sector"] == "Financials" and any(s in str(row.get("sub", "")) for s in FINANCIAL_SUBS)


def metrics(row, d, price, rf):
    """Raw ratios for one stock. Anything that can't be computed honestly (negative earnings, missing lines) is None."""
    sector, info = row["sector"], d["info"]
    fin = is_financial(row)
    shares = info.get("sharesOutstanding") or info.get("impliedSharesOutstanding") or _at(d, "bs", 0, "Ordinary Shares Number")
    mcap = price * shares
    debt = _at(d, "bs", 0, "Total Debt") or 0.0
    cash = _at(d, "bs", 0, "Cash Cash Equivalents And Short Term Investments", "Cash And Cash Equivalents") or 0.0
    ev = mcap + debt - cash
    rev = [v for _, v in _row(d, "inc", "Total Revenue", "Operating Revenue")]
    ebit = [v for _, v in _row(d, "inc", "EBIT", "Operating Income")]
    ebitda = _at(d, "inc", 0, "EBITDA", "Normalized EBITDA")
    ni = [v for _, v in _row(d, "inc", "Net Income Common Stockholders", "Net Income")]
    gp = [v for _, v in _row(d, "inc", "Gross Profit")]
    fcf = [v for _, v in _row(d, "cf", "Free Cash Flow")]
    equity = _at(d, "bs", 0, "Stockholders Equity", "Common Stock Equity")
    interest = _at(d, "inc", 0, "Interest Expense", "Interest Expense Non Operating")
    eps_t, eps_f = info.get("trailingEps"), info.get("forwardEps")
    beta = _clamp(info.get("beta") or 1.0, 0.5, 2.0)
    ke = rf + beta * ERP
    kd = _clamp(_div(abs(interest or 0), debt), 0.02, 0.12) if debt else 0.05
    wacc = _clamp(mcap / (mcap + debt) * ke + debt / (mcap + debt) * kd * (1 - TAX), 0.06, 0.14)
    g = d.get("growth_estimates", {})
    est_g = next((g.get(p, {}).get("stockTrend") for p in ("LTG", "+1y", "0y") if g.get(p, {}).get("stockTrend") is not None), None)
    m = {"mcap": mcap, "ev": ev, "wacc": wacc, "price": price}

    # Pillar 1: valuation multiples
    m["fwd_pe"] = _div(price, eps_f) if eps_f and eps_f > 0 else None
    m["ttm_pe"] = _div(price, eps_t) if eps_t and eps_t > 0 else None
    m["ev_ebitda"] = _div(ev, ebitda) if not fin and ebitda and ebitda > 0 else None
    m["ev_gp"] = _div(ev, gp[0]) if not fin and gp and gp[0] > 0 else None      # EV/sales adjusted for gross margin
    m["ps"] = _div(mcap, rev[0]) if fin and rev and rev[0] > 0 else None
    m["fcf_yield"] = _div(fcf[0], mcap) if not fin and fcf else None
    m["peg"] = _div(m["fwd_pe"], est_g * 100) if m["fwd_pe"] and est_g and est_g > 0.01 else None
    tbv = _at(d, "bs", 0, "Tangible Book Value") if fin else equity
    m["pb"] = _div(mcap, tbv) if sector in ASSET_HEAVY and tbv and tbv > 0 else None
    div_paid = _at(d, "cf", 0, "Cash Dividends Paid", "Common Stock Dividend Paid") or 0.0
    net_stock = _at(d, "cf", 0, "Net Common Stock Issuance") or 0.0
    net_debt_iss = 0.0 if fin else (_at(d, "cf", 0, "Net Issuance Payments Of Debt") or 0.0)
    m["sh_yield"] = -(div_paid + net_stock + net_debt_iss) / mcap

    # Own history: the same multiples at each past fiscal year end
    hist = {k: [] for k in OWN_HISTORY}
    dates = [k for k, _ in _row(d, "inc", "Total Revenue", "Operating Revenue")]
    sh_rows = [v for _, v in _row(d, "bs", "Ordinary Shares Number")]
    debt_rows = [v for _, v in _row(d, "bs", "Total Debt")]
    cash_rows = [v for _, v in _row(d, "bs", "Cash Cash Equivalents And Short Term Investments", "Cash And Cash Equivalents")]
    ebitda_rows = [v for _, v in _row(d, "inc", "EBITDA", "Normalized EBITDA")]
    now_annual = {}
    for i, day in enumerate(dates):
        p_i = price if i == 0 else _price_on(d.get("monthly", {}), day)
        if not p_i:
            continue
        ratio = sh_rows[i] / sh_rows[0] if len(sh_rows) > i and sh_rows[0] else 1.0
        # shortcut: a share-count jump of 40%+ is assumed to be a split the statements didn't restate; prices are split-adjusted
        ratio = ratio if 0.6 < ratio < 1.6 else 1.0
        mc = mcap * (p_i / price) * ratio
        ev_i = mc + (debt_rows[i] if len(debt_rows) > i else debt) - (cash_rows[i] if len(cash_rows) > i else cash)
        vals = {"ttm_pe": _div(mc, ni[i]) if len(ni) > i and ni[i] > 0 else None,
                "ev_ebitda": _div(ev_i, ebitda_rows[i]) if not fin and len(ebitda_rows) > i and ebitda_rows[i] > 0 else None,
                "ev_gp": _div(ev_i, gp[i]) if not fin and len(gp) > i and gp[i] > 0 else None,
                "fcf_yield": _div(fcf[i], mc) if not fin and len(fcf) > i else None}
        for k, v in vals.items():
            if v is None:
                continue
            if i == 0:
                now_annual[k] = v
            else:
                hist[k].append(min(v, 100) if k != "fcf_yield" else v)   # winsorise P/E-style multiples at 100
    m["_own"] = {k: (now_annual[k], hist[k]) for k in OWN_HISTORY if k in now_annual and len(hist[k]) >= 2}

    # Pillar 2: intrinsic value
    rev_cagr = _cagr(rev[0], rev[3], 3) if len(rev) > 3 else (_cagr(rev[0], rev[-1], len(rev) - 1) if len(rev) > 1 else None)
    fcf_cagr = _cagr(fcf[0], fcf[3], 3) if len(fcf) > 3 else None
    iv = None
    if not fin and len(fcf) >= 2 and sum(fcf[:3]) / len(fcf[:3]) > 0:
        base = sum(fcf[:3]) / len(fcf[:3])                       # 3-year average smooths one odd year
        hist_g = fcf_cagr if fcf_cagr is not None else rev_cagr
        g1 = _clamp(min(x for x in (hist_g, est_g, 0.15) if x is not None), -0.05, 0.15)
        iv = (dcf_ev(base, g1, wacc) - debt + cash) / shares
        m["implied_g"] = implied_growth(base, ev, wacc)
        m["growth_gap"] = (rev_cagr - m["implied_g"]) if rev_cagr is not None else None
        m["dcf_g1"] = g1
    elif fin and equity and equity > 0 and ni and ni[0] > 0:
        roe = ni[0] / equity
        gf = 0.03
        if ke > gf:                                              # justified P/B: book x (ROE - g) / (cost of equity - g)
            iv = equity / shares * max(roe - gf, 0) / (ke - gf)
    m["iv"] = iv
    m["mos"] = _clamp((iv - price) / iv, -3, 0.9) if iv and iv > 0 else (-3 if iv is not None else None)
    m["ey_spread"] = (eps_t / price - rf) if eps_t else None

    # Pillar 3: quality
    ic = _at(d, "bs", 0, "Invested Capital") or ((debt + (equity or 0) - cash) or None)
    m["roic_spread"] = (ebit[0] * (1 - TAX) / ic - wacc) if not fin and ebit and ic and ic > 0 else None
    m["roe"] = _clamp(ni[0] / equity, -1, 1) if ni and equity and equity > 0 else None
    margins = [_div(e, r) for e, r in zip(ebit, rev)]
    gms = [_div(a, r) for a, r in zip(gp, rev)]
    m["op_margin"] = margins[0] if margins and not fin else None
    m["op_margin_trend"] = (margins[0] - margins[2]) / 2 if len(margins) > 2 and None not in margins[:3] and not fin else None
    m["gm_trend"] = (gms[0] - gms[2]) / 2 if len(gms) > 2 and None not in gms[:3] else None
    m["rev_cagr3"] = rev_cagr
    m["fcf_cagr3"] = fcf_cagr if not fin else None
    m["fcf_conv"] = _clamp(sum(fcf[:3]) / sum(ni[:3]), -1, 1.5) if not fin and len(fcf) >= 3 and len(ni) >= 3 and sum(ni[:3]) > 0 else None

    # Pillar 4: sentiment and dilution
    tr = d.get("eps_trend", {}).get("+1y", {})
    m["eps_trend_90d"] = _div(tr.get("current"), tr.get("90daysAgo")) - 1 if tr.get("current") and tr.get("90daysAgo") and tr["90daysAgo"] > 0 else None
    rv = d.get("eps_revisions", {}).get("+1y", {})
    up, down = rv.get("upLast30days") or 0, rv.get("downLast30days") or 0
    m["revisions_net"] = (up - down) / (up + down) if up + down else None
    ins = d.get("insiders")
    m["insider_net"] = (ins["buy"] - ins["sell"]) / mcap if ins else None
    m["insider_buy"] = ins["buy"] if ins else None
    sbc = _at(d, "cf", 0, "Stock Based Compensation")
    m["sbc_pct"] = _div(sbc, rev[0]) if sbc is not None and rev else None
    m["dilution"] = sh_rows[0] / sh_rows[1] - 1 if len(sh_rows) > 1 and sh_rows[1] and 0.6 < sh_rows[0] / sh_rows[1] < 1.6 else None
    m["short_pct"] = info.get("shortPercentOfFloat")

    # Veto checks and warnings
    m["piotroski"] = piotroski(d)
    m["altman_z"] = None if sector in LEVERED_OK else altman_z(d, mcap)
    m["nd_ebitda"] = _div(debt - cash, ebitda) if not fin and ebitda and ebitda > 0 else None
    m["interest_cover"] = _div(ebit[0], abs(interest)) if ebit and interest else None
    m["current_ratio"] = _div(_at(d, "bs", 0, "Current Assets"), _at(d, "bs", 0, "Current Liabilities")) if not fin else None
    vetoes, warns = [], []
    if not fin and m["piotroski"] is not None and m["piotroski"] <= 3:   # its current-ratio and margin tests don't fit banks
        vetoes.append(f"weak Piotroski F-score {m['piotroski']}/9")
    if m["altman_z"] is not None and m["altman_z"] < 1.81:
        vetoes.append(f"Altman Z {m['altman_z']:.2f} (distress zone)")
    if sector not in LEVERED_OK and m["nd_ebitda"] is not None and m["nd_ebitda"] > 4:
        vetoes.append(f"net debt {m['nd_ebitda']:.1f}x EBITDA")
    if m["interest_cover"] is not None and m["interest_cover"] < 2:
        vetoes.append(f"interest cover {m['interest_cover']:.1f}x")
    if m["current_ratio"] is not None and m["current_ratio"] < 1:
        warns.append(f"current ratio {m['current_ratio']:.2f}")
    if m["short_pct"] and m["short_pct"] > 0.10:
        warns.append(f"short interest {m['short_pct']:.0%}")
    if m["dilution"] and m["dilution"] > 0.03:
        warns.append(f"share count up {m['dilution']:.1%}")
    if m["sbc_pct"] and m["sbc_pct"] > 0.10:
        warns.append(f"stock pay {m['sbc_pct']:.0%} of revenue")
    if eps_t is not None and eps_t <= 0:
        warns.append("losing money (P/E not used)")
    m["vetoes"], m["warnings"] = vetoes, warns
    return m


def piotroski(d):
    """Classic 9-point F-score from the two latest years. None if the statements are too thin."""
    g = lambda sec, i, *l: _at(d, sec, i, *l)
    ta0, ta1 = g("bs", 0, "Total Assets"), g("bs", 1, "Total Assets")
    ni0, ni1 = g("inc", 0, "Net Income"), g("inc", 1, "Net Income")
    cfo0 = g("cf", 0, "Operating Cash Flow")
    if None in (ta0, ta1, ni0, ni1, cfo0) or not ta0 or not ta1:
        return None
    s = (ni0 > 0) + (cfo0 > 0) + (ni0 / ta0 > ni1 / ta1) + (cfo0 > ni0)
    ltd0, ltd1 = g("bs", 0, "Long Term Debt") or 0, g("bs", 1, "Long Term Debt") or 0
    s += ltd0 / ta0 <= ltd1 / ta1
    ca0, cl0, ca1, cl1 = g("bs", 0, "Current Assets"), g("bs", 0, "Current Liabilities"), g("bs", 1, "Current Assets"), g("bs", 1, "Current Liabilities")
    s += bool(ca0 and cl0 and ca1 and cl1 and ca0 / cl0 > ca1 / cl1)
    sh0, sh1 = g("bs", 0, "Ordinary Shares Number"), g("bs", 1, "Ordinary Shares Number")
    s += bool(sh0 and sh1 and sh0 <= sh1 * 1.005)
    r0, r1 = g("inc", 0, "Total Revenue", "Operating Revenue"), g("inc", 1, "Total Revenue", "Operating Revenue")
    gp0, gp1 = g("inc", 0, "Gross Profit"), g("inc", 1, "Gross Profit")
    s += bool(r0 and r1 and gp0 and gp1 and gp0 / r0 > gp1 / r1)
    s += bool(r0 and r1 and r0 / ta0 > r1 / ta1)
    return int(s)


def altman_z(d, mcap):
    g = lambda sec, *l: _at(d, sec, 0, *l)
    ta, tl = g("bs", "Total Assets"), g("bs", "Total Liabilities Net Minority Interest")
    if not ta or not tl:
        return None
    wc = g("bs", "Working Capital") or 0
    re = g("bs", "Retained Earnings") or 0
    ebit = g("inc", "EBIT", "Operating Income") or 0
    sales = g("inc", "Total Revenue", "Operating Revenue") or 0
    return 1.2 * wc / ta + 1.4 * re / ta + 3.3 * ebit / ta + 0.6 * mcap / tl + 1.0 * sales / ta


# ---------- scoring ----------

def pct_rank(x, peers, higher_better):
    """0-100: how x ranks among peers (100 = cheapest / healthiest). Ranks, so outliers can't distort it."""
    vals = [v for v in peers if v is not None]
    if x is None or len(vals) < 5:
        return None
    p = (sum(v < x for v in vals) + 0.5 * sum(v == x for v in vals)) / len(vals)
    return 100 * (p if higher_better else 1 - p)


def own_rank(now, hist, higher_better):
    p = (sum(h < now for h in hist) + 0.5 * sum(h == now for h in hist)) / len(hist)
    return 100 * (p if higher_better else 1 - p)


def score_all(rows):
    """rows: [{"symbol","sector",...,"m": metrics}] -> adds pillar scores, composite, bucket, fair value."""
    by_sector = {}
    for r in rows:
        by_sector.setdefault(r["sector"], []).append(r)
    for r in rows:
        peers = by_sector[r["sector"]] if len(by_sector[r["sector"]]) >= 8 else rows
        m, parts, used, possible = r["m"], {}, 0, 0
        r["detail"] = {}
        for pillar, mets in PILLARS.items():
            scores = []
            for k, hb in mets.items():
                peer_vals = [p["m"].get(k) for p in peers]
                if sum(v is not None for v in peer_vals) < 5:
                    continue                                   # metric not used in this sector at all
                possible += 1
                s = pct_rank(m.get(k), peer_vals, hb)
                if s is None:
                    continue
                if k in m.get("_own", {}):
                    s = (s + own_rank(*m["_own"][k], hb)) / 2
                scores.append(s)
                used += 1
                vals = [v for v in peer_vals if v is not None]
                r["detail"][k] = {"value": m.get(k), "sector_median": median(vals), "score": round(s)}
            parts[pillar] = sum(scores) / len(scores) if len(scores) >= 2 else None
        avail = {p: s for p, s in parts.items() if s is not None}
        total = sum(WEIGHTS[p] * s for p, s in avail.items()) / sum(WEIGHTS[p] for p in avail) if avail else None
        if total is not None and m["vetoes"]:
            total = min(total, VETO_CAP)
        r["pillars"] = {p: (round(s) if s is not None else None) for p, s in parts.items()}
        r["score"] = round(total) if total is not None else None
        r["bucket"] = (None if total is None else "Likely underpriced" if total >= 70
                       else "Fairly valued / mixed" if total >= 40 else "Likely overpriced")
        cover = used / possible if possible else 0
        r["confidence"] = "high" if cover >= .75 else "medium" if cover >= .5 else "low"
        fair_value(r, peers)
    return rows


def fair_value(r, peers):
    """Median of up to three price estimates: the DCF (or justified P/B), the stock's own usual P/E, and its sector's forward P/E."""
    m, price, est = r["m"], r["m"]["price"], []
    if m.get("iv") and m["iv"] > 0:
        est.append(m["iv"])
    own = m.get("_own", {}).get("ttm_pe")
    if own and own[0] > 0:
        est.append(price * median(own[1]) / own[0])
    sector_fpe = [p["m"].get("fwd_pe") for p in peers if p["m"].get("fwd_pe")]
    if m.get("fwd_pe") and len(sector_fpe) >= 5:
        est.append(price * median(sector_fpe) / m["fwd_pe"])
    r["fair_value"] = median(est) if est else None
    r["fair_sources"] = len(est)
    r["vs_fair_pct"] = (price / r["fair_value"] - 1) * 100 if r["fair_value"] else None
    r["look_price"] = r["fair_value"] * (1 - LOOK_BELOW) if r["fair_value"] else None


LABELS = {"fwd_pe": "forward P/E", "ttm_pe": "trailing P/E", "ev_ebitda": "EV/EBITDA", "ev_gp": "EV/gross profit",
          "ps": "price/sales", "fcf_yield": "FCF yield", "peg": "PEG", "pb": "price/book", "sh_yield": "shareholder yield",
          "mos": "DCF margin of safety", "growth_gap": "real growth minus priced-in growth", "ey_spread": "earnings yield minus 10y rate",
          "roic_spread": "ROIC minus WACC", "roe": "ROE", "op_margin": "operating margin", "op_margin_trend": "operating margin change a year",
          "gm_trend": "gross margin change a year", "rev_cagr3": "revenue growth a year (3y)", "fcf_cagr3": "FCF growth a year (3y)",
          "fcf_conv": "FCF / net income", "eps_trend_90d": "next-year EPS estimate change (90 days)",
          "revisions_net": "net estimate revisions (30 days)", "insider_net": "insider net buying / market cap",
          "sbc_pct": "stock pay / revenue", "dilution": "share count change", "short_pct": "short interest"}
YAHOO_TO_GICS = {"Technology": "Information Technology", "Healthcare": "Health Care", "Financial Services": "Financials",
                 "Consumer Cyclical": "Consumer Discretionary", "Consumer Defensive": "Consumer Staples",
                 "Basic Materials": "Materials", "Communication Services": "Communication Services",
                 "Industrials": "Industrials", "Energy": "Energy", "Utilities": "Utilities", "Real Estate": "Real Estate"}


def _r(v, n=3):
    return round(v, n) if isinstance(v, float) else v


def for_stock(symbol, price=None):
    """Layer 1 numbers for one stock, in or out of the S&P 500, ranked against the latest cached S&P 500 scan.
    Recomputed now at the given price. Facts only: no blended fair value, no AI view. None if there's no scan yet."""
    p = DIR / "scores.json"
    if not p.exists():
        return None
    j = json.loads(p.read_text())
    known = next((r for r in j["rows"] if r["symbol"] == symbol), None)
    d = fetch(symbol)
    info = d["info"]
    row = ({k: known.get(k) for k in ("symbol", "name", "sector", "sub")} if known else
           {"symbol": symbol, "name": info.get("shortName", symbol),
            "sector": YAHOO_TO_GICS.get(info.get("sector"), info.get("sector")), "sub": info.get("industry", "")})
    price = price or info.get("currentPrice") or info.get("regularMarketPrice")
    row["m"] = metrics(row, d, price, j["risk_free"])
    rows = [dict(r, m=dict(r["m"])) for r in j["rows"] if r["symbol"] != symbol] + [row]
    score_all(rows)
    m = row["m"]
    return {
        "what_this_is": ("Computed in code from financial statements and ranked against S&P 500 stocks in the same sector "
                         f"(scan of {j['date']}). rank_0_100: 100 = cheapest or healthiest in its sector. The DCF uses a "
                         f"{j['risk_free']:.1%} 10-year rate and caps growth at 15%, so it is harsh on fast growers."),
        "in_sp500": bool(known), "sector": row["sector"],
        "score_0_100": row["score"], "bucket": row["bucket"], "pillars_0_100": row["pillars"], "data_coverage": row["confidence"],
        "metrics_vs_sector_median": {LABELS.get(k, k): {"value": _r(v["value"]), "sector_median": _r(v["sector_median"]),
                                                        "rank_0_100": v["score"]} for k, v in row["detail"].items()},
        "own_history": {LABELS.get(k, k): {"now": _r(now), "past_fiscal_years": [_r(h) for h in hist]}
                        for k, (now, hist) in m.get("_own", {}).items()},
        "dcf": {"assumed_growth_5y": _r(m.get("dcf_g1")), "wacc": _r(m.get("wacc")), "value_per_share": _r(m.get("iv"), 2),
                "margin_of_safety": _r(m.get("mos")), "growth_priced_in": _r(m.get("implied_g")),
                "real_revenue_growth_3y": _r(m.get("rev_cagr3")), "earnings_yield_minus_10y": _r(m.get("ey_spread"))},
        "checks": {"piotroski_f_score": m.get("piotroski"), "altman_z": _r(m.get("altman_z"), 2),
                   "net_debt_to_ebitda": _r(m.get("nd_ebitda"), 2), "interest_cover": _r(m.get("interest_cover"), 1),
                   "roic_minus_wacc": _r(m.get("roic_spread")), "fcf_to_net_income": _r(m.get("fcf_conv")),
                   "vetoes": m["vetoes"], "warnings": m["warnings"]},
    }


def review_points(symbol, max_age_days=45):
    """Only the 'what to check' parts of the Layer 2 review: never its verdict or fair value, so agents judge for themselves."""
    p = DIR / "review" / f"{symbol}.json"
    if not p.exists():
        return None
    x = json.loads(p.read_text())
    if (date.today() - date.fromisoformat(x["date"])).days > max_age_days:
        return None
    v = x["review"]
    pts = [s for s in (v.get("trap_reason"), v.get("watch_for")) if s]
    return {"note": (f"Points raised by an earlier quick AI screen on {x['date']}. Check each against the evidence "
                     "yourself; they are leads, not conclusions."), "points_to_check": pts} if pts else None


# ---------- run ----------

def universe():
    import discover
    return [r for r in discover.universe() if r["index"] == "S&P 500"]


def run(only=None, pause=0.7, log=print):
    rows = universe()
    syms = [r["symbol"] for r in rows]
    px, rf = prices(syms), risk_free()
    done, errors = [], {}
    for n, r in enumerate(rows, 1):
        sym = r["symbol"]
        fresh = not (DIR / f"{sym}.json").exists() or (only and sym in only)
        try:
            if only and sym not in only and not (DIR / f"{sym}.json").exists():
                continue                                       # partial run: score against what's cached
            d = fetch(sym, 0 if only and sym in only else 24 * 7)
            if sym not in px:
                raise RuntimeError("no price")
            done.append({**r, "m": metrics(r, d, px[sym], rf)})
        except Exception as e:
            errors[sym] = str(e)[:120]
        if fresh:
            time.sleep(pause)
        if n % 25 == 0:
            log(f"{n}/{len(rows)} fetched, {len(errors)} errors")
    score_all(done)
    save(done, errors, rf)
    return done, errors


def _fmt(v, kind):
    if v is None:
        return "–"
    return f"{v:.1f}" if kind == "x" else f"{v * 100:.1f}%" if kind == "%" else f"{v:,.2f}"


def save(rows, errors, rf):
    DIR.mkdir(parents=True, exist_ok=True)
    OUT.mkdir(parents=True, exist_ok=True)
    slim = [{k: v for k, v in r.items() if k != "m"} | {"m": {k: v for k, v in r["m"].items() if k != "_own"}} for r in rows]
    (DIR / "scores.json").write_text(json.dumps({"date": date.today().isoformat(), "risk_free": rf, "rows": slim,
                                                 "errors": errors}, default=str))
    cols = ["symbol", "name", "sector", "score", "bucket", "confidence", "price", "fair_value", "vs_fair_pct", "look_price"]
    mcols = ["fwd_pe", "ttm_pe", "ev_ebitda", "fcf_yield", "peg", "mos", "implied_g", "rev_cagr3", "roic_spread", "piotroski", "altman_z"]
    with open(OUT / "scores.csv", "w", newline="") as f:
        w = csv.writer(f)
        w.writerow(cols + [f"pillar_{p}" for p in WEIGHTS] + mcols + ["vetoes", "warnings"])
        for r in sorted(rows, key=lambda r: -(r["score"] or -1)):
            w.writerow([r["symbol"], r["name"], r["sector"], r["score"], r["bucket"], r["confidence"], round(r["m"]["price"], 2),
                        r["fair_value"] and round(r["fair_value"], 2), r["vs_fair_pct"] and round(r["vs_fair_pct"], 1),
                        r["look_price"] and round(r["look_price"], 2)] + [r["pillars"][p] for p in WEIGHTS]
                       + [r["m"].get(k) if not isinstance(r["m"].get(k), float) else round(r["m"][k], 4) for k in mcols]
                       + ["; ".join(r["m"]["vetoes"]), "; ".join(r["m"]["warnings"])])
    (OUT / "REPORT.md").write_text(report(rows, errors, rf))


def _line(r):
    m, dt = r["m"], r["detail"]
    fpe = dt.get("fwd_pe")
    bits = [f"fwd P/E {fpe['value']:.1f} vs sector {fpe['sector_median']:.1f}" if fpe else None,
            f"FCF yield {m['fcf_yield']:.1%}" if m.get("fcf_yield") is not None else None,
            f"DCF margin of safety {m['mos']:.0%}" if m.get("mos") is not None else None,
            f"priced-in growth {m['implied_g']:.0%} vs real {m['rev_cagr3']:.0%}" if m.get("implied_g") is not None and m.get("rev_cagr3") is not None else None,
            f"F-score {m['piotroski']}" if m.get("piotroski") is not None else None]
    fair = f"${r['fair_value']:,.2f} ({r['vs_fair_pct']:+.0f}%)" if r["fair_value"] else "–"
    look = f"${r['look_price']:,.2f}" if r["look_price"] else "–"
    p = r["pillars"]
    flags = "; ".join(m["vetoes"] + m["warnings"]) or ""
    return (f"| {r['symbol']} | {r['sector']} | **{r['score']}** | {r['confidence']} | ${m['price']:,.2f} | {fair} | {look} | "
            f"{p['valuation']}/{p['intrinsic']}/{p['quality']}/{p['sentiment']} | {', '.join(b for b in bits if b)} | {flags} |")


def report(rows, errors, rf):
    scored = [r for r in rows if r["score"] is not None]
    head = ("| Stock | Sector | Score | Confidence | Price | Fair value (price vs it) | Look-into-it price | "
            "Pillars V/I/Q/S | Key numbers | Vetoes and warnings |\n|---|---|---|---|---|---|---|---|---|---|")
    counts = {b: sum(r["bucket"] == b for r in scored) for b in ("Likely underpriced", "Fairly valued / mixed", "Likely overpriced")}
    top = sorted(scored, key=lambda r: -r["score"])
    L = [f"# S&P 500 valuation scan ({date.today():%d %b %Y})", "",
         "Computed in code from Yahoo financial statements. No AI and no analyst price targets. "
         f"10-year US rate used: {rf:.2%}. Opinion from a formula, not financial advice.", "",
         f"Scored {len(scored)} of {len(rows) + len(errors)} stocks: " + ", ".join(f"{v} {k.lower()}" for k, v in counts.items())
         + f". {sum(bool(r['m']['vetoes']) for r in scored)} have a veto flag (capped at {VETO_CAP}).", "",
         "Score 0-100: 70+ likely underpriced, 40-69 fairly valued or mixed, under 40 likely overpriced. Pillars: valuation 35%, "
         "intrinsic value 25%, quality 25%, sentiment 15%, each ranked against the stock's sector. Fair value is the median of "
         "the DCF (justified P/B for financials), the stock's own usual P/E, and its sector's forward P/E; the look-into-it "
         f"price is {LOOK_BELOW:.0%} below that.", "",
         "## Highest scores (cheapest for their quality)", "", head] + [_line(r) for r in top[:30]] + [
         "", "## Lowest scores (most expensive or weakest)", "", head] + [_line(r) for r in top[::-1][:30]] + [
         "", "## Biggest gaps below fair value (with no veto)", "", head] + [
         _line(r) for r in sorted([r for r in scored if r["vs_fair_pct"] is not None and not r["m"]["vetoes"]],
                                  key=lambda r: r["vs_fair_pct"])[:20]] + ["", f"Full table: `results/value/scores.csv`."]
    if errors:
        L += ["", f"Not scored ({len(errors)}): " + ", ".join(f"{s} ({e})" for s, e in sorted(errors.items()))]
    return "\n".join(L) + "\n"


if __name__ == "__main__":
    from dotenv import load_dotenv
    load_dotenv(ROOT / ".env")
    only = set(a.upper() for a in sys.argv[1:]) or None
    done, errors = run(only)
    print(f"scored {sum(r['score'] is not None for r in done)}, errors {len(errors)}")
