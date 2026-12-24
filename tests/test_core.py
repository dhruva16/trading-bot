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
    import ai, daily, deep, discover, review
    assert {deep.RESEARCH_MODEL, deep.BROKER_MODEL} == {"opus"}
    assert {ai.MODEL, daily.MODEL, discover.FULL_MODEL, review.MODEL} == {"sonnet"}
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


if __name__ == "__main__":
    for name, fn in list(globals().items()):
        if name.startswith("test_"):
            fn()
            print("ok ", name)
