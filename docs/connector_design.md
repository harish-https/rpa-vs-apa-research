# Invoice Connector Design

## 1. Input Contract (JSON)
```json
{
  "invoice_number": "INV-001",
  "date": "20260401",
  "customer": "Test Customer One",
  "sales_ledger": "Sales",
  "tax_rate": 18,
  "items": [
    { "name": "Item A", "qty": 2, "rate": 500.0 }
  ]
}
```
Required validations before posting:
- Non-empty `invoice_number`, `date` (`YYYYMMDD`), `customer`, and `items` list.
- Every item must have a valid `name`, numeric `qty > 0`, and `rate >= 0`.
- `tax_rate` must match an allowed slab (e.g., `0`, `5`, `12`, `18`, `28` — sample benchmark uses `18`).

## 2. Output Contract (JSON)
Every connector (`api`, `rpa`, `agent`) must return a uniform JSON object:
```json
{
  "status": "success | error | duplicate | skipped",
  "external_id": "INV-001",
  "error_code": null,
  "error_message": null
}
```

## 3. Idempotency Key
Compute a deterministic key for every invoice payload:
```text
idempotency_key = sha256(f"{customer}|{invoice_number}|{date}|{total:.2f}")
```
- `total` is the computed invoice total (sum of `qty * rate`, plus tax if applicable) formatted consistently to two decimal places.
- Store/log `idempotency_key` alongside every attempt so retries or replays can be traced.

## 4. Retry & Duplicate-Prevention Rules
1. **Pre-flight check:** Before posting, verify all masters exist (`customer`, `items`) and query the target system for `invoice_number`. If `invoice_number` already exists, **do not post**; return `status: "duplicate"`.
2. **Pre-retry lookup (mandatory):** If a network timeout, 5xx error, or UI crash occurs mid-post, the server may still have committed the voucher. **Before any retry, query the target system for `invoice_number`**. Only retry if the invoice is confirmed absent.
3. **Bounded backoff:** Retry transient transport failures at most 2–3 times with exponential backoff (e.g., 1s, 2s, 4s). Never auto-retry validation errors (`MISSING_ITEM`, `UNKNOWN_CUSTOMER`, `INVALID_QTY`, `INVALID_TAX`).
