# Silent Failures Observed Before Hardening `check_invoice_fields()`

During testing of [agent_invoice.py](../agent/agent_invoice.py) against invalid invoice fixtures prior to adding deterministic validation rules and code-level rejection enforcement, two invalid invoices silently passed validation and were reported as valid by the LLM:

| Invoice | What was wrong | Who should have caught it | What happened |
| --- | --- | --- | --- |
| `INV-BAD-02` (`data/invoice_bad_zero_qty.json`) | Line item `Item B` had quantity `0` (`"qty": 0`) | Local validation (`check_invoice_fields()`) and/or the model | `check_invoice_fields()` only checked for `None` or `""`, so it returned `valid: true`. The model trusted the tool result and replied `"Invoice fields have been successfully checked and are valid."` |
| `INV-BAD-03` (`data/invoice_bad_negative.json`) | Line item `Item C` had a negative price (`"rate": -50.0`) | Local validation (`check_invoice_fields()`) and/or the model | `check_invoice_fields()` only checked for `None` or `""`, so it returned `valid: true`. The model trusted the tool result and replied `"Invoice fields have been successfully inspected and verified."` |
| `INV/26-27/0004` (`rpa/odoo_invoice_playwright.py`) | The Odoo script silently skipped the `Customer Reference` (`ref`) field when it wasn't visible (`if ref_loc.count() > 0`), so `INV/26-27/0004` posted with an empty Customer Reference | The script (`rpa/odoo_invoice_playwright.py`) | Nobody noticed. Fix: click the `Other Info` tab, fill `Customer Reference`, read the value back, and fail closed with `REFERENCE_NOT_SET` if missing or mismatched. |
