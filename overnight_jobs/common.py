"""Shared helpers for the overnight jobs. Imports the app's modules read-only; never writes into them
or into the app's deep-analysis cache / track record. Everything goes under results/."""
import copy
import json
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from dotenv import load_dotenv  # noqa: E402
load_dotenv(ROOT / ".env")

import ai  # noqa: E402
import deep  # noqa: E402

RESULTS = ROOT / "results"
LOGS = RESULTS / "logs"
SNAP = RESULTS / "snapshots"
for d in (RESULTS, LOGS, SNAP):
    d.mkdir(parents=True, exist_ok=True)

PARAMS = {"amount": 1000, "currency": "AUD", "horizon": "long", "drop": 25}
SEM = threading.Semaphore(5)          # never more than 5 Claude calls at once
STOP = threading.Event()              # set when the plan's usage limit is hit or calls keep failing
STOP_REASON = {"why": None}
_fail_lock = threading.Lock()
_consecutive_fail = [0]
MAX_CONSECUTIVE_FAIL = 4
LIMIT_WORDS = ("usage limit", "hit your limit", "limit reached", "rate limit", "out of extra usage",
               "credit balance", "quota", "too many requests", "overloaded", "429")
HARD_LIMIT_WORDS = ("usage credits", "5-hour limit", "usage limit", "hit your limit", "limit reached", "out of extra usage", "credit balance", "quota")


class Stopped(Exception):
    pass


def log(msg):
    line = f"[{datetime.now().strftime('%H:%M:%S')}] {msg}"
    print(line, flush=True)


def jdump(path: Path, obj):
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(obj, indent=2, default=str))
    tmp.replace(path)


def stop(why):
    if not STOP.is_set():
        STOP_REASON["why"] = why
        STOP.set()
        jdump(RESULTS / "logs" / "STOPPED.json", {"why": why, "at": datetime.now().isoformat()})
        log(f"STOPPING new work: {why}")


def call(label, prompt, schema, system, tools, model, timeout=600, attempts=3):
    """One Claude call with retry + exponential backoff. Records usage to results/logs/usage.jsonl.
    Returns None if it fails after retries (the pipeline carries on where it can)."""
    for i in range(attempts):
        if STOP.is_set():
            raise Stopped(STOP_REASON["why"])
        meta, t0 = {}, time.time()
        try:
            with SEM:
                out = ai._claude(prompt, schema, system, tools=tools, model=model, timeout=timeout, meta=meta)
            with _fail_lock:
                _consecutive_fail[0] = 0
            with open(LOGS / "usage.jsonl", "a") as f:
                f.write(json.dumps({"label": label, "model": model, "ok": True, **meta}) + "\n")
            time.sleep(1)
            return out
        except ai.AIUnavailable as e:
            msg = str(e)
            low = msg.lower()
            with open(LOGS / "usage.jsonl", "a") as f:
                f.write(json.dumps({"label": label, "model": model, "ok": False, "error": msg[:300],
                                    "seconds": round(time.time() - t0)}) + "\n")
            log(f"  ! {label} attempt {i + 1} failed: {msg[:200]}")
            if any(w in low for w in HARD_LIMIT_WORDS):
                stop(f"Claude plan usage limit reached ({msg[:160]})")
                raise Stopped(STOP_REASON["why"])
            if i < attempts - 1:
                wait = (60 if any(w in low for w in LIMIT_WORDS) else 10) * (3 ** i)
                time.sleep(wait)
    with _fail_lock:
        _consecutive_fail[0] += 1
        if _consecutive_fail[0] >= MAX_CONSECUTIVE_FAIL:
            stop(f"{_consecutive_fail[0]} Claude calls in a row failed after retries")
    return None


def usage_total():
    p = LOGS / "usage.jsonl"
    rows = [json.loads(l) for l in p.read_text().splitlines() if l.strip()] if p.exists() else []
    ok = [r for r in rows if r.get("ok")]
    return {"calls_ok": len(ok), "calls_failed": len(rows) - len(ok),
            "cost_usd": round(sum(r.get("cost_usd", 0) for r in ok), 2),
            "input_tokens": sum(r.get("input_tokens", 0) for r in ok),
            "output_tokens": sum(r.get("output_tokens", 0) for r in ok),
            "searches": sum(r.get("searches", 0) for r in ok),
            "claude_seconds": sum(r.get("seconds", 0) for r in ok)}


# ---------- frozen data ----------
def portfolio():
    """Trading 212 portfolio, fetched ONCE and saved (account summary is rate limited)."""
    p = RESULTS / "portfolio_snapshot.json"
    if p.exists():
        return json.loads(p.read_text())
    import portfolio as t212
    for i in range(4):
        try:
            pf = t212.get_portfolio()
            jdump(p, pf)
            return pf
        except Exception as e:  # noqa: BLE001
            log(f"get_portfolio failed ({type(e).__name__}); retrying")
            time.sleep(6 * (2 ** i))
    raise RuntimeError("Could not read the Trading 212 portfolio.")


def snapshot(symbol):
    """data.get_stock(symbol), frozen to disk once; every later run reads the same file."""
    p = SNAP / f"{symbol}.json"
    if p.exists():
        return json.loads(p.read_text())
    import data
    last = None
    for i in range(4):
        try:
            s = data.get_stock(symbol)
            jdump(p, s)
            return s
        except Exception as e:  # noqa: BLE001
            last = e
            time.sleep(5 * (2 ** i))
    raise RuntimeError(f"Could not fetch data for {symbol}: {last}")


def fact_pack(stock):
    # like deep._fact_pack, but WITHOUT the app's live AI-overview cache so the input stays frozen
    pack = {k: v for k, v in stock.items() if k not in ("fetched_at", "reddit")}
    return json.dumps(pack, default=str, separators=(",", ":"))


def sector_of(symbol):
    p = SNAP / f"{symbol}.json"
    if not p.exists():
        return None
    s = json.loads(p.read_text())
    o = s.get("overview") or {}
    return o.get("sector") or o.get("category") or (s.get("profile") or {}).get("sector") or (
        "ETF" if s.get("is_fund") else None)


# ---------- schemas (copied from deep.py and extended) ----------
obj, S, N, enum, arr = deep.obj, deep.S, deep.N, deep.enum, deep.arr
SCORE = {"type": "integer", "minimum": 1, "maximum": 10}

PRE_MORTEM = obj(
    failure_mechanism={**S, "description": "The exact business, competitive, valuation or macro mechanism that broke "
                       "the thesis. Specific to THIS company; 'market crash' or 'recession' alone is not allowed."},
    narrative={**S, "description": "4-6 sentences told from December 2027 looking back: what happened, in order."},
    category=enum("business", "competitive", "valuation", "macro", "regulatory", "balance sheet"),
    probability=enum("Low", "Medium", "High"),
    early_warning_triggers=arr(obj(metric=S, threshold=S, where_to_check=S),
                               "3-5 falsifiable quarterly triggers: a specific metric with a number, a margin "
                               "threshold, or exact guidance language that would show this failure is under way."),
)


def bear_schema():
    s = copy.deepcopy(deep.ADVOCATE_SCHEMA)
    s["properties"]["pre_mortem"] = PRE_MORTEM
    s["required"].append("pre_mortem")
    return s


def broker_schema(risk_premortem=False):
    s = copy.deepcopy(deep.BROKER_SCHEMA)
    extra = {
        "conviction_score": {**SCORE, "description": "1-10: how sure you are of your verdict."},
        "quality_score": {**SCORE, "description": "1-10: quality and durability of the business (10 = exceptional)."},
        "value_score": {**SCORE, "description": "1-10: attractiveness of today's price vs fair value (10 = very cheap)."},
    }
    if risk_premortem:
        extra["pre_mortem"] = PRE_MORTEM
        extra["risk_manager_action"] = {**S, "description": "Concrete action for this existing holding now: e.g. hold, "
                                        "trim to X% weight, add below $Y, set review trigger, exit; with the reason."}
    for k, v in extra.items():
        s["properties"][k] = v
        s["required"].append(k)
    return s


PREMORTEM_BEAR = """

PRE-MORTEM (required, field pre_mortem): Assume it is now December 2027 and this stock has fallen 40% from \
today's price. Name the exact business, competitive, valuation or macro mechanism that broke the thesis. Generic \
excuses ("the market crashed", "a recession hit") are NOT allowed: the mechanism must be specific to this company \
or fund. Estimate its probability (Low/Medium/High). Turn it into 3-5 falsifiable early-warning triggers an \
investor can check every quarter: a specific metric with a threshold, a margin level, or exact guidance wording."""

PREMORTEM_RISK = """

This investor ALREADY OWNS this holding (see portfolio). Your job now is a red-team audit of an existing position.
PRE-MORTEM (required, field pre_mortem): Assume it is December 2027 and the stock fell 40% from today. Using the \
bears' pre-mortems below and the brief, name the single most likely exact mechanism that broke the thesis (no \
generic market-crash excuses), estimate probability (Low/Medium/High), and give 3-5 falsifiable early-warning \
triggers to monitor quarterly. Then give risk_manager_action: what to do with the existing position now."""

# Job B variants -------------------------------------------------------------
STRICT_QUANT = """
- STRICT QUANT RULE (overrides style): every bull or bear claim MUST cite at least one concrete number taken from \
the fact pack (e.g. "operating margin 31.2% (fact pack)", "forward P/E 28.4 vs 5-yr avg 22"). Claims with no \
number are not allowed. Banned vague phrases unless immediately backed by a number: "strong moat", "solid \
management", "well positioned", "best-in-class", "tailwinds", "robust", "compelling". Fact-checkers must strike \
any claim without a number from the fact pack, and brokers must ignore unquantified points."""

AGGRESSIVE_BEAR_ADV = """
AGGRESSIVE BEAR MODE: be harsher than usual. Assume the bulls' single strongest argument is the one the market \
already believes most (usually the growth story or the moat). Identify that argument yourself and make your first \
point a direct, evidence-based attack on it. Set your fair value range conservatively (use trough multiples)."""

AGGRESSIVE_BEAR_REB = """
AGGRESSIVE BEAR MODE: before anything else, name the bulls' single strongest point and attack it directly in the \
field strongest_bull_point_attack. Concede only what is undeniable. Score the bull case harshly."""


def rebuttal_schema(aggressive=False):
    s = copy.deepcopy(deep.REBUTTAL_SCHEMA)
    if aggressive:
        s["properties"]["strongest_bull_point_attack"] = obj(bull_point=S, attack=S, how_much_it_survives=enum(
            "barely", "partly", "mostly"))
        s["required"].append("strongest_bull_point_attack")
    return s


VERDICT_MAP = {"Buy": "BUY", "Buy gradually": "BUY", "Wait": "HOLD", "Avoid": "AVOID"}


def map_verdict(call_):
    return VERDICT_MAP.get(call_, "HOLD")  # three-way split ("No clear call: wait") -> HOLD


# ---------- the pipeline ----------
def run_pipeline(symbol, stock, pf, variant="baseline", premortem=False, web=True, tag=""):
    """The app's 7-agent debate (5 researchers -> 2 rebuttals -> fact-check -> 3 brokers), reusing deep.py's
    prompt constants. variant: baseline | strict_quant | aggressive_bear. Returns the full result dict."""
    t_start = time.time()
    tools = deep.WEB if web else ""
    rm, bm = deep.RESEARCH_MODEL, deep.BROKER_MODEL
    name = (stock.get("overview") or {}).get("longName", symbol)
    price = (stock.get("price") or {}).get("currentPrice") or (stock.get("price") or {}).get("regularMarketPrice")
    horizon = "long-term hold (years)"
    system = deep.BASE.format(today=date.today().isoformat(), task="an in-depth analysis of one stock",
                              investor=f"thinking of investing {PARAMS['currency']} {PARAMS['amount']:,.0f}; {horizon}; "
                                       f"would be uncomfortable with a fall bigger than about {PARAMS['drop']}%")
    if not web:
        system += ("\n- Web search is switched off for this run: work ONLY from the fact pack (it includes recent news "
                   "headlines). Ignore any instruction below to do web searches; cite \"fact pack\" as the source.")
    if variant == "strict_quant":
        system += STRICT_QUANT
    ctx = deep._safe(deep.portfolio_context, pf, symbol, sector_of) if pf else None
    broker_extra = deep.PORTFOLIO.format(currency=ctx["currency"], context=deep._j(ctx)) if ctx else ""
    head = f"Stock: {name} ({symbol}). Current price: {price}.\n\nFact pack (JSON):\n{fact_pack(stock)}"
    L = lambda k: f"{tag}{symbol}:{variant}:{k}"  # noqa: E731

    # 1. research
    with ThreadPoolExecutor(5) as ex:
        futs = {}
        for k, (n, b) in deep.RESEARCHERS.items():
            sysk = system + deep.ADVOCATE.format(name=n, brief=b)
            schema = deep.ADVOCATE_SCHEMA
            if k.startswith("bear"):
                if variant == "aggressive_bear":
                    sysk += AGGRESSIVE_BEAR_ADV
                if premortem:
                    sysk += PREMORTEM_BEAR
                    schema = bear_schema()
            futs[k] = ex.submit(call, L(k), head, schema, sysk, tools, rm)
        futs["neutral"] = ex.submit(call, L("neutral"), head, deep.NEUTRAL_SCHEMA, system + deep.NEUTRAL, tools, rm)
        research = {k: f.result() for k, f in futs.items()}
    bulls = {k: research[k] for k in ("bull_a", "bull_b") if research[k]}
    bears = {k: research[k] for k in ("bear_a", "bear_b") if research[k]}
    if not bulls or not bears:
        raise RuntimeError("Not enough researchers finished to make a fair case for both sides.")

    # 2. debate
    def rebut(side, own, other):
        prompt = (f"Stock: {name} ({symbol}), price {price}.\n\nYour side's cases:\n{deep._j(own)}\n\n"
                  f"The other side's cases:\n{deep._j(other)}")
        aggressive = variant == "aggressive_bear" and side == "bear"
        sysr = system + deep.REBUTTAL.format(side=side) + (AGGRESSIVE_BEAR_REB if aggressive else "")
        return call(L(f"rebut_{side}"), prompt, rebuttal_schema(aggressive), sysr, "", rm, timeout=400)
    with ThreadPoolExecutor(2) as ex:
        fb, fr = ex.submit(rebut, "bull", bulls, bears), ex.submit(rebut, "bear", bears, bulls)
        debate = {"bull_reply": fb.result(), "bear_reply": fr.result()}

    # 3. fact-check
    fc_prompt = (f"{head}\n\nResearch reports:\n{deep._j({k: v for k, v in research.items() if v})}\n\n"
                 f"Debate replies:\n{deep._j(debate)}")
    brief = call(L("factcheck"), fc_prompt, deep.FACTCHECK_SCHEMA, system + deep.FACTCHECK, tools, rm)

    # 4. brokers
    key_numbers = {k: stock.get(k) for k in ("price", "valuation", "technicals", "analysts")}
    neutral_short = research["neutral"] and {k: research["neutral"][k] for k in
                                             ("fair_value", "scenarios_12m", "realistic_worst_fall_pct", "timing")}
    material = (f"Fact-checked brief:\n{deep._j(brief)}" if brief else
                f"Research cases (not fact-checked):\n{deep._j(bulls | bears)}\n\nDebate:\n{deep._j(debate)}")
    if variant == "aggressive_bear" and debate.get("bear_reply"):
        material += f"\n\nBear team's direct attack on the strongest bull point:\n" \
                    f"{deep._j(debate['bear_reply'].get('strongest_bull_point_attack'))}"
    b_prompt = (f"Stock: {name} ({symbol}), price {price}.\n\n{material}\n\n"
                f"Neutral analyst's numbers:\n{deep._j(neutral_short)}\n\nKey figures:\n{json.dumps(key_numbers, default=str)}")
    bear_pm = {k: v.get("pre_mortem") for k, v in bears.items() if v.get("pre_mortem")}
    with ThreadPoolExecutor(3) as ex:
        bf = {}
        for k, (_, st) in deep.BROKERS.items():
            sysb = system + deep.BROKER.format(style=st) + broker_extra
            prompt = b_prompt
            is_risk_pm = premortem and k == "risk"
            if is_risk_pm:
                sysb += PREMORTEM_RISK
                prompt += f"\n\nBears' pre-mortems (Dec 2027, stock -40%):\n{deep._j(bear_pm)}"
            bf[k] = ex.submit(call, L(f"broker_{k}"), prompt, broker_schema(is_risk_pm), sysb, "", bm, 400)
        brokers = {k: f.result() for k, f in bf.items()}
    votes = {k: v for k, v in brokers.items() if v}
    if not votes:
        raise RuntimeError("None of the senior brokers finished.")
    tally = deep._tally(votes)

    conv = [v["conviction_score"] for v in votes.values()]
    q = (votes.get("quality") or {}).get("quality_score") or round(sum(v["quality_score"] for v in votes.values()) / len(votes), 1)
    val = (votes.get("value") or {}).get("value_score") or round(sum(v["value_score"] for v in votes.values()) / len(votes), 1)
    return {
        "ticker": symbol, "name": name, "price": price, "variant": variant, "web_search": web,
        "verdict": map_verdict(tally["call"]), "raw_call": tally["call"], "tally": tally,
        "conviction_score": round(sum(conv) / len(conv), 1),
        "quality_score": q, "value_score": val,
        "broker_votes": {k: {"verdict": v["verdict"], "confidence": v["confidence"],
                             "conviction_score": v["conviction_score"], "quality_score": v["quality_score"],
                             "value_score": v["value_score"]} for k, v in votes.items()},
        "brokers": brokers, "brief": brief, "research": research, "debate": debate, "portfolio_context": ctx,
        "params": PARAMS, "models": {"research": rm, "brokers": bm},
        "seconds": round(time.time() - t_start),
        "generated_at": datetime.now().astimezone().isoformat(timespec="seconds"),
    }
