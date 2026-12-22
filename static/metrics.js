// Plain-English explanations and rule-of-thumb verdicts for every number on the page.
//
// Each entry:  n = display name, d = what it is, g = how to read it (what's good / bad),
//              j(v, F) = verdict for this value -> [tone, text]
//                        tone: "good" | "ok" | "bad" | "info"
// Percent fields arrive already as percentages (e.g. 25 means 25%).
// F holds every number for the ticker (flattened), plus F.price and F.isFund.
//
// These are general rules of thumb for large US companies, not hard rules:
// what's "normal" differs a lot between industries.

const P = (x, dp = 1) => (x > 0 ? "" : "") + Number(x).toFixed(dp) + "%";
const S = (x, dp = 1) => (x > 0 ? "+" : "") + Number(x).toFixed(dp) + "%";
const $$ = (x) => (x == null ? "—" : "$" + Number(x).toLocaleString("en-US", { maximumFractionDigits: 2 }));
const B = (x) => { const a = Math.abs(x); return (x < 0 ? "-$" : "$") + (a >= 1e12 ? (a / 1e12).toFixed(2) + "T" : a >= 1e9 ? (a / 1e9).toFixed(1) + "B" : a >= 1e6 ? (a / 1e6).toFixed(0) + "M" : a.toLocaleString()); };
const N = (x) => { const a = Math.abs(x); return a >= 1e9 ? (x / 1e9).toFixed(2) + "B" : a >= 1e6 ? (x / 1e6).toFixed(1) + "M" : a >= 1e3 ? (x / 1e3).toFixed(1) + "K" : String(x); };
const vsPrice = (target, F) => F.price ? (target / F.price - 1) * 100 : null;
const daysUntil = (iso) => Math.round((new Date(iso) - new Date(new Date().toDateString())) / 864e5);

// ---- shared judges ----
function peJudge(v, F, kind) {
  if (v == null) return ["info", "Not available."];
  if (v <= 0) return ["bad", "Negative: the company isn't making a profit, so P/E can't be used."];
  const g = (F.earningsGrowth ?? F.revenueGrowth);
  const growthNote = g != null && g > 25 ? ` Profits are growing fast (${P(g, 0)}), which can justify a higher P/E.` : "";
  const years = ` You're paying about ${Math.round(v)} years of ${kind} profit for each share.`;
  if (v < 12) return ["good", "Cheap compared with the market (S&P 500 is usually around 20–25)." + years + " Very low P/E can also mean investors expect trouble, so check why."];
  if (v < 20) return ["good", "Reasonable: at or below the market average." + years + growthNote];
  if (v < 30) return ["ok", "A bit above the market average: investors expect solid growth." + years + growthNote];
  if (v < 45) return ["bad", "Pricey: investors are paying a premium and expecting strong growth. Disappointing results could hit the price hard." + years + growthNote];
  return ["bad", "Very pricey: a lot of future growth is already in the price." + years + growthNote];
}
const PE_GUIDE = "Rule of thumb: under 12 cheap · 12–20 reasonable · 20–30 above average · 30–45 pricey · over 45 very pricey. Compare with similar companies: fast growers (tech) usually sit higher, banks and utilities lower.";

function retJudge(label) {
  return (v, F) => {
    if (v == null) return ["info", "Not available."];
    const tone = v > 1 ? "good" : v < -5 ? "bad" : "ok";
    let t = `${v >= 0 ? "Up" : "Down"} ${P(Math.abs(v))} over ${label}.`;
    if (label === "the last year" && F.sp500_return_1y_pct != null) {
      const diff = v - F.sp500_return_1y_pct;
      t += diff >= 0 ? ` That beat the S&P 500 (${S(F.sp500_return_1y_pct)}) by ${P(diff)}.` : ` That trailed the S&P 500 (${S(F.sp500_return_1y_pct)}) by ${P(-diff)}.`;
    }
    return [tone, t + " Past moves don't predict the future, but they show the trend and mood."];
  };
}

function marginJudge(good, ok, what) {
  return (v) => {
    if (v == null) return ["info", "Not available."];
    if (v < 0) return ["bad", `Negative: the company is losing money on ${what}.`];
    if (v >= good) return ["good", `Strong: keeps ${P(v, 0)} of each sales dollar as ${what}. Above ${good}% is excellent for most industries.`];
    if (v >= ok) return ["ok", `Decent: keeps ${P(v, 0)} of each sales dollar as ${what}.`];
    return ["bad", `Thin: only ${P(v, 0)} of each sales dollar becomes ${what}, so small cost increases can wipe out profit.`];
  };
}

function growthJudge(what) {
  return (v) => {
    if (v == null) return ["info", "Not available."];
    if (v >= 25) return ["good", `Very fast: ${what} grew ${P(v, 0)} vs a year ago.`];
    if (v >= 10) return ["good", `Healthy: ${what} grew ${P(v, 0)} vs a year ago.`];
    if (v >= 3) return ["ok", `Modest: ${what} grew ${P(v, 0)}, roughly in line with inflation plus a bit.`];
    if (v >= 0) return ["ok", `Flat: ${what} barely grew (${P(v)}).`];
    return ["bad", `Shrinking: ${what} fell ${P(-v, 0)} vs a year ago. Find out why: one-off or a trend?`];
  };
}

function yieldJudge(v) {
  if (v == null || v === 0) return ["info", "No dividend. Many growth companies reinvest profits or buy back shares instead, which isn't bad."];
  if (v < 1) return ["ok", `Small dividend (${P(v, 2)} a year). You're mostly here for growth, not income.`];
  if (v < 4) return ["good", `Healthy income: about $${(v * 10).toFixed(0)} a year for every $1,000 invested.`];
  if (v < 7) return ["ok", `High income (${P(v, 2)}). Check the payout ratio to make sure it's sustainable.`];
  return ["bad", `Very high (${P(v, 2)}). Yields this high often mean the price has fallen because investors fear a dividend cut.`];
}
const YIELD_GUIDE = "Rule of thumb: 0% none · under 1% small · 1–4% healthy · 4–7% high (check it's sustainable) · over 7% warning sign.";

function targetJudge(label, graded = true) {
  return (v, F) => {
    const up = vsPrice(v, F);
    if (up == null) return ["info", "Not available."];
    let tone = !graded ? "info" : up > 10 ? "good" : up < -5 ? "bad" : "ok";
    if (tone === "good" && F.targetCheck?.level === "Low") tone = "ok";  // big upside but shaky targets
    const tc = F.targetCheck;
    const trust = tc ? ` Believability: ${tc.level} (see "Can you trust these targets?" in the Analysts section).` : "";
    return [tone, `${label} is ${$$(v)}, which is ${up >= 0 ? P(up) + " above" : P(-up) + " below"} today's price. Targets are often wrong; treat them as a mood gauge, not a forecast.` + trust];
  };
}
const TARGET_GUIDE = "Over 10% above the price = analysts see room to rise · within ±5% = fairly priced in their view · below the price = they think it's run ahead of itself.";

function avgLineJudge(days) {
  return (v, F) => {
    if (!F.price || v == null) return ["info", "Not available."];
    const d = (F.price / v - 1) * 100;
    if (d > 0) return ["good", `Price is ${P(d)} above its ${days}-day average: the ${days === 50 ? "short" : "long"}-term trend is up.`];
    return ["bad", `Price is ${P(-d)} below its ${days}-day average: the ${days === 50 ? "short" : "long"}-term trend is down.`];
  };
}

function info(t) { return () => ["info", t]; }

const METRICS = {
  // ---------- overview ----------
  exchange: { n: "Exchange", d: "The stock market it trades on. NMS/NGM = Nasdaq, NYQ = New York Stock Exchange, PCX = NYSE Arca (many ETFs).", j: info("Just where it's listed. Doesn't affect quality.") },
  currency: { n: "Currency", d: "The currency the price is quoted in.", j: info("US stocks are priced in USD. Your returns in AUD also depend on the AUD/USD exchange rate.") },
  sector: { n: "Sector", d: "The broad part of the economy it belongs to (e.g. Technology, Healthcare).", j: info("Useful for spreading risk: owning many stocks in one sector means they'll often fall together.") },
  industry: { n: "Industry", d: "The narrower business it's in.", j: info("Compare its numbers (P/E, margins) with others in the same industry, not with the whole market.") },
  country: { n: "Country", d: "Where the company is headquartered.", j: info("") },
  website: { n: "Website", d: "Company website. Look for 'Investor Relations' for official reports.", j: info("") },
  fullTimeEmployees: { n: "Employees", d: "Number of full-time staff.", j: (v, F) => F.totalRevenue && v ? ["info", `About ${B(F.totalRevenue / v)} of revenue per employee.`] : ["info", ""] },
  quoteType: { n: "Type", d: "EQUITY = a company's shares. ETF = a fund that holds many stocks in one.", j: info("") },
  category: { n: "Category", d: "What kind of fund it is, e.g. 'Large Blend' = big US companies, mix of growth and value.", j: info("") },
  fundFamily: { n: "Fund family", d: "The company that runs the fund (e.g. Vanguard, iShares).", j: info("") },

  // ---------- price ----------
  currentPrice: { n: "Price", d: "Latest price per share (may be ~15 min delayed).", j: info("Price alone says nothing about cheap or expensive. Use P/E and the other valuation numbers for that.") },
  regularMarketPrice: { n: "Price", d: "Latest price per share (may be ~15 min delayed).", j: info("Price alone says nothing about cheap or expensive.") },
  previousClose: { n: "Previous close", d: "Price when the market closed on the last trading day.", j: (v, F) => F.price ? ["info", `Today it's ${S((F.price / v - 1) * 100, 2)} from that close.`] : ["info", ""] },
  open: { n: "Open", d: "Price when the market opened today.", j: (v, F) => F.price ? ["info", `Price has moved ${S((F.price / v - 1) * 100, 2)} since the open.`] : ["info", ""] },
  dayLow: { n: "Day low", d: "Lowest price today.", j: (v, F) => F.dayHigh ? ["info", `Today's range: ${$$(v)}–${$$(F.dayHigh)} (${P((F.dayHigh / v - 1) * 100)} wide). Over 3% is a big day for a large company.`] : ["info", ""] },
  dayHigh: { n: "Day high", d: "Highest price today.", j: (v, F) => F.dayLow ? ["info", `Today's range: ${$$(F.dayLow)}–${$$(v)} (${P((v / F.dayLow - 1) * 100)} wide).`] : ["info", ""] },
  fiftyTwoWeekLow: { n: "52-week low", d: "Lowest price in the past year.", g: "Price near the low can mean a bargain or a business in trouble; near the high means strong momentum.", j: (v, F) => F.price ? ["info", `Price is ${P((F.price / v - 1) * 100)} above the year's low.`] : ["info", ""] },
  fiftyTwoWeekHigh: { n: "52-week high", d: "Highest price in the past year.", g: "Within ~5% of the high = strong momentum. 20%+ below = a meaningful pullback.", j: (v, F) => { if (!F.price) return ["info", ""]; const d = (1 - F.price / v) * 100; return [d < 5 ? "good" : d > 20 ? "bad" : "ok", d < 1 ? "At its 1-year high." : `${P(d)} below the year's high.`]; } },
  fiftyDayAverage: { n: "50-day average", d: "Average price over the last ~2.5 months. Smooths out daily noise.", g: "Price above it = short-term uptrend. Below it = short-term downtrend.", j: avgLineJudge(50) },
  twoHundredDayAverage: { n: "200-day average", d: "Average price over the last ~10 months. The most watched long-term trend line.", g: "Price above it = long-term uptrend (good). Below it = long-term downtrend.", j: avgLineJudge(200) },
  volume: { n: "Volume", d: "Number of shares traded today.", g: "Much higher than average (1.5×+) = something is happening: news, earnings, or big investors moving.", j: (v, F) => { if (!F.averageVolume) return ["info", ""]; const r = v / F.averageVolume; return [r > 1.5 ? "ok" : "info", r > 1.5 ? `Busy day: ${r.toFixed(1)}× normal trading. Check the news.` : `${r.toFixed(1)}× normal trading. Nothing unusual.`]; } },
  averageVolume: { n: "Average volume", d: "Shares traded on a typical day.", g: "Over 1M shares a day = easy to buy and sell at a fair price.", j: (v) => v > 1e6 ? ["good", "Very easy to trade: lots of buyers and sellers."] : v > 1e5 ? ["ok", "Trades reasonably often."] : ["bad", "Thinly traded: prices can jump and it may be harder to sell."] },
  marketCap: { n: "Market cap", d: "Total value of all the company's shares (price × number of shares).", g: "Over $200B mega-cap · $10–200B large · $2–10B mid · under $2B small (more risk, more potential).", j: (v) => v >= 2e11 ? ["good", `${B(v)}: a mega-cap, among the largest companies in the world. Usually steadier.`] : v >= 1e10 ? ["good", `${B(v)}: a large, established company.`] : v >= 2e9 ? ["ok", `${B(v)}: mid-sized. More room to grow, more ups and downs.`] : ["bad", `${B(v)}: a small company. Can grow fast but much riskier.`] },
  beta: { n: "Beta", d: "How much the stock moves compared with the whole market. 1 = moves like the market; 1.5 = swings 50% more; 0.5 = half as much.", g: "Under 0.8 calm · 0.8–1.2 like the market · 1.2–1.6 jumpy · over 1.6 very jumpy.", j: betaJ },
  beta3Year: { n: "Beta (3y)", d: "How much the fund moves compared with the market over 3 years. 1 = same as the market.", g: "Under 0.8 calm · 0.8–1.2 like the market · over 1.2 jumpier.", j: betaJ },
  allTimeHigh: { n: "All-time high", d: "Highest price it has ever traded at.", j: (v, F) => { if (!F.price) return ["info", ""]; const d = (1 - F.price / v) * 100; return [d < 5 ? "good" : d > 30 ? "bad" : "ok", d < 1 ? "Trading at an all-time high." : `${P(d)} below its all-time high.`]; } },

  // ---------- valuation ----------
  trailingPE: { n: "P/E (trailing)", d: "Price ÷ profit per share over the last 12 months. Tells you how much you pay for each $1 of profit.", g: PE_GUIDE, j: (v, F) => peJudge(v, F, "last year's") },
  forwardPE: { n: "P/E (forward)", d: "Price ÷ the profit analysts expect over the next 12 months.", g: PE_GUIDE + " If forward P/E is lower than trailing, profits are expected to grow.", j: (v, F) => { const [t, s] = peJudge(v, F, "expected"); const extra = F.trailingPE && v > 0 ? (v < F.trailingPE ? ` It's lower than the trailing P/E (${F.trailingPE.toFixed(1)}), so analysts expect profits to grow.` : ` It's higher than the trailing P/E (${F.trailingPE.toFixed(1)}), so analysts expect profits to shrink.`) : ""; return [t, s + extra]; } },
  pegRatio: { n: "PEG", d: "P/E divided by the profit growth rate. Adjusts P/E for how fast the company grows.", g: "Under 1 = cheap for its growth · 1–2 = fair · over 2 = expensive for its growth. Negative = profits expected to fall.", j: pegJ },
  trailingPegRatio: { n: "PEG", d: "P/E divided by the profit growth rate. Adjusts P/E for how fast the company grows.", g: "Under 1 = cheap for its growth · 1–2 = fair · over 2 = expensive for its growth. Negative = profits expected to fall.", j: pegJ },
  priceToSalesTrailing12Months: { n: "Price / Sales", d: "Company value ÷ one year of sales. Useful when profits are small or negative.", g: "Under 2 cheap · 2–8 normal (higher is fine if margins are high) · over 10 pricey.", j: (v, F) => { const m = F.profitMargins != null ? ` Its profit margin is ${P(F.profitMargins, 0)}, so ${F.profitMargins > 25 ? "a higher ratio is easier to justify" : "a high ratio is harder to justify"}.` : ""; return [v < 2 ? "good" : v <= 8 ? "ok" : "bad", `Investors pay $${v.toFixed(2)} for every $1 of yearly sales.` + m]; } },
  priceToBook: { n: "Price / Book", d: "Price vs the accounting value of what the company owns minus what it owes.", g: "Under 1.5 cheap · 1.5–5 normal · over 5 high. Matters most for banks and asset-heavy firms; tech companies are usually high because their value is in brands and software.", j: (v) => v <= 0 ? ["bad", "Negative book value: the company owes more than its assets are worth on paper (often due to big share buybacks)."] : [v < 1.5 ? "good" : v <= 5 ? "ok" : "info", `Priced at ${v.toFixed(1)}× its book value.${v > 5 ? " High, but common for asset-light businesses." : ""}`] },
  enterpriseToEbitda: { n: "EV / EBITDA", d: "Total company value (including debt) ÷ yearly operating profit before interest, tax and depreciation. Favourite way for professionals to compare companies.", g: "Under 10 cheap · 10–20 fair · over 20 pricey.", j: (v) => v <= 0 ? ["bad", "Negative: the business isn't making an operating profit."] : [v < 10 ? "good" : v <= 20 ? "ok" : "bad", `About ${v.toFixed(1)} years of operating profit to pay for the whole company.`] },
  enterpriseValue: { n: "Enterprise value", d: "Market cap + debt − cash: roughly what it would cost to buy the whole company outright.", j: (v, F) => F.marketCap ? (v < F.marketCap ? ["good", `Lower than the market cap (${B(F.marketCap)}), meaning it has more cash than debt.`] : ["info", `Higher than the market cap (${B(F.marketCap)}) because it carries more debt than cash.`]) : ["info", ""] },

  // ---------- financials ----------
  totalRevenue: { n: "Revenue (12 months)", d: "Total sales over the last year, before any costs.", j: (v) => ["info", `${B(v)} in yearly sales. Look at revenue growth to see the direction.`] },
  revenueGrowth: { n: "Revenue growth", d: "How much sales grew vs the same quarter last year.", g: "Over 10% healthy · 3–10% modest · under 0% shrinking. Mega-caps growing 10%+ are doing very well.", j: growthJudge("sales") },
  earningsGrowth: { n: "Earnings growth", d: "How much profit per share grew vs a year ago.", g: "Over 10% healthy · 0–10% modest · negative = profits falling.", j: growthJudge("profit") },
  earningsQuarterlyGrowth: { n: "Quarterly earnings growth", d: "Profit growth for the latest quarter vs the same quarter a year ago.", g: "Over 10% healthy · 0–10% modest · negative = profits falling.", j: growthJudge("quarterly profit") },
  grossMargins: { n: "Gross margin", d: "Of each $1 of sales, what's left after the direct cost of making the product.", g: "Over 50% excellent (software, brands) · 30–50% decent · under 30% thin (retail, manufacturing). Compare within the industry.", j: marginJudge(50, 30, "gross profit") },
  operatingMargins: { n: "Operating margin", d: "Profit from the core business per $1 of sales, after running costs but before interest and tax.", g: "Over 20% excellent · 10–20% healthy · under 10% thin.", j: marginJudge(20, 10, "operating profit") },
  profitMargins: { n: "Profit margin", d: "Final profit per $1 of sales after every cost, interest and tax.", g: "Over 15% excellent · 5–15% healthy · under 5% thin · negative = losing money.", j: marginJudge(15, 5, "final profit") },
  returnOnEquity: { n: "Return on equity (ROE)", d: "Yearly profit ÷ shareholders' money in the business. How well management turns your money into profit.", g: "Over 15% strong · 8–15% okay · under 8% weak. Very high (100%+) is usually due to buybacks shrinking equity, not magic.", j: (v) => v < 0 ? ["bad", "Negative: the company lost money."] : v > 100 ? ["good", `Extremely high (${P(v, 0)}). Very profitable, though partly because buybacks have shrunk the equity number.`] : [v >= 15 ? "good" : v >= 8 ? "ok" : "bad", `Earns ${P(v, 0)} a year on shareholders' money.`] },
  returnOnAssets: { n: "Return on assets (ROA)", d: "Yearly profit ÷ everything the company owns.", g: "Over 8% strong · 3–8% okay · under 3% low (banks are naturally low).", j: (v) => v < 0 ? ["bad", "Negative: the company lost money."] : [v >= 8 ? "good" : v >= 3 ? "ok" : "bad", `Earns ${P(v)} a year on its assets.`] },
  freeCashflow: { n: "Free cash flow", d: "Cash left after paying for operations and investment. This is the money that funds dividends, buybacks and paying off debt.", g: "Positive and growing = great · negative = burning cash (fine for young companies, worrying for mature ones).", j: (v, F) => v < 0 ? ["bad", `Burning ${B(-v)} a year. It needs to borrow, raise money, or use cash reserves.`] : ["good", `Generates ${B(v)} of spare cash a year${F.totalRevenue ? ` (${P(v / F.totalRevenue * 100, 0)} of sales)` : ""}.`] },
  operatingCashflow: { n: "Operating cash flow", d: "Cash the day-to-day business brings in.", g: "Positive = the core business pays for itself.", j: (v) => v > 0 ? ["good", `The business brings in ${B(v)} of cash a year.`] : ["bad", "The core business is using more cash than it brings in."] },
  totalCash: { n: "Cash", d: "Cash and short-term investments on hand.", g: "More cash than debt = financially very safe.", j: (v, F) => F.totalDebt != null ? (v >= F.totalDebt ? ["good", `More cash (${B(v)}) than debt (${B(F.totalDebt)}): very safe position.`] : ["ok", `Less cash (${B(v)}) than debt (${B(F.totalDebt)}). Normal for many companies; check debt/equity.`]) : ["info", ""] },
  totalDebt: { n: "Debt", d: "Total money borrowed.", g: "Compare with free cash flow: under 3 years of cash flow to repay is comfortable, over 5 is heavy.", j: (v, F) => { if (!v) return ["good", "No debt."]; if (F.freeCashflow > 0) { const y = v / F.freeCashflow; return [y < 3 ? "good" : y < 5 ? "ok" : "bad", `Could repay all debt with about ${y.toFixed(1)} years of free cash flow.`]; } return ["bad", `${B(v)} of debt and no positive free cash flow to repay it.`]; } },
  debtToEquity: { n: "Debt / Equity", d: "Debt compared with shareholders' money, shown as a %. 100 = equal amounts of debt and equity.", g: "Under 50 low · 50–150 moderate · over 150 high (riskier when interest rates rise). Negative = more liabilities than assets on paper.", j: (v) => v < 0 ? ["bad", "Negative equity on paper, usually from heavy buybacks. Check cash flow instead."] : [v < 50 ? "good" : v <= 150 ? "ok" : "bad", `${v.toFixed(0)}: ${v < 50 ? "low debt" : v <= 150 ? "a moderate amount of debt" : "a lot of debt"} relative to equity.`] },
  currentRatio: { n: "Current ratio", d: "Short-term assets ÷ bills due within a year. Can it pay what it owes soon?", g: "Over 1.5 comfortable · 1–1.5 okay · under 1 tight (some big companies run this way on purpose).", j: (v) => [v >= 1.5 ? "good" : v >= 1 ? "ok" : "bad", `Has $${v.toFixed(2)} of short-term assets for every $1 due this year.`] },
  trailingEps: { n: "EPS (12 months)", d: "Earnings per share: total profit ÷ number of shares, over the last year.", g: "Positive = profitable. Rising over time = good.", j: (v) => v > 0 ? ["good", `Earned ${$$(v)} of profit per share last year.`] : ["bad", `Lost ${$$(-v)} per share last year.`] },
  forwardEps: { n: "EPS (forecast)", d: "Profit per share analysts expect over the next year.", g: "Higher than trailing EPS = profit growth expected.", j: (v, F) => F.trailingEps ? (() => { const g = (v / F.trailingEps - 1) * 100; return [g > 5 ? "good" : g < 0 ? "bad" : "ok", `Analysts expect ${$$(v)}, ${g >= 0 ? "up" : "down"} ${P(Math.abs(g), 0)} from last year's ${$$(F.trailingEps)}.`]; })() : ["info", ""] },

  // ---------- dividends ----------
  dividendRate: { n: "Dividend per year", d: "Cash paid to shareholders for each share they own, per year.", j: (v) => ["info", `${$$(v)} per share per year. For 10 shares that's ${$$(v * 10)}.`] },
  dividendYield: { n: "Dividend yield", d: "Yearly dividend as a % of the share price: the 'interest rate' you get just for holding.", g: YIELD_GUIDE, j: yieldJudge },
  yield: { n: "Yield", d: "Income the fund pays out each year as a % of its price.", g: YIELD_GUIDE, j: yieldJudge },
  trailingAnnualDividendYield: { n: "Trailing yield", d: "Dividends actually paid over the last 12 months ÷ price.", g: YIELD_GUIDE, j: yieldJudge },
  fiveYearAvgDividendYield: { n: "5-year avg yield", d: "Average dividend yield over the past five years.", g: "Current yield above its 5-year average can mean the shares are cheaper than usual (or the dividend was raised).", j: (v, F) => F.dividendYield != null ? ["info", F.dividendYield > v ? `Current yield (${P(F.dividendYield, 2)}) is above the 5-year average, so the shares are relatively cheaper than usual vs their dividend.` : `Current yield (${P(F.dividendYield, 2)}) is below the 5-year average: the price has risen faster than the dividend.`] : ["info", ""] },
  payoutRatio: { n: "Payout ratio", d: "Share of profit paid out as dividends.", g: "Under 60% safe with room to grow · 60–90% okay · over 90% risky: the dividend may be cut if profits dip.", j: (v) => v === 0 ? ["info", "Pays no dividend."] : [v < 60 ? "good" : v <= 90 ? "ok" : "bad", `Pays out ${P(v, 0)} of profit. ${v < 60 ? "Plenty of room to keep paying and raise it." : v <= 90 ? "Manageable, but less cushion." : "Paying out nearly all (or more than) it earns."}`] },
  exDividendDate: { n: "Ex-dividend date", d: "You must own the shares BEFORE this date to receive the next dividend.", j: exDivJ },

  // ---------- fund ----------
  totalAssets: { n: "Fund size", d: "Total money invested in the fund.", g: "Over $10B = large and well established. Under $100M = small; small funds sometimes close.", j: (v) => [v >= 1e10 ? "good" : v >= 1e8 ? "ok" : "bad", `${B(v)} invested. ${v >= 1e10 ? "Large, popular and cheap to trade." : v >= 1e8 ? "A reasonable size." : "Small; check it's not at risk of closing."}`] },
  netExpenseRatio: { n: "Expense ratio", d: "The fund's yearly fee, as a % of your investment. Taken automatically from the fund's value.", g: "Under 0.1% very cheap · 0.1–0.5% okay · over 0.5% expensive · over 1% very expensive. Fees compound against you over decades.", j: (v) => [v <= 0.1 ? "good" : v <= 0.5 ? "ok" : "bad", `Costs about $${(v * 10).toFixed(2)} a year per $1,000 invested.`] },
  ytdReturn: { n: "Year-to-date return", d: "Return since 1 January this year.", j: (v) => [v > 0 ? "good" : "bad", `${S(v)} so far this year.`] },
  threeYearAverageReturn: { n: "3-year avg return", d: "Average yearly return over the last three years.", g: "The US market has averaged roughly 10% a year long term. Above that is strong.", j: avgRetJ },
  fiveYearAverageReturn: { n: "5-year avg return", d: "Average yearly return over the last five years.", g: "The US market has averaged roughly 10% a year long term. Above that is strong.", j: avgRetJ },
  navPrice: { n: "NAV", d: "Net asset value: what the fund's holdings are actually worth per share.", g: "Market price should be very close to NAV for big ETFs.", j: (v, F) => F.price ? ["info", `Price is ${S((F.price / v - 1) * 100, 2)} vs NAV. NAV is usually from the previous close, so on big market days a gap like this is normal for large ETFs.`] : ["info", ""] },
  fundInceptionDate: { n: "Started", d: "When the fund launched.", j: (v) => { const y = (Date.now() - new Date(v)) / 3.15e10; return [y > 5 ? "good" : "ok", `Running for about ${Math.floor(y)} years.`]; } },

  // ---------- ownership ----------
  heldPercentInsiders: { n: "Held by insiders", d: "Share of the company owned by its executives and directors.", g: "For mega-caps, even 0.1% is a lot of money. Higher insider ownership = management's interests line up with yours.", j: (v) => [v >= 5 ? "good" : "info", `Insiders own ${P(v, 2)}.${v >= 5 ? " Management has real skin in the game." : ""}`] },
  heldPercentInstitutions: { n: "Held by institutions", d: "Share owned by big investors: funds, pension plans, banks.", g: "60–80% is normal for large US companies.", j: (v) => ["info", `${P(v, 0)} held by big investors. ${v > 60 ? "Typical for a large company; professionals are comfortable owning it." : "Lower than typical."}`] },
  shortPercentOfFloat: { n: "Short interest", d: "Share of tradable stock borrowed by people betting the price will fall.", g: "Under 5% normal · 5–10% elevated · over 10% high (lots of doubters; can also cause sharp 'short squeeze' jumps) · over 20% extreme.", j: (v) => [v < 5 ? "good" : v < 10 ? "ok" : "bad", `${P(v, 1)} of shares are bet against. ${v < 5 ? "Few people are betting against it." : v < 10 ? "Some doubters." : "Many investors expect it to fall."}`] },
  shortRatio: { n: "Days to cover", d: "How many days of normal trading it would take short-sellers to buy back their shares.", g: "Under 3 normal · 3–7 elevated · over 7 high (bigger squeeze potential).", j: (v) => [v < 3 ? "good" : v <= 7 ? "ok" : "bad", `${v.toFixed(1)} days.`] },
  sharesOutstanding: { n: "Shares outstanding", d: "Total number of shares that exist.", g: "Falling over time (buybacks) = each share owns more of the company. Rising = dilution.", j: (v) => ["info", `${N(v)} shares.`] },
  floatShares: { n: "Float", d: "Shares available for the public to trade (excludes those locked up by insiders).", j: (v, F) => F.sharesOutstanding ? ["info", `${P(v / F.sharesOutstanding * 100, 0)} of all shares are freely traded.`] : ["info", ""] },

  // ---------- analysts ----------
  recommendationMean: { n: "Analyst score", d: "Average rating from professional analysts: 1 = Strong Buy, 2 = Buy, 3 = Hold, 4 = Sell, 5 = Strong Sell.", g: "Under 2 = analysts broadly positive · 2–2.5 positive · 2.5–3.2 neutral · over 3.2 negative. Analysts lean positive in general, so a 'Hold' is often a quiet negative.", j: (v, F) => [v < 2.5 ? (F.targetCheck?.level === "Low" ? "ok" : "good") : v <= 3.2 ? "ok" : "bad", `Score of ${v.toFixed(2)}: ${v < 1.8 ? "strong buy" : v < 2.5 ? "buy" : v <= 3.2 ? "hold" : "sell"} on average. Analysts rarely say sell, so this tends to look rosier than reality.${F.targetCheck ? ` Their price targets have ${F.targetCheck.level.toLowerCase()} believability.` : ""}`] },
  numberOfAnalystOpinions: { n: "Number of analysts", d: "How many professional analysts cover the stock.", g: "Over 20 = very well followed · under 5 = thin coverage, so the averages are less reliable.", j: (v) => [v >= 10 ? "good" : "ok", `${v} analysts. ${v >= 20 ? "Very widely followed." : v >= 10 ? "Well covered." : "Few analysts, so treat the averages with care."}`] },
  targetMeanPrice: { n: "Average price target", d: "Average of where analysts think the price will be in about 12 months.", g: TARGET_GUIDE, j: targetJudge("The average target") },
  targetMedianPrice: { n: "Median price target", d: "The middle analyst target (less affected by one extreme view).", g: TARGET_GUIDE, j: targetJudge("The middle target") },
  targetHighPrice: { n: "Highest target", d: "The most optimistic analyst's 12-month target.", j: targetJudge("The most optimistic target", false) },
  targetLowPrice: { n: "Lowest target", d: "The most pessimistic analyst's 12-month target.", j: targetJudge("The most pessimistic target", false) },

  // ---------- technicals ----------
  return_1w_pct: { n: "1 week", d: "Price change over the last 5 trading days.", j: retJudge("the last week") },
  return_1m_pct: { n: "1 month", d: "Price change over the last month.", j: retJudge("the last month") },
  return_3m_pct: { n: "3 months", d: "Price change over the last 3 months.", j: retJudge("3 months") },
  return_6m_pct: { n: "6 months", d: "Price change over the last 6 months.", j: retJudge("6 months") },
  return_1y_pct: { n: "1 year", d: "Price change over the last year.", g: "Compare with the S&P 500 (the whole US market). Beating it = outperforming.", j: retJudge("the last year") },
  sp500_return_1y_pct: { n: "S&P 500 (1 year)", d: "How the 500 biggest US companies did over the same year. The benchmark to compare against.", j: (v) => ["info", `The overall US market moved ${S(v)} over the year. Use it as the yardstick for this stock's 1-year return.`] },
  trend: { n: "Trend", d: "Compares the price with its 50-day and 200-day averages.", g: "Uptrend = price > 50-day > 200-day (healthy). Downtrend = the reverse. Mixed = the trend is changing or unclear.", j: (v) => v === "uptrend" ? ["good", "Uptrend: price is above both its short- and long-term averages."] : v === "downtrend" ? ["bad", "Downtrend: price is below both averages. Buyers have been losing."] : ["ok", "Mixed: the short- and long-term trends disagree. Often happens at turning points."] },
  rsi14: { n: "RSI (14-day)", d: "Relative Strength Index: a momentum gauge from 0 to 100 based on the last 14 days of moves.", g: "Over 70 'overbought' (rose fast, may cool off) · 30–70 normal · under 30 'oversold' (fell fast, may bounce). Mostly useful for short-term trading.", j: (v) => v > 70 ? ["bad", `${v.toFixed(0)}: overbought. It has risen quickly; short-term pullbacks are common from here.`] : v < 30 ? ["ok", `${v.toFixed(0)}: oversold. It has fallen quickly; bounces are common, but it can stay low if the news is bad.`] : v < 40 ? ["ok", `${v.toFixed(0)}: normal range but leaning weak; sellers have had the upper hand lately.`] : v > 60 ? ["ok", `${v.toFixed(0)}: normal range but leaning strong; buyers have had the upper hand lately.`] : ["ok", `${v.toFixed(0)}: right in the middle, no strong momentum either way.`] },
  volatility_annual_pct: { n: "Volatility", d: "How much the price typically swings over a year.", g: "Under 20% calm · 20–35% moderate · over 35% high. For reference the S&P 500 is usually ~15–20%.", j: (v) => [v < 20 ? "good" : v <= 35 ? "ok" : "bad", `${P(v, 0)} a year: ${v < 20 ? "a calm ride." : v <= 35 ? "normal ups and downs for a single stock." : "a bumpy ride. Expect big swings; size positions carefully."}`] },
  max_drawdown_1y_pct: { n: "Biggest drop (1 year)", d: "Largest fall from a peak to a low during the past year.", g: "Under 15% mild · 15–30% moderate · over 30% deep. Ask yourself whether you could hold through a drop like this.", j: (v) => { const a = -v; return [a < 15 ? "good" : a <= 30 ? "ok" : "bad", `At its worst it fell ${P(a, 0)} from a peak in the past year. $1,000 would have briefly been worth $${Math.round(1000 * (1 - a / 100))}.`]; } },
  position_in_52w_range_pct: { n: "Place in 52-week range", d: "Where today's price sits between the year's low (0%) and high (100%).", g: "Over 80% near the highs (strong momentum) · under 20% near the lows (weak, or a possible bargain).", j: (v) => [v > 60 ? "good" : v < 25 ? "bad" : "ok", `${P(v, 0)} of the way from the year's low to its high.`] },

  // ---------- calendar ----------
  "Earnings Date": { n: "Next earnings", d: "When the company reports its quarterly results. Prices often move 5–10% on the day.", g: "Short-term traders: big moves either way. Long-term holders: watch whether revenue and guidance meet expectations.", j: (v) => { const iso = Array.isArray(v) ? v[0] : String(v).split(",")[0]; const d = daysUntil(iso); return [d >= 0 && d <= 14 ? "ok" : "info", d < 0 ? "Already reported." : d === 0 ? "Reports today: expect a big move." : `In ${d} days.${d <= 14 ? " Coming up soon: expect bigger price swings around it." : ""}`]; } },
  "Earnings Average": { n: "Expected EPS (quarter)", d: "Average analyst forecast for profit per share in the coming report.", g: "Beating this number usually pushes the price up; missing it pushes it down.", j: (v, F) => F["Earnings High"] ? ["info", `Forecasts range from ${$$(F["Earnings Low"])} to ${$$(F["Earnings High"])}. ${(F["Earnings High"] - F["Earnings Low"]) / v > 0.2 ? "Wide range: analysts are unsure, so a surprise is more likely." : "Tight range: analysts broadly agree."}`] : ["info", ""] },
  "Earnings High": { n: "Highest EPS forecast", d: "The most optimistic analyst forecast for the coming quarter.", j: info("Beating even this would be a strong result.") },
  "Earnings Low": { n: "Lowest EPS forecast", d: "The most pessimistic analyst forecast for the coming quarter.", j: info("Coming in below this would likely disappoint the market.") },
  "Revenue Average": { n: "Expected revenue (quarter)", d: "Average analyst forecast for sales in the coming report.", j: (v) => ["info", `About ${B(v)} expected.`] },
  "Revenue High": { n: "Highest revenue forecast", d: "Most optimistic analyst sales forecast for the quarter.", j: (v) => ["info", B(v)] },
  "Revenue Low": { n: "Lowest revenue forecast", d: "Most pessimistic analyst sales forecast for the quarter.", j: (v) => ["info", B(v)] },
  "Dividend Date": { n: "Dividend pay date", d: "When the next dividend is paid into shareholders' accounts.", j: (v) => { const d = daysUntil(v); return ["info", d >= 0 ? `Paid in ${d} days.` : "Last one already paid."]; } },
  "Ex-Dividend Date": { n: "Ex-dividend date", d: "You must own the shares BEFORE this date to receive the next dividend.", j: exDivJ },
};

function betaJ(v) {
  return [v < 0.8 ? "good" : v <= 1.2 ? "ok" : "bad",
    v < 0.8 ? `${v.toFixed(2)}: calmer than the market. If the market falls 10%, this has tended to fall about ${(v * 10).toFixed(0)}%.`
      : v <= 1.2 ? `${v.toFixed(2)}: moves roughly in line with the market.`
      : `${v.toFixed(2)}: swings more than the market. A 10% market drop has tended to mean about ${(v * 10).toFixed(0)}% here (and bigger gains on the way up).`];
}
function pegJ(v) {
  if (v < 0) return ["bad", "Negative: profits are expected to shrink, so this ratio doesn't mean much."];
  return [v < 1 ? "good" : v <= 2 ? "ok" : "bad", `${v.toFixed(2)}: ${v < 1 ? "cheap relative to its expected growth." : v <= 2 ? "fairly priced for its growth." : "expensive even after accounting for growth."}`];
}
function avgRetJ(v) { return [v >= 10 ? "good" : v >= 5 ? "ok" : "bad", `About ${S(v)} a year on average.`]; }
function exDivJ(v) {
  const d = daysUntil(v);
  return ["info", d > 0 ? `In ${d} days. Buy before then to get the next payment.` : `Was ${-d} days ago. US companies usually pay quarterly, so the next one is likely within ~3 months.`];
}

// Column headers in the analyst and filings tables.
const HEADS = {
  "Strong buy": "Analysts who think it will clearly beat the market.",
  "Buy": "Analysts who expect it to do better than the market. (Some firms call this 'Overweight' or 'Outperform'.)",
  "Hold": "Analysts who expect it to roughly match the market. Often a polite 'not exciting'.",
  "Sell": "Analysts who expect it to underperform. Rare, so it's a meaningful signal.",
  "Strong sell": "Analysts who strongly expect it to underperform.",
  "Action": "Upgrade = more positive than before · Downgrade = more negative · Maintained/Reiterated = same view · New coverage = first rating from that firm.",
  "Rating": "The firm's rating. Overweight / Outperform ≈ Buy; Equal-weight / Neutral / In-line / Market perform ≈ Hold; Underweight / Underperform ≈ Sell.",
  "Target": "Where that analyst thinks the price will be in ~12 months.",
  "Avg EPS": "Average forecast of profit per share for that period.",
  "Growth": "Expected growth in profit per share vs the same period a year earlier.",
  "# analysts": "How many analysts made a forecast.",
  "Form": "10-K = annual report · 10-Q = quarterly report · 8-K = major news (results, deals, leadership changes) · DEF 14A = shareholder meeting and executive pay.",
  "Value": "Dollar value of the trade.",
  "What": "Sales are common (taxes, planned selling programs). Purchases with their own money are a stronger signal of confidence.",
};
