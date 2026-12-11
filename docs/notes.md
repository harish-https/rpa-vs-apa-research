# R&D Project Notes — RPA vs APA Invoice Posting

## 1. Project Info
- **Goal:** Compare scripted RPA / API automation vs. AI-agent (APA) automation for posting sales invoices into accounting systems.
- **Data policy:** Made-up synthetic data only; zero real company or PII data.
- **Target systems:** TallyPrime (Educational mode, local XML API) and web ERP prototype stubs (Odoo/Zoho).

## 2. Setup Log
- [x] TallyPrime installed in Educational mode.
- [x] Company `"Test C1"` created and loaded.
- [x] Tally XML Server enabled and listening on `http://localhost:9000`.
- [x] Python 3.15 installed (standard library baseline).
- [x] `tally_api/test_connection.py` verified against Tally XML server.

## 3. Key Facts
- TallyPrime Educational mode restricts voucher dates to the **1st, 2nd, or last day of a month** — using `20260401` (`2026-04-01`).
- Tally XML requests are `HTTP POST` with `Content-Type: text/xml`.
- Required masters for sample invoices: `Test Customer One` (Sundry Debtors), `Sales` (Sales Accounts), and `Item A`, `Item B`, `Item C` (`Nos`).
- Budget guard: stop any LLM/APA run if `spend_log.csv` running total would exceed `$20.00`.

## 4. Manual Run Steps (Baseline Observation)
| Step | Screen / Action | Inputs Used | Time (s) | Notes / Friction |
| --- | --- | --- | --- | --- |
| 1 | | | | |
| 2 | | | | |
| 3 | | | | |
| 4 | | | | |
| 5 | | | | |

## 5. Failure Cases (20-Invoice Suite)
- **Unknown customer:** Ledger does not exist in target system.
- **Wrong tax rate:** Invalid/unsupported tax rate (e.g., 25% instead of standard slab or mismatched line tax).
- **Duplicate invoice number:** Invoice number already posted in Tally.
- **Missing item:** Stock item not present in master list.
- **Blank quantity:** Empty/null quantity field on a line item.

## 6. Commands
```powershell
python tally_api\test_connection.py
python tally_api\setup_masters.py
python tally_api\post_invoice.py data\invoice_sample.json
python benchmark\run_benchmark.py --approach api
python log_spend.py --what "test" --tokens 0 --cost 0.00
```

## 7. Comparison Matrix
See [comparison_matrix.md](comparison_matrix.md) for the evaluation template across API script, RPA, and APA agent.

## 8. Spend Log
Tracked in `spend_log.csv` via `log_spend.py` with a hard `$20.00` cumulative safety cap.

## 9. Benchmark Plan
1. Run `data/invoices_20.json` (15 valid, 5 invalid) through `api`, `rpa`, and `agent` approaches.
2. Record status, latency, cost, and caught vs. silent failures in `benchmark/results/results.csv`.
3. Compare reliability, failure detection, auditability, and unit economics.

## 10. Deliverables Checklist
- [x] Repo structure, `.gitignore`, `README.md`
- [x] Core docs (`notes.md`, `glossary.md`, `comparison_matrix.md`, `connector_design.md`, `risks.md`)
- [x] Tally API client, master setup, and invoice poster
- [x] Synthetic datasets (`invoice_sample.json`, `invoices_20.json`)
- [x] Benchmark harness & spend cap logger
- [x] RPA & APA prototype stubs
- [ ] Live benchmark execution & final findings report
