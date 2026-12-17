# RPA vs APA Invoice Automation

This research project compares scripted Robotic Process Automation (**RPA**) and LLM-driven Agentic Process Automation (**APA**) for validating and posting customer invoices to accounting software (Odoo Online via Playwright, alongside a local TallyPrime XML client). Every customer, item, tax rate, and invoice in the repository is made-up test data only.

## Folder Map

- `tally_api/`: Local TallyPrime XML client, master setup scripts, and invoice poster.
- `rpa/`: Playwright browser automation (`odoo_invoice_playwright.py`) for Odoo Online invoices.
- `agent/`: Gemini-backed invoice agent (`agent_invoice.py`) and read-only Odoo validation helpers (`odoo_readonly.py`).
- `benchmark/`: Benchmark runners (`run_agent_checks.py`, `run_rpa_dryrun.py`, `run_real_posts.py`) and CSV result logs.
- `data/`: Sample invoices, 20-invoice and 15-invoice synthetic benchmark datasets (`benchmark/`, `benchmark_fresh/`), and idempotency key stores.
- `docs/`: Architecture notes, silent-failure records, and project documentation.

## Key Results

1. Real posts to Odoo: the Agent posted **4 of 5** valid invoices in about **118 s** per posted invoice (1 stopped on `ODOO_LOGIN_FAILED` during pre-check), while RPA posted **5 of 5** in about **40–42 s** each (`~42 s` on four of the five runs).
2. Bad invoices (`BM-016`–`BM-020`): **5 of 5** caught by both the Agent and RPA (`UNKNOWN_CUSTOMER`, `QTY_NOT_POSITIVE`, `RATE_NEGATIVE`, `MISSING_ITEM`, `INVALID_TAX_RATE`) before opening any invoice form.
3. Unnoticed bad invoices: **0** (and **0** new Odoo drafts created on invalid or duplicate inputs).
4. Fresh good runs (`BM-101`–`BM-115`): Agent `--checks-only` passed **9 of 15** (`6` hit `ODOO_TIMEOUT` or `LLM_UNAVAILABLE`); RPA `--dry-run` passed **6 of 15** (`9` hit timeouts, leaving **8** auto-saved drafts).
5. Cost & safety: Agent runs averaged roughly `2,600`–`3,000` free-tier Gemini tokens per full check/post with a hard `$20.00` spend cap tracked in `spend_log.csv`.

## How Safety Rules Work

- **Validation in code:** Both the Agent and RPA share local field validation (finite numbers, `qty > 0`, `rate >= 0`, required fields, matching totals within `0.01`) and read-only Odoo checks (customer, items, and configured Sales tax lookup in `/odoo/taxes`) before opening the `New` invoice form. The LLM cannot override a failed check.
- **Duplicate keys:** Before posting, the Agent checks both a local SHA-256 idempotency store (`data/posted_invoices_agent.json`) and Odoo's existing invoices/Customer References; a `"pending"` key is only written immediately before clicking `Confirm`, and pre-Confirm failures release it cleanly.
- **Approval gate:** Posting in `agent_invoice.py` is blocked unless `--approve-ref <invoice_number>` is explicitly passed on the CLI matching the JSON `invoice_number`; `--checks-only` and `--dry-run` never confirm invoices.
- **Read-back:** After `Confirm`, the system re-opens the invoice in Odoo read-only and checks that the Odoo invoice number, `"Posted"` status, total, and Customer Reference match the input before marking the key `"posted"`.

## Setup

1. Create a virtual environment and install dependencies:
   ```powershell
   python -m venv .venv
   .\.venv\Scripts\python.exe -m pip install -r requirements.txt
   ```
2. Create `.env` in the repository root using placeholder values (never commit `.env` or real credentials):
   ```dotenv
   ODOO_URL=https://your-instance.odoo.com
   ODOO_USER=your-email@example.com
   ODOO_PASSWORD=your-odoo-password
   GEMINI_API_KEY=your-gemini-api-key
   ```

## Privacy & Test Data Notice

All customers, products, amounts, and invoices in this project are completely made-up synthetic data. Running the agent with a free-tier `GEMINI_API_KEY` sends the prompt and test invoice JSON payloads to Google's Gemini API.
