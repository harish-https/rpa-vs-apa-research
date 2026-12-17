"""Run live Odoo invoice posts (Agent BM-001..BM-005, RPA BM-006..BM-010) and record results."""

import csv
import json
import subprocess
import sys
import time
from pathlib import Path

ROOT_DIR = Path(__file__).resolve().parent.parent
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

from agent.agent_invoice import _search_invoices_by_reference
from agent.odoo_readonly import OdooReadError, open_readonly_session
from rpa.odoo_invoice_playwright import _normalize_invoice_payload

BENCHMARK_DIR = ROOT_DIR / "data" / "benchmark"
AGENT_SCRIPT = ROOT_DIR / "agent" / "agent_invoice.py"
RPA_SCRIPT = ROOT_DIR / "rpa" / "odoo_invoice_playwright.py"
RESULTS_CSV = ROOT_DIR / "benchmark" / "results_real_posts.csv"

PLAN = [
    *[(f"BM-{i:03d}.json", "agent") for i in range(1, 6)],
    *[(f"BM-{i:03d}.json", "rpa") for i in range(6, 11)],
]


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


def main() -> int:
    """Execute pre-checks and live posts sequentially with zero retries."""
    RESULTS_CSV.parent.mkdir(parents=True, exist_ok=True)
    fieldnames = [
        "file",
        "invoice_number",
        "approach",
        "seconds",
        "tokens",
        "final_status",
        "odoo_invoice_number",
        "expected_total",
        "readback_total",
        "total_matches",
        "error_code",
    ]

    t_all = time.monotonic()
    rows: list[dict] = []

    with RESULTS_CSV.open("w", newline="", encoding="utf-8") as f:
        writer = csv.DictWriter(f, fieldnames=fieldnames)
        writer.writeheader()
        f.flush()

        for fname, approach in PLAN:
            inv_path = BENCHMARK_DIR / fname
            inv_data = json.loads(inv_path.read_text(encoding="utf-8"))
            inv_no = str(inv_data.get("invoice_number") or "").strip()
            _lines, _u, _t, expected_total = _normalize_invoice_payload(inv_data)

            t0 = time.monotonic()
            tokens: int | str = 0 if approach == "agent" else ""
            final_status = "error"
            odoo_no = ""
            readback_total: float | str = ""
            total_matches = False
            error_code = ""

            # Pre-check read-only that no invoice or draft with this reference exists in Odoo.
            skip_run = False
            try:
                existing = _search_invoices_by_reference(inv_no)
                if existing:
                    final_status = "skipped_reference_exists"
                    error_code = "REFERENCE_EXISTS"
                    odoo_no = str(existing[0].get("number") or "")
                    skip_run = True
            except OdooReadError as exc:
                final_status = "unknown"
                error_code = exc.error_code
                skip_run = True
            except Exception as exc:
                final_status = "unknown"
                error_code = type(exc).__name__
                skip_run = True

            if not skip_run:
                cmd = (
                    [sys.executable, "-u", str(AGENT_SCRIPT), str(inv_path), "--approve-ref", inv_no]
                    if approach == "agent"
                    else [sys.executable, "-u", str(RPA_SCRIPT), str(inv_path)]
                )
                try:
                    proc = subprocess.run(
                        cmd,
                        cwd=str(ROOT_DIR),
                        capture_output=True,
                        text=True,
                    )
                    payload = _extract_json(proc.stdout)
                    if payload is not None:
                        final_status = str(payload.get("status") or "error")
                        if approach == "agent":
                            tokens = int(payload.get("tokens") or 0)
                        odoo_no = str(payload.get("external_id") or "")
                        raw_tot = payload.get("total")
                        if raw_tot is not None:
                            readback_total = round(float(raw_tot), 2)
                            total_matches = abs(readback_total - expected_total) < 0.01
                        error_code = str(payload.get("error_code") or "")
                        if not error_code and final_status not in ("posted", "success"):
                            error_code = final_status.upper()
                    else:
                        final_status = "error"
                        error_code = f"NO_JSON_EXIT_{proc.returncode}"
                except Exception as exc:
                    final_status = "error"
                    error_code = type(exc).__name__

            elapsed = round(time.monotonic() - t0, 2)
            row = {
                "file": fname,
                "invoice_number": inv_no,
                "approach": approach,
                "seconds": elapsed,
                "tokens": tokens,
                "final_status": final_status,
                "odoo_invoice_number": odoo_no,
                "expected_total": expected_total,
                "readback_total": readback_total,
                "total_matches": total_matches,
                "error_code": error_code,
            }
            rows.append(row)
            writer.writerow(row)
            f.flush()

            print(
                f"{fname} [{approach}]: status={final_status} inv={odoo_no or '-'} "
                f"total={readback_total}/{expected_total} match={total_matches} "
                f"tokens={tokens or '-'} err={error_code or '-'} {elapsed:.2f}s",
                flush=True,
            )

    # Post-run read-only sweep for any Drafts left behind with BM-001..BM-010 references.
    drafts_left: list[dict] = []
    try:
        with open_readonly_session() as session:
            for fname, _approach in PLAN:
                inv_no = fname.replace(".json", "")
                try:
                    matches = _search_invoices_by_reference(inv_no, session=session)
                    for m in matches:
                        if str(m.get("status") or "").casefold() == "draft":
                            drafts_left.append(m)
                except Exception as exc:
                    drafts_left.append({"reference": inv_no, "check_error": str(exc)})
    except Exception as exc:
        drafts_left.append({"check_error": str(exc)})

    total_seconds = round(time.monotonic() - t_all, 2)
    print("\nTOTAL_SECONDS:", total_seconds, flush=True)
    print("DRAFTS_LEFT:", json.dumps(drafts_left, indent=2), flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
