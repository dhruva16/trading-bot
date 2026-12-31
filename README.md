# Stock Dashboard

Type a US stock or ETF ticker and get:

- **The simple version**: a plain-English summary from Claude, four quick ratings (business health,
  valuation, momentum, mood), reasons it could do well, risks, what could move the price, and what
  matters for long-term holders vs short-term traders.
- **Full details** underneath: price chart, trend stats, valuation, financials, analyst ratings and
  price targets, earnings forecasts, dividends, ownership and short interest, upcoming events, news,
  Reddit posts, insider trades, and official SEC filings.
- **Explanations everywhere**: hover (or tap on a phone) any underlined label to see what it means
  and what's good or bad. Hover any number to see whether it looks good, okay or a concern, and why.
  Numbers are coloured green / amber / red, and each section header counts them. The rules live in
  `static/metrics.js`; they're general rules of thumb for large US companies.

It's information to help you decide, not advice, and it doesn't predict prices.

## Run it

```bash
cd stock-dashboard
.venv/bin/uvicorn app:app --port 8000
```

Then open http://localhost:8000. To set it up on a new machine, run
`python3 -m venv .venv && .venv/bin/pip install -r requirements.txt` first.

## AI overview

Every stock you look up gets an AI overview at the top: what the company is, how it makes money,
how it's been doing, what has moved the price recently (with links to the news), what to expect
(three scenarios), risks, upcoming events, and a bottom line.

It runs through **Claude Code** on this Mac (`claude -p`), using your existing Claude login:
no API key and no extra bill. It counts towards your Claude plan's usage limits. Claude
searches the web for recent news, so a new overview takes about 30-90 seconds. It's then saved
in `cache/ai/` for 12 hours, so looking the stock up again is instant and free. Use "Refresh" on
the overview to force a new one.

The default model is Sonnet. To change it, set `AI_MODEL=opus` (or `haiku`) in `.env`.

## In-depth "should I buy?" analysis

Press **Deep analysis** on any stock and answer three questions: how much, long-term or short-term,
and how big a fall you could stomach. A team of Claude agents then works through it:

1. **Research** (in parallel, each with web search): Bull A (the business), Bull B (the price),
   Bear A (what could break the business), Bear B (why the price or timing is wrong), and a neutral
   analyst (fair value, scenarios, realistic worst fall, entry zone).
2. **Debate**: the bull team answers the bears and the bear team answers the bulls.
3. **Fact-check**: weak or unsupported claims are struck out; it writes a neutral fact sheet and a
   short brief.
4. **Three senior brokers** (quality investor, value investor, risk manager) decide independently
   from the brief, then vote. 3-0 or 2-1 gives the verdict; a three-way split gives "No clear call: wait".

If Trading 212 is connected, the brokers also see your portfolio (holdings, sectors, cash, what
your ETFs hold) and judge how the buy fits: whether you already own it, whether it doubles down on
a bet you already have, and its share of your portfolio afterwards. Untick the box on the form to
judge the stock on its own.

It takes about 3-6 minutes and is saved for 24 hours per stock, set of answers and portfolio mix. Each verdict is
saved with the price on the day, and the Past calls page shows how they have done. The bottom of
each result shows how much usage it took.

Models: every agent runs on Opus.
Change them in `.env` with `DEEP_RESEARCH_MODEL=` and `DEEP_BROKER_MODEL=` (`haiku`, `sonnet` or
`opus`). All-Opus uses about 2x as much of the plan as Sonnet researchers with Opus brokers.

## S&P 500 page

**S&P 500** in the side menu lists every stock in the index with its price, fair value, phone-alert price, rating and score (`screen.py`).
Hover or tap the question mark for the reasons. AI-reviewed stocks show a checked range and have a phone alert; for the rest, `~` marks
the formula's rough estimate and there is no alert. The Ask chat can use the same data.

## Ask about your account

**Ask** in the top bar opens a chat about your Trading 212 history: what you put in, bought, sold and earned over any period, how
a holding or a stock's price did, and what the dashboard's saved calls say. On a stock page, "this stock" works too.

- `ledger.py` reads every trade, deposit, fee and dividend (read-only) and does all the sums in code.
- `chat.py` lets Claude (Sonnet) ask for the figures it needs, up to 3 times, then write the answer. It can search the web for why a
  price moved. It can't trade, and it gives no buy or sell call of its own.
- An answer takes about 5 to 45 seconds. Your account figures go to Claude with each question; the account number doesn't. The
  conversation is kept in your browser until you press Clear.

## Trading 212 portfolio

The Portfolio page (it opens first) reads your Trading 212 Invest account through its official
Public API. It is **read-only**: the dashboard only ever sends GET requests.

1. In Trading 212: Settings > API (Beta) > Generate API key. Give it the read permissions
   (Account data, Portfolio, History and its sub-items, Metadata, Orders: read). **Leave
   "Orders: execute" and "Pies: write" off.** IP restriction can stay unrestricted if you move
   between networks; the read-only permissions are what keep it safe.
2. Put the key and secret in `.env` as `T212_API_KEY=` and `T212_API_SECRET=`, then restart.

The page shows your value over time against the money you put in (`/api/portfolio/history`, worked out in `ledger.py` from your orders and daily closes), what moved it today, gains and losses (in your account currency, including currency moves),
a check-up (concentration, ETF vs single stocks, duplicate funds), "what you really own" (your ETFs'
top holdings added to your direct shares), deposits, dividends and real return, and alerts:
moves well beyond the market, earnings within 2 weeks, analyst up/downgrades and big target
changes, new SEC filings, large insider sales and fresh headlines. Stock pages for anything you own
show a "You own this" bar.

## Turn on Reddit

1. Go to reddit.com/prefs/apps and choose "create app", type **script** (any redirect URL works,
   e.g. http://localhost).
2. Put the ID (under the app name) and the secret into `.env` as `REDDIT_CLIENT_ID` and
   `REDDIT_CLIENT_SECRET`. Restart.

It searches r/stocks, r/investing, r/wallstreetbets, r/StockMarket and r/ValueInvesting for the
last month.

## Review my holding (keep, trim or sell?)

It runs on one holding at a time, which you choose: the picker above the portfolio's Holdings table, the "Team review" column, the "Run the full team review" button on a stock's daily check card (for example after a Trim call), or "Review my holding" on any stock you own. It uses the same 9-agent team as the deep analysis, focused on the shares you already hold:
- **Keep A and Keep B** argue for keeping it: the business, and the upside left in the price.
- **Sell A and Trim B** argue for selling or trimming: what's breaking, and whether the position is too big or too expensive.
- **A neutral analyst** gives fair value, scenarios and a buy-back price range.
- **Debate and fact-check**, as in the deep analysis.
- **Three Opus brokers** (quality, value, risk) each say Add, Hold, Trim or Sell. Each gives a target weight, how much to sell or add in A$, a staged plan, what to look out for while selling, where the money could go, and whether and at what price they'd buy back.

The team also gets the latest daily check's news pack (sourced facts only, not the daily judge's call), so it's an independent second opinion. No agent gives tax advice. It takes 5-8 minutes and about US$2-3 of your Claude plan. Reviews are saved in `cache/ai/deep/hold-*.json`, and the newest one becomes the standing plan the daily check measures against.

## How the brokers decide

Every verdict-giving agent (the 3 brokers in Should I buy? and Holding review, and the daily check judge) first scores the stock 1-10 on **business**, **price** and **risk fit**, and can flag a **dealbreaker**. Code then turns the scores into the call with fixed bands (`verdict_from_scores` in `deep.py`), so the same scores always give the same verdict, and Wait, Avoid, Trim and Sell are reachable on the numbers rather than by tone. Every point must rest on a figure or a dated, sourced fact; adjectives like "strong moat" don't count. The scores show under each call on the page.

The old prompts are kept in `results/prompt_test/old/`; `results/prompt_test/run_test.py` compares old and new on 2 strong and 2 weak stocks and writes `REPORT.md`.

## Daily check

Every morning from 7 AM (`~/Library/LaunchAgents/com.stockdashboard.daily.plist`), `daily.py` checks each holding with four Sonnet agents:
1. **A news gatherer** searches the web once for what's new since the last check, with sources.
2. **A bull and a bear** argue from that same news pack.
3. **A judge** decides Keep, Add, Trim or Sell, and whether the reason to own it is intact, weakening or broken. It is given its recent calls and the standing plan (the latest holding review, or the overnight audit), and it changes its call only on new evidence.

**If the Mac is off or asleep at 7:** the job tries every hour (and right after you log in). Each try checks only the holdings not yet checked that day, so a missed or half-finished run (for example after hitting the Claude usage limit) catches up at the next hourly try, and a finished day costs nothing.

- **Which holdings:** single stocks worth A$400 or more daily. ETFs and smaller holdings weekly. Rheinmetall never (`SKIP` in `daily.py`).
- **Quiet days:** a daily stock that moved less than 3% and has had no major news since its last full check gets a "no change" entry without calling Claude, for up to 6 days. The hourly phone-alert filter decides what counts as major. If it finds something later that day, the next hourly try does the full check.
- **Alerts:** when the judge newly says Trim or Sell (or moves from Trim to Sell), your phone gets an alert.
- **Where it shows:** the "Daily check" column on the portfolio page, and a card with the news, both cases and the history on each stock's page.
- **Cost:** about US$0.40 per full check, roughly US$1-2 a day at API prices, counted against your Claude plan. A usage-limit error stops the run cleanly.
- **Run one now:** `.venv/bin/python daily.py NVDA --force`
- **Log:** `cache/notify.log` (lines starting "daily"). Startup errors go to `~/Library/Logs/stockdashboard-daily.log`.

## New stocks (find stocks, build a pie)

The **New stocks** page looks for stocks outside what you already own.

- **Industries:** 17 industries, each with a bar showing how closely it has moved with your portfolio. The bar is for you only: the agents never see it or your holdings, and judge each stock on its own. This is the correlation of weekly returns over 2 years, measured against an ETF for that industry. Hover a row to see how far the industry typically moved when your portfolio fell 10%. It's approximate. Industries under 50% are ticked by default.
- **Find stocks** runs three steps:
  1. Code scores every S&P 1500 stock (S&P 500, MidCap 400 and SmallCap 600) in the ticked industries: companies worth US$2B+ with 4+ analysts that Trading 212 offers. Scores are 25% analyst rating, 15% upside to target, 25% quality, 20% valuation and 15% size (a gentle tilt towards established companies).
  2. Haiku notes the top ~25 and picks 6–8 finalists.
  3. Each finalist gets the full **Should I buy?** analysis (2 bulls, 2 bears, a neutral analyst, a debate, a fact-check and 3 brokers), with everything on Sonnet and without your portfolio. Two run at a time, so a run takes about 10–15 minutes and roughly US$10–15 of your Claude plan. An analysis saved in the last 24 hours is reused. Each one also lands on the Past calls page, and "Full analysis" opens it.
- **Build a pie** (or **Split into a pie** after Find stocks) then gives the finalists with a unanimous 3–0 Buy ("Buy" or "Buy gradually" from all three brokers) to three Opus brokers (Value, Growth, Risk). They compare them side by side, may leave one out, and each propose a split for your amount. The page shows the consensus: picks at least two brokers chose, with their percentages averaged and no slice under A$150. If no finalist gets a 3–0 Buy there is no pie; if only one does, it gets 100%. The page also shows before and after figures: your tech and AI share, your largest holding, and how much the pie moves with your portfolio.
- **Include ETFs** adds the industry ETFs plus broad ones (VXUS, VEA, RSP, SCHD, IJR).
- **Placing it:** the app never places orders. You build the pie in Trading 212 yourself.
- **Saving:** the last run of each kind is saved and shown when you come back.

## Phone alerts

Alerts arrive through the free **ntfy** app (iPhone or Android). In the app, subscribe to the topic in `.env` (`NTFY_TOPIC`), on the default server ntfy.sh. Anyone who knows the topic name can read the alerts, so keep it private. Alerts contain tickers and percentages, never money amounts.

A background job (`~/Library/LaunchAgents/com.stockdashboard.notify.plist`) runs `notify.py` every 5 minutes while the Mac is awake, whether or not the dashboard is open. It sends:

| Alert | When | Sound |
|---|---|---|
| Portfolio below its high | 10%, then 15, 20 and 25% (tracked from when alerts were turned on; deposits don't count) | Urgent, also at night |
| A stock you own falls | 7% in a day, again at 12% (ETFs: 4% and 8%) | High |
| Watchlist price | ANT below $110, $100 or $83 | High |
| Results coming | 7 days before each holding's earnings date | Normal |
| Analyst downgrade | Any downgrade, or a price-target cut of 10% or more | Normal |
| Major news | Checked hourly. Claude Haiku picks only headlines that could change the investment case (uses a little of your Claude plan) | Normal |
| Order filled or cancelled | On Trading 212 | Normal |
| Morning summary | Once a day from 8 AM, or as soon as the Mac is on after that: the last session's move, biggest movers, the week ahead | Quiet |

Between 10 PM and 7 AM, everything except portfolio-drop alerts arrives silently. Change the thresholds at the top of `notify.py`.

- Send a test: `.venv/bin/python notify.py --test`
- See what it would send without sending: `.venv/bin/python notify.py --dry`
- Log: `cache/notify.log` (startup errors: `~/Library/Logs/stockdashboard-notify.log`)
- Stop the job: `launchctl bootout gui/$(id -u)/com.stockdashboard.notify`
- Start it again: `launchctl bootstrap gui/$(id -u) ~/Library/LaunchAgents/com.stockdashboard.notify.plist`

If the project folder moves, the job's paths in the plist need updating.

## Use it on your phone

Run the server with `--host 0.0.0.0` and open `http://<your-mac's-IP>:8000` on your phone while on
the same Wi-Fi. For access from anywhere, install Tailscale on both devices (free) and use the
Mac's Tailscale address. In Safari, Share → Add to Home Screen makes it feel like an app.

## Where the data comes from

| Data | Source |
|---|---|
| Prices, chart, fundamentals, analysts, news, insiders | Yahoo Finance via `yfinance` (unofficial, free, can be ~15 min delayed) |
| Filings, official annual revenue/profit/EPS (cross-checks Yahoo) | SEC EDGAR (official) |
| Social posts | Reddit official API (optional) |
| AI overview | Claude Code (your Claude login) + web search (prefers company releases, SEC filings and major outlets; each source is labelled) |

X (Twitter) isn't included: its API is paid only, and scraping it breaks its rules and gets blocked.

## Files

- `data.py`: fetches and tidies all the data
- `ai.py`: the Claude prompt, the shape of the overview, and the disk cache
- `portfolio.py`: the read-only Trading 212 connection, check-up and alerts
- `daily.py`: the daily holdings check (news gatherer, bull, bear, judge)
- `notify.py`: phone alerts through ntfy, run every 5 minutes in the background
- `run_server.py`: starts the dashboard. It runs as a background service (`~/Library/LaunchAgents/com.stockdashboard.server.plist`) that starts when you log in and restarts itself within about 10 seconds if it stops. Log: `~/Library/Logs/stockdashboard-server.log`. After changing Python code, restart it: `launchctl kickstart -k gui/$(id -u)/com.stockdashboard.server`. To turn it off: `launchctl bootout gui/$(id -u)/com.stockdashboard.server`.
- `static/lightweight-charts-4.2.0.js`: the chart library (TradingView, Apache 2.0), kept in the project instead of loaded from a CDN
- `discover.py`: the New stocks page (industry linkage, scan, screener, a full analysis per finalist, pie brokers)
- `tests/test_core.py`: quick checks of the pie split, the alerts and the server's local-only rule. Run it after changes (it calls neither Claude nor Trading 212).
- `CONDOM-REPORT.md`: the latest security and legal check

The server only answers this Mac's own pages: requests with another host name, or sent from another website, are refused.
- `deep.py`: the in-depth analysis team (prompts, flow, vote, track record)
- `app.py`: the web server and caching
- `static/index.html`: the whole page

## Finding underpriced stocks (three layers)

1. **`value.py`** (free, no AI): scores every S&P 500 stock 0-100 from Yahoo financial statements on valuation (35%),
   intrinsic value (25%), quality (25%) and sentiment (15%), ranked against its sector, with Piotroski, Altman Z,
   leverage and interest-cover vetoes. No analyst price targets. `python value.py`; statements are cached a week.
2. **`review.py`** (AI, monthly): checks the top 100 scores plus the watchlist for traps the formula can't see and sets a
   fair-value range and look-into-it price per stock. Uses Sonnet (the first run, 23 Dec 2026, used Opus). Reviews are
   cached 20 days. `python review.py`.
3. **Alerts** (`notify.py`, every 15 minutes): one phone alert when a reviewed stock drops below its look-into-it price,
   re-armed when it is 5% back above; reviews older than 45 days stop alerting. The alert says "look into it", never buy.

`monthly.py` repeats steps 1 and 2 on the 23rd of each month from 10 AM
(`~/Library/LaunchAgents/com.stockdashboard.monthly.plist`). It checks hourly whether a run is due, so a Mac that was off or
a Claude plan limit only delays it, and it sends one phone message when it finishes.

Results go to `results/value/` (kept off Git).
