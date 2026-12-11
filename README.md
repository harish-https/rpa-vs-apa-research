# RPA vs APA Accounting Invoice Posting R&D

Research and benchmarking project comparing scripted automation (**API / RPA**) against agentic automation (**APA**) for posting sales invoices into accounting systems (TallyPrime Educational mode locally, plus web-ERP prototype stubs), using **made-up data only**.

## Constraints & Safety
- **No hardcoded secrets:** API keys are read from environment variables or `.env` (never committed).
- **Python 3.15, standard library only** for core Tally API, benchmark, and spend-logging scripts.
- **Idempotency & pre-checks:** Invoices are checked before posting to prevent duplicate entries.
- **Spend cap:** LLM runs halt automatically if `spend_log.csv` running total would exceed `$20.00`.

## Project Layout
```
docs/         Project notes, glossary, comparison matrix, connector design, risks
tally_api/    urllib-based TallyPrime XML client, master setup, and invoice poster
data/         Synthetic sample invoice and 20-invoice benchmark dataset
benchmark/    Benchmark runner (--approach api|rpa|agent) and results output
rpa/          Playwright web-invoice automation stub
agent/        Agentic invoice-posting prototype stub (capped at 15 steps)
spend_log.csv Token and USD spend tracking (checked by log_spend.py)
```

## Quick Start (TallyPrime XML Server on `localhost:9000`)
1. Verify read-only connectivity:
   ```powershell
   python tally_api\test_connection.py
   ```
2. Create required masters (`Test Customer One`, `Sales`, `Item A/B/C`) if missing:
   ```powershell
   python tally_api\setup_masters.py
   ```
3. Post the sample invoice:
   ```powershell
   python tally_api\post_invoice.py data\invoice_sample.json
   ```
