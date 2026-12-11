"""Benchmark runner for invoices_20.json across api, rpa, and agent approaches."""

import argparse
import csv
import json
import sys
import time
from pathlib import Path

ROOT_DIR = Path(__file__).resolve().parent.parent
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

from agent import agent_invoice
from log_spend import BudgetExceededError, check_budget
from rpa import playwright_web_invoice
from tally_api import post_invoice as tally_post

DATA_PATH = ROOT_DIR / "data" / "invoices_20.json"
RESULTS_CSV = ROOT_DIR / "benchmark" / "results" / "results.csv"


def classify_outcome(expected: str, actual_status: str) -> str:
    """Compare actual status against expected_outcome to detect caught vs silent failures."""
    if expected == "error":
        return "caught" if actual_status != "success" else "silent_failure"
    if expected == "success":
        return "ok" if actual_status == "success" else "unexpected_error"
    return "unknown"


def dispatch_invoice(approach: str, invoice: dict) -> tuple[dict, float]:
    """Execute one invoice through the chosen approach and return (result_dict, cost_usd)."""
    if approach == "api":
        return tally_post.post_invoice(invoice), 0.0
    if approach == "rpa":
        return playwright_web_invoice.post_invoice(invoice), 0.0
    if approach == "agent":
        check_budget()
        res = agent_invoice.post_invoice(invoice)
        return res, float(res.get("cost_usd", 0.0))
    raise ValueError(f"Unsupported approach: {approach}")


def run_benchmark(approach: str, data_path: Path = DATA_PATH, results_csv: Path = RESULTS_CSV) -> int:
    """Run all invoices in invoices_20.json, write results.csv, and print a summary."""
    invoices = json.loads(data_path.read_text(encoding="utf-8"))
    results_csv.parent.mkdir(parents=True, exist_ok=True)

    rows: list[dict] = []
    silent_failures: list[str] = []
    matched_expected = 0
    total_cost = 0.0
    total_time = 0.0

    for idx, invoice in enumerate(invoices, start=1):
        inv_no = str(invoice.get("invoice_number") or f"ROW-{idx}")
        expected = str(invoice.get("expected_outcome", "success"))
        t0 = time.perf_counter()
        try:
            res, cost_usd = dispatch_invoice(approach, invoice)
        except BudgetExceededError as exc:
            print(f"STOPPED on {inv_no}: {exc}", file=sys.stderr)
            break
        elapsed = round(time.perf_counter() - t0, 4)

        status = str(res.get("status", "error"))
        failure_check = classify_outcome(expected, status)
        if failure_check in ("ok", "caught"):
            matched_expected += 1
        if failure_check == "silent_failure":
            silent_failures.append(f"{inv_no} ({invoice.get('failure_reason', 'bad_case')})")

        total_cost += cost_usd
        total_time += elapsed
        rows.append(
            {
                "index": idx,
                "approach": approach,
                "invoice_number": inv_no,
                "expected_outcome": expected,
                "status": status,
                "error_code": res.get("error_code") or "",
                "failure_check": failure_check,
                "time_sec": f"{elapsed:.4f}",
                "cost_usd": f"{cost_usd:.6f}",
            }
        )

    fieldnames = [
        "index",
        "approach",
        "invoice_number",
        "expected_outcome",
        "status",
        "error_code",
        "failure_check",
        "time_sec",
        "cost_usd",
    ]
    with results_csv.open("w", newline="", encoding="utf-8") as fh:
        writer = csv.DictWriter(fh, fieldnames=fieldnames)
        writer.writeheader()
        writer.writerows(rows)

    total_ran = len(rows)
    success_rate = (matched_expected / total_ran * 100.0) if total_ran else 0.0
    print(f"\n=== Benchmark Summary ({approach}) ===")
    print(f"Invoices processed : {total_ran}/{len(invoices)}")
    print(f"Expected-match rate: {matched_expected}/{total_ran} ({success_rate:.1f}%)")
    print(f"Total time (s)     : {total_time:.4f}")
    print(f"Total cost (USD)   : ${total_cost:.6f}")
    print(f"Silent failures    : {len(silent_failures)}")
    if silent_failures:
        for item in silent_failures:
            print(f"  - {item}")
    print(f"Results written to : {results_csv}")
    return 0


def main() -> int:
    """Parse CLI arguments and run the invoice benchmark."""
    parser = argparse.ArgumentParser(description="Run the 20-invoice benchmark.")
    parser.add_argument("--approach", choices=["api", "rpa", "agent"], required=True)
    args = parser.parse_args()
    return run_benchmark(args.approach)


if __name__ == "__main__":
    raise SystemExit(main())
