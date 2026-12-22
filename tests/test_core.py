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


if __name__ == "__main__":
    for name, fn in list(globals().items()):
        if name.startswith("test_"):
            fn()
            print("ok ", name)
