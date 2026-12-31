# Product

<!-- impeccable:product-schema 1 -->

## Platform

web

## Users

One person: a beginner investor based in Australia who buys mostly US stocks and ETFs on a Trading 212 Invest account (shares only, no CFDs), holding for the long term with a little short-term experimenting. They use it on their Mac in two ways: a quick daily check (portfolio value, today's move, the daily check verdicts) and longer research sessions (reading AI overviews, running holding reviews and deep analyses before deciding to buy, trim or sell). Phone use is secondary and goes through push alerts (ntfy), not the dashboard.

## Product Purpose

A private, local stock dashboard: look up any stock or ETF and see everything about it, with a plain-English summary on top and full details underneath; see the live Trading 212 portfolio; and get Claude agent teams' opinions on whether to buy, keep, trim or sell. Success is the investor understanding a stock or their portfolio quickly and making calmer, better-informed decisions.

## Positioning

It joins three things no single retail app does together: their own live Trading 212 holdings (read-only), official SEC figures cross-checked against Yahoo, and teams of Claude agents (bull, bear, neutral, fact-checker, brokers) that argue a case and give a verdict tied to their actual portfolio, with a daily check on each holding that alerts their phone when the call turns to Trim or Sell.

## Operating Context

- Runs locally at http://localhost:8000 (FastAPI + one static `static/index.html`, vanilla JS, lightweight-charts). Background launchd jobs: phone alerts every 5 minutes, the daily check at 7 AM.
- Data: Yahoo Finance (delayed about 15 minutes), SEC EDGAR, Trading 212 public API (read-only key), Claude Code headless for every AI feature (counts against the user's Claude plan).
- Pages, all reachable from the side rail (a bottom bar on phones), which also lists every holding with today's move: portfolio (opens first; live every 5 seconds: total, value over time against money put in, what moved it today, holdings with both verdict columns, alerts, check-up, look-through exposure, income); stock page (price and chart with the owner's average cost, their holding, every saved verdict side by side, then tabs: Summary, Verdicts, Numbers, Analysts, News and filings, About); S&P 500 (every stock with price, fair value, alert price and hover reasons); New stocks; Past calls (track record of past analyses); the Ask panel on every page (questions about the account's history, with sums done in code). Search accepts typos and opens with "/".

## Capabilities and Constraints

- Read-only: the app never trades or moves money.
- Everything AI is opinion, not financial advice; the page says so once, not everywhere.
- No tax features: no agent gives tax advice.
- Values are in AUD for the portfolio, the listing currency for prices.

## Brand Commitments

- Keep the hover (or tap) explanations on metric labels.
- Keep the good / okay / bad colouring of metric values and verdicts.
- Must not feel: flashy (gradients, glow, big icons, emoji, decoration), hard to read (small, low-contrast or jumpy numbers), or like a corporate bank website.
- The user wants less explanatory copy: a section does not need a paragraph saying what it is or how many agents it uses.

## Evidence on Hand

Real data only: the user's live Trading 212 account, Yahoo and SEC figures, saved AI results under `cache/ai/`. No testimonials, users or claims exist; none may be invented.

## Product Principles

1. Numbers first: the figures the user acts on are the most legible thing on the page.
2. Summary, then detail: the verdict or one-liner is visible, the long reasoning folds away until asked for.
3. Say it once: no repeated disclaimers or self-description.
4. Honest about uncertainty: sources, data quality and dissent stay visible, not buried.
5. Calm under movement: live updates and red days should not feel alarming.
