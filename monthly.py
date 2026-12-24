"""Monthly refresh behind the underpriced-stock alerts: the S&P 500 scan (value.py), then the Sonnet reviews (review.py).

launchd starts this every hour; it only works when a run is due (from 10 AM on the 23rd, after the morning check) and
not finished. So if the Mac was off or the Claude plan hit its limit, the next hour carries on: finished reviews are kept.
"""
import json
import traceback
from datetime import date, datetime, timedelta

import notify
import review
import value

STATE = value.DIR / "monthly.json"
DAY, START_HOUR = 23, 10
MIN_SCORED = 450    # fewer than this means Yahoo was failing: keep the old scan and try again
MAX_TRIES = 24      # then finish with whatever was reviewed, and say so


def period(now):
    """The latest 23rd (10 AM) that has passed."""
    start = now.replace(day=DAY, hour=START_HOUR, minute=0, second=0, microsecond=0)
    if now < start:
        start = (start.replace(day=1) - timedelta(days=1)).replace(day=DAY)
    return start.date().isoformat()


def main(now=None):
    st = json.loads(STATE.read_text()) if STATE.exists() else {}
    due = period(now or datetime.now())
    if st.get("done", "") >= due:
        return "not due"
    if st.get("period") != due:
        st = {"done": st.get("done", ""), "period": due, "scanned": False, "tries": 0}
    st["tries"] += 1
    STATE.write_text(json.dumps(st))   # saved first, so a crash still counts as a try

    problem = None
    try:
        if not st["scanned"]:
            f = value.DIR / "scores.json"
            old = f.read_text() if f.exists() else None
            rows, _ = value.run()
            scored = sum(r["score"] is not None for r in rows)
            if scored < MIN_SCORED:
                if old:
                    f.write_text(old)
                raise RuntimeError(f"only {scored} stocks could be scored")
            st["scanned"] = True
            STATE.write_text(json.dumps(st))
        done, errors = review.run()
        if errors:
            problem = f"{len(errors)} of {len(done) + len(errors)} reviews not done"
    except Exception as e:
        traceback.print_exc()
        problem = str(e)[:150]

    if problem and st["tries"] < MAX_TRIES:
        return f"try {st['tries']}: {problem}; trying again next hour"
    st["done"] = due
    STATE.write_text(json.dumps(st))
    if problem:
        notify.send("Monthly S&P 500 scan incomplete", f"{problem}. Alerts for stocks that weren't refreshed stop 45 days "
                    "after their last review.", priority=4, tags=["warning"])
    else:
        notify.send("Monthly S&P 500 scan done", f"{len(done)} stocks reviewed. Underpriced-stock alerts now use the new prices.",
                    tags=["mag"])
    return f"finished: {problem or 'all reviewed'}"


if __name__ == "__main__":
    print(datetime.now().isoformat(timespec="minutes"), main(), flush=True)
