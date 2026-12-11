# Automation Risks & Controls

## 1. Credential Storage
- **Risk:** Hardcoded API keys, ERP passwords, or session cookies in scripts/prompts can leak via Git or logs.
- **Controls:**
  - Read all secrets exclusively from environment variables or a gitignored `.env` file.
  - Never pass raw credentials inside LLM system prompts or screenshot-exposed fields; inject auth via isolated secret managers or pre-authenticated sessions.
  - Use least-privilege service accounts (e.g., invoice-posting role only, no company deletion or bank-transfer rights).

## 2. Audit Trail and Screenshots
- **Risk:** Silent failures or hallucinated agent confirmations ("Posted INV-009" when nothing saved) break accounting integrity.
- **Controls:**
  - Log every request, response, `idempotency_key`, timestamp, token count, and USD cost.
  - For API runs, persist raw request/response IDs (`CREATED` count and voucher ID).
  - For RPA/APA runs, capture before/after screenshots and verify by re-querying the accounting system's voucher register rather than trusting UI toast messages.

## 3. UI Changes
- **Risk:** ERP upgrades, theme tweaks, modal popups, or column reordering break RPA selectors and can mislead vision agents into clicking wrong fields.
- **Controls:**
  - Prefer API integration wherever available (immune to UI layout changes).
  - In RPA, use semantic accessibility/test-ID selectors rather than brittle coordinates or deep CSS paths, and fail fast on missing elements.
  - In APA, enforce strict step caps (15 steps) and post-action state verification.

## 4. Where a Human Should Approve (HITL)
- **Unknown master data:** Never let an agent auto-create new customers, tax ledgers, or stock items on the fly.
- **High-value or anomalous invoices:** Require approval above a monetary threshold, unusual tax rates, or backdated entries.
- **Ambiguous retries / partial failures:** Any timeout where post-check state is uncertain must pause for human verification.
- **Final financial posting (in regulated workflows):** Optionally stage as Draft/Park and require human sign-off to finalize.
