"""AI overview of a stock, written by Claude.

Runs through the Claude Code CLI (`claude -p`) on this Mac, so it uses your existing Claude
login: no API key and no separate bill (it counts towards your plan's usage limits).
Claude can search the web, so the overview includes recent news on what moved the price.

Results are cached on disk, so each ticker is generated at most once per CACHE_HOURS.
"""
import json
import os
import re
import shutil
import subprocess
import threading
import time
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).parent
CACHE_DIR = ROOT / "cache" / "ai"
WORK_DIR = ROOT / "cache" / "claude-work"  # empty folder so Claude Code doesn't pick up project files
CACHE_HOURS = 12
MODEL = os.getenv("AI_MODEL", "sonnet")
TIMEOUT_S = 300


class AIUnavailable(Exception):
    pass


SYSTEM = """You are an experienced stockbroker writing a briefing for a beginner investor in Australia who buys \
US stocks and ETFs on Trading 212. They mostly hold large companies and ETFs for the long term, and experiment \
with a small amount of short-term trading. After reading your briefing they should fully understand what this \
company is, how it has been doing, why the price has moved, and what to expect next.

How to work:
- You are given fresh market data. Prices and market data come from Yahoo Finance. "official_financials" are \
taken directly from the company's filings with the SEC and are the most authoritative figures: prefer them for \
annual revenue, profit and EPS, and say so when you use them. If the data contains numbers that look wrong \
or inconsistent (wrong currency, impossible ratios, stale figures), list them in data_warnings.
- Use web search to find what has actually moved the price over the last 1-3 months, the latest results and \
guidance, and upcoming events. Do 3-6 searches. Use the best sources you can find, in this order:
  1. Primary: the company's own investor relations site and press releases, earnings call coverage, SEC filings, \
regulators and central banks.
  2. Major news outlets: Reuters, Bloomberg, Wall Street Journal, Financial Times, CNBC, Barron's, MarketWatch, \
The Economist, Nikkei Asia, AP, BBC, New York Times, Axios, The Information.
  3. Specialist outlets for context: Morningstar, Investopedia (for explanations), trade press for the industry, \
Seeking Alpha and Motley Fool (opinion only: label it as opinion).
  Avoid content farms, crypto news sites, auto-generated "why is X stock moving" pages, and social media posts as \
evidence. If the only source for a claim is low quality, either find a better one or leave the claim out.
- Every news claim needs a date and a source URL you actually opened or saw in results. Where you can, confirm \
important events with a second independent source. Never invent a URL.
- Plain, everyday English. Short sentences. Explain any finance term in the same sentence you use it.
- Be balanced and honest. Point out risks clearly. Analyst price targets are often optimistic and stale.
- Forecasts: describe realistic scenarios with the conditions that would cause each, anchored on the data \
(analyst targets, growth, valuation). Never present any one outcome as certain. Don't tell them to buy or sell; \
this overview is for understanding.
- Write for the reader: never mention "JSON", "the data you were given" or field names. Say "the latest figures".
- Today's date is {today}."""

LABEL = {"type": "object", "additionalProperties": False, "required": ["label", "reason"],
         "properties": {"label": {"type": "string"}, "reason": {"type": "string"}}}
STR_LIST = {"type": "array", "items": {"type": "string"}}

OVERVIEW_SCHEMA = {
    "type": "object",
    "additionalProperties": False,
    "required": ["one_liner", "what_it_is", "how_it_makes_money", "recent_performance", "price_drivers",
                 "health", "valuation", "momentum", "sentiment", "bull_case", "bear_case", "outlook",
                 "upcoming_catalysts", "long_term_view", "short_term_view", "bottom_line", "jargon",
                 "sources", "data_warnings"],
    "properties": {
        "one_liner": {"type": "string", "description": "One sentence: what this is and how it's doing right now."},
        "what_it_is": {"type": "string", "description": "2-3 sentences: what the company (or fund) is, in plain words."},
        "how_it_makes_money": {"type": "string", "description": "Main revenue sources and who the customers are. For ETFs: what it holds."},
        "recent_performance": {"type": "string", "description": "3-4 sentences on price moves over 1 month, 3 months and 1 year, vs the S&P 500, using the data."},
        "price_drivers": {
            "type": "array", "description": "3-6 real events from the last ~3 months that moved the price, newest first.",
            "items": {"type": "object", "additionalProperties": False,
                      "required": ["date", "event", "effect", "explanation", "source_url", "source_name", "source_type", "confirmed"],
                      "properties": {"date": {"type": "string"}, "event": {"type": "string"},
                                     "effect": {"type": "string", "enum": ["up", "down", "mixed"]},
                                     "explanation": {"type": "string"}, "source_url": {"type": "string"},
                                     "source_name": {"type": "string", "description": "Publisher, e.g. Reuters."},
                                     "source_type": {"type": "string", "enum": ["primary", "major outlet", "specialist", "other"]},
                                     "confirmed": {"type": "boolean", "description": "True if a second independent source reported it too."}}}},
        "sources": {
            "type": "array", "description": "Every source you relied on, best first.",
            "items": {"type": "object", "additionalProperties": False, "required": ["title", "url", "publisher", "type"],
                      "properties": {"title": {"type": "string"}, "url": {"type": "string"}, "publisher": {"type": "string"},
                                     "type": {"type": "string", "enum": ["primary", "major outlet", "specialist", "other"]}}}},
        "data_warnings": {**STR_LIST, "description": "Numbers in the data that look wrong or stale, in plain words. Empty if none."},
        "health": {**LABEL, "description": "Business health. label: Strong | Solid | Mixed | Weak | N/A."},
        "valuation": {**LABEL, "description": "label: Cheap | Fair | Pricey | Very pricey | Unclear."},
        "momentum": {**LABEL, "description": "label: Rising | Steady | Falling | Choppy."},
        "sentiment": {**LABEL, "description": "Mood of news, analysts and investors. label: Positive | Mixed | Negative | Quiet."},
        "bull_case": {**STR_LIST, "description": "3-5 reasons it could do well."},
        "bear_case": {**STR_LIST, "description": "3-5 risks."},
        "outlook": {
            "type": "object", "additionalProperties": False,
            "required": ["summary", "analyst_view", "scenarios"],
            "properties": {
                "summary": {"type": "string", "description": "What to realistically expect over the next 6-12 months, 2-4 sentences."},
                "analyst_view": {"type": "string", "description": "What analysts expect (earnings growth, targets) and how much to trust it."},
                "scenarios": {
                    "type": "array", "description": "Exactly 3: Optimistic, Middle, Pessimistic.",
                    "items": {"type": "object", "additionalProperties": False,
                              "required": ["name", "likelihood", "what_happens", "rough_price_range"],
                              "properties": {"name": {"type": "string"},
                                             "likelihood": {"type": "string", "enum": ["more likely", "possible", "less likely"]},
                                             "what_happens": {"type": "string"},
                                             "rough_price_range": {"type": "string", "description": "e.g. '$480-$560 in 12 months', anchored on the data."}}}}}},
        "upcoming_catalysts": {
            "type": "array", "description": "3-6 upcoming events or ongoing factors that could move the price.",
            "items": {"type": "object", "additionalProperties": False, "required": ["when", "what", "direction", "why"],
                      "properties": {"when": {"type": "string"}, "what": {"type": "string"},
                                     "direction": {"type": "string", "enum": ["up", "down", "either"]},
                                     "why": {"type": "string"}}}},
        "long_term_view": {"type": "string", "description": "What matters for someone holding 3+ years."},
        "short_term_view": {"type": "string", "description": "What matters for days-to-weeks trading, incl. volatility and risk."},
        "bottom_line": {"type": "string", "description": "3-4 sentences: if they read nothing else, what should they understand and expect."},
        "jargon": {"type": "array", "items": {"type": "object", "additionalProperties": False, "required": ["term", "meaning"],
                                              "properties": {"term": {"type": "string"}, "meaning": {"type": "string"}}}},
    },
}


BACKUP_CONFIG = Path.home() / ".claude-account2"  # Claude 2's login


def _claude(prompt: str, schema: dict, system: str, tools: str = "WebSearch,WebFetch",
            model: str | None = None, timeout: int = TIMEOUT_S, meta: dict | None = None) -> dict:
    """Run on Claude 1; if it is signed out or out of usage, run the same thing on Claude 2."""
    args = (prompt, schema, system, tools, model, timeout, meta)
    try:
        return _run_claude(*args)
    except AIUnavailable as e:
        if not BACKUP_CONFIG.is_dir() or not re.search(r"limit|usage|log(ged)? ?in|signed in|auth", str(e), re.I):
            raise
        print(f"Claude 1 unavailable ({str(e)[:120]}), retrying on Claude 2")
        return _run_claude(*args, env={**os.environ, "CLAUDE_CONFIG_DIR": str(BACKUP_CONFIG)})


def _run_claude(prompt, schema, system, tools, model, timeout, meta, env=None) -> dict:
    exe = shutil.which("claude") or str(Path.home() / ".local/bin/claude")
    if not Path(exe).exists():
        raise AIUnavailable("Claude Code isn't installed on this Mac.")
    WORK_DIR.mkdir(parents=True, exist_ok=True)
    cmd = [exe, "-p", "--model", model or MODEL, "--output-format", "json", "--no-session-persistence",
           "--json-schema", json.dumps(schema), "--append-system-prompt", system,
           "--tools", tools, "--allowedTools", tools]
    try:
        proc = subprocess.run(cmd, input=prompt, capture_output=True, text=True, timeout=timeout, cwd=WORK_DIR, env=env)
    except subprocess.TimeoutExpired:
        raise AIUnavailable("Claude took too long to answer. Try again.")
    try:
        out = json.loads(proc.stdout)
    except json.JSONDecodeError:
        msg = (proc.stderr or proc.stdout or "").strip()[:300]
        if "login" in msg.lower() or "auth" in msg.lower():
            raise AIUnavailable("Claude Code isn't signed in. Open Claude Code once and sign in.")
        raise AIUnavailable(f"Claude Code failed: {msg or 'no output'}")
    if out.get("is_error") or out.get("subtype") != "success":
        raise AIUnavailable(f"Claude Code error: {str(out.get('result'))[:300]}")
    result = out.get("structured_output")
    if meta is not None:  # usage, so the page can show what each run cost against the plan
        u = out.get("usage") or {}
        meta.update(cost_usd=out.get("total_cost_usd") or 0, seconds=round((out.get("duration_ms") or 0) / 1000),
                    output_tokens=u.get("output_tokens", 0),
                    input_tokens=u.get("input_tokens", 0) + u.get("cache_creation_input_tokens", 0) + u.get("cache_read_input_tokens", 0),
                    models=sorted(out.get("modelUsage") or {}),  # what actually answered, not what was asked for
                    searches=(u.get("server_tool_use") or {}).get("web_search_requests", 0))
    if not isinstance(result, dict):
        raise AIUnavailable("Claude didn't return a structured answer. Try again.")
    return result


# ---------- caching (disk) + one run per ticker at a time ----------
_locks: dict = {}
_locks_guard = threading.Lock()


def _cached_run(kind: str, symbol: str, refresh: bool, make):
    CACHE_DIR.mkdir(parents=True, exist_ok=True)
    path = CACHE_DIR / f"{symbol}-{kind}.json"
    with _locks_guard:
        lock = _locks.setdefault((kind, symbol), threading.Lock())
    with lock:  # if the same ticker is already being generated, wait for it instead of starting another run
        if not refresh and path.exists() and time.time() - path.stat().st_mtime < CACHE_HOURS * 3600:
            return json.loads(path.read_text())
        result = make()
        result["generated_at"] = datetime.now().astimezone().isoformat(timespec="seconds")
        result["model"] = MODEL
        path.write_text(json.dumps(result))
        return result


def _compact(stock: dict) -> str:
    keep = {k: v for k, v in stock.items() if k not in ("fetched_at", "reddit")}
    return json.dumps(keep, default=str, separators=(",", ":"))


def overview(stock: dict, today: str, refresh: bool = False) -> dict:
    sym = stock["symbol"]
    name = (stock.get("overview") or {}).get("longName", sym)

    def make():
        prompt = (f"Write the overview briefing for {name} ({sym}).\n\n"
                  f"Fresh market data (JSON):\n{_compact(stock)}")
        return _claude(prompt, OVERVIEW_SCHEMA, SYSTEM.format(today=today))

    return _cached_run("overview", sym, refresh, make)
