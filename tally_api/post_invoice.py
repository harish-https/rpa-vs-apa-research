"""Read an invoice JSON file, validate masters/duplicates, and post (or dry-run) to TallyPrime."""

import argparse
import hashlib
import json
import sys
from datetime import datetime, timezone
from pathlib import Path

try:
    from tally_api import tally_client
except ImportError:
    import tally_client

VALID_TAX_RATES = {0, 5, 12, 18, 28}
POSTED_STORE_PATH = Path(__file__).resolve().parent.parent / "data" / "posted_invoices.json"


def _result(status: str, external_id: str | None, error_code: str | None, error_message: str | None) -> dict:
    """Build the standardized connector output dictionary."""
    return {
        "status": status,
        "external_id": external_id,
        "error_code": error_code,
        "error_message": error_message,
    }


def validate_invoice_payload(invoice: dict) -> dict | None:
    """Validate local invoice fields (items, quantities, tax rate); return error dict or None."""
    inv_no = str(invoice.get("invoice_number") or "").strip() or None
    if not inv_no:
        return _result("error", None, "MISSING_INVOICE_NUMBER", "Invoice number is required.")
    if not str(invoice.get("customer") or "").strip():
        return _result("error", inv_no, "MISSING_CUSTOMER", "Customer name is required.")

    tax_rate = invoice.get("tax_rate")
    try:
        tax_num = float(tax_rate)
    except (TypeError, ValueError):
        return _result("error", inv_no, "INVALID_TAX_RATE", f"Invalid tax_rate: {tax_rate!r}")
    if tax_num not in VALID_TAX_RATES:
        return _result("error", inv_no, "INVALID_TAX_RATE", f"Unsupported tax_rate {tax_num}; expected one of {sorted(VALID_TAX_RATES)}.")

    items = invoice.get("items") or []
    if not items:
        return _result("error", inv_no, "NO_ITEMS", "Invoice must contain at least one item.")
    for idx, item in enumerate(items, start=1):
        qty = item.get("qty")
        if qty is None or str(qty).strip() == "":
            return _result("error", inv_no, "BLANK_QUANTITY", f"Item #{idx} ({item.get('name')}) has blank quantity.")
        try:
            qty_num = float(qty)
            float(item.get("rate"))
        except (TypeError, ValueError):
            return _result("error", inv_no, "INVALID_LINE_ITEM", f"Item #{idx} has non-numeric qty or rate.")
        if qty_num <= 0:
            return _result("error", inv_no, "INVALID_QUANTITY", f"Item #{idx} quantity must be > 0.")
    return None


def _get_tax_ledger_names(invoice: dict) -> list[str]:
    """Return the tax ledger names from invoice JSON or tally_client.DEFAULT_TAX_LEDGERS."""
    if "tax_ledgers" in invoice and invoice["tax_ledgers"] is not None:
        return [str(name).strip() for name in invoice["tax_ledgers"] if str(name).strip()]
    tax_rate = float(invoice.get("tax_rate") or 0)
    return list(tally_client.DEFAULT_TAX_LEDGERS) if tax_rate > 0 else []


def dry_run_invoice(invoice: dict) -> dict:
    """Check masters, calculate GST totals, verify built XML, and write nothing to Tally."""
    validation_err = validate_invoice_payload(invoice)
    if validation_err is not None:
        return {**validation_err, "dry_run": True}

    inv_no = str(invoice["invoice_number"]).strip()
    customer = str(invoice["customer"]).strip()
    sales_ledger = str(invoice.get("sales_ledger", "Sales")).strip()
    tax_ledgers = _get_tax_ledger_names(invoice)
    item_names = [str(item.get("name") or "").strip() for item in invoice["items"]]

    try:
        _xml, totals = tally_client.build_sales_voucher_xml(invoice)
    except tally_client.VoucherValidationError as exc:
        return {**_result("error", inv_no, "TOTAL_MISMATCH", str(exc)), "dry_run": True}

    try:
        existing_ledgers = {name.strip().casefold() for name in tally_client.list_ledgers()}
        existing_items = {name.strip().casefold() for name in tally_client.list_stock_items()}
    except tally_client.TallyConnectionError as exc:
        return {
            **_result("error", inv_no, "TALLY_CONNECTION_ERROR", str(exc)),
            "dry_run": True,
            "totals": totals,
        }

    checks = {
        "customer": {"name": customer, "exists": customer.casefold() in existing_ledgers},
        "sales_ledger": {"name": sales_ledger, "exists": sales_ledger.casefold() in existing_ledgers},
        "tax_ledgers": [{"name": name, "exists": name.casefold() in existing_ledgers} for name in tax_ledgers],
        "items": [{"name": name, "exists": bool(name) and name.casefold() in existing_items} for name in item_names],
    }

    missing: list[str] = []
    if not checks["customer"]["exists"]:
        missing.append(f"Customer ledger: {customer}")
    if not checks["sales_ledger"]["exists"]:
        missing.append(f"Sales ledger: {sales_ledger}")
    for entry in checks["tax_ledgers"]:
        if not entry["exists"]:
            missing.append(f"Tax ledger: {entry['name']}")
    for entry in checks["items"]:
        if not entry["exists"]:
            missing.append(f"Stock item: {entry['name']}")

    if missing:
        return {
            **_result("error", inv_no, "MISSING_MASTERS", f"Missing in Tally: {', '.join(missing)}"),
            "dry_run": True,
            "totals": totals,
            "checks": checks,
        }

    return {
        **_result("dry_run_ok", inv_no, None, None),
        "dry_run": True,
        "totals": totals,
        "checks": checks,
    }


def compute_idempotency_key(invoice: dict, grand_total: float) -> str:
    """Return SHA-256 hex digest of customer, invoice_number, date, and formatted total."""
    customer = str(invoice.get("customer") or "").strip()
    inv_no = str(invoice.get("invoice_number") or "").strip()
    inv_date = str(invoice.get("date") or "").strip()
    raw = f"{customer}|{inv_no}|{inv_date}|{grand_total:.2f}"
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def load_posted_store(store_path: Path = POSTED_STORE_PATH) -> dict:
    """Load the local idempotency store JSON mapping key -> status metadata."""
    if not store_path.is_file():
        return {}
    text = store_path.read_text(encoding="utf-8").strip()
    return json.loads(text) if text else {}


def save_posted_store(store: dict, store_path: Path = POSTED_STORE_PATH) -> None:
    """Persist the local idempotency store JSON cleanly to disk."""
    store_path.parent.mkdir(parents=True, exist_ok=True)
    store_path.write_text(json.dumps(store, indent=2) + "\n", encoding="utf-8")


def _utc_now() -> str:
    """Return current UTC timestamp in ISO-8601 format."""
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _verify_readback_totals(readback: dict, customer: str, totals: dict, tax_ledgers: list[str], tax_rate: float) -> str | None:
    """Verify read-back voucher has expected grand total and CGST/SGST lines; return error or None."""
    ledger_totals = readback.get("ledger_totals") or {}
    party_amt = round(-ledger_totals.get(customer.casefold(), 0.0), 2)
    if party_amt != totals["grand_total"]:
        return (
            f"Read-back party total {party_amt:.2f} != expected grand_total {totals['grand_total']:.2f}."
        )
    if tax_rate > 0:
        cgst_name = tax_ledgers[0].casefold()
        sgst_name = tax_ledgers[1].casefold()
        cgst_amt = round(ledger_totals.get(cgst_name, 0.0), 2)
        sgst_amt = round(ledger_totals.get(sgst_name, 0.0), 2)
        if cgst_amt != totals["cgst_amount"] or sgst_amt != totals["sgst_amount"]:
            return (
                f"Read-back tax mismatch: {tax_ledgers[0]}={cgst_amt:.2f} (expected {totals['cgst_amount']:.2f}), "
                f"{tax_ledgers[1]}={sgst_amt:.2f} (expected {totals['sgst_amount']:.2f})."
            )
    return None


def post_invoice(invoice: dict, store_path: Path = POSTED_STORE_PATH) -> dict:
    """Check idempotency/masters, mark pending, post once, and confirm via Tally read-back."""
    validation_err = validate_invoice_payload(invoice)
    if validation_err is not None:
        return validation_err

    inv_no = str(invoice["invoice_number"]).strip()
    inv_date = str(invoice.get("date") or "20260401").strip()
    customer = str(invoice["customer"]).strip()
    sales_ledger = str(invoice.get("sales_ledger", "Sales")).strip()
    tax_ledgers = _get_tax_ledger_names(invoice)
    tax_rate = float(invoice.get("tax_rate") or 0)
    items = invoice["items"]

    try:
        _xml, totals = tally_client.build_sales_voucher_xml(invoice)
    except tally_client.VoucherValidationError as exc:
        return _result("error", inv_no, "TOTAL_MISMATCH", str(exc))

    idem_key = compute_idempotency_key(invoice, totals["grand_total"])
    store = load_posted_store(store_path)
    existing_entry = store.get(idem_key)
    if existing_entry and existing_entry.get("status") in ("posted", "pending"):
        stored_vno = existing_entry.get("tally_voucher_number")
        return _result(
            "duplicate_blocked",
            stored_vno,
            "DUPLICATE_BLOCKED",
            f"Invoice '{inv_no}' blocked by idempotency store (status={existing_entry['status']}, voucher={stored_vno}).",
        )

    try:
        existing_ledgers = {name.strip().casefold() for name in tally_client.list_ledgers()}
        if customer.casefold() not in existing_ledgers:
            return _result("error", inv_no, "UNKNOWN_CUSTOMER", f"Customer ledger '{customer}' not found in Tally.")
        if sales_ledger.casefold() not in existing_ledgers:
            return _result("error", inv_no, "MISSING_SALES_LEDGER", f"Sales ledger '{sales_ledger}' not found in Tally.")
        for tax_ledger in tax_ledgers:
            if tax_ledger.casefold() not in existing_ledgers:
                return _result("error", inv_no, "MISSING_TAX_LEDGER", f"Tax ledger '{tax_ledger}' not found in Tally.")

        existing_items = {name.strip().casefold() for name in tally_client.list_stock_items()}
        for item in items:
            item_name = str(item.get("name") or "").strip()
            if not item_name or item_name.casefold() not in existing_items:
                return _result("error", inv_no, "MISSING_ITEM", f"Stock item '{item_name}' not found in Tally.")

        matched_vno = tally_client.find_existing_voucher_number(inv_no, inv_date)
        if matched_vno is not None:
            return _result(
                "duplicate_blocked",
                matched_vno,
                "DUPLICATE_INVOICE",
                f"Matching Sales voucher '{matched_vno}' already exists in Tally for '{inv_no}'.",
            )
    except tally_client.DuplicateCheckError as exc:
        return _result("error", inv_no, "DUPLICATE_CHECK_FAILED", str(exc))
    except tally_client.TallyConnectionError as exc:
        return _result("error", inv_no, "TALLY_CONNECTION_ERROR", str(exc))

    # Two-phase guard: persist 'pending' BEFORE sending the import request.
    store[idem_key] = {
        "status": "pending",
        "tally_voucher_number": None,
        "timestamp": _utc_now(),
    }
    save_posted_store(store, store_path)

    try:
        res = tally_client.create_sales_voucher(invoice)
    except tally_client.TallyConnectionError as exc:
        # Leave key as 'pending' and never retry automatically on timeout/network failure.
        return _result(
            "unknown_needs_check",
            None,
            "UNKNOWN_NEEDS_CHECK",
            f"Import timed out or connection dropped ({exc}); key left pending for manual verification.",
        )

    unclear_reply = (
        not res.get("PARSE_OK", False)
        or (
            res["CREATED"] == 0
            and res["ERRORS"] == 0
            and res["LINEERROR"] == 0
            and res["IGNORED"] == 0
            and res["EXCEPTIONS"] == 0
        )
    )
    if unclear_reply:
        return _result(
            "unknown_needs_check",
            None,
            "UNKNOWN_NEEDS_CHECK",
            "Tally returned an unclear or unparseable import response; key left pending for manual verification.",
        )

    if not (
        res["CREATED"] == 1
        and res["ALTERED"] == 0
        and res["IGNORED"] == 0
        and res["ERRORS"] == 0
        and res["CANCELLED"] == 0
        and res["LINEERROR"] == 0
        and res["EXCEPTIONS"] == 0
    ):
        # Confirmed rejection (CREATED != 1 with explicit status/error); clear pending lock.
        store.pop(idem_key, None)
        save_posted_store(store, store_path)
        counts = (
            f"CREATED={res['CREATED']}, ALTERED={res['ALTERED']}, "
            f"IGNORED={res['IGNORED']}, ERRORS={res['ERRORS']}, "
            f"CANCELLED={res['CANCELLED']}, EXCEPTIONS={res['EXCEPTIONS']}"
        )
        reasons = res["LINEERROR_MESSAGES"] + res["EXCEPTIONS_MESSAGES"]
        reason_text = "; ".join(reasons)
        err_detail = f"{counts}; {reason_text}" if reason_text else counts
        return _result("error", inv_no, "TALLY_IMPORT_ERROR", err_detail)

    try:
        readback = tally_client.read_back_voucher(inv_no, inv_date, res.get("LASTVCHID", 0))
    except (tally_client.TallyConnectionError, tally_client.DuplicateCheckError) as exc:
        return _result(
            "unknown_needs_check",
            None,
            "UNKNOWN_NEEDS_CHECK",
            f"Voucher import returned CREATED=1 but read-back failed ({exc}); key left pending.",
        )

    if readback is None or not readback.get("voucher_number"):
        return _result(
            "unknown_needs_check",
            None,
            "UNKNOWN_NEEDS_CHECK",
            "Voucher import returned CREATED=1 but voucher was not found on read-back; key left pending.",
        )

    real_vno = readback["voucher_number"]
    mismatch = _verify_readback_totals(readback, customer, totals, tax_ledgers, tax_rate)
    if mismatch is not None:
        return _result("error", real_vno, "READBACK_MISMATCH", mismatch)

    store[idem_key] = {
        "status": "posted",
        "tally_voucher_number": real_vno,
        "timestamp": _utc_now(),
    }
    save_posted_store(store, store_path)
    return _result("success", real_vno, None, None)


def print_voucher_xml(invoice: dict) -> int:
    """Validate payload, build and verify the voucher XML, and print it without sending."""
    validation_err = validate_invoice_payload(invoice)
    if validation_err is not None:
        print(json.dumps(validation_err, indent=2))
        return 1
    try:
        xml_req, _totals = tally_client.build_sales_voucher_xml(invoice)
    except tally_client.VoucherValidationError as exc:
        inv_no = str(invoice.get("invoice_number") or "").strip() or None
        print(json.dumps(_result("error", inv_no, "TOTAL_MISMATCH", str(exc)), indent=2))
        return 1
    print(xml_req)
    return 0


def main(argv: list[str]) -> int:
    """Load an invoice JSON file from CLI args, print XML, dry-run, or post."""
    parser = argparse.ArgumentParser(description="Validate and post a sales invoice JSON to TallyPrime.")
    parser.add_argument("invoice_json", help="Path to the invoice JSON file.")
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Check customer, sales ledger, tax ledgers, and items exist without writing to Tally.",
    )
    parser.add_argument(
        "--print-xml",
        action="store_true",
        help="Print the built voucher XML and send nothing to Tally.",
    )
    args = parser.parse_args(argv[1:])

    path = Path(args.invoice_json)
    if not path.is_file():
        print(json.dumps(_result("error", None, "FILE_NOT_FOUND", f"File not found: {path}")))
        return 1

    invoice = json.loads(path.read_text(encoding="utf-8"))
    if args.print_xml:
        return print_voucher_xml(invoice)
    output = dry_run_invoice(invoice) if args.dry_run else post_invoice(invoice)
    print(json.dumps(output, indent=2))
    return 0 if output["status"] in ("success", "dry_run_ok") else 1


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
