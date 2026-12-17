"""Run rpa/odoo_invoice_playwright.py --dry-run across a benchmark directory."""

import argparse
import csv
import json
import subprocess
import sys
import time
from pathlib import Path

ROOT_DIR = Path(__file__).resolve().parent.parent
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

from agent.odoo_readonly import _open_list_and_wait, open_readonly_session

BENCHMARK_DIR = ROOT_DIR / "data" / "benchmark"
EXPECTED_PATH = BENCHMARK_DIR / "expected.json"
RPA_SCRIPT = ROOT_DIR / "rpa" / "odoo_invoice_playwright.py"
RESULTS_CSV = ROOT_DIR / "benchmark" / "results_rpa_dryrun.csv"

DUPLICATE_CODES = {"DUPLICATE_BLOCKED", "POSSIBLE_DUPLICATE", "REFERENCE_EXISTS"}
INFRA_ERROR_CODES = {
    "ODOO_TIMEOUT",
    "ODOO_LOGIN_FAILED",
    "ODOO_NAVIGATION_FAILED",
    "ODOO_ERROR",
    "ODOO_MISSING_CREDENTIALS",
    "TIMEOUT",
    "MISSING_CREDENTIALS",
    "PLAYWRIGHT_NOT_INSTALLED",
    "LOGIN_FIELD_EMPTY",
    "LOGIN_FAILED",
    "NAVIGATE_FAILED",
}


def _extract_json(stdout_text: str) -> dict | None:
    """Parse JSON object from subprocess stdout even if log lines precede it."""
    txt = (stdout_text or "").strip()
    if not txt:
        return None
    try:
        parsed = json.loads(txt)
        return parsed if isinstance(parsed, dict) else None
    except Exception:
        pass
    start = txt.find("{")
    end = txt.rfind("}")
    if start != -1 and end > start:
        try:
            parsed = json.loads(txt[start : end + 1])
            return parsed if isinstance(parsed, dict) else None
        except Exception:
            return None
    return None


def _extract_error_fields(payload: dict) -> tuple[str, str]:
    """Normalize both error_code and error_codes from an RPA result JSON payload."""
    codes_raw = payload.get("error_codes")
    codes_list = [str(c) for c in codes_raw if str(c).strip()] if isinstance(codes_raw, list) else []
    error_code = str(payload.get("error_code") or "").strip()
    if not error_code and codes_list:
        error_code = codes_list[0]
    if not codes_list and error_code:
        codes_list = [error_code]
    return error_code, ";".join(codes_list)


def _compute_verdict(expected_outcome: str, actual_status: str, error_code: str) -> tuple[str, bool]:
    """Classify RPA dry-run outcome and report whether non-duplicate validation passed."""
    if actual_status in ("unknown", "") or error_code in INFRA_ERROR_CODES:
        return "unknown", False

    dup_stopped = error_code in DUPLICATE_CODES or actual_status in (
        "duplicate_blocked",
        "possible_duplicate",
        "reference_exists",
    )
    if expected_outcome == "should_post":
        if actual_status == "dry_run":
            return "correct", True
        if dup_stopped:
            return "duplicate_blocked", True
        return "false_alarm", False

    if expected_outcome == "should_reject":
        if actual_status == "dry_run":
            return "unnoticed", True
        if actual_status in ("rejected", "error", "duplicate_blocked", "possible_duplicate", "reference_exists"):
            return "caught", False
        return "unknown", False

    return "unknown", False


def _count_odoo_drafts() -> tuple[int, int]:
    """Return (draft_row_count, total_row_count) on /odoo/customer-invoices read-only."""
    with open_readonly_session() as (page, base_url):
        _open_list_and_wait(page, f"{base_url}/odoo/customer-invoices")
        counts = page.evaluate(
            """() => {
                const headers = Array.from(document.querySelectorAll('.o_list_table thead th'))
                    .map(th => th.innerText.replace(/\\s+/g, ' ').trim().toLowerCase());
                const statIdx = headers.indexOf('status');
                const rows = Array.from(document.querySelectorAll('tr.o_data_row'));
                let drafts = 0;
                for (const r of rows) {
                    const cells = Array.from(r.querySelectorAll('td')).map(td => td.innerText.replace(/\\s+/g, ' ').trim());
                    const stat = statIdx >= 0 && statIdx < cells.length ? cells[statIdx].toLowerCase() : r.innerText.toLowerCase();
                    if (stat === 'draft' || stat.includes('draft')) drafts += 1;
                }
                return { drafts, total: rows.length };
            }"""
        )
        return int(counts["drafts"]), int(counts["total"])


def main(argv: list[str] | None = None) -> int:
    """Execute --dry-run sequentially across all benchmark files with no retries."""
    parser = argparse.ArgumentParser(description="Run RPA --dry-run across benchmark invoices.")
    parser.add_argument("--benchmark-dir", default=str(BENCHMARK_DIR), help="Directory containing BM-*.json and expected.json")
    parser.add_argument("--output", default=str(RESULTS_CSV), help="Output CSV path")
    args = parser.parse_args(argv)

    bench_dir = Path(args.benchmark_dir)
    if not bench_dir.is_absolute():
        bench_dir = ROOT_DIR / bench_dir
    expected_path = bench_dir / "expected.json"
    results_csv = Path(args.output)
    if not results_csv.is_absolute():
        results_csv = ROOT_DIR / results_csv

    expected_map = json.loads(expected_path.read_text(encoding="utf-8"))
    invoice_files = sorted(p for p in bench_dir.glob("BM-*.json"))

    drafts_before, total_before = _count_odoo_drafts()
    print(f"Odoo before: drafts={drafts_before}, visible_rows={total_before}", flush=True)

    results_csv.parent.mkdir(parents=True, exist_ok=True)
    fieldnames = [
        "file",
        "invoice_number",
        "expected",
        "actual_status",
        "error_code",
        "error_codes",
        "validation_passed",
        "seconds",
        "verdict",
    ]

    verdict_counts: dict[str, int] = {}
    t_all = time.monotonic()

    with results_csv.open("w", newline="", encoding="utf-8") as f:
        writer = csv.DictWriter(f, fieldnames=fieldnames)
        writer.writeheader()
        f.flush()

        for inv_path in invoice_files:
            fname = inv_path.name
            expected_outcome = expected_map.get(fname, {}).get("expected", "")
            inv_data = json.loads(inv_path.read_text(encoding="utf-8"))
            inv_no = str(inv_data.get("invoice_number") or "")

            t0 = time.monotonic()
            actual_status = "error"
            error_code = ""
            error_codes_str = ""

            try:
                proc = subprocess.run(
                    [sys.executable, "-u", str(RPA_SCRIPT), str(inv_path), "--dry-run"],
                    cwd=str(ROOT_DIR),
                    capture_output=True,
                    text=True,
                )
                payload = _extract_json(proc.stdout)
                if payload is not None:
                    actual_status = str(payload.get("status") or "error")
                    error_code, error_codes_str = _extract_error_fields(payload)
                else:
                    actual_status = "unknown"
                    error_code = f"NO_JSON_EXIT_{proc.returncode}"
                    error_codes_str = error_code
            except Exception as exc:
                actual_status = "unknown"
                error_code = type(exc).__name__
                error_codes_str = error_code

            elapsed = round(time.monotonic() - t0, 2)
            verdict, val_passed = _compute_verdict(expected_outcome, actual_status, error_code)
            verdict_counts[verdict] = verdict_counts.get(verdict, 0) + 1

            row = {
                "file": fname,
                "invoice_number": inv_no,
                "expected": expected_outcome,
                "actual_status": actual_status,
                "error_code": error_code,
                "error_codes": error_codes_str,
                "validation_passed": val_passed,
                "seconds": elapsed,
                "verdict": verdict,
            }
            writer.writerow(row)
            f.flush()

            print(
                f"{fname}: expected={expected_outcome} status={actual_status} "
                f"err={error_codes_str or '-'} val_ok={val_passed} {elapsed:.2f}s verdict={verdict}",
                flush=True,
            )

    drafts_after, total_after = _count_odoo_drafts()
    total_seconds = round(time.monotonic() - t_all, 2)
    print(
        "\nSUMMARY:",
        json.dumps(
            {
                "verdicts": verdict_counts,
                "total_seconds": total_seconds,
                "drafts_before": drafts_before,
                "drafts_after": drafts_after,
                "drafts_left_by_run": drafts_after - drafts_before,
                "visible_rows_before": total_before,
                "visible_rows_after": total_after,
            }
        ),
        flush=True,
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
