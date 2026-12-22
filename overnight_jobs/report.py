"""Builds results/MORNING_REPORT.md from whatever Job A and Job B have saved so far."""
import csv
import json
import statistics as st
from collections import Counter, defaultdict
from datetime import datetime

from common import RESULTS, usage_total

AUDIT, STRESS = RESULTS / "audit", RESULTS / "stress_test"


def fmt(x):
    return "–" if x is None else (f"{x:.1f}" if isinstance(x, float) else str(x))


def sd(xs):
    xs = [x for x in xs if isinstance(x, (int, float))]
    return round(st.pstdev(xs), 2) if len(xs) > 1 else None


def mean(xs):
    xs = [x for x in xs if isinstance(x, (int, float))]
    return round(st.mean(xs), 1) if xs else None


def main():
    L = []
    w = L.append
    w(f"# Morning report: portfolio audit & prompt stress test")
    w(f"_Generated {datetime.now().astimezone().strftime('%Y-%m-%d %H:%M %Z')}_\n")

    pf = json.loads((RESULTS / "portfolio_snapshot.json").read_text()) if (RESULTS / "portfolio_snapshot.json").exists() else None
    positions = [p for p in (pf or {}).get("positions", []) if p.get("symbol")]
    audits = {f.stem: json.loads(f.read_text()) for f in sorted(AUDIT.glob("*.json")) if not f.name.startswith("_")} if AUDIT.exists() else {}
    syn_p = AUDIT / "_PORTFOLIO_SYNTHESIS.json"
    syn = json.loads(syn_p.read_text()) if syn_p.exists() else None
    stopped = json.loads((RESULTS / "logs" / "STOPPED.json").read_text()) if (RESULTS / "logs" / "STOPPED.json").exists() else None
    rows = list(csv.DictReader(open(STRESS / "summary.csv"))) if (STRESS / "summary.csv").exists() else []
    tick = json.loads((STRESS / "tickers.json").read_text()) if (STRESS / "tickers.json").exists() else {"tickers": [], "why": {}}
    expected_b = len(tick["tickers"]) * 9

    # ---------- headline ----------
    w("## Read this first")
    if syn:
        w(syn["executive_summary"] + "\n")
    elif audits:
        w("The Chief Risk Officer synthesis did not run; per-holding results are below.\n")
    if audits:
        c = Counter(a["verdict"] for a in audits.values())
        w(f"- **Job A**: {len(audits)}/{len(positions)} holdings audited. Verdicts: "
          + ", ".join(f"{k} {v}" for k, v in c.most_common()) + ".")
    w(f"- **Job B**: {len(rows)}/{expected_b} stress-test runs finished on {len(tick['tickers'])} tickers.")
    if stopped:
        w(f"- **Incomplete**: see the section at the end.")
    w("")

    # ---------- Job A ----------
    w("## Job A: portfolio red-team audit + Dec-2027 pre-mortem\n")
    if audits:
        w("| Holding | Weight | Verdict | Conviction | Quality | Value | Pre-mortem prob. | Failure mechanism | Risk manager action |")
        w("|---|---:|---|---:|---:|---:|---|---|---|")
        for a in sorted(audits.values(), key=lambda a: -a["weight_pct"]):
            mech = (a.get("pre_mortem_mechanism") or "").replace("|", "/").replace("\n", " ")
            act = (a.get("risk_manager_action") or "").replace("|", "/").replace("\n", " ")
            w(f"| {a['ticker']} | {a['weight_pct']:.1f}% | **{a['verdict']}** ({a['raw_call']}) | {fmt(a['conviction_score'])} | "
              f"{fmt(a['quality_score'])} | {fmt(a['value_score'])} | {a.get('pre_mortem_probability') or '–'} | {mech[:220]} | {act[:220]} |")
        w("")
    if syn:
        w("### Hidden correlation clusters")
        for cl in syn["correlation_clusters"]:
            w(f"- **{cl['name']}** ({', '.join(cl['holdings'])}; {fmt(cl['combined_weight_pct'])}% combined): "
              f"{cl['shared_failure_mode']} _Why hidden:_ {cl['why_hidden']} _Watch:_ {cl['what_to_watch']}")
        w("\n### Weakest links (worst risk-to-reward now)")
        for wl in sorted(syn["weakest_links"], key=lambda x: x["rank"]):
            w(f"{int(wl['rank'])}. **{wl['ticker']}** ({fmt(wl['weight_pct'])}%): {wl['why_worst_risk_reward']} "
              f"→ _{wl['suggested_action']}_")
        b = syn["portfolio_blind_spot"]
        w(f"\n### Portfolio-wide blind spot\n**{b['event']}** (severity {b['severity']}, ~{fmt(b['pct_of_portfolio_hit'])}% "
          f"of the portfolio hit: {', '.join(b['holdings_hit'])}).\n\n{b['mechanism']}\n\n_Mitigation:_ {b['mitigation']}")
        w("\n### Top red flags")
        for f in syn["top_red_flags"]:
            w(f"- {f}")
        w(f"\n### Concentration\n{syn['concentration_notes']}")
        w("\n### Quarterly watchlist (most important triggers)")
        for q in syn["quarterly_watchlist"]:
            w(f"- **{q['ticker']}**: {q['trigger']}")
        w("")
    if audits:
        w("### Per-holding pre-mortems and early-warning triggers")
        for a in sorted(audits.values(), key=lambda a: -a["weight_pct"]):
            w(f"\n**{a['ticker']}** ({a['name']}, {a['weight_pct']:.1f}%): {a.get('pre_mortem_category') or ''} risk, "
              f"probability {a.get('pre_mortem_probability') or '–'}")
            if a.get("pre_mortem_narrative"):
                w(f"> {a['pre_mortem_narrative']}")
            for t in a.get("early_warning_triggers") or []:
                w(f"- {t['metric']}: {t['threshold']} _(check: {t['where_to_check']})_")
        w("\nFull debates: `results/audit/{ticker}.json` (key `full_run`).\n")

    # ---------- Job B ----------
    w("## Job B: prompt-hardening & consistency stress test\n")
    if tick["tickers"]:
        w("Tickers: " + ", ".join(f"{t} ({tick['why'].get(t, '')})" for t in tick["tickers"]) + ".")
        w("Each run used the same frozen data snapshot with web search switched off, so differences come only "
          "from the prompt variant and model randomness.\n")
    if rows:
        for r in rows:
            for k in ("conviction_score", "quality_score", "value_score"):
                r[k] = float(r[k]) if r[k] not in ("", None) else None
        by = defaultdict(list)
        for r in rows:
            by[(r["ticker"], r["variant"])].append(r)
        w("### Verdict consistency per ticker and variant")
        w("| Ticker | Variant | Runs | Verdicts | Agreement | Conviction mean (sd) | Quality mean (sd) | Value mean (sd) |")
        w("|---|---|---:|---|---:|---|---|---|")
        for (t, v), rs in sorted(by.items()):
            vc = Counter(r["verdict"] for r in rs)
            agree = vc.most_common(1)[0][1] / len(rs)
            w(f"| {t} | {v} | {len(rs)} | {', '.join(f'{k}×{n}' for k, n in vc.most_common())} | {agree:.0%} | "
              + " | ".join(f"{fmt(mean([r[k] for r in rs]))} ({fmt(sd([r[k] for r in rs]))})"
                           for k in ("conviction_score", "quality_score", "value_score")) + " |")
        w("\n### Prompt comparison (averaged over tickers)")
        w("| Variant | Runs | Verdict stability¹ | Avg within-cell conviction sd | Avg conviction | Avg quality | Avg value | BUY / HOLD / AVOID |")
        w("|---|---:|---:|---:|---:|---:|---:|---|")
        for v in ("baseline", "strict_quant", "aggressive_bear"):
            cells = [rs for (t, vv), rs in by.items() if vv == v]
            allr = [r for rs in cells for r in rs]
            if not allr:
                continue
            stab = mean([Counter(r["verdict"] for r in rs).most_common(1)[0][1] / len(rs) for rs in cells if len(rs) > 1])
            csd = mean([sd([r["conviction_score"] for r in rs]) for rs in cells if len(rs) > 1])
            vc = Counter(r["verdict"] for r in allr)
            w(f"| {v} | {len(allr)} | {fmt(stab)} | {fmt(csd)} | {fmt(mean([r['conviction_score'] for r in allr]))} | "
              f"{fmt(mean([r['quality_score'] for r in allr]))} | {fmt(mean([r['value_score'] for r in allr]))} | "
              f"{vc.get('BUY', 0)} / {vc.get('HOLD', 0)} / {vc.get('AVOID', 0)} |")
        w("\n¹ Share of repeats that agree with the most common verdict in each ticker/variant cell (1.0 = always the same), "
          "averaged over cells with 2+ runs.")
        # verdict shift vs baseline
        shifts = []
        for t in tick["tickers"]:
            base = Counter(r["verdict"] for r in by.get((t, "baseline"), []))
            if not base:
                continue
            bmode = base.most_common(1)[0][0]
            for v in ("strict_quant", "aggressive_bear"):
                c = Counter(r["verdict"] for r in by.get((t, v), []))
                if c and c.most_common(1)[0][0] != bmode:
                    shifts.append(f"{t}: baseline {bmode} → {v} {c.most_common(1)[0][0]}")
        w("\n### Where a variant flipped the majority verdict")
        w("\n".join(f"- {s}" for s in shifts) if shifts else "- None: every variant kept the baseline's majority verdict.")
        w("")
    else:
        w("No stress-test runs finished.\n")

    # ---------- usage / method ----------
    u = usage_total()
    w("## Usage")
    w(f"- Claude calls: {u['calls_ok']} succeeded, {u['calls_failed']} failed attempts.")
    w(f"- Equivalent API cost: about US${u['cost_usd']} (counts against the Claude plan, not billed separately).")
    w(f"- Tokens: {u['input_tokens']:,} in, {u['output_tokens']:,} out; {u['searches']} web searches; "
      f"{round(u['claude_seconds'] / 60)} min of model time.\n")
    w("## How this was run (choices made overnight)")
    w("- Pipeline = the app's 7-agent debate (5 researchers → 2 rebuttals → fact-checker → 3 brokers), re-implemented in "
      "`overnight_jobs/common.py` from `deep.py`'s prompt constants without touching the app's cache or track record. "
      "Researchers/debate/fact-check on Sonnet, brokers and CRO on Opus. Investor: AUD 1,000, long horizon, 25% drop tolerance.")
    w("- Verdict mapping: Buy / Buy gradually → BUY; Wait or a 3-way split → HOLD; Avoid → AVOID. "
      "conviction_score = average of the 3 brokers' 1-10 conviction; quality_score from the Quality broker; value_score from the Value broker.")
    w("- Pre-mortem: Bear A and Bear B each write one; the Risk manager receives both and writes the final pre-mortem, "
      "triggers and an action for the existing position.")
    w("- Job A used live web search; Job B switched web search off so every run sees the identical frozen snapshot.")
    w("- Snapshots: `results/snapshots/`, portfolio: `results/portfolio_snapshot.json`, logs: `results/logs/`.\n")

    if stopped or len(audits) < len(positions) or not syn or len(rows) < expected_b:
        w("## Incomplete")
        if stopped:
            w(f"- Stopped launching new runs at {stopped['at'][:16]}: {stopped['why']}.")
        missing_a = [p["symbol"] for p in positions if p["symbol"] not in audits]
        if missing_a:
            w(f"- Job A holdings not audited: {', '.join(missing_a)}.")
        if not syn:
            w("- Job A Chief Risk Officer synthesis not written.")
        if len(rows) < expected_b:
            w(f"- Job B: {len(rows)}/{expected_b} runs done.")
        errs = list(RESULTS.glob("*/_errors/*.json"))
        if errs:
            w(f"- {len(errs)} runs errored (details in `results/*/_errors/`).")
        w("- Re-running the task continues from where it stopped: finished files are skipped.\n")

    w("---\n_This is AI-generated opinion from a team of Claude agents, not financial advice. Verify numbers before acting._")
    (RESULTS / "MORNING_REPORT.md").write_text("\n".join(L))
    print("report written")


if __name__ == "__main__":
    main()
