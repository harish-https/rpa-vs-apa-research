"""Read-only script to list all Sales vouchers (live and cancelled) on 20260401 fresh from Tally."""

import sys
import xml.etree.ElementTree as ET

try:
    from tally_api import tally_client
except ImportError:
    import tally_client

TARGET_DATE = "20260401"


def _extract_party_amount(vch: ET.Element, party_name: str) -> str:
    """Extract the invoice total from the party ledger entry (or '-' if empty/cancelled)."""
    party_fold = party_name.strip().casefold()
    entries = list(vch.findall("./LEDGERENTRIES.LIST")) + list(vch.findall("./ALLLEDGERENTRIES.LIST"))
    for entry in entries:
        lname = (entry.findtext("LEDGERNAME") or "").strip().casefold()
        is_party = (entry.findtext("ISPARTYLEDGER") or "").strip().casefold() == "yes"
        amt_text = (entry.findtext("AMOUNT") or "").strip()
        if amt_text and (is_party or (party_fold and lname == party_fold)):
            try:
                return f"{abs(float(amt_text)):.2f}"
            except ValueError:
                return amt_text
    return "-"


def format_voucher_rows(vouchers: list[ET.Element]) -> list[dict]:
    """Convert VOUCHER XML elements into display dicts (number, date, party, amount, cancelled)."""
    rows: list[dict] = []
    for vch in vouchers:
        vno = (vch.findtext("VOUCHERNUMBER") or "").strip()
        dt = (vch.findtext("DATE") or "").strip()
        party = (vch.findtext("PARTYLEDGERNAME") or "").strip() or "-"
        cancelled = (vch.findtext("ISCANCELLED") or "").strip() or "No"
        amount = _extract_party_amount(vch, party if party != "-" else "")
        rows.append(
            {
                "voucher_number": vno,
                "date": dt,
                "party": party,
                "amount": amount,
                "cancelled": cancelled,
            }
        )
    return rows


def main() -> int:
    """Fetch fresh Sales vouchers for 20260401 and print a summary table."""
    try:
        vouchers = tally_client.fetch_sales_vouchers(TARGET_DATE, explode=True, skip_cancelled=False)
    except (tally_client.TallyConnectionError, tally_client.DuplicateCheckError) as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 1

    rows = format_voucher_rows(vouchers)
    print(f"Sales vouchers on {TARGET_DATE} ({len(rows)} found):")
    print(f"{'No.':<10} {'Date':<10} {'Party':<24} {'Amount':>10} {'Cancelled':<10}")
    print("-" * 68)
    for row in rows:
        print(
            f"{row['voucher_number']:<10} {row['date']:<10} "
            f"{row['party'][:24]:<24} {row['amount']:>10} {row['cancelled']:<10}"
        )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
