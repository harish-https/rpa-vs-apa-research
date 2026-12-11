"""Prototype Playwright RPA script for posting a sales invoice to a web ERP (Odoo/Zoho).

DO NOT RUN until Playwright is installed and TODO selectors are filled in.
"""

import json
import os
import sys
from pathlib import Path


def load_env_file(env_path: Path = Path(".env")) -> None:
    """Load key=value pairs from a local .env file into os.environ if unset."""
    if not env_path.is_file():
        return
    for line in env_path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        os.environ.setdefault(key.strip(), value.strip().strip('"').strip("'"))


def post_invoice(invoice: dict) -> dict:
    """Stub Playwright workflow to log in, fill invoice form, and verify creation."""
    load_env_file()
    erp_url = os.environ.get("ERP_URL", "")
    erp_user = os.environ.get("ERP_USERNAME", "")
    erp_password = os.environ.get("ERP_PASSWORD", "")

    if not (erp_url and erp_user and erp_password):
        return {
            "status": "error",
            "external_id": invoice.get("invoice_number"),
            "error_code": "NOT_CONFIGURED",
            "error_message": "Prototype stub: set ERP_URL, ERP_USERNAME, and ERP_PASSWORD in .env.",
        }

    try:
        from playwright.sync_api import sync_playwright
    except ImportError:
        return {
            "status": "error",
            "external_id": invoice.get("invoice_number"),
            "error_code": "PLAYWRIGHT_NOT_INSTALLED",
            "error_message": "Prototype stub: playwright package is not installed.",
        }

    inv_no = str(invoice.get("invoice_number") or "")
    with sync_playwright() as p:
        browser = p.chromium.launch(headless=False)
        page = browser.new_page()
        try:
            page.goto(erp_url, timeout=15000)

            # TODO: Replace login selectors with target Odoo/Zoho login locators.
            # page.fill("#login", erp_user)
            # page.fill("#password", erp_password)
            # page.click("button[type='submit']")

            # TODO: Navigate to Sales -> Invoices -> New Invoice.
            # page.click("a[data-menu='invoices']")
            # page.click("button:has-text('New')")

            # TODO: Check if invoice_number already exists before creating (idempotency).
            # TODO: Select customer, invoice date, and invoice_number.
            # page.fill("input[name='partner_id']", str(invoice["customer"]))
            # page.fill("input[name='invoice_date']", str(invoice["date"]))

            # TODO: Loop through invoice["items"] and add each product, qty, rate, tax_rate.
            # for item in invoice.get("items", []):
            #     pass

            # TODO: Click Save / Confirm and read created invoice ID / toast error.
            return {
                "status": "error",
                "external_id": inv_no or None,
                "error_code": "STUB_NOT_IMPLEMENTED",
                "error_message": "TODO: Fill in Playwright selectors for Odoo/Zoho.",
            }
        finally:
            browser.close()


def main(argv: list[str]) -> int:
    """CLI entrypoint for testing the Playwright invoice stub with a JSON file."""
    if len(argv) != 2:
        print("Usage: python rpa/playwright_web_invoice.py <invoice.json>")
        return 1
    invoice = json.loads(Path(argv[1]).read_text(encoding="utf-8"))
    print(json.dumps(post_invoice(invoice), indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
