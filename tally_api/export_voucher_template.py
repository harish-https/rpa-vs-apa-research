"""Read-only exporter for Sales voucher #5 (20260401) in TallyPrime company Test C1."""

import sys
import xml.etree.ElementTree as ET
from pathlib import Path
from xml.sax.saxutils import escape

try:
    from tally_api import tally_client
except ImportError:
    import tally_client

TARGET_VOUCHER_NUMBER = "5"
TARGET_DATE = "20260401"
OUTPUT_PATH = Path(__file__).resolve().parent.parent / "logs" / "voucher5_template.xml"


def export_daybook_sales(voucher_date: str = TARGET_DATE, company: str = tally_client.COMPANY_NAME) -> str:
    """Request full Day Book Sales XML for the given date and company (read-only)."""
    safe_date = escape(str(voucher_date).strip())
    safe_company = escape(str(company).strip())
    # BEST GUESS XML: Full Day Book export (EXPLODEFLAG=Yes) for one date and company.
    xml_req = f"""<ENVELOPE>
  <HEADER>
    <TALLYREQUEST>Export Data</TALLYREQUEST>
  </HEADER>
  <BODY>
    <EXPORTDATA>
      <REQUESTDESC>
        <REPORTNAME>Day Book</REPORTNAME>
        <STATICVARIABLES>
          <SVEXPORTFORMAT>$$SysName:XML</SVEXPORTFORMAT>
          <SVCURRENTCOMPANY>{safe_company}</SVCURRENTCOMPANY>
          <SVFROMDATE>{safe_date}</SVFROMDATE>
          <SVTODATE>{safe_date}</SVTODATE>
          <VOUCHERTYPENAME>Sales</VOUCHERTYPENAME>
          <EXPLODEFLAG>Yes</EXPLODEFLAG>
        </STATICVARIABLES>
      </REQUESTDESC>
    </EXPORTDATA>
  </BODY>
</ENVELOPE>"""
    return tally_client.send(xml_req)


def main() -> int:
    """Always fetch fresh Day Book XML from Tally, overwrite output file, and report vouchers."""
    # Remove any prior file first so an old export can never be mistaken for a fresh fetch.
    OUTPUT_PATH.parent.mkdir(parents=True, exist_ok=True)
    OUTPUT_PATH.unlink(missing_ok=True)

    try:
        cleaned_xml = export_daybook_sales()
    except tally_client.TallyConnectionError as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 1

    OUTPUT_PATH.write_text(cleaned_xml, encoding="utf-8")
    print(f"Saved fresh response ({len(cleaned_xml)} chars) to {OUTPUT_PATH}")

    try:
        root = ET.fromstring(cleaned_xml)
    except ET.ParseError as exc:
        print(f"WARNING: Saved XML could not be parsed cleanly: {exc}", file=sys.stderr)
        return 1

    found_numbers = [
        (
            (vch.findtext("VOUCHERTYPENAME") or "").strip(),
            (vch.findtext("VOUCHERNUMBER") or "").strip(),
            (vch.findtext("DATE") or "").strip(),
            "CANCELLED" if (vch.findtext("ISCANCELLED") or "").strip().casefold() == "yes" else "LIVE",
        )
        for vch in root.iter("VOUCHER")
    ]
    print(f"Vouchers in response: {found_numbers}")
    has_target = any(
        vno == TARGET_VOUCHER_NUMBER and (not vtype or vtype.casefold() == "sales")
        for vtype, vno, _dt, _state in found_numbers
    )
    if not has_target:
        print(
            f"WARNING: Sales voucher '{TARGET_VOUCHER_NUMBER}' on {TARGET_DATE} was not found in response.",
            file=sys.stderr,
        )
        return 1
    print(f"OK: Found Sales voucher '{TARGET_VOUCHER_NUMBER}' in {OUTPUT_PATH}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
