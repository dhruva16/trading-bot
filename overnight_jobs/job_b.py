"""Job B: prompt-hardening & consistency stress test. 5 tickers x 3 variants x 3 repeats on a frozen snapshot.
Outputs: results/stress_test/{ticker}_{variant}_run{n}.json and summary.csv. Re-running skips finished runs.
Web search is OFF here so every run sees exactly the same frozen numbers and news (pure prompt/LLM variance)."""
import csv
import json
import threading
import traceback
from concurrent.futures import ThreadPoolExecutor

from common import RESULTS, STOP, STOP_REASON, Stopped, jdump, log, portfolio, run_pipeline, snapshot

OUT = RESULTS / "stress_test"
OUT.mkdir(parents=True, exist_ok=True)
CSV = OUT / "summary.csv"
COLS = ["ticker", "variant", "run_id", "verdict", "conviction_score", "quality_score", "value_score"]
VARIANTS = ["baseline", "strict_quant", "aggressive_bear"]
REPEATS = 3
_csv_lock = threading.Lock()
NOT_OWNED_CANDIDATES = ["NVDA", "AAPL", "TSM", "AMD", "MSFT", "COST"]


def pick_tickers(pf):
    p = RESULTS / "stress_test" / "tickers.json"
    if p.exists():
        return json.loads(p.read_text())
    pos = [x for x in pf["positions"] if x.get("symbol")]
    owned = {x["symbol"] for x in pos}
    stocks = [x for x in pos if x["type"] != "ETF"]
    etfs = [x for x in pos if x["type"] == "ETF"]
    chosen, why = [], {}

    def add(sym, reason):
        if sym and sym not in chosen and len(chosen) < 5:
            chosen.append(sym)
            why[sym] = reason
    if stocks:
        add(stocks[0]["symbol"], "largest stock holding")
    if etfs:
        add(etfs[0]["symbol"], "largest ETF holding")
    add("RHM.DE", "non-US listing" + (" (owned)" if "RHM.DE" in owned else " (not owned)"))
    if stocks:
        rest = [x for x in stocks if x["symbol"] not in chosen]
        if rest:
            add(min(rest, key=lambda x: x["weight"])["symbol"], "smallest stock holding")
    add(next((s for s in NOT_OWNED_CANDIDATES if s not in owned), None), "not owned")
    for x in pos:  # top up if the portfolio is tiny
        add(x["symbol"], "filler holding")
    jdump(p, {"tickers": chosen, "why": why})
    return {"tickers": chosen, "why": why}


def append_csv(row):
    with _csv_lock:
        new = not CSV.exists()
        with open(CSV, "a", newline="") as f:
            w = csv.DictWriter(f, fieldnames=COLS)
            if new:
                w.writeheader()
            w.writerow({k: row[k] for k in COLS})
            f.flush()


def one(sym, variant, n, stock, pf):
    out = OUT / f"{sym}_{variant}_run{n}.json"
    if out.exists() or STOP.is_set():
        return
    log(f"B {sym} {variant} run{n} ...")
    try:
        r = run_pipeline(sym, stock, pf, variant=variant, premortem=False, web=False, tag=f"B{n}:")
        r["run_id"] = n
        jdump(out, r)
        append_csv({"ticker": sym, "variant": variant, "run_id": n, **{k: r[k] for k in COLS[3:]}})
        log(f"  B {sym} {variant} run{n}: {r['verdict']} conv {r['conviction_score']} Q{r['quality_score']} V{r['value_score']}")
    except Stopped:
        pass
    except Exception as e:  # noqa: BLE001
        log(f"  B {sym} {variant} run{n} FAILED: {e}")
        jdump(OUT / "_errors" / f"{sym}_{variant}_run{n}.json", {"error": str(e), "trace": traceback.format_exc()})


def main():
    pf = portfolio()
    sel = pick_tickers(pf)
    log(f"Job B tickers: {sel}")
    snaps = {}
    for s in sel["tickers"]:  # freeze once, before any loop
        try:
            snaps[s] = snapshot(s)
        except Exception as e:  # noqa: BLE001
            log(f"snapshot {s} failed: {e}")
    # Each pipeline already runs up to 5 calls in parallel; run 2 pipelines at once, the global
    # semaphore in common.call keeps total concurrent Claude calls at 5.
    jobs = [(s, v, n) for n in range(1, REPEATS + 1) for s in snaps for v in VARIANTS]
    with ThreadPoolExecutor(2) as ex:
        list(ex.map(lambda a: one(a[0], a[1], a[2], snaps[a[0]], pf), jobs))
    if STOP.is_set():
        log(f"Job B stopped early: {STOP_REASON['why']}")
    log("Job B finished.")


if __name__ == "__main__":
    main()
