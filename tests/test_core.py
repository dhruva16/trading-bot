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


if __name__ == "__main__":
    for name, fn in list(globals().items()):
        if name.startswith("test_"):
            fn()
            print("ok ", name)
