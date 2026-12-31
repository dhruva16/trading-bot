"""Daily check on the holdings you own: a news gatherer, a bull, a bear and a judge (all Sonnet).

  python daily.py              check every holding that's due (launchd runs this every hour; before 7 AM, and for
                               holdings already checked today, it does nothing, so a check missed while the Mac
                               was off or asleep runs at the next hourly try)
  python daily.py NVDA --force check one holding now, even if it isn't due

Which holdings, and how often:
  - single stocks worth DAILY_MIN or more (account currency): every day
  - ETFs and smaller holdings: once a week
  - SKIP: never
A daily holding with a small price move and no major news since its last full check gets a "no change" entry without
calling Claude, for up to 6 days. The hourly filter in notify.py decides what's major; if it finds something later that
day, the next hourly try does the full check. When the judge says Trim or Sell (and didn't before), it sends a phone alert.
"""
import json
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timedelta
from pathlib import Path

import ai
import deep
import notify
from data import get_stock
from deep import S, arr, enum, obj

MODEL = "sonnet"
DAILY_MIN = 400
START_HOUR = 7  # the day's checks start at 7 AM local time
SKIP = {"RHM.DE"}
QUIET_MOVE_PCT = 3
WEEKLY_DAYS = 6.5
KEEP = 120  # entries kept per holding
DIR = ai.CACHE_DIR / "daily"
WEB = "WebSearch,WebFetch"
ACTION = ("Trim", "Sell")

NEWS_SCHEMA = obj(
    since=S,
    items=arr(obj(date=S, headline=S, what_it_means=S, importance=enum("high", "medium", "low"),
                  source_name=S, source_url=S), "What's new, most important first. At most 8."),
    price_action={**S, "description": "How the price moved since then, and why if known."},
    upcoming=arr(S, "Dated events in the next 30 days."),
    nothing_material={"type": "boolean"},
)
SIDE_SCHEMA = obj(
    summary={**S, "description": "2 sentences."},
    points=arr(obj(point=S, based_on={**S, "description": "The news item or figure it rests on."}), "At most 4."),
    what_would_change_my_view=S,
)
JUDGE_SCHEMA = obj(
    scores=deep.SCORES,
    thesis=enum("intact", "weakening", "broken"),
    confidence=enum("high", "medium", "low"),
    headline={**S, "description": "One sentence for the card."},
    what_changed={**S, "description": "What's new since the last check that matters, or 'Nothing important.'"},
    reasoning={**S, "description": "One short paragraph."},
    triggers_fired=arr(S, "Warning signs from the standing plan that have now fired. Empty if none."),
    plan_progress={**S, "description": "How things stand against the standing plan."},
    watch_next=arr(S, "At most 3 things to watch, with dates where known."),
)

BASE = """You are part of a small team that checks, every day, one stock that a beginner investor in Australia \
already owns (Trading 212, shares only, long-term investor, uncomfortable with a portfolio fall bigger than about \
25%). Today is {today}. The question is not "is this a good company?" but "given what's new, should they keep, \
add to, trim or sell what they hold?". Every point must rest on a figure from the data or a dated item in the news \
pack: "strong moat" or "tailwinds" on their own are not evidence. Plain English; explain jargon in brackets. Be brief. Leave tax out entirely: no capital gains tax, CGT discount, holding-period or tax-loss points. The investor handles tax separately."""

GATHER = """
Your role: news gatherer. Find what's new about {name} ({sym}) since {since}: company news, results and guidance, \
analyst moves, regulation, competitors and industry news that affect it, and why the price moved. Do 3-6 web \
searches. Sources, best first: company releases, SEC filings and regulators; major outlets (Reuters, Bloomberg, WSJ, \
FT, CNBC, Barron's, MarketWatch, Nikkei Asia, AP); specialist trade press. Never content farms, auto-generated \
"why is X moving" pages or social posts. Never invent a URL. Report facts, not advice. If nothing material \
happened, say so and set nothing_material to true."""

SIDES = {
    "bull": """
Your role: the bull. Using ONLY the news pack and the data given (no web search), make the strongest honest case for \
keeping this holding, or adding to it. Tie each point to the news pack or the data. Don't exaggerate.""",
    "bear": """
Your role: the bear. Using ONLY the news pack and the data given (no web search), make the strongest honest case for \
trimming or selling this holding. Tie each point to the news pack or the data. Don't exaggerate.""",
}

JUDGE = """
Your role: the judge. You have the same news pack, the bull's and the bear's cases, the investor's position, your \
recent calls and the standing plan (an earlier in-depth review of this holding). Decide: Keep (hold as it is), \
Add, Trim (sell part) or Sell (sell all)."""
JUDGE += deep.SCORE_RUBRIC.format(risk_fit=deep.HOLD_RISK, hold_dealbreaker=", or the original reason to own it is broken",
                                  bands=deep.HOLD_BANDS.format(keep="Keep")).replace("make your plan, amounts and wording", "make your wording")
JUDGE += """
Rules:
- Change your scores from last time only on genuinely new evidence, and say exactly what changed. Normal daily \
moves and noise are not evidence.
- If the standing plan already says to trim, don't repeat it as if it were news: report progress in plan_progress \
and whether its warning signs have fired.
- Trim or Sell sends the investor an urgent phone alert and they will then review it themselves. Use them only when \
you'd genuinely tell them to act soon.
- thesis: is the reason to own it intact, weakening or broken?
No web search: use what you're given."""

_stop = threading.Event()


def _path(sym):
    return DIR / f"{sym}.json"


def history(sym):
    p = _path(sym)
    return list(reversed(json.loads(p.read_text()))) if p.exists() else []


def latest():
    """Newest entry per holding, plus the last full (non-quiet) verdict."""
    out = {}
    for p in DIR.glob("*.json") if DIR.exists() else []:
        h = json.loads(p.read_text())
        if h:
            full = next((e for e in reversed(h) if not e.get("quiet")), None)
            out[p.stem] = {**h[-1], "last_full": full and {k: full.get(k) for k in ("date", "verdict", "thesis", "headline")}}
    return out


def _save(sym, entry):
    DIR.mkdir(parents=True, exist_ok=True)
    p = _path(sym)
    h = json.loads(p.read_text()) if p.exists() else []
    h.append(entry)
    p.write_text(json.dumps(h[-KEEP:]))


def _age_days(iso):
    return (datetime.now().astimezone() - datetime.fromisoformat(iso)).total_seconds() / 86400


def _call(prompt, schema, system, tools, usage):
    if _stop.is_set():
        raise ai.AIUnavailable("Stopped: Claude plan usage limit reached earlier in this run.")
    meta = {}
    try:
        out = ai._claude(prompt, schema, system, tools=tools, model=MODEL, timeout=600, meta=meta)
    except ai.AIUnavailable as e:
        if "limit" in str(e).lower():
            _stop.set()
        raise
    usage.append(meta)
    return out


def _price(stock):
    p = stock.get("price") or {}
    return p.get("currentPrice") or p.get("regularMarketPrice")


def check(row, pf, frequency, force=False):
    sym, name = row["symbol"], row["name"]
    hist = history(sym)
    last = next((e for e in hist if not e.get("quiet")), None)
    major = bool(last) and _after(_major_news().get(sym), datetime.fromisoformat(last["date"]))
    if hist and not force and hist[0]["date"][:10] == date.today().isoformat() and not (hist[0].get("quiet") and major):
        return f"{sym}: already checked today"
    if last and not force and frequency == "weekly" and _age_days(last["date"]) < WEEKLY_DAYS:
        return f"{sym}: weekly, not due"
    stock = deep._no_price_targets(get_stock(sym))   # analyst price targets left out on purpose
    price = _price(stock)
    now = datetime.now().astimezone().isoformat(timespec="seconds")

    if last and not force and frequency == "daily" and _age_days(last["date"]) < 6 and price and last.get("price"):
        moved = abs(price / last["price"] - 1) * 100
        if moved < QUIET_MOVE_PCT and not major:
            _save(sym, {"date": now, "price": price, "quiet": True, "frequency": frequency, "verdict": last["verdict"],
                        "thesis": last.get("thesis"), "headline": f"No change: price {moved:.1f}% from the last full check, no major news."})
            return f"{sym}: quiet day"

    usage = []
    since = last["date"][:10] if last else (date.today() - timedelta(days=7)).isoformat()
    system = BASE.format(today=date.today().isoformat())
    data = {k: stock.get(k) for k in ("price", "valuation", "technicals", "analysts", "calendar")}
    data["recent_rating_changes"] = ((stock.get("analyst_detail") or {}).get("recent_rating_changes") or [])[:8]
    scan = deep._safe(deep.value.for_stock, sym, price)
    if scan:
        data["valuation_scan"] = scan
    data["headlines"] = [{k: n.get(k) for k in ("title", "publisher", "published", "url")} for n in (stock.get("news") or [])[:10]]
    head = f"Stock: {name} ({sym}). Price now: ${price}.\n\nData (JSON):\n{json.dumps(data, default=str, separators=(',', ':'))}"

    news = _call(head, NEWS_SCHEMA, system + GATHER.format(name=name, sym=sym, since=since), WEB, usage)
    ctx = deep.portfolio_context(pf, sym)
    position = {k: ctx[k] for k in ("currency", "total_value", "etf_share_pct", "already_own_this", "this_stock_inside_their_etfs_pct", "real_exposure_top")}
    plan = deep._prior_review(sym)
    shared = (f"{head}\n\nNews pack:\n{deep._j(news)}\n\nThe investor's position:\n{deep._j(position)}"
              f"\n\nStanding plan (earlier in-depth review):\n{deep._j(plan) if plan else 'None yet.'}")
    with ThreadPoolExecutor(2) as ex:
        sides = {k: ex.submit(_call, shared, SIDE_SCHEMA, system + v, "", usage) for k, v in SIDES.items()}
        sides = {k: f.result() for k, f in sides.items()}
    recent = [{k: e.get(k) for k in ("date", "verdict", "scores", "thesis", "headline")} for e in hist if not e.get("quiet")][:3]
    verdict = _call(f"{shared}\n\nBull:\n{deep._j(sides['bull'])}\n\nBear:\n{deep._j(sides['bear'])}"
                    f"\n\nYour recent calls (newest first):\n{deep._j(recent) if recent else 'None: this is the first check.'}",
                    JUDGE_SCHEMA, system + JUDGE, "", usage)

    verdict["verdict"] = deep.verdict_from_scores("hold", verdict["scores"], keep="Keep")
    entry = {"date": now, "price": price, "frequency": frequency, **verdict, "news": news, "bull": sides["bull"], "bear": sides["bear"],
             "weight_pct": round(row["weight"], 1), "model": MODEL,
             "usage": {"cost_usd": round(sum(u.get("cost_usd", 0) for u in usage), 3), "calls": len(usage),
                       "seconds": sum(u.get("seconds", 0) for u in usage)}}
    _save(sym, entry)
    prev = last and last["verdict"]
    if verdict["verdict"] in ACTION and (prev not in ACTION or (prev, verdict["verdict"]) == ("Trim", "Sell")):
        notify.send(f"Daily check: {verdict['verdict'].upper()} {sym}", f"{verdict['headline']} Open the dashboard and "
                    f"review it before doing anything.", priority=4, tags=["rotating_light"])
    return f"{sym}: {verdict['verdict']} ({verdict['thesis']}), US${entry['usage']['cost_usd']}"


def _major_news():
    """{symbol: when its newest major story was published}, as picked by the hourly filter in notify.py."""
    return json.loads(notify.STATE.read_text()).get("major", {}) if notify.STATE.exists() else {}


def _after(published, since):
    try:
        d = datetime.fromisoformat(str(published).replace("Z", "+00:00"))
        return (d if d.tzinfo else d.astimezone()) > since
    except Exception:
        return False


def run(only=None, force=False):
    pf = notify.get_portfolio()
    jobs = []
    for r in pf["positions"]:
        sym = r["symbol"]
        if not sym or sym in SKIP or (only and sym != only):
            continue
        freq = "daily" if r["type"] != "ETF" and r["value"] >= DAILY_MIN else "weekly"
        jobs.append((r, freq))

    def one(job):
        r, freq = job
        try:
            msg = check(r, pf, freq, force)
        except Exception as e:  # one holding failing shouldn't stop the others
            msg = f"{r['symbol']}: failed: {e}"
        if not msg.endswith(("already checked today", "not due")):  # keep the hourly no-op runs out of the log
            notify.log(f"daily {msg}")
        return msg

    with ThreadPoolExecutor(3) as ex:
        return list(ex.map(one, jobs))


if __name__ == "__main__":
    args = [a for a in sys.argv[1:] if not a.startswith("--")]
    if not args and "--force" not in sys.argv and datetime.now().hour < START_HOUR:
        sys.exit(0)  # hourly job: too early, today's checks start at 7
    for line in run(args[0].upper() if args else None, "--force" in sys.argv):
        print(line)
