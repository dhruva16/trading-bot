"""In-depth "should I buy?" analysis, and the "review my holding" version (mode="hold"): a team of Claude agents, run through Claude Code.

Flow (one job per analysis, run in a background thread):
  1. Fact pack     - the dashboard's own data (no AI)
  2. Research      - Bull A, Bull B, Bear A, Bear B and a Neutral analyst, in parallel, each with web search
  3. Debate        - the bull team answers the bears, the bear team answers the bulls
  4. Fact-check    - strikes weak claims, writes a neutral fact sheet and a short brief
  5. Brokers       - three senior brokers with different styles decide independently
  6. Vote          - counted in code; saved with today's price for the track record

mode="hold" reviews a stock the investor already owns: same team and flow, but the bulls argue for keeping it,
the bears for trimming or selling, and the brokers decide Add / Hold / Trim / Sell with a target weight.
"""
import hashlib
import json
import os
import re
import threading
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime
from pathlib import Path

import ai
import value

RESEARCH_MODEL = os.getenv("DEEP_RESEARCH_MODEL", "opus")
BROKER_MODEL = os.getenv("DEEP_BROKER_MODEL", "opus")
DEEP_DIR = ai.CACHE_DIR / "deep"
HISTORY = ai.CACHE_DIR / "deep-history.json"
CACHE_HOURS = 24
WEB = "WebSearch,WebFetch"


# ---------- schema helpers ----------
def obj(**props):
    return {"type": "object", "additionalProperties": False, "required": list(props), "properties": props}


S = {"type": "string"}
N = {"type": "number"}
def enum(*v): return {"type": "string", "enum": list(v)}
def arr(item, desc=None): return {"type": "array", "items": item, **({"description": desc} if desc else {})}


POINT = obj(point=S, evidence=S, source_name=S, source_url=S, confidence=enum("high", "medium", "low"))
ADVOCATE_SCHEMA = obj(
    summary={**S, "description": "2-3 sentences: your case in plain English."},
    points=arr(POINT, "Your 5 strongest points, best first. No more than 5."),
    fair_value=obj(low=N, high=N, reasoning=S),
    weakest_part_of_my_case={**S, "description": "Honestly, where your case is most vulnerable."},
)
CASE = obj(what_happens=S, price=N, chance=enum("likely", "possible", "unlikely"))
NEUTRAL_SCHEMA = obj(
    summary=S,
    fair_value=obj(low=N, mid=N, high=N, method=S),
    priced_in={**S, "description": "What the current price already assumes."},
    scenarios_12m=obj(best=CASE, base=CASE, worst=CASE),
    realistic_worst_fall_pct={**N, "description": "How far it could realistically fall from today, as a positive %."},
    timing=obj(view=S, entry_zone=S, key_dates=arr(S)),
    key_risks=arr(obj(risk=S, likelihood=enum("high", "medium", "low"), impact=enum("high", "medium", "low"))),
    sources=arr(obj(title=S, url=S, publisher=S)),
)
REBUTTAL_SCHEMA = obj(
    responses=arr(obj(their_point=S, response=S, outcome=enum("refuted", "partly valid", "conceded"))),
    updated_summary=S,
)
RATED = obj(point=S, evidence=S, strength=enum("strong", "moderate", "weak"))
FACTCHECK_SCHEMA = obj(
    fact_sheet=arr(S, "6-10 plain, undisputed facts that matter."),
    removed=arr(obj(claim=S, by=S, reason=S), "Claims you struck out, and why."),
    bull_points=arr(RATED, "Up to 6 strongest surviving bull points."),
    bear_points=arr(RATED, "Up to 6 strongest surviving bear points."),
    disputed=arr(obj(issue=S, bull_view=S, bear_view=S)),
    valuation=S, risk=S, timing=S,
    data_quality=enum("good", "mixed", "poor"), data_quality_note=S,
)
# The brokers score; code turns the scores into the verdict, so the same numbers always give the same call.
SCORES = obj(
    business={**N, "description": "1-10: how strong and durable the business is now (rubric in your instructions)."},
    price={**N, "description": "1-10: today's price versus what it's worth (rubric in your instructions)."},
    risk_fit={**N, "description": "1-10: whether this investor could live with the realistic worst case at this size."},
    dealbreaker={"type": "boolean", "description": "True only for a specific, serious problem named in dealbreaker_reason."},
    dealbreaker_reason={**S, "description": "The dealbreaker, with its evidence. Empty if none."},
)
SCORE_RUBRIC = """
Score before you decide anything else, using whole numbers and this rubric:
- business: 9-10 exceptional and still growing, shown by the numbers; 7-8 strong; 5-6 average or mixed; 3-4 \
weakening (falling sales or margins, rising debt, losing share); 1-2 broken.
- price: compare the price with a fair value you can defend from the brief. 9-10 more than 30% below fair value; \
7-8 about 10-30% below; 5-6 within about 10% of fair value; 3-4 about 10-30% above (priced for perfection); 1-2 \
far above.
- risk_fit: {risk_fit}
- dealbreaker: true only for a specific, serious problem such as accounting or fraud concerns, a debt or funding \
crisis, a business in structural decline{hold_dealbreaker}. Name it and its evidence. Ordinary risks are not dealbreakers.
The verdict is then computed in code from your scores: {bands}
So make your plan, amounts and wording fit the verdict your scores give. Wait, Avoid, Trim and Sell are normal \
outcomes, not failures: most stocks at most prices are not a buy. Don't round a 5 up to a 6 to be polite."""
BUY_BANDS = ("Avoid if there is a dealbreaker, business is 3 or less, or the weighted total (40% business, 35% price, "
             "25% risk_fit) is under 4; Buy if the total is 7.5 or more with price 7+ and risk_fit 6+; Buy gradually "
             "if the total is 6 or more with price 5+ and risk_fit 5+ (an overpriced stock is not bought gradually: "
             "it's a Wait); otherwise Wait.")
HOLD_BANDS = ("Sell if there is a dealbreaker or business is 3 or less; Trim if risk_fit is 4 or less (the position "
              "is too big for their drop tolerance) or price is 2 or less; Add if the weighted total (40% business, "
              "35% price, 25% risk_fit) is 7.5 or more with price 7+ and risk_fit 7+; otherwise {keep}.")
BUY_RISK = ("9-10 the realistic worst case at your suggested amount is well within their drop tolerance; 7-8 within "
            "it; 5-6 close to the limit; 3-4 it would breach the limit at a normal size; 1-2 it would breach it even "
            "at a small size.")
HOLD_RISK = ("judge the position AT ITS CURRENT SIZE, counting what their ETFs hold of it: 9-10 a bad year for this "
             "stock would barely dent the portfolio; 7-8 manageable; 5-6 a bad year would take a real bite; 3-4 it "
             "could push the whole portfolio past their drop tolerance; 1-2 it almost certainly would.")


def verdict_from_scores(mode, sc, keep="Hold"):
    """The fixed bands from SCORE_RUBRIC. mode "buy" -> Buy / Buy gradually / Wait / Avoid; "hold" -> Add / keep / Trim / Sell."""
    b, p, r = (max(1, min(10, float(sc.get(k) or 0))) for k in ("business", "price", "risk_fit"))
    total = 0.4 * b + 0.35 * p + 0.25 * r
    if mode == "hold":
        if sc.get("dealbreaker") or b <= 3:
            return "Sell"
        if r <= 4 or p <= 2:
            return "Trim"
        return "Add" if total >= 7.5 and p >= 7 and r >= 7 else keep
    if mode == "short":  # business = how strong the case for a fall is; price = how overpriced (10 = far above fair value)
        if sc.get("dealbreaker") or r <= 3 or total < 6:
            return "Don't short"
        if total >= 7.5 and p >= 7 and r >= 6:
            return "Short"
        return "Short a small amount" if r >= 4 and p >= 6 else "Don't short"
    if sc.get("dealbreaker") or b <= 3 or total < 4:
        return "Avoid"
    if total >= 7.5 and p >= 7 and r >= 6:
        return "Buy"
    return "Buy gradually" if total >= 6 and p >= 5 and r >= 5 else "Wait"


BROKER_SCHEMA = obj(
    scores=SCORES,
    confidence=enum("high", "medium", "low"),
    headline={**S, "description": "One sentence."},
    reasoning={**S, "description": "One short paragraph."},
    strongest_counterargument=S,
    fair_value_view=S,
    suggested_amount={**N, "description": "How much of the investor's amount you'd actually invest, in their currency."},
    portfolio_fit={**S, "description": "How this buy fits what they already own: overlap, concentration afterwards, "
                   "whether it diversifies or doubles down. 'No portfolio given.' if none was provided."},
    sizing_note=S,
    entry_plan=arr(obj(step=S, amount=N, when_or_trigger=S)),
    change_my_mind=arr(S, "What would move your call one step up and one step down: specific prices, numbers or events."),
    watch=arr(obj(when=S, what=S)),
)

# ---------- prompts ----------
BASE = """You are part of a team producing {task} for a beginner investor in \
Australia who buys US stocks and ETFs on Trading 212 (Invest account: shares only, no CFDs or leverage). \
Today's date is {today}.

The investor: {investor}.

Rules for everyone on the team:
- The fact pack (JSON) is the source of truth for prices and financials. "official_financials" come straight \
from SEC filings and outrank Yahoo figures. Prices are in USD.
- Source quality, best first: company releases, SEC filings and regulators; major outlets (Reuters, Bloomberg, \
WSJ, FT, CNBC, Barron's, MarketWatch, Nikkei Asia, AP); specialist outlets (Morningstar, industry trade press; \
Seeking Alpha and Motley Fool count as opinion). Never use content farms, auto-generated "why is X moving" pages, \
crypto sites or social posts as evidence. Never invent a URL; for facts from the data write source_name \
"fact pack" and source_url "".
- Every point must rest on a number from the fact pack or a dated fact with a source. Words like "strong moat", \
"experienced management" or "tailwinds" are not evidence on their own: say which number or event shows it, or \
leave the point out.
- "valuation_scan" ranks this stock's ratios against S&P 500 stocks in its sector and its own past years, with a DCF, \
reverse DCF and health checks. Use it to say whether the stock is cheap or dear for its sector and why, and question \
it where the business explains the numbers (peak-cycle earnings, one-offs). "earlier_screen_points_to_check" are leads \
to verify, not conclusions.
- Analyst price targets are left out on purpose: don't look them up or use them as evidence. Analysts' earnings \
estimates and ratings are fine.
- Be concrete: numbers, dates, prices. Plain English; explain jargon in brackets.
- Be brief. Quality beats quantity.
- Leave tax out entirely: no capital gains tax, CGT discount, holding-period or tax-loss points. The investor handles tax separately."""

ADVOCATE = """
Your role: {name}, an advocate. {brief}
You argue one side, but don't exaggerate or ignore facts: a fact-checker will strike out anything unsupported \
or overstated, and senior brokers will discount weak points. Do 3-6 web searches. Give your own fair value range \
in USD per share, with the method."""

RESEARCHERS = {
    "bull_a": ("Bull A", "Make the strongest honest case that the BUSINESS will keep winning: growth drivers, "
               "competitive advantages (moat), products, management, industry tailwinds."),
    "bull_b": ("Bull B", "Make the strongest honest case that the PRICE is attractive now: undervalued versus "
               "peers, its own history and its growth; upside catalysts; why now is a good moment to buy."),
    "bear_a": ("Bear A", "Write like a short-seller: make the strongest honest case that something could BREAK "
               "the business: competition, disruption, customer concentration, debt, margins, regulation, "
               "geopolitics, management."),
    "bear_b": ("Bear B", "Make the strongest honest case that the PRICE is wrong or the timing is bad: overvalued, "
               "too much optimism priced in (see the reverse DCF), weak trend, near-term events that could "
               "push it down."),
}

NEUTRAL = """
Your role: the neutral analyst. You take no side. Work out: a fair value range in USD per share (show the method, \
e.g. P/E versus peers and its own history, or a simple cash-flow estimate); what the current price already \
assumes; best, base and worst cases over 12 months with rough prices and chances; how far it could realistically \
fall (look at past drawdowns and what happened in previous sell-offs); timing and a sensible entry zone; the key \
risks ranked. Do 3-6 web searches."""

REBUTTAL = """
Your role: the {side} team (two {side} researchers), answering the other side. Below are your own cases and the \
other side's cases. For each of the other side's points, say whether it is refuted, partly valid or conceded, \
with a short evidence-based reason. Concede points that are true: an honest concession is worth more than a \
weak denial. Then give an updated summary of your side's case. No web search needed: use the material given."""

FACTCHECK = """
Your role: fact-checker and editor. You receive five research reports (two bull, two bear, one neutral) and the \
two debate replies.
1. Check each claim against the fact pack and its cited source. Strike claims that are only adjectives, with no \
number or dated event behind them. Spot-check the most important claims with web \
search (up to 5 checks). Strike out anything unsupported, outdated, contradicted by the official figures, from a \
weak source, or exaggerated, and list what you removed and why.
2. Write a neutral fact sheet: 6-10 plain facts that matter and nobody disputes.
3. Write the brief for the senior brokers: up to 6 strongest surviving bull points and 6 bear points, each rated \
strong, moderate or weak, taking the debate into account (a conceded point is weak for its side); the issues \
still genuinely disputed; one short paragraph each on valuation, risk and timing (draw on the neutral analyst).
The brokers will see ONLY your output, so make it complete but short."""

BROKER = """
Your role: a senior stockbroker making the final call for this investor. {style}
You've been given a fact-checked brief from your research team. Decide on your own. Treat bull and bear points \
as advocacy: weigh the evidence, not the volume. Your verdict must fit THIS investor's amount, horizon and drop \
tolerance.
Verdicts: Buy (buy now), Buy gradually (in parts over time or on dips), Wait (not now: say what would make it a \
buy), Avoid (don't own it).{rubric}
Give an entry plan in the investor's currency whose amounts add up to no more than suggested_amount (zero steps \
is fine for Wait or Avoid). Name the strongest argument against your own verdict. List specific triggers that \
would change your mind. No web search: use the brief."""

PORTFOLIO = """

The investor's current portfolio (from their Trading 212 account, values in {currency}):
{context}

Use it. Consider: whether they already own this stock (adding to a winner or loser versus a new position); how big this stock, its sector and its theme would be in their portfolio after your suggested buy, counting what their ETFs already hold; whether it diversifies them or doubles down on a bet they already have; and whether they have the cash (cash_available) or would need to deposit more. A great stock can still be the wrong buy for this portfolio: size your suggestion accordingly, and explain it in portfolio_fit."""

BROKERS = {
    "quality": ("Quality investor", "Your style: long-term quality investor. You care most about how durable the "
                "business is, its competitive advantage, management and long-run growth. You'll pay a fair price "
                "for a great business and ignore short-term noise."),
    "value": ("Value investor", "Your style: value investor. You care most about the price paid versus what the "
              "business is worth, and a margin of safety (buying below fair value so there's room for error). "
              "You're happy to wait for a better price."),
    "risk": ("Risk manager", "Your style: risk manager. You care most about what could go wrong, how bad the "
             "realistic worst case is, and whether this investor could live with it given their drop tolerance "
             "and horizon. You size positions so a bad outcome is survivable."),
}

HOLD_RESEARCHERS = {
    "bull_a": ("Keep A", "Make the strongest honest case for KEEPING this holding because the BUSINESS is still "
               "winning: growth drivers, moat, products, management, tailwinds. Say why the reason to own it still holds."),
    "bull_b": ("Keep B", "Make the strongest honest case that the PRICE still leaves upside from here, and what "
               "selling would cost: missing further gains, the risk of buying back higher, giving up a winner too early."),
    "bear_a": ("Sell A", "Make the strongest honest case for SELLING: what is weakening or could break the business "
               "or the original reason to own it: competition, margins, regulation, customers, debt, management."),
    "bear_b": ("Trim B", "Make the strongest honest case for TRIMMING: the position is too big for this portfolio, "
               "the price is stretched, too much optimism is priced in, or near-term events could hurt. Say what a "
               "sensible size would be and why."),
}
HOLD_NEUTRAL = """
This investor already owns the stock. Also say, in timing.entry_zone, at what price range it would be a good buy \
again for someone who sold some."""

HOLD_BROKER_SCHEMA = obj(
    scores=SCORES,
    confidence=enum("high", "medium", "low"),
    headline={**S, "description": "One sentence."},
    reasoning={**S, "description": "One short paragraph."},
    strongest_counterargument=S,
    fair_value_view=S,
    target_weight_pct={**N, "description": "This holding's share of the portfolio after your plan. Its current weight for Hold."},
    sell_amount={**N, "description": "Total to sell, in the account currency. 0 for Hold or Add."},
    add_amount={**N, "description": "Total to add, in the account currency. 0 unless Add."},
    plan=arr(obj(step=S, amount=N, when_or_trigger=S), "Steps in the account currency (staged trims or adds). Empty for Hold."),
    if_selling=obj(what_to_look_for={**S, "description": "Practical points when selling: timing around results, "
                                       "limit orders, selling in steps. 'Not selling.' for Hold or Add."},
                   use_of_money={**S, "description": "Where the money could sensibly go, in general terms. 'Not selling.' for Hold or Add."}),
    buy_back=obj(would_buy_back=enum("yes", "maybe", "no", "not selling"), price_zone=S, conditions=S),
    portfolio_fit={**S, "description": "How this holding fits the whole portfolio: concentration, overlap with ETFs, theme risk."},
    change_my_mind=arr(S, "What would move your call one step up and one step down: specific prices, numbers or events."),
    watch=arr(obj(when=S, what=S)),
)
HOLD_BROKER = """
Your role: a senior stockbroker reviewing a position this investor ALREADY OWNS. {style}
You've been given a fact-checked brief from your research team (the bulls argued for keeping it, the bears for \
trimming or selling). Decide on your own and be honest: don't default to Hold. "I already own it" is not a reason \
to keep it; ask "would I hold this much of it if I were buying today?". What they paid is history: don't anchor on \
the gain or loss when judging what happens next.
Verdicts: Add (buy more), Hold (keep it as it is), Trim (sell part of it), Sell (sell all of it).{rubric}
Judge it inside the whole portfolio: its weight, what the ETFs already hold, theme risk, and the investor's drop \
tolerance. If you say Trim or Sell: give the target weight, the amount to sell in the account currency ({currency}), \
whether to do it at once or in steps (and when), what to look out for while selling, where the money could go in \
general terms, and whether and at what price you'd buy back. Name the strongest argument against your own call and \
specific triggers that would change your mind. No web search: use the brief."""

SHORT_RESEARCHERS = {
    "bull_a": ("Against A", "Make the strongest honest case AGAINST shorting because the BUSINESS will keep winning: "
               "growth, products, customers, margins improving, catalysts that could lift the price. Say what would "
               "make the stock rise sharply."),
    "bull_b": ("Against B", "Make the strongest honest case AGAINST shorting because the TRADE itself is dangerous: "
               "how high the price could realistically go and how fast (past jumps, small free float, index inclusion, "
               "results beats), short interest and the risk of a short squeeze (short sellers forced to buy back, "
               "pushing the price up), the cost and availability of borrowing the shares, and timing."),
    "bear_a": ("Short A", "Write like a short-seller: make the strongest honest case that the BUSINESS is weaker than "
               "the price assumes: competition, margins, cash burn, customer concentration, dependence on partners, "
               "accounting, governance, regulation."),
    "bear_b": ("Short B", "Make the strongest honest case that the PRICE will fall: overvaluation versus peers and its "
               "growth, share lock-up expiries and unlocks (dates and sizes), insider and early-investor selling, "
               "dilution, near-term events that could push it down, and a realistic target and timeline."),
}
SHORT_NEUTRAL = """
The investor is considering SHORTING this stock (selling borrowed shares to profit if the price falls). Also cover, in \
key_risks and timing: the free float and upcoming lock-up expiries or unlocks (dates and share counts), short interest \
and borrow cost if you can find them, the biggest realistic rise from here over 12 months (put it in scenarios_12m.best), \
and the dates of results and other events that could move the price sharply either way."""
SHORT_SCORES = obj(
    business={**N, "description": "1-10: how strong the evidence is that the price will fall (rubric in your instructions)."},
    price={**N, "description": "1-10: how far ABOVE fair value the price is: 10 = far above, 5 = about fair, 1 = well below."},
    risk_fit={**N, "description": "1-10: whether this investor could survive a realistic sharp rise at your suggested size."},
    dealbreaker={"type": "boolean", "description": "True for a specific reason not to short at all, named in dealbreaker_reason."},
    dealbreaker_reason={**S, "description": "The dealbreaker, with its evidence. Empty if none."},
)
SHORT_BROKER_SCHEMA = obj(
    scores=SHORT_SCORES,
    confidence=enum("high", "medium", "low"),
    headline={**S, "description": "One sentence."},
    reasoning={**S, "description": "One or two short paragraphs."},
    strongest_counterargument=S,
    fair_value_view=S,
    suggested_amount={**N, "description": "Size of the short you'd take, in the investor's currency. 0 for Don't short."},
    stop_loss={**S, "description": "The price at which you'd close the short to cap the loss, and the loss at that point in the investor's currency. 'Not shorting.' if none."},
    loss_if_squeezed={**S, "description": "What a realistic sharp rise (say from the best case) would cost at your size, in the investor's currency."},
    take_profit={**S, "description": "Price targets where you'd close some or all of the short, with the reason. 'Not shorting.' if none."},
    timing={**S, "description": "When to open it, if at all (before or after which dates or events), and how long to hold."},
    costs_and_mechanics={**S, "description": "Borrow cost, overnight financing, dividends owed, and what account type it needs."},
    better_alternative={**S, "description": "A simpler way to act on the same view for this investor, if there is one."},
    change_my_mind=arr(S, "What would move your call one step up and one step down: specific prices, numbers or events."),
    watch=arr(obj(when=S, what=S)),
)
SHORT_RUBRIC = """
Score before you decide anything else, using whole numbers and this rubric:
- business (the case for a fall): 9-10 strong, specific evidence the price will fall soon (weakening numbers, a dated \
unlock or event, overvaluation that has started to unwind); 7-8 a solid case; 5-6 mixed; 3-4 weak, mostly opinion; \
1-2 the business is clearly getting stronger.
- price (overpricing): 9-10 more than 50% above a fair value you can defend from the brief; 7-8 about 25-50% above; \
5-6 within about 25% of fair value; 3-4 at or below fair value; 1-2 well below.
- risk_fit: 9-10 even a sharp realistic rise at your size would barely dent the investor; 7-8 a squeeze would hurt but \
stays well within their drop tolerance with a stop-loss; 5-6 close to the limit; 3-4 a squeeze could breach the limit \
at a normal size; 1-2 it would breach it even at a small size.
- dealbreaker: true for a specific reason not to short at all, such as shares that are hard or very costly to borrow, a \
tiny free float with high short interest (squeeze risk), a takeover or other upward catalyst likely soon, or an \
account that cannot short. Name it and its evidence.
The verdict is then computed in code from your scores: Don't short if there is a dealbreaker, risk_fit is 3 or less, \
or the weighted total (40% business, 35% price, 25% risk_fit) is under 6; Short if the total is 7.5 or more with \
price 7+ and risk_fit 6+; Short a small amount if price is 6+ and risk_fit 4+; otherwise Don't short.
So make your plan, amounts and wording fit the verdict your scores give. Don't short is a normal outcome: shorting \
has unlimited loss if the price rises, and most stocks are not good shorts even when overpriced."""
SHORT_BROKER = """
Your role: a senior stockbroker deciding whether THIS investor should SHORT this stock (sell borrowed shares to profit \
if the price falls). {style}
You've been given a fact-checked brief from your research team (the "Against" researchers argued against shorting, \
the "Short" researchers for it). Decide on your own. Treat both sides as advocacy: weigh the evidence, not the volume.
Verdicts: Short (open a short now or in steps), Short a small amount (a small, tightly limited position), Don't short.{rubric}
Remember: a short loses money without limit if the price rises, costs a borrow fee, and is not possible in a Trading \
212 Invest account (shares only; it needs a CFD account, which this investor does not use). Say so plainly in \
costs_and_mechanics, and still give your view of the trade itself. If you would short, give the size, a stop-loss \
price and the loss at it, take-profit levels and timing in the investor's currency ({currency}). Name the strongest \
argument against your own call and specific triggers that would change your mind. No web search: use the brief."""

MODES = {
    "buy": {"researchers": RESEARCHERS, "broker": BROKER, "schema": BROKER_SCHEMA,
            "rubric": SCORE_RUBRIC.format(risk_fit=BUY_RISK, hold_dealbreaker="", bands=BUY_BANDS),
            "order": ["Buy", "Buy gradually", "Wait", "Avoid"], "split": "No clear call: wait"},
    "hold": {"researchers": HOLD_RESEARCHERS, "broker": HOLD_BROKER, "schema": HOLD_BROKER_SCHEMA,
             "rubric": SCORE_RUBRIC.format(risk_fit=HOLD_RISK, hold_dealbreaker=", or the original reason to own it is broken",
                                           bands=HOLD_BANDS.format(keep="Hold")),
             "order": ["Add", "Hold", "Trim", "Sell"], "split": "No clear call: hold"},
    "short": {"researchers": SHORT_RESEARCHERS, "broker": SHORT_BROKER, "schema": SHORT_BROKER_SCHEMA, "rubric": SHORT_RUBRIC,
              "order": ["Short", "Short a small amount", "Don't short"], "split": "No clear call: don't short"},
}


def steps(mode="buy"):
    rs = MODES[mode]["researchers"]
    side = {"hold": ("Keep team", "Sell team"), "short": ("Against team", "Short team")}.get(mode, ("Bull team", "Bear team"))
    return ([("data", "Collecting the data")]
            + [(k, f"{v[0]} researching") for k, v in rs.items()] + [("neutral", "Neutral analyst researching")]
            + [("rebut_bull", f"{side[0]} answering the {side[1].lower()}"), ("rebut_bear", f"{side[1]} answering the {side[0].lower()}"),
               ("factcheck", "Fact-checking and writing the brief")]
            + [(f"broker_{k}", f"{v[0]} deciding") for k, v in BROKERS.items()] + [("vote", "Counting the votes")])


STEPS = ([("data", "Collecting the data")]
         + [(k, f"{v[0]} researching") for k, v in RESEARCHERS.items()] + [("neutral", "Neutral analyst researching")]
         + [("rebut_bull", "Bull team answering the bears"), ("rebut_bear", "Bear team answering the bulls"),
            ("factcheck", "Fact-checking and writing the brief")]
         + [(f"broker_{k}", f"{v[0]} deciding") for k, v in BROKERS.items()] + [("vote", "Counting the votes")])


# ---------- jobs ----------
_jobs: dict = {}
_running: dict = {}  # cache key -> job id, so the same request isn't run twice at once
_guard = threading.Lock()


def _key(symbol, p, pf=None):
    # holdings rounded to 5%, so a cached analysis is redone only if the portfolio has changed noticeably
    sig = sorted((h["symbol"], round(h["weight"] / 5)) for h in pf["positions"]) if pf else None
    mode = p.get("mode", "buy")
    raw = json.dumps([symbol, p["amount"], p["currency"], p["horizon"], p["drop"], sig] + ([mode] if mode != "buy" else [])
                     + [p.get("research_model", RESEARCH_MODEL), p.get("broker_model", BROKER_MODEL)]
                     + (["lump_sum"] if p.get("lump_sum") else [])
                     + ([p["outlook"]] if p.get("outlook") else []))
    return f"{mode + '-' if mode != 'buy' else ''}{symbol}-{hashlib.sha1(raw.encode()).hexdigest()[:10]}"


def start(symbol: str, params: dict, stock: dict, refresh: bool = False, pf=None, sector_of=None) -> dict:
    """Returns a cached analysis if there's a fresh one, otherwise starts a job and returns its id.
    pf: the Trading 212 portfolio (or None); sector_of: symbol -> sector/category, used to describe it."""
    DEEP_DIR.mkdir(parents=True, exist_ok=True)
    key = _key(symbol, params, pf)
    path = DEEP_DIR / f"{key}.json"
    if not refresh and path.exists() and time.time() - path.stat().st_mtime < CACHE_HOURS * 3600:
        return {"status": "done", "result": json.loads(path.read_text()), "cached": True}
    with _guard:
        if key in _running and _jobs[_running[key]]["status"] == "running":
            return job(_running[key])
        jid = uuid.uuid4().hex[:12]
        _jobs[jid] = {"id": jid, "symbol": symbol, "status": "running", "started": time.time(),
                      "steps": [{"id": i, "label": l, "status": "pending"} for i, l in steps(params.get("mode", "buy"))], "error": None}
        _running[key] = jid
    threading.Thread(target=_run, args=(jid, symbol, params, stock, path, pf, sector_of), daemon=True).start()
    return job(jid)


def job(jid: str) -> dict | None:
    j = _jobs.get(jid)
    if not j:
        return None
    return {**j, "elapsed": round(time.time() - j["started"])}


def _step(jid, sid, status, **extra):
    for s in _jobs[jid]["steps"]:
        if s["id"] == sid:
            s.update(status=status, **extra)


def _call(jid, sid, prompt, schema, system, tools, model, timeout=1200):
    """Run one agent, recording progress and usage. Returns None if it fails (the team carries on)."""
    _step(jid, sid, "running", t0=time.time())
    meta = {}
    try:
        out = ai._claude(prompt, schema, system, tools=tools, model=model, timeout=timeout, meta=meta)
        _step(jid, sid, "done", **meta)
        return out
    except ai.AIUnavailable as e:
        _step(jid, sid, "failed", error=str(e), seconds=round(time.time() - _step_t0(jid, sid)))
        return None


def _step_t0(jid, sid):
    return next(s.get("t0", time.time()) for s in _jobs[jid]["steps"] if s["id"] == sid)


_TARGET_NEWS = re.compile(r"price target|\btarget (to|of|at|from)\b|(lifts|raises|cuts|lowers|boosts|trims|sets|hikes) (its |the )?(price )?target", re.I)


def _no_price_targets(stock):
    """Analyst PRICE targets are left out on purpose (they're often far off). Ratings and earnings estimates stay."""
    s = dict(stock)
    if isinstance(s.get("analysts"), dict):
        s["analysts"] = {k: v for k, v in s["analysts"].items() if not k.startswith("target")}
    if isinstance(s.get("analyst_detail"), dict):
        ad = {k: v for k, v in s["analyst_detail"].items() if k not in ("price_targets", "target_check")}
        ad["recent_rating_changes"] = [{k: v for k, v in c.items() if "pricetarget" not in k.lower()}
                                       for c in ad.get("recent_rating_changes") or []]
        s["analyst_detail"] = ad
    s["news"] = [n for n in s.get("news") or [] if not _TARGET_NEWS.search(f"{n.get('title')} {n.get('summary')}")]
    return s


def _broker_numbers(stock, pack):
    """The figures brokers see directly, besides the fact-checked brief: no analyst price targets, plus the valuation scan."""
    clean = _no_price_targets(stock)
    nums = {k: clean.get(k) for k in ("price", "valuation", "technicals", "analysts")}
    scan = json.loads(pack).get("valuation_scan")
    return {**nums, "valuation_scan": scan} if scan else nums


def _fact_pack(stock):
    pack = {k: v for k, v in _no_price_targets(stock).items() if k not in ("fetched_at", "reddit")}
    if not stock.get("is_fund"):
        price = (stock.get("price") or {}).get("currentPrice") or (stock.get("price") or {}).get("regularMarketPrice")
        scan = _safe(value.for_stock, stock["symbol"], price)
        if scan:
            pack["valuation_scan"] = scan
        pts = _safe(value.review_points, stock["symbol"])
        if pts:
            pack["earlier_screen_points_to_check"] = pts
    ov = ai.CACHE_DIR / f"{stock['symbol']}-overview.json"
    if ov.exists():  # today's AI overview, if there is one, as extra context
        o = json.loads(ov.read_text())
        pack["ai_overview_excerpt"] = {k: o.get(k) for k in ("bottom_line", "price_drivers", "outlook", "upcoming_catalysts")}
    return json.dumps(pack, default=str, separators=(",", ":"))


def _j(x):
    return json.dumps(x, separators=(",", ":"))


def _fx(frm, to):
    if frm == to:
        return 1.0
    try:
        import yfinance as yf
        return yf.Ticker(f"{frm}{to}=X").fast_info["last_price"] or None
    except Exception:
        return None


def portfolio_context(pf, symbol, sector_of=None):
    """A compact picture of what the investor owns, for the brokers."""
    pos = pf["positions"]
    sectors = {}
    if sector_of:
        with ThreadPoolExecutor(5) as ex:
            sectors = dict(zip([h["symbol"] for h in pos], ex.map(lambda h: _safe(sector_of, h["symbol"]), pos)))
    mine = [h for h in pos if h["symbol"] == symbol]
    expo = next((e for e in pf.get("exposure", []) if e["symbol"] == symbol), None)
    acct = pf["account"]
    return {
        "currency": pf["currency"], "total_value": round(acct.get("totalValue") or 0),
        "cash_available": round((acct.get("cash") or {}).get("availableToTrade") or 0),
        "etf_share_pct": round(sum(h["weight"] for h in pos if h["type"] == "ETF"), 1),
        "holdings": [{"symbol": h["symbol"], "name": h["name"], "type": h["type"], "sector": sectors.get(h["symbol"]),
                      "weight_pct": round(h["weight"], 1), "gain_loss_pct": h["pl_pct"] and round(h["pl_pct"], 1)} for h in pos],
        "already_own_this": {"weight_pct": round(sum(h["weight"] for h in mine), 1), "value": round(sum(h["value"] for h in mine)),
                             "avg_price_paid": mine[0]["avg_price"], "gain_loss_pct": mine[0]["pl_pct"] and round(mine[0]["pl_pct"], 1)} if mine else None,
        "this_stock_inside_their_etfs_pct": round(expo["via_funds"] / max(acct.get("totalValue") or 1, 1) * 100, 2) if expo else 0,
        "real_exposure_top": [{"symbol": e["symbol"], "pct": round(e["pct"], 1)} for e in pf.get("exposure", [])[:8]],
    }


def _safe(fn, *a):
    try:
        return fn(*a)
    except Exception:
        return None


def _weight_after(ctx, amount, fx):
    """This stock's share of the portfolio after the suggested buy (direct + inside ETFs)."""
    if not ctx or fx is None:
        return None
    add = (amount or 0) * fx
    total = ctx["total_value"] + max(add - ctx["cash_available"], 0)  # buying from cash doesn't grow the account
    now = (ctx["already_own_this"] or {}).get("value", 0) + ctx["this_stock_inside_their_etfs_pct"] / 100 * ctx["total_value"]
    return round((now + add) / total * 100, 1) if total else None


def _run(jid, symbol, p, stock, path, pf=None, sector_of=None):
    try:
        _step(jid, "data", "running")
        name = (stock.get("overview") or {}).get("longName", symbol)
        price = (stock.get("price") or {}).get("currentPrice") or (stock.get("price") or {}).get("regularMarketPrice")
        horizon = ("long-term hold (years)" if p["horizon"] == "long" else "short-term trade (weeks to a few months)")
        mode = p.get("mode", "buy")
        M = MODES[mode]
        if mode == "hold":
            task = "a review of a stock the investor ALREADY OWNS, to decide whether to keep it, add to it, trim it or sell it"
            investor = f"already owns this stock (position below); {horizon}; would be uncomfortable with a fall bigger than about {p['drop']}% in their portfolio"
        elif mode == "short":
            task = "an in-depth analysis of whether to SHORT one stock (bet on its price falling)"
            investor = (f"thinking of shorting about {p['currency']} {p['amount']:,.0f} worth; {horizon}; would be uncomfortable "
                        f"with a loss bigger than about {p['drop']}% of that amount")
        else:
            task = "an in-depth analysis of one stock"
            investor = f"thinking of investing {p['currency']} {p['amount']:,.0f}; {horizon}; would be uncomfortable with a fall bigger than about {p['drop']}%"
            if p.get("lump_sum"):
                investor += ("; will invest the WHOLE amount in one go now and will NOT buy in parts or on dips, so judge whether "
                             "today is a good entry: if the timing is poor (stretched price, a big event just ahead, a falling "
                             "trend), score price lower and say so, rather than suggesting buying gradually")
        system = BASE.format(today=date.today().isoformat(), task=task, investor=investor)
        ctx = _safe(portfolio_context, pf, symbol, sector_of) if pf else None
        if mode == "hold" and not (ctx and ctx["already_own_this"]):
            raise RuntimeError("This stock isn't in your Trading 212 portfolio, so there's no holding to review.")
        fx = _fx(p["currency"], ctx["currency"]) if ctx else None
        broker_extra = PORTFOLIO.format(currency=ctx["currency"], context=_j(ctx)) if ctx else ""
        pack = _fact_pack(stock)
        head = f"Stock: {name} ({symbol}). Current price: ${price}.\n\nFact pack (JSON):\n{pack}"
        outlook = (f"\n\nLong-range outlook for the industry and this company (researched separately today; opinion plus "
                   f"sourced facts, so challenge it and check what you rely on):\n{_j(p['outlook'])}") if p.get("outlook") else ""
        head += outlook
        if mode == "hold":  # everyone needs the position, not only the brokers
            head += f"\n\nThe investor's position and portfolio (values in {ctx['currency']}):\n{_j(ctx)}"
            news = _daily_news(symbol)
            if news:
                head += ("\n\nRecent news collected by the dashboard's daily news gatherer (facts with sources; check "
                         f"anything you rely on, and search for newer news yourself):\n{_j(news)}")
        rm = p.get("research_model", RESEARCH_MODEL)
        _step(jid, "data", "done")

        # 2. research, all five at once
        with ThreadPoolExecutor(5) as ex:
            futs = {k: ex.submit(_call, jid, k, head, ADVOCATE_SCHEMA,
                                 system + ADVOCATE.format(name=n, brief=b), WEB, rm)
                    for k, (n, b) in M["researchers"].items()}
            futs["neutral"] = ex.submit(_call, jid, "neutral", head, NEUTRAL_SCHEMA,
                                        system + NEUTRAL + {"hold": HOLD_NEUTRAL, "short": SHORT_NEUTRAL}.get(mode, ""), WEB, rm)
            research = {k: f.result() for k, f in futs.items()}
        bulls = {k: research[k] for k in ("bull_a", "bull_b") if research[k]}
        bears = {k: research[k] for k in ("bear_a", "bear_b") if research[k]}
        if not bulls or not bears:
            raise RuntimeError("Not enough researchers finished to make a fair case for both sides.")

        # 3. debate
        def rebut(side, own, other):
            prompt = (f"Stock: {name} ({symbol}), price ${price}.\n\nYour side's cases:\n{_j(own)}\n\n"
                      f"The other side's cases:\n{_j(other)}")
            return _call(jid, f"rebut_{side}", prompt, REBUTTAL_SCHEMA, system + REBUTTAL.format(side=side),
                         "", rm, timeout=900)
        with ThreadPoolExecutor(2) as ex:
            fb, fr = ex.submit(rebut, "bull", bulls, bears), ex.submit(rebut, "bear", bears, bulls)
            debate = {"bull_reply": fb.result(), "bear_reply": fr.result()}

        # 4. fact-check
        fc_prompt = (f"{head}\n\nResearch reports:\n{_j({k: v for k, v in research.items() if v})}\n\n"
                     f"Debate replies:\n{_j(debate)}")
        brief = _call(jid, "factcheck", fc_prompt, FACTCHECK_SCHEMA, system + FACTCHECK, WEB, rm)

        # 5. brokers, independently
        key_numbers = _broker_numbers(stock, pack)
        neutral_short = research["neutral"] and {k: research["neutral"][k] for k in
                                                 ("fair_value", "scenarios_12m", "realistic_worst_fall_pct", "timing")}
        if brief:
            material = f"Fact-checked brief:\n{_j(brief)}"
        else:  # fact-checker failed: fall back to the raw cases
            material = f"Research cases (not fact-checked):\n{_j(bulls | bears)}\n\nDebate:\n{_j(debate)}"
        b_prompt = (f"Stock: {name} ({symbol}), price ${price}.\n\n{material}\n\n"
                    f"Neutral analyst's numbers:\n{_j(neutral_short)}\n\nKey figures:\n{json.dumps(key_numbers, default=str)}{outlook}")
        with ThreadPoolExecutor(3) as ex:
            bf = {k: ex.submit(_call, jid, f"broker_{k}", b_prompt, M["schema"],
                               system + M["broker"].format(style=st, currency=ctx["currency"] if ctx else p["currency"], rubric=M["rubric"]) + broker_extra,
                               "", p.get("broker_model", BROKER_MODEL), 900)
                  for k, (_, st) in BROKERS.items()}
            brokers = {k: f.result() for k, f in bf.items()}
        votes = {k: v for k, v in brokers.items() if v}
        for v in votes.values():
            v["verdict"] = verdict_from_scores(mode, v["scores"])
        if mode == "buy":
            for v in votes.values():
                v["weight_after_pct"] = _weight_after(ctx, v.get("suggested_amount"), fx)
        if not votes:
            raise RuntimeError("None of the senior brokers finished.")

        # 6. vote
        _step(jid, "vote", "running")
        result = {
            "symbol": symbol, "name": name, "price": price, "params": p, "portfolio": ctx, "mode": mode,
            "verdict": _tally(votes, M["order"], M["split"]), "brokers": {k: {**v, "style": BROKERS[k][0]} for k, v in brokers.items() if v},
            "brief": brief, "research": research, "debate": debate,
            "usage": _usage(jid), "models": {"research": rm, "brokers": p.get("broker_model", BROKER_MODEL)},
            "generated_at": datetime.now().astimezone().isoformat(timespec="seconds"),
        }
        path.write_text(json.dumps(result))
        if mode == "buy":  # the track record is for buy calls only
            _remember(result, path.name)
        _step(jid, "vote", "done")
        _jobs[jid].update(status="done", result=result)
    except Exception as e:  # noqa: BLE001 - report any failure to the page
        _jobs[jid].update(status="failed", error=str(e))


def _tally(votes, order=MODES["buy"]["order"], split="No clear call: wait"):
    counts = {v: 0 for v in order}
    for b in votes.values():
        counts[b["verdict"]] += 1
    top = max(order, key=lambda v: counts[v])
    n = len(votes)
    if counts[top] * 2 > n:
        call, strength = top, ("unanimous" if counts[top] == n else "majority")
    else:
        call, strength = split, "split"
    dissent = [k for k, b in votes.items() if b["verdict"] != call]
    return {"call": call, "strength": strength, "score": f"{counts[top]}–{n - counts[top]}" if strength != "split" else "split",
            "counts": {k: c for k, c in counts.items() if c}, "dissent": dissent, "of": n}


def _usage(jid):
    steps = [s for s in _jobs[jid]["steps"] if "cost_usd" in s]
    return {"cost_usd": round(sum(s["cost_usd"] for s in steps), 2),
            "output_tokens": sum(s["output_tokens"] for s in steps),
            "input_tokens": sum(s["input_tokens"] for s in steps),
            "searches": sum(s["searches"] for s in steps),
            "seconds": round(time.time() - _jobs[jid]["started"]),
            "agents": len(steps)}


# ---------- track record ----------
def _remember(r, file):
    with _guard:  # New stocks runs two analyses at once
        _append_history(r, file)


def _append_history(r, file):
    hist = json.loads(HISTORY.read_text()) if HISTORY.exists() else []
    hist.append({"symbol": r["symbol"], "name": r["name"], "date": r["generated_at"], "price": r["price"],
                 "call": r["verdict"]["call"], "score": r["verdict"]["score"],
                 "amount": r["params"]["amount"], "currency": r["params"]["currency"],
                 "horizon": r["params"]["horizon"], "file": file})
    HISTORY.write_text(json.dumps(hist))


def history():
    return json.loads(HISTORY.read_text()) if HISTORY.exists() else []


def latest_review(symbol: str):
    """The newest holding review of this stock, or None."""
    files = sorted(DEEP_DIR.glob(f"hold-{symbol}-*.json"), key=lambda f: f.stat().st_mtime) if DEEP_DIR.exists() else []
    return json.loads(files[-1].read_text()) if files else None


def reviews():
    """Latest holding review per stock: call, score and date (for the portfolio page)."""
    out = {}
    for f in sorted(DEEP_DIR.glob("hold-*.json"), key=lambda f: f.stat().st_mtime) if DEEP_DIR.exists() else []:
        r = json.loads(f.read_text())
        out[r["symbol"]] = {"call": r["verdict"]["call"], "score": r["verdict"]["score"], "date": r["generated_at"]}
    return out


def _daily_news(symbol):
    """The latest daily check's news pack only: facts, not the daily judge's opinion, so the review stays independent."""
    import daily  # here, not at the top: daily imports this module
    e = next((e for e in daily.history(symbol) if e.get("news")), None)
    return e and {"collected": e["date"], **{k: e["news"].get(k) for k in ("items", "price_action", "upcoming")}}


def _prior_review(symbol):
    """A short version of the last holding review, or else the overnight audit, for context."""
    r = latest_review(symbol)
    if r:
        return {"date": r["generated_at"], "call": r["verdict"]["call"],
                "brokers": {k: {x: b.get(x) for x in ("verdict", "headline", "target_weight_pct", "plan")} for k, b in r["brokers"].items()}}
    audit = Path(__file__).parent / "results" / "audit" / f"{symbol}.json"
    if audit.exists():
        a = json.loads(audit.read_text())
        return {"date": "2026-12-18 overnight portfolio audit", "verdict": a.get("raw_call"),
                "risk_manager_action": a.get("risk_manager_action"), "early_warning_triggers": a.get("early_warning_triggers")}
    return None


def saved(file: str):
    path = DEEP_DIR / Path(file).name  # name only: no reading outside the folder
    return json.loads(path.read_text()) if path.exists() else None
