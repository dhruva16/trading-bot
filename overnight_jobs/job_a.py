"""Job A: full portfolio red-team audit + 1-year pre-mortem, then a Chief Risk Officer synthesis.
Outputs: results/audit/{ticker}.json, results/audit/_PORTFOLIO_SYNTHESIS.json. Re-running skips finished files."""
import json
import traceback

from common import (RESULTS, Stopped, STOP, STOP_REASON, call, deep, jdump, log, obj, S, N, arr, enum,
                    portfolio, run_pipeline, snapshot)

AUDIT = RESULTS / "audit"
AUDIT.mkdir(parents=True, exist_ok=True)

CRO_SYSTEM = """You are the Chief Risk Officer of a small family office, reviewing the red-team audit of one \
investor's whole Trading 212 portfolio (an Australian beginner investor, long horizon, uncomfortable with falls \
over ~25%). For every holding you get the audit summary: portfolio weight, verdict, scores, the risk manager's \
1-year pre-mortem (assume Dec 2027, stock -40%) and its early-warning triggers. Today's date is {today}.
Think across holdings, not one at a time. Be specific and quantitative (use the weights). Plain English.
1. Hidden correlation clusters: groups of 2-4 holdings that share the SAME underlying failure mode (the same \
customer, supply chain, macro driver, valuation regime or theme), including overlap hidden inside ETFs. Add up \
their combined weight.
2. Weakest links: the 3 holdings with the worst risk-to-reward right now, ranked, with the reason and an action.
3. One portfolio-wide blind spot: a single macro event that would hurt MORE THAN HALF the portfolio (by weight) \
at once, the mechanism, which holdings, the share of the portfolio hit, and how to mitigate it.
No web search: use only the audits given."""

CRO_SCHEMA = obj(
    executive_summary={**S, "description": "4-6 sentences for the investor to read first."},
    correlation_clusters=arr(obj(name=S, holdings=arr(S), combined_weight_pct=N, shared_failure_mode=S,
                                 why_hidden=S, what_to_watch=S), "2-4 clusters."),
    weakest_links=arr(obj(rank=N, ticker=S, weight_pct=N, why_worst_risk_reward=S, suggested_action=S),
                      "Exactly 3, worst first."),
    portfolio_blind_spot=obj(event=S, mechanism=S, holdings_hit=arr(S), pct_of_portfolio_hit=N,
                             severity=enum("Low", "Medium", "High"), mitigation=S),
    concentration_notes=S,
    top_red_flags=arr(S, "3-6 specific red flags across the portfolio, most urgent first."),
    quarterly_watchlist=arr(obj(ticker=S, trigger=S), "The 5-8 most important early-warning triggers portfolio-wide."),
)


def summary_row(r, weight, pos):
    risk = (r["brokers"] or {}).get("risk") or {}
    pm = risk.get("pre_mortem") or {}
    return {
        "ticker": r["ticker"], "name": r["name"], "t212": pos.get("t212"), "type": pos.get("type"),
        "weight_pct": round(weight, 2), "verdict": r["verdict"], "raw_call": r["raw_call"],
        "conviction_score": r["conviction_score"], "quality_score": r["quality_score"], "value_score": r["value_score"],
        "pre_mortem_narrative": pm.get("narrative"),
        "pre_mortem_mechanism": pm.get("failure_mechanism"), "pre_mortem_category": pm.get("category"),
        "pre_mortem_probability": pm.get("probability"),
        "early_warning_triggers": pm.get("early_warning_triggers") or [],
        "risk_manager_action": risk.get("risk_manager_action"),
        "bear_pre_mortems": {k: (r["research"].get(k) or {}).get("pre_mortem") for k in ("bear_a", "bear_b")},
        "gain_loss_pct": pos.get("pl_pct"),
    }


def main():
    pf = portfolio()
    positions = [p for p in pf["positions"] if p.get("symbol")]
    skipped = [p.get("t212") for p in pf["positions"] if not p.get("symbol")]
    if skipped:
        log(f"No Yahoo symbol for: {skipped} (skipped)")
    log(f"Job A: {len(positions)} holdings: " + ", ".join(f"{p['symbol']} {p['weight']:.1f}%" for p in positions))

    for p in positions:  # freeze every snapshot first (also gives the brokers sectors)
        try:
            snapshot(p["symbol"])
        except Exception as e:  # noqa: BLE001
            log(f"snapshot {p['symbol']} failed: {e}")

    for p in positions:
        sym = p["symbol"]
        out = AUDIT / f"{sym}.json"
        if out.exists():
            log(f"skip {sym} (done)")
            continue
        if STOP.is_set():
            break
        log(f"audit {sym} ({p['weight']:.1f}%) ...")
        try:
            stock = snapshot(sym)
            r = run_pipeline(sym, stock, pf, premortem=True, web=True, tag="A:")
            row = summary_row(r, p["weight"], p)
            jdump(out, {**row, "full_run": r})
            log(f"  {sym}: {row['verdict']} conv {row['conviction_score']} Q{row['quality_score']} "
                f"V{row['value_score']} PM {row['pre_mortem_probability']} ({r['seconds']}s)")
        except Stopped:
            break
        except Exception as e:  # noqa: BLE001
            log(f"  {sym} FAILED: {e}")
            jdump(AUDIT / "_errors" / f"{sym}.json", {"error": str(e), "trace": traceback.format_exc()})

    done = sorted(f for f in AUDIT.glob("*.json") if not f.name.startswith("_"))
    syn = AUDIT / "_PORTFOLIO_SYNTHESIS.json"
    if STOP.is_set():
        log(f"Job A stopped early: {STOP_REASON['why']}")
        return
    if syn.exists():
        log("synthesis exists, skip")
        return
    if len(done) < 2:
        log("Not enough audits for a synthesis.")
        return
    rows = [{k: v for k, v in json.loads(f.read_text()).items() if k != "full_run"} for f in done]
    missing = [p["symbol"] for p in positions if not (AUDIT / f"{p['symbol']}.json").exists()]
    ctx = {"currency": pf["currency"], "total_value": (pf["account"] or {}).get("totalValue"),
           "real_exposure_top": [{"symbol": e["symbol"], "pct": round(e["pct"], 1), "funds": e.get("funds")}
                                 for e in pf.get("exposure", [])],
           "duplicate_funds": pf.get("duplicates"), "not_audited": missing}
    prompt = f"Portfolio context:\n{json.dumps(ctx, default=str)}\n\nPer-holding audits:\n{json.dumps(rows, default=str)}"
    from datetime import date
    log("CRO synthesis ...")
    try:
        r = call("A:CRO", prompt, CRO_SCHEMA, CRO_SYSTEM.format(today=date.today().isoformat()), "",
                 deep.BROKER_MODEL, timeout=600)
    except Stopped:
        return
    if r:
        jdump(syn, {**r, "holdings_included": [x["ticker"] for x in rows], "not_audited": missing})
        log("synthesis saved")
    else:
        log("synthesis FAILED")


if __name__ == "__main__":
    main()
