"""Quick checks for the logic that is easy to break. Run: python tests/test_core.py (no Claude, no Trading 212 calls)."""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import discover  # noqa: E402
import notify  # noqa: E402


def test_pie_split_adds_up():
    pies = [{"pie": [{"symbol": "A", "pct": 40}, {"symbol": "B", "pct": 35}, {"symbol": "C", "pct": 25}]},
            {"pie": [{"symbol": "A", "pct": 30}, {"symbol": "B", "pct": 30}, {"symbol": "C", "pct": 20}, {"symbol": "D", "pct": 20}]},
            {"pie": [{"symbol": "A", "pct": 34}, {"symbol": "C", "pct": 33}, {"symbol": "E", "pct": 33}]}]
    out = discover._consensus(pies, 3000, 8)
    assert sum(s["pct"] for s in out) == 100, out
    assert {s["symbol"] for s in out} == {"A", "B", "C"}, out  # D and E had only one broker each
    assert all(s["amount"] >= discover.MIN_SLICE for s in out), out


def test_day_change_uses_the_official_close():
    """A 10% fall after hours, still down at the open, must show and alert as a 10% fall."""
    import portfolio
    from types import SimpleNamespace
    fi = {"last_price": 90.0, "previous_close": 90.5, "regular_market_previous_close": 100.0}
    real = portfolio.yf
    try:
        portfolio.yf = SimpleNamespace(Ticker=lambda s: SimpleNamespace(fast_info=fi))
        assert round(portfolio._day_change_fetch("XYZ"), 6) == -10 and [round(x, 6) for x in notify.quote("XYZ")] == [-10, 90, 100]
        fi["regular_market_previous_close"] = float("nan")
        assert portfolio._day_change_fetch("XYZ") is None and notify.quote("XYZ") is None
    finally:
        portfolio.yf = real


def test_watchlist_alert_for_a_stock_you_dont_own():
    sent = []
    notify.send = lambda title, msg, **kw: sent.append(title)
    notify.quote = lambda s: (-1.0, 90.0, 100.0) if s == "ANT" else (0.5, 10.0, 9.95)
    notify.WATCH_BELOW = {"ANT": [110, 100, 83]}
    st = {}
    notify.check_moves(st, [{"symbol": "NVDA", "name": "Nvidia", "type": "STOCK", "weight": 100}])
    assert sent == ["ANT below $110", "ANT below $100"], sent
    notify.check_moves(st, [{"symbol": "NVDA", "name": "Nvidia", "type": "STOCK", "weight": 100}])
    assert len(sent) == 2, "the same level alerted twice"


def test_failed_send_is_retried():
    def boom(*a, **kw):
        raise RuntimeError("ntfy down")
    notify.send = boom
    notify.quote = lambda s: (-8.0, 50.0, 54.0)
    notify.WATCH_BELOW = {}
    st = {}
    try:
        notify.check_moves(st, [{"symbol": "XYZ", "name": "X", "type": "STOCK", "weight": 100}])
    except RuntimeError:
        pass
    assert not any(k.startswith("drop:") for k in st.get("sent", {})), "a failed alert was marked as sent"


def test_only_local_pages_can_use_the_server():
    from fastapi.testclient import TestClient
    import app
    c = TestClient(app.app, base_url="http://127.0.0.1:8000")
    assert c.get("/api/deep-history?prices=false").status_code == 200
    assert TestClient(app.app, base_url="http://attacker.example").get("/api/deep-history?prices=false").status_code == 400
    assert c.get("/api/deep-history?prices=false", headers={"Sec-Fetch-Site": "cross-site"}).status_code == 403
    assert c.get("/api/deep-history?prices=false", headers={"Sec-Fetch-Site": "same-origin"}).status_code == 200



def test_daily_check_skips_a_holding_already_checked_today():
    import daily
    from datetime import datetime
    daily.history = lambda sym: [{"date": datetime.now().astimezone().isoformat(timespec="seconds"), "verdict": "Keep"}]
    daily.get_stock = lambda sym: (_ for _ in ()).throw(AssertionError("fetched data for a holding already done today"))
    assert daily.check({"symbol": "NVDA", "name": "Nvidia", "weight": 50}, None, "daily").endswith("already checked today")



def test_only_major_news_or_a_real_move_triggers_a_full_check():
    import json, tempfile, daily
    from datetime import datetime, timedelta
    ago = lambda **k: (datetime.now().astimezone() - timedelta(**k)).isoformat()
    saved = daily.history, daily.get_stock, daily._save, daily._call, notify.STATE
    notify.STATE = Path(tempfile.mkdtemp()) / "state.json"
    entries = []
    def full(*a): raise RuntimeError("full check")
    def run(price=100.0, major=None, checked=ago(days=1), quiet_today=False):
        notify.STATE.write_text(json.dumps({"major": {"XYZ": major} if major else {}}))
        hist = [{"date": checked, "price": 100.0, "verdict": "Keep"}]
        daily.history = lambda s: ([{"date": ago(), "quiet": True, "verdict": "Keep"}] if quiet_today else []) + hist
        daily.get_stock = lambda s: {"price": {"currentPrice": price}, "news": [{"title": "Random story", "published": ago(minutes=5)}]}
        try:
            return daily.check({"symbol": "XYZ", "name": "Xyz", "weight": 5}, None, "daily").split(": ")[1]
        except RuntimeError as e:
            return str(e)
    try:
        daily._save, daily._call = lambda s, e: entries.append(e), full
        assert run() == "quiet day" and entries[-1]["quiet"]            # a random new headline doesn't count
        assert run(price=102.9) == "quiet day" and run(price=96.9) == "full check"
        assert run(major=ago(hours=1)) == "full check"
        assert run(major=ago(days=2)) == "quiet day"                    # already covered by the last full check
        assert run(checked=ago(days=6, hours=1)) == "full check"
        assert run(quiet_today=True) == "already checked today"
        assert run(quiet_today=True, major=ago(hours=1)) == "full check"   # major news after a quiet morning
    finally:
        daily.history, daily.get_stock, daily._save, daily._call, notify.STATE = saved


def test_major_news_is_saved_for_every_stock_it_is_listed_under():
    import ai
    from datetime import datetime, timezone
    now = datetime.now(timezone.utc).isoformat()
    story, other = ({"url": u, "title": u, "published": now} for u in ("big", "small"))
    saved = ai._claude, notify.get_stock, notify.send
    try:
        notify.get_stock = lambda s: {"news": [story] + ([other] if s == "CCC" else [])} if s != "BBB" else {"news": [other]}
        notify.send = lambda *a, **k: None
        ai._claude = lambda prompt, *a, **k: {"major": [{"id": next(int(l.split(".")[0]) for l in prompt.splitlines() if "] big" in l), "why": "x"}]}
        st = {}
        notify.check_slow(st, [{"symbol": s, "name": s} for s in ("AAA", "BBB", "CCC")])
    finally:
        ai._claude, notify.get_stock, notify.send = saved
    assert st["major"] == {"AAA": now, "CCC": now}, st


def test_scores_decide_the_verdict():
    import deep
    v = lambda mode, b, p, r, d=False, **kw: deep.verdict_from_scores(mode, {"business": b, "price": p, "risk_fit": r, "dealbreaker": d}, **kw)
    assert v("buy", 9, 8, 8) == "Buy"
    assert v("buy", 8, 6, 7) == "Buy gradually"
    assert v("buy", 8, 4, 7) == "Wait"            # good business, too expensive today
    assert v("buy", 3, 9, 9) == "Avoid"           # broken business, however cheap
    assert v("buy", 9, 9, 9, True) == "Avoid"     # dealbreaker overrides everything
    assert v("hold", 9, 6, 3) == "Trim"           # great stock, position too big
    assert v("hold", 7, 6, 6) == "Hold"
    assert v("hold", 7, 6, 6, keep="Keep") == "Keep"
    assert v("hold", 9, 8, 8) == "Add"
    assert v("hold", 2, 9, 9) == "Sell"


def test_every_prompt_builds():
    import deep, daily
    for m in (deep.MODES["buy"], deep.MODES["hold"]):
        text = m["broker"].format(style="x", currency="AUD", rubric=m["rubric"])
        assert "{" not in text and "Wait, Avoid" in text, text[-300:]
    assert "risk_fit" in daily.JUDGE and "{" not in daily.JUDGE



def test_short_verdicts():
    import deep
    v = lambda b, p, r, d=False: deep.verdict_from_scores("short", {"business": b, "price": p, "risk_fit": r, "dealbreaker": d})
    assert v(9, 9, 7) == "Short"
    assert v(7, 7, 5) == "Short a small amount"
    assert v(8, 8, 3) == "Don't short"      # a squeeze would breach their limit
    assert v(9, 9, 9, True) == "Don't short"  # e.g. hard to borrow
    assert v(5, 5, 7) == "Don't short"      # no real case
    m = deep.MODES["short"]
    assert "{" not in m["broker"].format(style="x", currency="AUD", rubric=m["rubric"])


def test_claude2_is_used_only_when_claude1_cannot_run():
    import ai
    real, backup, calls = ai._run_claude, ai.BACKUP_CONFIG, []

    def fake(error):
        def run(*args, env=None):
            calls.append(env and env["CLAUDE_CONFIG_DIR"])
            if env is None:
                raise ai.AIUnavailable(error)
            return {"ok": True}
        return run
    try:
        ai.BACKUP_CONFIG = Path(__file__).parent  # any folder that exists
        for error in ("Claude Code error: You've hit your limit", "Claude Code error: Not logged in"):
            calls.clear()
            ai._run_claude = fake(error)
            assert ai._claude("p", {}, "s") == {"ok": True}
            assert calls == [None, str(ai.BACKUP_CONFIG)]
        calls.clear()
        ai._run_claude = fake("Claude took too long to answer. Try again.")
        try:
            ai._claude("p", {}, "s")
            raise AssertionError("a timeout should not switch accounts")
        except ai.AIUnavailable:
            assert calls == [None]
    finally:
        ai._run_claude, ai.BACKUP_CONFIG = real, backup


def test_value_dcf_and_ranks():
    import value
    ev = value.dcf_ev(100, 0.08, 0.09)
    assert value.dcf_ev(100, 0.12, 0.09) > ev > value.dcf_ev(100, 0.08, 0.11)   # more growth up, higher discount rate down
    assert abs(value.implied_growth(100, ev, 0.09) - 0.08) < 1e-6                 # reverse DCF recovers the growth rate
    peers = [10, 12, 14, 16, 18, 20]
    assert value.pct_rank(10, peers, value.LOW) > value.pct_rank(20, peers, value.LOW)   # lower P/E ranks cheaper
    assert value.pct_rank(None, peers, value.LOW) is None and value.pct_rank(10, peers[:3], value.LOW) is None
    assert value.is_financial({"sector": "Financials", "sub": "Diversified Banks"})
    assert not value.is_financial({"sector": "Financials", "sub": "Transaction & Payment Processing Services"})


def test_value_alert_fires_once_and_rearms():
    from datetime import date
    sent_msgs = []
    real = notify.send
    notify.send = lambda title, msg, **k: sent_msgs.append((title, msg))
    try:
        st = {}
        rev = {"CRM": {"date": "2026-12-23", "review": {"look_price": 130, "fair_low": 145, "fair_high": 210, "trap_risk": "high"}}}
        day = date(2026, 12, 24)
        notify.value_alerts(st, rev, {"CRM": 140}, day)
        assert sent_msgs == []                                  # above the price: nothing
        notify.value_alerts(st, rev, {"CRM": 128}, day)
        notify.value_alerts(st, rev, {"CRM": 125}, day)
        assert len(sent_msgs) == 1 and "$" not in sent_msgs[0][1]  # once, and no money amounts
        notify.value_alerts(st, rev, {"CRM": 140}, day)         # back 5%+ above: re-armed
        notify.value_alerts(st, rev, {"CRM": 129}, day)
        assert len(sent_msgs) == 2
        notify.value_alerts({}, rev, {"CRM": 100}, date(2027, 3, 1))
        assert len(sent_msgs) == 2                              # a review older than 45 days stays quiet
    finally:
        notify.send = real


def test_monthly_scan_runs_once_and_resumes():
    import tempfile
    import monthly
    from datetime import datetime as dt
    from pathlib import Path
    assert monthly.period(dt(2027, 1, 23, 9)) == "2026-12-23" and monthly.period(dt(2027, 1, 23, 10)) == "2027-01-23"
    assert monthly.period(dt(2027, 3, 5, 12)) == "2027-02-23" and monthly.review.MAX_AGE_DAYS < 28 - 7
    saved = (monthly.STATE, monthly.value.DIR, monthly.value.run, monthly.review.run, monthly.notify.send)
    scans, sent, results = [], [], [([1], {"A": "limit"}), ([1, 2], {})]
    try:
        d = Path(tempfile.mkdtemp())
        monthly.STATE, monthly.value.DIR = d / "monthly.json", d
        monthly.STATE.write_text('{"done": "2026-12-23"}')
        monthly.value.run = lambda: (scans.append(1), ([{"score": 50}] * 500, {}))[1]
        monthly.review.run = lambda: results.pop(0)
        monthly.notify.send = lambda *a, **k: sent.append(a[0])
        assert monthly.main(dt(2027, 1, 10, 12)) == "not due"
        assert "next hour" in monthly.main(dt(2027, 1, 23, 10)) and not sent      # hit the plan limit
        assert monthly.main(dt(2027, 1, 23, 11)).startswith("finished")            # carries on without a second scan
        assert monthly.main(dt(2027, 1, 23, 12)) == "not due"
        assert len(scans) == 1 and sent == ["Monthly S&P 500 scan done"]
    finally:
        monthly.STATE, monthly.value.DIR, monthly.value.run, monthly.review.run, monthly.notify.send = saved


def test_only_should_i_buy_is_on_opus():
    import ai, chat, daily, deep, discover, review
    assert {deep.RESEARCH_MODEL, deep.BROKER_MODEL} == {"opus"}
    assert {ai.MODEL, chat.MODEL, daily.MODEL, discover.FULL_MODEL, review.MODEL} == {"sonnet"}
    base = {"amount": 1000, "currency": "AUD", "horizon": "long", "drop": 30}
    assert deep._key("X", base) != deep._key("X", {**base, "research_model": "sonnet"})   # an older Sonnet answer isn't reused


def test_agents_get_no_price_targets_and_no_screen_verdict():
    import json, value, deep
    stock = {"symbol": "XYZ", "is_fund": True, "fetched_at": "x",
             "analysts": {"recommendationKey": "buy", "targetMeanPrice": 200, "targetHighPrice": 250},
             "analyst_detail": {"price_targets": {"mean": 200}, "target_check": {"ok": 1}, "earnings_estimates": [1],
                                "recent_rating_changes": [{"Firm": "A", "ToGrade": "Buy", "currentPriceTarget": 210,
                                                           "priorPriceTarget": 190, "priceTargetAction": "Raises"}]}}
    stock["news"] = [{"title": "Wells Fargo Lifts Target to $165"}, {"title": "Firm sets price target at $200"},
                     {"title": "Company beats revenue targets"}]
    pack = deep._fact_pack(stock)
    assert "beats revenue" in pack                                          # ordinary news stays
    assert "target" not in pack.lower().replace("target_weight", "").replace("revenue targets", "")     # no price target anywhere in the pack
    assert "recommendationKey" in pack and "earnings_estimates" in pack   # ratings and estimates stay
    assert "target" not in json.dumps(deep._broker_numbers(stock, pack)).lower()   # nor in what the brokers see directly
    p = value.DIR / "review" / "ZZTEST.json"
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps({"date": __import__("datetime").date.today().isoformat(), "review": {
        "verdict": "Agree", "real_bucket": "Likely underpriced", "fair_low": 1, "fair_high": 2, "look_price": 1,
        "trap_reason": "peak cycle", "watch_for": "March results"}}))
    try:
        pts = json.dumps(value.review_points("ZZTEST"))
        assert "peak cycle" in pts and "March results" in pts
        assert "underpriced" not in pts and "look_price" not in pts and "fair_" not in pts   # leads only, no verdict
    finally:
        p.unlink()


def test_sp500_page_rows():
    import screen
    d = lambda v, med, score: {"value": v, "sector_median": med, "score": score}
    row = lambda s, bucket: {"symbol": s, "name": s, "sector": "Tech", "score": 50, "bucket": bucket, "fair_value": 80.0, "m": {"price": 100.0,
                             "vetoes": ["net debt 4.7x EBITDA"], "warnings": []},
                             "detail": {"fwd_pe": d(10, 20, 90), "ttm_pe": d(12.8, 13.7, 20), "roe": d(.05, .2, 10)}}
    review = {"date": "2026-12-23", "review": {"real_bucket": "Likely underpriced", "fair_low": 110, "fair_high": 130, "look_price": 90,
                                               "verdict_reason": "cheap", "trap_reason": "debt", "look_reason": "margin"}}
    a, b = screen.rows({"rows": [row("AAA", "Likely overpriced"), row("BBB", "Likely overpriced")]}, {"AAA": review}, {"AAA": 99.0})
    assert (a["rating"], a["alert"], round(a["vs_fair_pct"], 6), round(a["to_alert_pct"], 6), a["live"]) == ("Underpriced", 90, -10, 10, True)   # the AI's view wins
    assert (b["rating"], b["alert"], b["price"], b["vs_fair_pct"], b["live"]) == ("Overpriced", None, 100, 25, False)   # no review: no alert, scan-day price
    assert len(b["why"]["for"]) == 1 and len(b["why"]["against"]) == 1      # 12.8x isn't called high next to a sector at 13.7x
    assert b["why"]["flags"] == ["Heavy debt: 4.7x its yearly operating profit"]


def _ledger():
    t = lambda day, side, shares, amount, profit=None: {"date": day, "utc_day": day, "symbol": "XYZ", "name": "Xyz", "side": side, "shares": shares,
                                                        "price": 1, "currency": "USD", "amount": amount, "fees": 1, "profit": profit, "auto": False}
    return {"trades": [t("2026-01-10", "BUY", 10, 1500), t("2026-02-05", "BUY", 10, 1800), t("2026-02-20", "SELL", 5, 1000, 150)],
            "cash": [{"date": "2026-01-09", "type": "DEPOSIT", "amount": 3000}, {"date": "2026-02-01", "type": "TRANSFER", "amount": 1000},
                     {"date": "2026-02-02", "type": "FEE", "amount": -7}, {"date": "2026-02-25", "type": "WITHDRAW", "amount": -200}],
            "dividends": [{"date": "2026-02-15", "symbol": "XYZ", "amount": 4}]}


def test_history_sums():
    import ledger
    led = _ledger()
    allt, feb = ledger.totals(led), ledger.by_period(led, 7)["2026-02"]
    assert (allt["money_put_in"], allt["money_taken_out"], allt["net_money_put_in"]) == (4000, 200, 3800)   # a transfer in is your money
    assert (allt["shares_bought_for"], allt["bought_minus_sold"]) == (3300, 2300)
    assert (feb["shares_bought_for"], feb["money_put_in"], feb["account_fees"], feb["profit_on_sales"], feb["dividends"]) == (1800, 1000, 7, 150, 4)
    stock = ledger.by_stock(led, {"positions": [{"symbol": "XYZ", "value": 2500}]})[0]
    assert stock["total_gain"] == 2500 + 1000 - 3300 + 4
    assert "money_put_in" not in ledger.totals(led, symbol="XYZ") and ledger.totals(led, symbol="ABC")["buy_trades"] == 0


def test_value_history():
    import ledger
    led = _ledger()
    for x in led["cash"] + led["dividends"]:
        x["utc_day"] = x["date"]
    closes = lambda s, start: ({"2026-01-09": 1.5}, "AUD") if "=X" in s else ({"2026-01-12": 100.0, "2026-02-26": 120.0}, "USD")
    out = ledger.value_history(led, {"currency": "AUD", "positions": []}, closes)
    pts = {p["t"]: p for p in out["points"]}
    assert (pts["2026-01-09"]["value"], pts["2026-01-09"]["put_in"]) == (3000, 3000) and "2026-01-10" not in pts   # weekends are skipped
    assert pts["2026-01-13"]["value"] == 3000 - 1500 + 10 * 100 * 1.5   # the last close carries over a day without one
    assert (pts["2026-02-26"]["value"], pts["2026-02-26"]["put_in"]) == (4000 - 200 - 7 + 4 - 3300 + 1000 + 15 * 120 * 1.5, 3800)
    assert ledger.value_history(led, {"currency": "AUD", "positions": []}, lambda s, start: ({}, None))["left_out"] == ["XYZ"]


def test_holding_gain_over_a_period():
    import ledger
    px = {"2026-01-30": 110.0, "2026-02-27": 130.0}
    closes = lambda s, start: ({"2026-01-30": 1.5, "2026-02-27": 1.6}, "AUD") if "=X" in s else (px, "USD")
    out = ledger.performance(_ledger(), {"currency": "AUD", "positions": []}, "2026-02-01", "2026-02-28", closes)
    h = out["holdings"][0]
    assert (h["value_at_start"], h["value_at_end"]) == (10 * 110 * 1.5, 15 * 130 * 1.6)
    assert h["gain"] == 3120 - 1650 - 1800 + 1000 + 4 == out["all_holdings"]["gain"]
    gone = ledger.performance(_ledger(), {"currency": "AUD", "positions": []}, "2026-02-01", "2026-02-28", lambda s, start: ({}, None))
    assert gone["no_price_data_so_left_out"] == ["XYZ"] and not gone["holdings"]   # said, not guessed


def test_chat_looks_things_up_then_answers():
    import ai, chat, ledger
    pf = {"currency": "AUD", "day_pl": 1.0, "pending_orders": [], "positions": [],
          "account": {"id": 99887766, "totalValue": 4000.0, "cash": {}, "investments": {}}}
    prompts, none = [], {"columns": [], "rows": []}
    q = {"tool": "totals", "symbol": "XYZ", "start": "2026-02-01", "end": "2026-02-28"}
    replies = [{"lookups": [q], "answer": "", "table": none, "web_sources": []},
               {"lookups": [], "answer": "You bought **A$1,800.00**.", "table": none, "web_sources": []}]
    saved = ai._claude, ledger.load
    try:
        ledger.load = _ledger
        ai._claude = lambda prompt, *a, **k: (prompts.append(prompt), replies.pop(0))[1]
        out = chat.ask("How much XYZ did I buy in February?", [], "", pf)
    finally:
        ai._claude, ledger.load = saved
    assert out["answer"].startswith("You bought") and out["table"] is None and out["sources"] == ["Trading 212"]
    assert '"shares_bought_for":1800' in prompts[1].split("Lookup results:")[1]
    assert chat.lookup({"tool": "sum", "numbers": [10, 5.5, -3]}, _ledger(), pf) == {"sum": 12.5}
    assert chat.lookup({"tool": "percent", "numbers": [5, 20]}, _ledger(), pf) == {"percent": 25.0}
    assert "99887766" not in prompts[0]                                    # the account number never leaves
    assert "error" in chat.lookup({**q, "symbol": "../x"}, _ledger(), pf) and "error" in chat.lookup({**q, "start": "soon"}, _ledger(), pf)


if __name__ == "__main__":
    for name, fn in list(globals().items()):
        if name.startswith("test_"):
            fn()
            print("ok ", name)
