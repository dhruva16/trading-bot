import time
from datetime import date
from pathlib import Path

from dotenv import load_dotenv

load_dotenv(Path(__file__).parent / ".env")

from fastapi import FastAPI, HTTPException, Request  # noqa: E402
from fastapi.middleware.trustedhost import TrustedHostMiddleware  # noqa: E402
from fastapi.concurrency import run_in_threadpool  # noqa: E402
from fastapi.responses import FileResponse, PlainTextResponse  # noqa: E402
from fastapi.staticfiles import StaticFiles  # noqa: E402

import ai  # noqa: E402
import data  # noqa: E402

app = FastAPI(title="Stock Dashboard")
# Only this Mac's own pages may use the server: blocks DNS rebinding (another site pointing its name at 127.0.0.1)
# and other websites starting paid Claude runs through plain links.
app.add_middleware(TrustedHostMiddleware, allowed_hosts=["localhost", "127.0.0.1"])


@app.middleware("http")
async def same_site_only(request: Request, call_next):
    if request.headers.get("sec-fetch-site") == "cross-site":
        return PlainTextResponse("Requests from other websites are refused.", status_code=403)
    return await call_next(request)


STATIC = Path(__file__).parent / "static"
app.mount("/static", StaticFiles(directory=STATIC), name="static")

# Tiny in-memory cache so repeat lookups are instant and don't re-bill Claude.
_cache: dict = {}
STOCK_TTL = 10 * 60
AI_TTL = 60 * 60


def _cached(key, ttl, fn):
    hit = _cache.get(key)
    if hit and time.time() - hit[0] < ttl:
        return hit[1]
    val = fn()
    _cache[key] = (time.time(), val)
    return val


@app.get("/")
def index():
    return FileResponse(STATIC / "index.html", headers={"Cache-Control": "no-cache"})  # always pick up a new version


@app.get("/api/stock/{symbol}")
async def stock(symbol: str):
    try:
        return await run_in_threadpool(_cached, ("stock", symbol.upper()), STOCK_TTL, lambda: data.get_stock(symbol))
    except ValueError as e:
        raise HTTPException(404, str(e))


@app.get("/api/search")
async def search(q: str):
    q = q.strip()[:60]
    try:
        return await run_in_threadpool(_cached, ("search", q.lower()), 24 * 3600, lambda: data.search(q))
    except Exception:
        return []


@app.get("/api/history/{symbol}")
async def history(symbol: str, period: str = "1y"):
    if period not in {"1d", "5d", "1mo", "6mo", "1y", "5y", "max"}:
        raise HTTPException(400, "bad period")
    ttl = 60 if period in ("1d", "5d") else STOCK_TTL
    return await run_in_threadpool(_cached, ("hist", symbol.upper(), period), ttl,
                                   lambda: data.get_history(symbol, period))


@app.get("/api/overview/{symbol}")
async def overview(symbol: str, refresh: bool = False):
    sym = symbol.upper()
    try:
        stock_data = await run_in_threadpool(_cached, ("stock", sym), STOCK_TTL, lambda: data.get_stock(sym))
        return await run_in_threadpool(ai.overview, stock_data, date.today().isoformat(), refresh)
    except ValueError as e:
        raise HTTPException(404, str(e))
    except ai.AIUnavailable as e:
        raise HTTPException(503, str(e))


# ---------- in-depth "should I buy?" analysis ----------
import chat  # noqa: E402
import daily  # noqa: E402
import deep  # noqa: E402
import screen  # noqa: E402
import ledger  # noqa: E402
import portfolio as t212  # noqa: E402
from pydantic import BaseModel, Field  # noqa: E402


class DeepRequest(BaseModel):
    amount: float = Field(default=0, ge=0, le=10_000_000)  # 0 for a holding review
    currency: str = Field(default="AUD", pattern="^(AUD|USD)$")
    horizon: str = Field(pattern="^(long|short)$")
    drop: int = Field(ge=5, le=80)
    use_portfolio: bool = True
    mode: str = Field(default="buy", pattern="^(buy|hold)$")
    refresh: bool = False


@app.post("/api/deep/{symbol}")
async def deep_start(symbol: str, req: DeepRequest):
    sym = symbol.upper()
    try:
        stock_data = await run_in_threadpool(_cached, ("stock", sym), STOCK_TTL, lambda: data.get_stock(sym))
    except ValueError as e:
        raise HTTPException(404, str(e))
    hold = req.mode == "hold"
    if not hold and req.amount <= 0:
        raise HTTPException(422, "Enter how much you're thinking of investing.")
    params = req.model_dump(exclude={"refresh", "use_portfolio"})
    pf = None
    if req.use_portfolio or hold:
        try:
            pf = await run_in_threadpool(_cached, ("t212",), 30, t212.get_portfolio)
        except Exception:
            pf = None  # not connected: a buy analysis runs without it
    if hold:
        if not pf or not any(h["symbol"] == sym for h in pf["positions"]):
            raise HTTPException(400, "A holding review needs your Trading 212 portfolio, and this stock must be in it.")
        params.update(amount=0, currency=pf["currency"])
    def sector_of(s):
        st = _cached(("stock", s.upper()), STOCK_TTL, lambda: data.get_stock(s))
        o = st.get("overview") or {}
        return o.get("category") if st.get("is_fund") else " / ".join(x for x in (o.get("sector"), o.get("industry")) if x)
    return deep.start(sym, params, stock_data, req.refresh, pf, sector_of)


@app.get("/api/holding-reviews")
def holding_reviews():
    return deep.reviews()


@app.get("/api/holding-review/{symbol}")
def holding_review(symbol: str):
    return deep.latest_review(symbol.upper())


@app.get("/api/daily")
def daily_checks():
    return daily.latest()


@app.get("/api/daily/{symbol}")
def daily_check(symbol: str):
    return daily.history(symbol.upper())


@app.get("/api/deep/job/{jid}")
def deep_job(jid: str):
    j = deep.job(jid)
    if not j:
        raise HTTPException(404, "That analysis isn't running any more (the server may have restarted).")
    return j


@app.get("/api/deep-history")
async def deep_history(prices: bool = True):
    hist = deep.history()
    if not prices:
        return list(reversed(hist))
    syms = sorted({h["symbol"] for h in hist})
    now = {}
    for s in syms:
        try:
            st = await run_in_threadpool(_cached, ("stock", s), STOCK_TTL, lambda s=s: data.get_stock(s))
            p = st.get("price") or {}
            now[s] = p.get("currentPrice") or p.get("regularMarketPrice")
        except Exception:
            now[s] = None
    return [{**h, "price_now": now.get(h["symbol"])} for h in reversed(hist)]


@app.get("/api/deep-saved/{file}")
def deep_saved(file: str):
    r = deep.saved(file)
    if not r:
        raise HTTPException(404, "Not found")
    return r


# ---------- Trading 212 portfolio (read-only) ----------


def _t212(fn):
    try:
        return fn()
    except t212.NotConnected as e:
        raise HTTPException(503, str(e))
    except Exception as e:  # network trouble, API changes...
        raise HTTPException(502, f"Couldn't reach Trading 212: {e}")


@app.get("/api/portfolio")
async def portfolio_view():
    return await run_in_threadpool(_t212, lambda: _cached(("t212",), 5, t212.get_portfolio))


@app.get("/api/portfolio/income")
async def portfolio_income():
    return await run_in_threadpool(_t212, lambda: _cached(("t212-income",), 3600, t212.get_income))


@app.get("/api/portfolio/history")
async def portfolio_history():
    return await run_in_threadpool(_t212, lambda: _cached(("t212-history",), 3600, lambda: ledger.value_history(ledger.load(), t212.get_portfolio())))


class ChatTurn(BaseModel):
    role: str = Field(pattern="^(user|assistant)$")
    text: str = Field(max_length=4000)


class ChatRequest(BaseModel):
    question: str = Field(min_length=1, max_length=1000)
    history: list[ChatTurn] = Field(default=[], max_length=12)
    viewing: str = Field(default="", pattern=r"^[A-Z0-9.\-]{0,12}$")


@app.post("/api/chat")
async def chat_ask(req: ChatRequest):
    def run():
        pf = _cached(("t212",), 5, t212.get_portfolio)
        try:
            return chat.ask(req.question.strip(), [h.model_dump() for h in req.history], req.viewing, pf)
        except ai.AIUnavailable as e:
            return e   # Claude's own message, not a Trading 212 problem
    out = await run_in_threadpool(_t212, run)
    if isinstance(out, ai.AIUnavailable):
        raise HTTPException(503, str(out))
    return out


@app.get("/api/portfolio/alerts")
async def portfolio_alerts():
    def run():
        p = _cached(("t212",), 5, t212.get_portfolio)
        holdings = [{**h, "ccy": p["currency"]} for h in p["positions"]]
        get = lambda s: _cached(("stock", s.upper()), STOCK_TTL, lambda: data.get_stock(s))
        return _cached(("t212-alerts",), 600, lambda: t212.alerts(holdings, get))
    return await run_in_threadpool(_t212, run)


@app.get("/api/sp500")
async def sp500():
    t = await run_in_threadpool(screen.table)
    if not t:
        raise HTTPException(404, "The S&P 500 scan hasn't been run yet. It runs on the 23rd of each month.")
    return t


# ---------- New stocks: find stocks / build a diversifying pie ----------
import discover  # noqa: E402


class DiscoverRequest(BaseModel):
    mode: str = Field(pattern="^(find|pie|split)$")
    amount: float = Field(default=0, ge=0, le=10_000_000)
    industries: list[str] = Field(min_length=1, max_length=len(discover.INDUSTRIES))
    etfs: bool = False


@app.get("/api/discover/industries")
async def discover_industries():
    def run():
        pf = _cached(("t212",), 30, t212.get_portfolio)
        return _cached(("discover-links",), 6 * 3600, lambda: discover.linkage(pf))
    return await run_in_threadpool(_t212, run)


@app.post("/api/discover")
async def discover_start(req: DiscoverRequest):
    known = {i[0] for i in discover.INDUSTRIES}
    if not set(req.industries) <= known:
        raise HTTPException(422, "Unknown industry.")
    if req.mode in ("pie", "split") and req.amount < discover.MIN_SLICE * 3:
        raise HTTPException(422, f"A pie needs at least {discover.MIN_SLICE * 3} to split into three or more slices.")
    pf = await run_in_threadpool(_t212, lambda: _cached(("t212",), 30, t212.get_portfolio))
    return discover.start(pf, {**req.model_dump(), "currency": pf["currency"]})


@app.get("/api/discover/job/{jid}")
def discover_job(jid: str):
    j = discover.job(jid)
    if not j:
        raise HTTPException(404, "That run has finished or the server restarted. Start it again.")
    return j


@app.get("/api/discover/last/{mode}")
def discover_last(mode: str):
    return discover.last(mode) if mode in ("find", "pie") else None
