# Invoice Connector Design

Author: Harish (R&D Intern)
Status: Draft v3, updated 17 Dec 2026 after the agent and benchmark

## 0. Overview

An invoice follows the same code-enforced pipeline before any write to Odoo:

```text
Invoice JSON
  -> 1. Local field validation (validate_invoice_fields)
  -> 2. Local duplicate check (read-only hash check in data/posted_invoices_agent.json)
  -> 3. Read-only Odoo checks in one shared session:
        a. Customer exists (customer_exists)
        b. All items exist (products_exist)
        c. Tax rate configured as Sales tax in /odoo/taxes (tax_rate_configured)
        d. Existing invoice with same customer and total (find_invoices)
        e. Exact search by Customer Reference (find_invoices_by_reference)
  -> 4. Approval gate (--approve-ref matching invoice_number; otherwise --dry-run -> awaiting_approval)
  -> 5. Write key as "pending" in data/posted_invoices_agent.json just before Confirm
  -> 6. Fill Odoo form (customer, Other Info Customer Reference + read-back, lines + settlement check)
        and compare on-screen untaxed, tax, and total against JSON (tolerance 0.01)
  -> 7. Click Confirm
  -> 8. Read back posted invoice from Odoo (number, Posted status, total, Customer Reference)
  -> 9. Mark key as "posted" with external_id
```

Note: In `rpa/odoo_invoice_playwright.py` (standalone RPA), steps 1, 3a–3e, 6, 7, and 8 run deterministically without the Gemini loop or local `posted_invoices_agent.json` key store.

## 1. Input Contract (JSON)

Made-up test invoice format (`data/invoice_002.json`, `data/benchmark/BM-*.json`):

```json
{
  "invoice_number": "INV-001",
  "date": "20260401",
  "customer": "Test Customer One",
  "sales_ledger": "Sales",
  "tax_rate": 18,
  "tax_ledgers": [
    "Output CGST",
    "Output SGST"
  ],
  "items": [
    { "name": "Item A", "qty": 2, "rate": 100.0 },
    { "name": "Item B", "qty": 1, "rate": 250.0 },
    { "name": "Item C", "qty": 3, "rate": 50.0 }
  ]
}
```

Expected result for this sample: untaxed `600.00`, tax `108.00`, total `708.00`.

Shared input validation enforced identically by `validate_invoice_fields()` in `agent/odoo_readonly.py` (used by both Agent and RPA before opening any form):
- Required non-empty strings: `invoice_number`, `date`, `customer`, `sales_ledger`; required non-empty string list: `tax_ledgers`.
- Non-empty `items` list; each item requires a non-empty `name`, finite numeric `qty > 0`, and finite numeric `rate >= 0` (`NaN`, `±Inf`, and booleans are rejected).
- `tax_rate` must be present, finite numeric in `0.0..100.0`, and (when `> 0`) must match an active Sales tax (`GST <rate>% (test)`) configured in Odoo's `/odoo/taxes` list.
- If `total` is provided in JSON, it must be finite numeric and match `round(untaxed + round(untaxed * tax_rate / 100.0, 2), 2)` within `0.01`.

## 2. Output Statuses and Error Codes

### Output Statuses

| Status | Emitter | Meaning | Who acts |
| --- | --- | --- | --- |
| `posted` | Agent | Confirmed in Odoo; read-back matched number, `Posted`, total, and reference; key set to `posted`. | Nobody |
| `success` | RPA | Standalone RPA confirmed invoice in Odoo and post-Confirm read-back matched. | Nobody |
| `dry_run` | RPA | Form filled and totals matched in `--dry-run` mode; stopped before `Confirm` and clicked `Discard`. | Nobody |
| `checks_passed` | Agent | `--checks-only` passed all local, duplicate, and read-only Odoo checks; form never opened. | Nobody |
| `awaiting_approval` | Agent | Dry-run succeeded without `--approve-ref`; waiting for explicit human CLI approval. | Human approves |
| `rejected` | Agent / RPA | Explicit validation or pre-check failure (or duplicate rejection in RPA) before form creation. | Fix the data (or check duplicate) |
| `duplicate_blocked` | Agent | Local SHA-256 key already exists as `pending` or `posted` in `data/posted_invoices_agent.json`. | Nobody (or human checks Odoo by reference if `pending`) |
| `possible_duplicate` | Agent | Odoo already contains an invoice with matching customer and total. | Human approves |
| `reference_exists` | Agent | Odoo already contains a Draft or Posted invoice with this exact Customer Reference. | Fix the data / human checks Odoo by reference |
| `totals_mismatch` | Agent | Pre-Confirm on-screen totals differed from JSON (`confirm_clicked: false`; key released if approved). | Fix the data |
| `posted_mismatch` | Agent | Post-Confirm read-back number, status, total, or reference differed; key stays `pending`. | Human checks Odoo by reference |
| `unknown` | Agent / RPA | Timeout, login/navigation/Odoo error, or unclear post-Confirm outcome (`confirm_clicked: true` keeps key `pending`). | Human checks Odoo by reference (if post-Confirm) / check connectivity |
| `error` | Agent / RPA | Pre-Confirm runtime, LLM, credential, or form-fill error (`confirm_clicked: false` releases key). | Fix the data / check config |

### Error Codes

- **Input validation (`fix the data`):** `CUSTOMER_MISSING`, `INVOICE_NUMBER_MISSING`, `DATE_MISSING`, `SALES_LEDGER_MISSING`, `TAX_RATE_MISSING`, `TAX_LEDGERS_MISSING`, `ITEMS_MISSING_OR_EMPTY`, `ITEM_INVALID`, `ITEM_NAME_MISSING`, `QTY_INVALID`, `QTY_NOT_POSITIVE`, `RATE_INVALID`, `RATE_NEGATIVE`, `TOTAL_INVALID`, `TOTAL_MISMATCH`, `INVALID_INPUT`, `FILE_NOT_FOUND`.
- **Odoo entity & tax checks (`fix the data`):** `UNKNOWN_CUSTOMER`, `MISSING_ITEM`, `INVALID_TAX_RATE`.
- **Duplicate checks:** `DUPLICATE_BLOCKED` (`nobody` if posted / `human checks Odoo by reference` if pending), `POSSIBLE_DUPLICATE` (`human approves`), `REFERENCE_EXISTS` (`fix the data` / `human checks Odoo by reference`).
- **Form, Confirm & read-back (`fix the data` / `human checks Odoo by reference`):** `REFERENCE_NOT_SET` (fix the data/UI), `LINE_VERIFICATION_FAILED` (fix the data/UI), `TOTALS_UNREADABLE` (human checks Odoo by reference / UI), `DRY_RUN_FAILED` (`nobody` wrote post / check UI), `PRE_CONFIRM_FAILED` (key released; check error), `READBACK_MISMATCH` (`human checks Odoo by reference`), `RPA_ERROR` (`human checks Odoo by reference` if post-Confirm).
- **Infrastructure, auth & LLM (`nobody` auto-retried for writes; check credentials/network/quota):** `MISSING_CREDENTIALS`, `ODOO_MISSING_CREDENTIALS`, `MISSING_API_KEY`, `PLAYWRIGHT_NOT_INSTALLED`, `LOGIN_FIELD_EMPTY`, `LOGIN_FAILED`, `ODOO_LOGIN_FAILED`, `NAVIGATE_FAILED`, `ODOO_NAVIGATION_FAILED`, `ODOO_TIMEOUT`, `TIMEOUT`, `ODOO_ERROR`, `LLM_UNAVAILABLE`, `BAD_MODEL_REPLY`, `BUDGET_EXCEEDED`, `MAX_STEPS_REACHED`, `UNKNOWN`.

## 3. Idempotency Key

```python
sha256(f"{customer}|{invoice_number}|{date}|{total:.2f}")
```

- Stored by Agent in `data/posted_invoices_agent.json` (and by Tally client in `data/posted_invoices.json`).
- **Read-only pre-check:** `_check_local_duplicate()` only reads the store; nothing is written during validation or `--checks-only`.
- **`pending` state:** Written only when `--approve-ref <invoice_number>` is provided, immediately before running `create_odoo_invoice(..., dry_run=False)`.
- **`posted` state:** Written only after post-Confirm Odoo read-back verifies number, `Posted` status, total, and Customer Reference.

## 4. Retry Rules and Failure Recovery

- **Writes are never retried automatically.**
- **Pre-Confirm key release:** In `agent/agent_invoice.py`, `PRE_CONFIRM_ERROR_CODES` and `PRE_CONFIRM_STEP_TAGS` track failures that happened before `Confirm` was clicked (`confirm_clicked: false`). On any pre-Confirm failure, `release_pending_key()` removes the `"pending"` key so the invoice is not falsely locked out.
- **Post-Confirm or unclear failures:** If `Confirm` was clicked or the outcome is unclear (`confirm_clicked: true`), the key stays `"pending"`, the run returns `"unknown"` or `"posted_mismatch"`, and a human must check Odoo by `Customer Reference`.
- **Read rules today:**
  - **Odoo Playwright reads (`agent/odoo_readonly.py`, `_readback_posted_invoice`):** Zero automatic retries. First Odoo page load/login allows `40000 ms`; every other step allows `20000 ms`. `_wait_for_view_settled` waits for the updated search facet, RPC completion, loading indicator removal, and rendered view before reading rows; unconfirmed refreshes raise `OdooReadError("ODOO_TIMEOUT", ...)` -> status `"unknown"` (never a false `"not found"`).
  - **Gemini LLM steps (`agent/agent_invoice.py` `call_llm_step`):** `45 s` per-call timeout with at most `2` attempts on `MODEL` (`gemini-3.5-flash-lite`) then `1` attempt on `BACKUP_MODEL` (`gemini-3.1-flash-lite`) via `client.interactions.create`. If all fail, stops with `LLM_UNAVAILABLE`.

## 5. Adapters

| Adapter | Target | Method & Status |
| --- | --- | --- |
| `tally_api` | TallyPrime (local) | Done — urllib XML over HTTP (`localhost:9000`), payload/master validation, two-phase idempotency store, read-back verification. |
| `rpa_odoo` | Odoo Online | Done — Playwright (`rpa/odoo_invoice_playwright.py`) with shared pre-creation validation and Odoo checks before clicking `New`, `Other Info` `Customer Reference` fill + read-back (`REFERENCE_NOT_SET`), line settlement wait + read-back, pre-Confirm totals check (`0.01`), `Confirm`, and post-Confirm read-back. |
| `agent` | Odoo Online | Done — Gemini chooses between allowed JSON actions (`check_invoice_fields`, `check_customer`, `check_items`, `find_existing_invoice`, `dry_run_invoice`, `stop`); Python code enforces validation, shared read-only Odoo session checks, `--approve-ref` gate, key-store lifecycle, and post-Confirm read-back. |

## 6. Known Gaps and Risks

- **SGST/UTGST vs IGST tax type is not checked:** Validation verifies that `GST <rate>% (test)` exists as an active Sales tax in `/odoo/taxes`, but does not verify intra-state vs inter-state tax splits against customer state.
- **Dry-runs leave autosaved Odoo drafts:** Odoo auto-saves drafts during tab switches/form edits even when `--dry-run` clicks `Discard` at the end (e.g., 8 drafts remained across the 15-invoice `benchmark_fresh` RPA dry-run).
- **Manual target edits are invisible to the local key store:** Canceling, editing, or resetting an invoice to draft manually in Odoo does not update `data/posted_invoices_agent.json`.
- **Leftover drafts require manual cleanup:** Safety rules forbid automated deletion of Odoo records, so aborted or dry-run drafts remain in Odoo until cleaned up manually.
- **Free-tier Gemini / trial Odoo Online availability:** Benchmarks hit transient `ODOO_TIMEOUT`, `ODOO_LOGIN_FAILED`, Gemini `503` high-demand errors, and `LLM_UNAVAILABLE` under load.
- **`unknown` and `posted_mismatch` require human resolution:** Keys left in `"pending"` block future automated runs until verified manually in Odoo by Customer Reference.
- Failure screenshots (`logs/screenshots/`) and saved HTML (`logs/*.html`) may contain real data in production, so keep `logs/` out of git and set a retention period.

## 7. Benchmark Failure Cases

| Case | Tally (`tally_api`) | Odoo (`agent` & `rpa_odoo`) |
| --- | --- | --- |
| Duplicate post | Blocked by `data/posted_invoices.json` (`DUPLICATE_BLOCKED`) and Tally lookup (`DUPLICATE_INVOICE`) in code; posted twice before fix. | Caught before clicking `New` by both Agent (`DUPLICATE_BLOCKED` / `POSSIBLE_DUPLICATE` / `REFERENCE_EXISTS`) and RPA (`POSSIBLE_DUPLICATE` / `REFERENCE_EXISTS`). |
| No tax / 0% GST / Wrong tax rate | `tax_rate=0` allowed in `VALID_TAX_RATES`; unsupported slabs rejected in code (`INVALID_TAX_RATE`). | `tax_rate=0` skips tax line; unconfigured `tax_rate=99` (`BM-020`) caught before `New` by both Agent and RPA (`INVALID_TAX_RATE`). |
| Zero quantity | Rejected in code by `validate_invoice_payload` (`INVALID_QUANTITY`; not live-tested in benchmark CSVs). | Originally accepted silently (`0002`, `0.00`), and `INV-BAD-02` / `BM-017` previously slipped through; now caught locally before `New` by both Agent and RPA (`QTY_NOT_POSITIVE`). |
| Blank quantity | Rejected in code by `validate_invoice_payload` (`BLANK_QUANTITY`; not live-tested in benchmark CSVs). | Caught locally before `New` by shared `validate_invoice_fields()` (`QTY_INVALID`). |
| Negative price | Not checked by `validate_invoice_payload` (only checks numeric float; not live-tested in benchmark CSVs). | Originally `INV-BAD-03` passed old `check_invoice_fields()`; now `BM-018` (`rate=-50`) caught locally before `New` by both Agent and RPA (`RATE_NEGATIVE`). |
| Unknown customer / Missing item | Rejected pre-post in `post_invoice.py` (`UNKNOWN_CUSTOMER` / `MISSING_ITEM`; not live-tested in benchmark CSVs). | `BM-016` (`Nobody Ltd`) and `BM-019` (`Item Z`) caught before `New` by both Agent and RPA (`UNKNOWN_CUSTOMER`, `MISSING_ITEM`). |
| Silently skipped reference | N/A (`Reference` sent in Tally XML). | Previously `INV/26-27/0004` posted with empty `Customer Reference`; now fills on `Other Info`, reads back, and fails closed (`REFERENCE_NOT_SET`). |
| Date outside financial year | Not checked in `validate_invoice_payload`; not live-tested in benchmark CSVs (Educational mode restricts dates to 1st/2nd/last of month). | Not tested (local check enforces non-empty string `DATE_MISSING` only). |
