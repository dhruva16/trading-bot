"""Layer 2: one AI review per stock of the Layer 1 numbers (value.py), plus recent headlines and the price trend.

It answers one question: is the formula's verdict right, or is the stock cheap (or expensive) for a reason the formula
can't see? It returns a fair-value range and the look-into-it price the phone alerts should use. It never sees the
investor's holdings. Reviews are cached for 30 days.

Run: python review.py                 top 100 scores + the symbols in cache/value/watchlist.json, with Sonnet
     python review.py MU EIX          just these
Writes cache/value/reviews.json and results/value/REVIEW.md.
"""
import json
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import date
from pathlib import Path

import yfinance as yf

import ai
from deep import S, arr, enum, obj

ROOT = Path(__file__).resolve().parent
DIR = ROOT / "cache" / "value"
RDIR = DIR / "review"
OUT = ROOT / "results" / "value"
MODEL = "sonnet"   # the first run (23 Dec 2026) used Opus; monthly reruns use Sonnet
MAX_AGE_DAYS = 30
TOP_N = 100
WATCH_FILE = DIR / "watchlist.json"   # your own list of symbols, kept on this Mac (cache/ is not in Git)
NUM = {"type": "number"}

SCHEMA = obj(
    verdict=enum("Agree", "Partly", "Disagree"),
    verdict_reason={**S, "description": "One or two sentences: why the formula's bucket is right or wrong, citing numbers given."},
    real_bucket=enum("Likely underpriced", "Fairly valued", "Likely overpriced"),
    trap_risk=enum("low", "medium", "high"),
    trap_reason={**S, "description": "What the formula can't see: peak-cycle earnings, a one-off gain, a lawsuit, a guidance "
                                      "cut, an accounting quirk. Empty if none."},
    fair_low={**NUM, "description": "Low end of a defensible fair value per share, in the stock's price currency."},
    fair_high=NUM,
    look_price={**NUM, "description": "Price at which the investor should be alerted to look into it: clearly cheap even "
                                       "allowing for the trap risk. Below the current price unless it is already that cheap."},
    look_reason=S,
    watch_for={**S, "description": "The next event or number that would change this view, with its date if known."},
    key_points=arr(obj(point=S, evidence=S), "2 to 4 points, each tied to a number or headline given."),
    confidence=enum("high", "medium", "low"),
)

SYSTEM = """You review the output of a stock-valuation formula for a beginner investor. The formula ranks each S&P 500
stock against its sector on valuation (35%), intrinsic value from a DCF (25%), quality (25%) and sentiment (15%), with
veto checks. It cannot see the business: peak or trough earnings in cyclical industries, one-off gains or charges,
lawsuits, lost customers, guidance cuts, changed accounting, a takeover. Your job is to say whether its verdict holds
and to set a sensible fair-value range and a look-into-it price for a phone alert.

Rules: use the numbers and headlines given; you may search the web for up to 3 recent facts if something important is
unclear (for example why the stock fell). Every key point must cite a number given, a headline, or a source you found.
Adjectives are not evidence. The formula's DCF uses a 10-year rate near 5% and caps growth at 15%, so it is harsh on
fast growers; its own-history P/E is distorted for cyclicals. Do not use analyst price targets. Never tell the investor
to buy or sell: the alert only says "look into it". Leave tax out. This is opinion, not financial advice."""

LABELS = {"fwd_pe": "forward P/E", "ttm_pe": "trailing P/E", "ev_ebitda": "EV/EBITDA", "ev_gp": "EV/gross profit",
          "ps": "price/sales", "fcf_yield": "FCF yield", "peg": "PEG", "pb": "price/book", "sh_yield": "shareholder yield",
          "mos": "DCF margin of safety", "growth_gap": "real growth minus priced-in growth", "ey_spread": "earnings yield minus 10y rate",
          "roic_spread": "ROIC minus WACC", "roe": "ROE", "op_margin": "operating margin", "op_margin_trend": "operating margin change a year",
          "gm_trend": "gross margin change a year", "rev_cagr3": "revenue growth a year (3y)", "fcf_cagr3": "FCF growth a year (3y)",
          "fcf_conv": "FCF / net income", "eps_trend_90d": "next-year EPS estimate change (90 days)",
          "revisions_net": "net estimate revisions (30 days)", "insider_net": "insider net buying / market cap",
          "sbc_pct": "stock pay / revenue", "dilution": "share count change", "short_pct": "short interest"}


def _r(v, n=3):
    return round(v, n) if isinstance(v, float) else v


def brief(row):
    """Everything Layer 1 worked out for one stock, plus headlines and price trend."""
    m = row["m"]
    t = yf.Ticker(row["symbol"])
    try:
        h = t.history(period="1y", interval="1d")["Close"]
        trend = {"change_3m_pct": round((h.iloc[-1] / h.iloc[-63] - 1) * 100, 1),
                 "change_12m_pct": round((h.iloc[-1] / h.iloc[0] - 1) * 100, 1),
                 "off_52w_high_pct": round((h.iloc[-1] / h.max() - 1) * 100, 1)}
    except Exception:
        trend = None
    try:
        news = [{"title": (n.get("content", n)).get("title"), "date": str((n.get("content", n)).get("pubDate"))[:10],
                 "summary": ((n.get("content", n)).get("summary") or "")[:300]} for n in (t.news or [])[:8]]
    except Exception:
        news = []
    return {
        "symbol": row["symbol"], "name": row["name"], "sector": row["sector"], "sub_industry": row.get("sub"),
        "price": _r(m["price"], 2), "formula_score": row["score"], "formula_bucket": row["bucket"],
        "pillars_0_to_100": row["pillars"], "data_coverage": row["confidence"],
        "metrics_vs_sector_median": {LABELS.get(k, k): {"value": _r(v["value"]), "sector_median": _r(v["sector_median"]),
                                                        "rank_0_100": v["score"]} for k, v in row["detail"].items()},
        "dcf": {"assumed_growth_5y": _r(m.get("dcf_g1")), "wacc": _r(m.get("wacc")), "value_per_share": _r(m.get("iv"), 2),
                "growth_priced_in": _r(m.get("implied_g"))},
        "formula_fair_value": _r(row["fair_value"], 2), "fair_value_estimates_used": row["fair_sources"],
        "checks": {"piotroski_f_score": m.get("piotroski"), "altman_z": _r(m.get("altman_z"), 2),
                   "net_debt_to_ebitda": _r(m.get("nd_ebitda"), 2), "interest_cover": _r(m.get("interest_cover"), 1),
                   "vetoes": m["vetoes"], "warnings": m["warnings"]},
        "price_trend": trend, "recent_headlines": news,
    }


def review(row, model=MODEL, refresh=False):
    RDIR.mkdir(parents=True, exist_ok=True)
    p = RDIR / f"{row['symbol']}.json"
    if p.exists() and not refresh:
        old = json.loads(p.read_text())
        if (date.today() - date.fromisoformat(old["date"])).days < MAX_AGE_DAYS:
            return old
    b, meta = brief(row), {}
    prompt = f"Today is {date.today().isoformat()}. Review this stock's formula output:\n\n" + json.dumps(b, default=str)
    out = ai._claude(prompt, SCHEMA, SYSTEM, tools="WebSearch", model=model, timeout=600, meta=meta)
    res = {"date": date.today().isoformat(), "symbol": row["symbol"], "model": model, "price": b["price"],
           "formula_score": row["score"], "formula_bucket": row["bucket"], "formula_fair_value": b["formula_fair_value"],
           "review": out, "cost_usd": meta.get("cost_usd", 0)}
    p.write_text(json.dumps(res, default=str))
    return res


def pick(rows, only=None):
    if only:
        return [r for r in rows if r["symbol"] in only]
    scored = sorted([r for r in rows if r["score"] is not None], key=lambda r: -r["score"])
    chosen = {r["symbol"]: r for r in scored[:TOP_N]}
    watch = set(json.loads(WATCH_FILE.read_text())) if WATCH_FILE.exists() else set()
    chosen.update({r["symbol"]: r for r in rows if r["symbol"] in watch})
    return list(chosen.values())


def run(only=None, workers=4, log=print):
    rows = json.loads((DIR / "scores.json").read_text())["rows"]
    todo = pick(rows, only)
    results, errors = [], {}

    def one(r):
        for attempt in range(2):
            try:
                return review(r, refresh=bool(only))
            except ai.AIUnavailable as e:
                if "limit" in str(e).lower() or attempt == 1:
                    raise
                time.sleep(20)

    with ThreadPoolExecutor(workers) as ex:
        futs = {ex.submit(one, r): r["symbol"] for r in todo}
        for n, (f, sym) in enumerate(futs.items(), 1):
            try:
                results.append(f.result())
            except Exception as e:
                errors[sym] = str(e)[:200]
            if n % 10 == 0:
                log(f"{n}/{len(todo)} reviewed, {len(errors)} errors, US${sum(x['cost_usd'] for x in results):.2f}")
    all_reviews = {p.stem: json.loads(p.read_text()) for p in RDIR.glob("*.json")}
    (DIR / "reviews.json").write_text(json.dumps(all_reviews, default=str))
    OUT.mkdir(parents=True, exist_ok=True)
    (OUT / "REVIEW.md").write_text(report(all_reviews, {r["symbol"]: r for r in rows}, errors))
    return results, errors


def report(revs, rows, errors):
    def line(x):
        v, row = x["review"], rows.get(x["symbol"], {})
        return (f"| {x['symbol']} | {row.get('name', '')} | {x['formula_score']} → **{v['real_bucket']}** ({v['verdict']}) | "
                f"${x['price']:,.2f} | ${v['fair_low']:,.0f}–{v['fair_high']:,.0f} | **${v['look_price']:,.2f}** "
                f"({(v['look_price'] / x['price'] - 1) * 100:+.0f}%) | {v['trap_risk']} | {v['confidence']} | "
                f"{v['verdict_reason']} {('Trap: ' + v['trap_reason']) if v['trap_reason'] else ''} |")
    xs = sorted(revs.values(), key=lambda x: (x["review"]["look_price"] / x["price"]), reverse=True)
    head = ("| Stock | Name | Formula score → review | Price | Fair value range | Look-into-it price (vs now) | Trap risk | "
            "Confidence | Why |\n|---|---|---|---|---|---|---|---|---|")
    under = [x for x in xs if x["review"]["real_bucket"] == "Likely underpriced"]
    L = [f"# Layer 2 review of the valuation scan ({date.today():%d %b %Y})", "",
         f"{len(revs)} stocks reviewed by AI, each given the formula's numbers, recent headlines and the price trend "
         f"(no holdings, no analyst price targets). Cost about US${sum(x['cost_usd'] for x in revs.values()):.2f}.", "",
         "> A formula plus an AI's opinion, not financial advice. I'm not a licensed adviser. An alert means look into it, not buy.", "",
         f"Agree {sum(x['review']['verdict'] == 'Agree' for x in xs)}, partly {sum(x['review']['verdict'] == 'Partly' for x in xs)}, "
         f"disagree {sum(x['review']['verdict'] == 'Disagree' for x in xs)}.", "",
         f"## Still likely underpriced after review ({len(under)})", "", head] + [line(x) for x in under] + [
         "", "## Everything reviewed, closest to its look-into-it price first", "", head] + [line(x) for x in xs]
    for x in under:
        v = x["review"]
        L += ["", f"### {x['symbol']}", "", v["verdict_reason"], ""] + [f"- **{k['point']}** {k['evidence']}" for k in v["key_points"]] + [
              "", f"Look-into-it price: {v['look_reason']}", f"Watch for: {v['watch_for']}"]
    if errors:
        L += ["", "Not reviewed: " + ", ".join(f"{s} ({e[:80]})" for s, e in errors.items())]
    return "\n".join(L) + "\n"


if __name__ == "__main__":
    from dotenv import load_dotenv
    load_dotenv(ROOT / ".env")
    only = set(a.upper() for a in sys.argv[1:]) or None
    res, err = run(only)
    print(f"reviewed {len(res)}, errors {len(err)}, US${sum(x['cost_usd'] for x in res):.2f}")
