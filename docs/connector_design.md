# Invoice Connector Design

Author: Harish (R&D Intern)
Status: Draft v2, updated after Tally API, Odoo RPA and failure tests

## 0. Overview

One invoice goes through the same steps, whatever the target system:

Invoice JSON
  -> 1. Validate input
  -> 2. Pre-checks in target (customer, items, tax exist)
  -> 3. Idempotency check (local key store)
  -> 4. Mark key as "pending"
  -> 5. Adapter posts the invoice (Tally API / Odoo RPA / Agent)
  -> 6. Read back and verify (number, total, tax)
  -> 7. Mark key as "posted"
  -> Output JSON

The connector never trusts the target system to block duplicates.
Our own key store is the main protection.

## 1. Input Contract (JSON)

```json
{
  "invoice_number": "INV-001",
  "date": "20260401",
  "customer": "Test Customer One",
  "sales_ledger": "Sales",
  "tax_rate": 18,
  "items": [
    { "name": "Item A", "qty": 2, "rate": 100.0 },
    { "name": "Item B", "qty": 1, "rate": 250.0 },
    { "name": "Item C", "qty": 3, "rate": 50.0 }
  ]
}
```

Expected result for this sample: untaxed 600.00, tax 108.00, total 708.00.

Input validation (before touching any system):
- invoice_number, date (YYYYMMDD), customer and items must not be empty.
- Date must fall inside the company's financial year.
- Every item needs a name, qty > 0 and rate >= 0.
- tax_rate must be an allowed GST slab (0, 5, 12, 18, 28). A 0% rate on
  a taxable item is flagged, because both Tally and Odoo accept it silently.

## 2. Output Contract (JSON)

Every adapter returns the same shape:

```json
{
  "status": "success | error | duplicate_blocked | unknown_needs_check | dry_run",
  "external_id": "INV/26-27/0004",
  "total": 708.0,
  "error_code": null,
  "error_message": null
}
```

- external_id is the number the TARGET system assigned, read back after
  posting (Tally: voucher 7, 9; Odoo: INV/26-27/0004). It is not our
  invoice_number, because neither system keeps ours as the main number.
- duplicate_blocked: the key was already "posted" or "pending".
- unknown_needs_check: the post may or may not have gone through
  (timeout, crash). A person or a read-back lookup must decide.
- dry_run: everything ran except the final save/confirm.

Error codes: UNKNOWN_CUSTOMER, MISSING_ITEM, INVALID_QTY, INVALID_TAX,
INVALID_DATE, TOTAL_MISMATCH, LOGIN_FAILED, NETWORK_ERROR, RPA_ERROR.

## 3. Idempotency Key

idempotency_key = sha256(f"{customer}|{invoice_number}|{date}|{total:.2f}")

- total = sum(qty * rate) + tax, rounded to 2 decimals.
- Stored in data/posted_invoices.json with: key, state, external_id,
  timestamp, adapter.
- States:
  - pending: written BEFORE sending to the target.
  - posted: written only AFTER read-back confirms the record.
- If the key exists as pending or posted, the connector does not post.

## 4. Posting Rules

1. Validate input (section 1). Stop with an error code if anything fails.
2. Pre-checks: customer, items and tax exist in the target system.
   If not, stop. Never let the connector create masters on the fly.
3. Idempotency: check data/posted_invoices.json. If the key is pending
   or posted, return duplicate_blocked with the stored external_id.
4. Write the key as pending before sending.
5. No automatic retries. A timeout or unclear reply leaves the key as
   pending and returns unknown_needs_check. A blind retry is how the
   Tally double-post happened.
6. Do not rely on the target system's invoice number for duplicate
   checks. Tally ignored ours; Odoo assigns its own sequence.
7. In a UI (RPA/agent): before clicking Confirm/Save, compare on-screen
   untaxed, tax and total with the input. A mismatch stops without
   confirming and returns TOTAL_MISMATCH.
8. After posting, read the record back: take the real number as
   external_id and check total and tax lines.
9. Only then set the key to posted and return success.
10. Every failure saves a screenshot (UI adapters) and a log line.

## 5. Adapters

| Adapter   | Target | Method                 | Status                          |
|-----------|--------|------------------------|---------------------------------|
| tally_api | Tally  | XML over HTTP, port 9000 | Done, tested, idempotency works |
| rpa_odoo  | Odoo   | Playwright browser script | Done, live run passed (0004)   |
| agent     | Any    | AI agent driving screens | Not started (waiting on API key) |

Router (not built yet): for each target, use the API if one is
available, then RPA, then the agent as a last resort.

Note: Odoo's external API may not be available on the free plan
(to be re-verified), which is why Odoo uses RPA here.

## 6. Known Gaps and Risks

- Odoo adapter has no idempotency check yet. A second run posts a
  second invoice. (Next fix.)
- Manual changes in the target (cancel, reset to draft) are not seen
  by the local key store.
- Half-finished records: failed RPA runs left stray Odoo drafts
  (e.g. a 118.00 draft). Needs a cleanup check.
- Odoo cannot delete posted invoices, only reset or credit them, so a
  wrong automated post is harder to undo than in Tally.
- Tally pop-ups (e.g. Party Details) can break fixed click scripts.
- A cloud agent cannot reach desktop Tally without a local helper.
- Network blips (ERR_SOCKET_NOT_CONNECTED) look the same as real
  failures, so they must not trigger automatic retries.

## 7. Failure Cases for the Benchmark

| Case               | Tally                    | Odoo                              |
|--------------------|--------------------------|-----------------------------------|
| Duplicate post     | Posted twice before fix; now blocked | Not protected yet       |
| No tax / 0% GST    | Accepted silently        | Accepted silently (0003, 200.00)  |
| Zero quantity      | To fill after test       | Accepted (0002, 0.00)             |
| Blank quantity     | To fill after test       | Same as zero quantity             |
| Unknown customer   | To fill after test       | To fill after test                |
| Date outside year  | To fill after test       | Not tested                        |

These cases become the "bad invoices" in the 20-invoice benchmark set.