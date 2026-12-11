"""Standard-library (urllib) client for TallyPrime's local XML server."""

import os
import re
import urllib.error
import urllib.request
import xml.etree.ElementTree as ET
from pathlib import Path
from xml.sax.saxutils import escape

TALLY_URL = os.environ.get("TALLY_URL", "http://localhost:9000")
TIMEOUT_SECONDS = 15
COMPANY_NAME = os.environ.get("TALLY_COMPANY", "Test C1")
DEFAULT_STATE_NAME = os.environ.get("TALLY_STATE", "Tamil Nadu")
DEFAULT_PLACE_OF_SUPPLY = os.environ.get("TALLY_PLACE_OF_SUPPLY", DEFAULT_STATE_NAME)
DEFAULT_GST_REG_TYPE = os.environ.get("TALLY_GST_REG_TYPE", "Regular")
DEFAULT_HSN_CODE = os.environ.get("TALLY_DEFAULT_HSN", "1234")
DEFAULT_GODOWN_NAME = os.environ.get("TALLY_GODOWN", "Main Location")
DEFAULT_BATCH_NAME = os.environ.get("TALLY_BATCH", "Primary Batch")
# Single config source for default output GST ledger names in Tally.
DEFAULT_TAX_LEDGERS = ("Output CGST", "Output SGST")
LAST_IMPORT_LOG = Path(__file__).resolve().parent.parent / "logs" / "last_import_response.xml"
# XML 1.0 forbids control codes 0-8, 11, 12, and 14-31 (9, 10, 13 are valid whitespace).
_INVALID_XML_CODES = set(range(0, 9)) | {11, 12} | set(range(14, 32))
_NUMERIC_CHAR_REF_RE = re.compile(r"&#(x?[0-9a-fA-F]+);")
_RAW_CONTROL_CHARS_RE = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f]")


class TallyConnectionError(RuntimeError):
    """Raised when TallyPrime cannot be reached, times out, or returns an HTTP error."""


class DuplicateCheckError(RuntimeError):
    """Raised when Tally's voucher lookup response cannot be safely parsed."""


class VoucherValidationError(ValueError):
    """Raised when built voucher XML totals fail balance/consistency checks."""


def clean_tally_xml(xml_text: str) -> str:
    """Strip invalid XML 1.0 numeric char refs (0-8, 11, 12, 14-31) and raw control chars."""
    def _replace_ref(match: re.Match[str]) -> str:
        token = match.group(1)
        code = int(token[1:], 16) if token.lower().startswith("x") else int(token, 10)
        return "" if code in _INVALID_XML_CODES else match.group(0)

    cleaned = _NUMERIC_CHAR_REF_RE.sub(_replace_ref, xml_text)
    return _RAW_CONTROL_CHARS_RE.sub("", cleaned)


def _send_raw(xml_payload: str, url: str = TALLY_URL, timeout: int = TIMEOUT_SECONDS) -> str:
    """Print the exact XML payload, send an HTTP POST to TallyPrime, and return the raw response."""
    print("--- XML REQUEST TO TALLY ---")
    print(xml_payload)
    print("----------------------------")
    req = urllib.request.Request(
        url,
        data=xml_payload.encode("utf-8"),
        headers={"Content-Type": "text/xml"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return resp.read().decode("utf-8", errors="replace")
    except urllib.error.HTTPError as exc:
        raise TallyConnectionError(f"Tally HTTP error {exc.code}: {exc.reason}") from exc
    except TimeoutError as exc:
        raise TallyConnectionError(
            f"Timed out after {timeout}s waiting for TallyPrime at {url} ({exc}). "
            "Tally may be showing a popup dialog that blocks the XML server; "
            "dismiss any popup and ensure TallyPrime is at the Gateway of Tally."
        ) from exc
    except (urllib.error.URLError, OSError) as exc:
        reason = getattr(exc, "reason", exc)
        if isinstance(reason, TimeoutError) or "timed out" in str(reason).lower():
            raise TallyConnectionError(
                f"Timed out after {timeout}s waiting for TallyPrime at {url} ({reason}). "
                "Tally may be showing a popup dialog that blocks the XML server; "
                "dismiss any popup and ensure TallyPrime is at the Gateway of Tally."
            ) from exc
        raise TallyConnectionError(
            f"Cannot connect to TallyPrime at {url} ({reason}). "
            "Ensure TallyPrime is running at the Gateway (no popup open), "
            f"XML Server is enabled on port 9000, and company '{COMPANY_NAME}' is loaded."
        ) from exc


def send(xml_payload: str, url: str = TALLY_URL, timeout: int = TIMEOUT_SECONDS) -> str:
    """Send an HTTP POST to TallyPrime and return the XML-cleaned response."""
    return clean_tally_xml(_send_raw(xml_payload, url=url, timeout=timeout))


def _parse_collection_names(xml_text: str, tag_name: str) -> list[str]:
    """Extract unique object names from a Tally XML Collection response."""
    root = ET.fromstring(xml_text)
    names: list[str] = []
    seen: set[str] = set()
    for elem in root.iter(tag_name):
        name = elem.attrib.get("NAME")
        if not name:
            name_node = elem.find("NAME")
            if name_node is not None and name_node.text:
                name = name_node.text.strip()
        if not name:
            # Tally often nests names under LANGUAGENAME.LIST/NAME.LIST/NAME.
            lang_name = elem.find(".//LANGUAGENAME.LIST/NAME.LIST/NAME")
            if lang_name is not None and lang_name.text:
                name = lang_name.text.strip()
        if name and name not in seen:
            seen.add(name)
            names.append(name)
    return names


def list_ledgers() -> list[str]:
    """Return all ledger names in the currently loaded Tally company."""
    xml_req = """<ENVELOPE>
  <HEADER>
    <VERSION>1</VERSION>
    <TALLYREQUEST>Export</TALLYREQUEST>
    <TYPE>Collection</TYPE>
    <ID>List of Ledgers</ID>
  </HEADER>
  <BODY>
    <DESC>
      <STATICVARIABLES>
        <SVEXPORTFORMAT>$$SysName:XML</SVEXPORTFORMAT>
      </STATICVARIABLES>
    </DESC>
  </BODY>
</ENVELOPE>"""
    return _parse_collection_names(send(xml_req), "LEDGER")


def ledger_exists(name: str) -> bool:
    """Return True if a ledger with the given name exists in Tally."""
    target = name.strip().casefold()
    return any(ledger.strip().casefold() == target for ledger in list_ledgers())


def list_stock_items() -> list[str]:
    """Return all stock item names using the built-in 'List of Stock Items' Collection."""
    xml_req = """<ENVELOPE>
  <HEADER>
    <VERSION>1</VERSION>
    <TALLYREQUEST>Export</TALLYREQUEST>
    <TYPE>Collection</TYPE>
    <ID>List of Stock Items</ID>
  </HEADER>
  <BODY>
    <DESC>
      <STATICVARIABLES>
        <SVEXPORTFORMAT>$$SysName:XML</SVEXPORTFORMAT>
      </STATICVARIABLES>
    </DESC>
  </BODY>
</ENVELOPE>"""
    return _parse_collection_names(send(xml_req), "STOCKITEM")


def stock_item_exists(name: str) -> bool:
    """Return True if a stock item with the given name exists in Tally."""
    target = name.strip().casefold()
    return any(item.strip().casefold() == target for item in list_stock_items())


def _send_import(xml_payload: str) -> str:
    """Send an Import request, print the full raw response, save it to logs/, and return cleaned XML."""
    raw_text = _send_raw(xml_payload)
    print("--- TALLY RAW IMPORT RESPONSE ---")
    print(raw_text)
    print("---------------------------------")
    LAST_IMPORT_LOG.parent.mkdir(parents=True, exist_ok=True)
    LAST_IMPORT_LOG.write_text(raw_text, encoding="utf-8")
    return clean_tally_xml(raw_text)


def parse_import_response(xml_text: str) -> dict:
    """Parse CREATED, ALTERED, DELETED, IGNORED, ERRORS, CANCELLED, LASTVCHID, LINEERROR, EXCEPTIONS."""
    result = {
        "PARSE_OK": True,
        "CREATED": 0,
        "ALTERED": 0,
        "DELETED": 0,
        "IGNORED": 0,
        "ERRORS": 0,
        "CANCELLED": 0,
        "LASTVCHID": 0,
        "LINEERROR": 0,
        "LINEERROR_MESSAGES": [],
        "EXCEPTIONS": 0,
        "EXCEPTIONS_MESSAGES": [],
        "RAW": xml_text,
    }
    cleaned = clean_tally_xml(xml_text)
    try:
        root = ET.fromstring(cleaned)
    except ET.ParseError as exc:
        result["PARSE_OK"] = False
        result["ERRORS"] = 1
        result["EXCEPTIONS"] = 1
        result["EXCEPTIONS_MESSAGES"] = [f"Invalid XML in Tally import response: {exc}"]
        return result

    def _int_tag(tag: str) -> int:
        node = root.find(f".//{tag}")
        if node is not None and node.text and node.text.strip().isdigit():
            return int(node.text.strip())
        return 0

    for tag in ("CREATED", "ALTERED", "DELETED", "IGNORED", "ERRORS", "CANCELLED", "EXCEPTIONS", "LASTVCHID"):
        result[tag] = _int_tag(tag)

    line_errors = [
        " ".join("".join(node.itertext()).split())
        for node in root.findall(".//LINEERROR")
        if "".join(node.itertext()).strip()
    ]
    exception_texts = [
        " ".join("".join(node.itertext()).split())
        for tag in ("EXCEPTIONS", "EXCEPTION")
        for node in root.findall(f".//{tag}")
        if "".join(node.itertext()).strip() and not "".join(node.itertext()).strip().isdigit()
    ]
    result["LINEERROR"] = len(line_errors)
    result["LINEERROR_MESSAGES"] = line_errors
    result["EXCEPTIONS"] = max(result["EXCEPTIONS"], len(exception_texts))
    result["EXCEPTIONS_MESSAGES"] = exception_texts
    return result


def create_ledger(name: str, parent: str) -> dict:
    """Create a ledger under the specified parent group and return import counts."""
    safe_name = escape(name)
    safe_parent = escape(parent)
    safe_company = escape(COMPANY_NAME)
    # BEST GUESS XML: Import Data envelope for creating a LEDGER master.
    xml_req = f"""<ENVELOPE>
  <HEADER>
    <TALLYREQUEST>Import Data</TALLYREQUEST>
  </HEADER>
  <BODY>
    <IMPORTDATA>
      <REQUESTDESC>
        <REPORTNAME>All Masters</REPORTNAME>
        <STATICVARIABLES>
          <SVCURRENTCOMPANY>{safe_company}</SVCURRENTCOMPANY>
        </STATICVARIABLES>
      </REQUESTDESC>
      <REQUESTDATA>
        <TALLYMESSAGE xmlns:UDF="TallyUDF">
          <LEDGER NAME="{safe_name}" ACTION="Create">
            <NAME>{safe_name}</NAME>
            <PARENT>{safe_parent}</PARENT>
          </LEDGER>
        </TALLYMESSAGE>
      </REQUESTDATA>
    </IMPORTDATA>
  </BODY>
</ENVELOPE>"""
    return parse_import_response(_send_import(xml_req))


def create_stock_item(name: str, unit: str) -> dict:
    """Create a stock item with the given base unit and return import counts."""
    safe_name = escape(name)
    safe_unit = escape(unit)
    safe_company = escape(COMPANY_NAME)
    # BEST GUESS XML: Import Data envelope for creating a STOCKITEM master.
    xml_req = f"""<ENVELOPE>
  <HEADER>
    <TALLYREQUEST>Import Data</TALLYREQUEST>
  </HEADER>
  <BODY>
    <IMPORTDATA>
      <REQUESTDESC>
        <REPORTNAME>All Masters</REPORTNAME>
        <STATICVARIABLES>
          <SVCURRENTCOMPANY>{safe_company}</SVCURRENTCOMPANY>
        </STATICVARIABLES>
      </REQUESTDESC>
      <REQUESTDATA>
        <TALLYMESSAGE xmlns:UDF="TallyUDF">
          <STOCKITEM NAME="{safe_name}" ACTION="Create">
            <NAME>{safe_name}</NAME>
            <BASEUNITS>{safe_unit}</BASEUNITS>
          </STOCKITEM>
        </TALLYMESSAGE>
      </REQUESTDATA>
    </IMPORTDATA>
  </BODY>
</ENVELOPE>"""
    return parse_import_response(_send_import(xml_req))


def fetch_sales_vouchers(
    voucher_date: str = "20260401",
    explode: bool = False,
    skip_cancelled: bool = True,
) -> list[ET.Element]:
    """Fetch Sales vouchers from Day Book for one date, optionally skipping cancelled ones."""
    safe_date = escape(str(voucher_date or "20260401").strip())
    safe_company = escape(COMPANY_NAME)
    explode_flag = "Yes" if explode else "No"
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
          <EXPLODEFLAG>{explode_flag}</EXPLODEFLAG>
        </STATICVARIABLES>
      </REQUESTDESC>
    </EXPORTDATA>
  </BODY>
</ENVELOPE>"""
    response_text = send(xml_req)
    try:
        root = ET.fromstring(response_text)
    except ET.ParseError as exc:
        raise DuplicateCheckError(f"Could not parse Tally Day Book XML: {exc}") from exc

    vouchers: list[ET.Element] = []
    for vch in root.iter("VOUCHER"):
        vch_type = (vch.findtext("VOUCHERTYPENAME") or "").strip().casefold()
        if vch_type and vch_type != "sales":
            continue
        dt = (vch.findtext("DATE") or "").strip()
        if voucher_date and dt and dt != voucher_date:
            continue
        is_cancelled = (vch.findtext("ISCANCELLED") or "").strip().casefold() == "yes"
        is_deleted = (vch.findtext("ISDELETED") or "").strip().casefold() == "yes"
        if is_deleted or (skip_cancelled and is_cancelled):
            continue
        vouchers.append(vch)
    return vouchers


def _voucher_matches_invoice(vch: ET.Element, target: str) -> bool:
    """Return True if VOUCHERNUMBER, REFERENCE, or NARRATION contains the target invoice no."""
    t_fold = target.strip().casefold()
    if not t_fold:
        return False
    vch_no = (vch.findtext("VOUCHERNUMBER") or "").strip().casefold()
    ref = (vch.findtext("REFERENCE") or "").strip().casefold()
    narration = (vch.findtext("NARRATION") or "").strip().casefold()
    if vch_no == t_fold or ref == t_fold:
        return True
    if narration and re.search(rf"(?<![a-z0-9_-]){re.escape(t_fold)}(?![a-z0-9_-])", narration):
        return True
    return False


def find_existing_voucher_number(voucher_number: str, voucher_date: str = "20260401") -> str | None:
    """Return the matching Tally voucher number if found (best effort via number/ref/narration)."""
    for vch in fetch_sales_vouchers(voucher_date, explode=False, skip_cancelled=True):
        if _voucher_matches_invoice(vch, voucher_number):
            return (vch.findtext("VOUCHERNUMBER") or "").strip() or voucher_number
    return None


def voucher_exists(voucher_number: str, voucher_date: str = "20260401") -> bool:
    """Check if a non-cancelled Sales voucher matches VOUCHERNUMBER, REFERENCE, or NARRATION."""
    return find_existing_voucher_number(voucher_number, voucher_date) is not None


def read_back_voucher(invoice_number: str, voucher_date: str = "20260401", last_vch_id: int = 0) -> dict | None:
    """Read back a posted Sales voucher via fetch_sales_vouchers(skip_cancelled=True) and extract ledger totals."""
    vouchers = fetch_sales_vouchers(voucher_date, explode=True, skip_cancelled=True)
    matched: ET.Element | None = None

    if last_vch_id > 0:
        target_id = str(last_vch_id)
        for vch in vouchers:
            if (vch.findtext("MASTERID") or "").strip() == target_id:
                matched = vch
                break

    if matched is None:
        candidates = [vch for vch in vouchers if _voucher_matches_invoice(vch, invoice_number)]
        if candidates:
            matched = candidates[-1]

    if matched is None:
        return None

    ledger_totals: dict[str, float] = {}
    for tag in ("LEDGERENTRIES.LIST", "ALLLEDGERENTRIES.LIST"):
        for entry in matched.findall(f"./{tag}"):
            lname = (entry.findtext("LEDGERNAME") or "").strip().casefold()
            amt_str = (entry.findtext("AMOUNT") or "0").strip()
            if lname:
                ledger_totals[lname] = round(ledger_totals.get(lname, 0.0) + float(amt_str), 2)

    return {
        "voucher_number": (matched.findtext("VOUCHERNUMBER") or "").strip(),
        "master_id": (matched.findtext("MASTERID") or "").strip(),
        "reference": (matched.findtext("REFERENCE") or "").strip(),
        "narration": (matched.findtext("NARRATION") or "").strip(),
        "ledger_totals": ledger_totals,
    }


def calculate_invoice_totals(invoice: dict) -> dict:
    """Calculate item total, split CGST/SGST (tax_rate / 2 each), and grand total."""
    items = invoice["items"]
    item_total = round(sum(round(float(item["qty"]) * float(item["rate"]), 2) for item in items), 2)
    tax_rate = float(invoice.get("tax_rate") or 0)
    half_rate = tax_rate / 2.0
    cgst = round(item_total * half_rate / 100.0, 2)
    sgst = round(item_total * half_rate / 100.0, 2)
    grand_total = round(item_total + cgst + sgst, 2)
    return {
        "item_total": item_total,
        "cgst_rate": half_rate,
        "cgst_amount": cgst,
        "sgst_rate": half_rate,
        "sgst_amount": sgst,
        "grand_total": grand_total,
    }


def _verify_built_voucher_totals(xml_req: str, expected_totals: dict, invoice: dict) -> None:
    """Parse built voucher XML and refuse to post if party/item/tax totals do not balance."""
    root = ET.fromstring(xml_req)
    voucher = root.find(".//VOUCHER")
    if voucher is None:
        raise VoucherValidationError("Built XML is missing VOUCHER element.")

    party_name = str(invoice["customer"]).strip()
    tax_names = list(invoice.get("tax_ledgers") or DEFAULT_TAX_LEDGERS)

    party_amount = 0.0
    tax_amount = 0.0
    for entry in voucher.findall("./LEDGERENTRIES.LIST"):
        ledger_name = (entry.findtext("LEDGERNAME") or "").strip()
        amt_text = (entry.findtext("AMOUNT") or "0").strip()
        amt = float(amt_text)
        if ledger_name == party_name:
            party_amount = round(party_amount + amt, 2)
        elif ledger_name in tax_names:
            tax_amount = round(tax_amount + amt, 2)

    inventory_amount = 0.0
    for inv_entry in voucher.findall("./ALLINVENTORYENTRIES.LIST"):
        amt_text = (inv_entry.findtext("AMOUNT") or "0").strip()
        inventory_amount = round(inventory_amount + float(amt_text), 2)

    expected_item_total = expected_totals["item_total"]
    expected_tax_total = round(expected_totals["cgst_amount"] + expected_totals["sgst_amount"], 2)
    expected_grand_total = expected_totals["grand_total"]

    if inventory_amount != expected_item_total:
        raise VoucherValidationError(
            f"Inventory total {inventory_amount:.2f} != expected item total {expected_item_total:.2f}."
        )
    if tax_amount != expected_tax_total:
        raise VoucherValidationError(
            f"Tax total {tax_amount:.2f} != expected CGST+SGST {expected_tax_total:.2f}."
        )
    credit_total = round(inventory_amount + tax_amount, 2)
    if credit_total != expected_grand_total or round(-party_amount, 2) != expected_grand_total:
        raise VoucherValidationError(
            f"Voucher total mismatch: party={-party_amount:.2f}, credits={credit_total:.2f}, "
            f"expected={expected_grand_total:.2f}."
        )
    if invoice.get("expected_total") is not None:
        required_total = round(float(invoice["expected_total"]), 2)
        if expected_grand_total != required_total:
            raise VoucherValidationError(
                f"Computed voucher total {expected_grand_total:.2f} != expected_total {required_total:.2f}."
            )


def build_sales_voucher_xml(invoice: dict) -> tuple[str, dict]:
    """Build Sales voucher XML mirroring voucher5_only.xml and verify totals."""
    customer = escape(str(invoice["customer"]))
    sales_ledger = escape(str(invoice.get("sales_ledger", "Sales")))
    invoice_number = escape(str(invoice["invoice_number"]))
    date_str = escape(str(invoice["date"]))
    state_name = escape(str(invoice.get("state") or DEFAULT_STATE_NAME))
    place_of_supply = escape(str(invoice.get("place_of_supply") or state_name))
    gst_reg_type = escape(str(invoice.get("gst_registration_type") or DEFAULT_GST_REG_TYPE))
    items = invoice["items"]
    totals = calculate_invoice_totals(invoice)
    full_rate = float(invoice.get("tax_rate") or 0)
    half_rate = totals["cgst_rate"]

    tax_ledgers = list(invoice.get("tax_ledgers") or DEFAULT_TAX_LEDGERS)
    if full_rate > 0 and len(tax_ledgers) < 2:
        raise VoucherValidationError("Expected two tax ledgers (CGST and SGST) when tax_rate > 0.")

    rate_specs = (
        ("CGST", "Based on Value", f"{half_rate:g}"),
        ("SGST/UTGST", "Based on Value", f"{half_rate:g}"),
        ("IGST", "Based on Value", f"{full_rate:g}"),
        ("Cess", "Not Applicable", "0"),
        ("State Cess", "Based on Value", "0"),
    )
    rate_details_xml = "\n".join(
        f"""            <RATEDETAILS.LIST>
              <GSTRATEDUTYHEAD>{escape(head)}</GSTRATEDUTYHEAD>
              <GSTRATEVALUATIONTYPE>{escape(val_type)}</GSTRATEVALUATIONTYPE>
              <GSTRATE>{rate_val}</GSTRATE>
            </RATEDETAILS.LIST>"""
        for head, val_type, rate_val in rate_specs
    )

    line_blocks: list[str] = []
    for item in items:
        item_name = escape(str(item["name"]))
        qty = float(item["qty"])
        rate = float(item["rate"])
        line_amount = round(qty * rate, 2)
        qty_str = f"{qty:g} Nos"
        hsn_code = escape(str(item.get("hsn") or invoice.get("hsn") or DEFAULT_HSN_CODE))
        godown_name = escape(str(item.get("godown") or DEFAULT_GODOWN_NAME))
        batch_name = escape(str(item.get("batch") or DEFAULT_BATCH_NAME))
        line_blocks.append(
            f"""          <ALLINVENTORYENTRIES.LIST>
            <STOCKITEMNAME>{item_name}</STOCKITEMNAME>
            <GSTOVRDNTAXABILITY>Taxable</GSTOVRDNTAXABILITY>
            <GSTOVRDNTYPEOFSUPPLY>Goods</GSTOVRDNTYPEOFSUPPLY>
            <GSTHSNNAME>{hsn_code}</GSTHSNNAME>
            <ISDEEMEDPOSITIVE>No</ISDEEMEDPOSITIVE>
            <RATE>{rate:.2f}/Nos</RATE>
            <AMOUNT>{line_amount:.2f}</AMOUNT>
            <ACTUALQTY>{qty_str}</ACTUALQTY>
            <BILLEDQTY>{qty_str}</BILLEDQTY>
            <BATCHALLOCATIONS.LIST>
              <GODOWNNAME>{godown_name}</GODOWNNAME>
              <BATCHNAME>{batch_name}</BATCHNAME>
              <AMOUNT>{line_amount:.2f}</AMOUNT>
              <ACTUALQTY>{qty_str}</ACTUALQTY>
              <BILLEDQTY>{qty_str}</BILLEDQTY>
            </BATCHALLOCATIONS.LIST>
            <ACCOUNTINGALLOCATIONS.LIST>
              <LEDGERNAME>{sales_ledger}</LEDGERNAME>
              <ISDEEMEDPOSITIVE>No</ISDEEMEDPOSITIVE>
              <ISPARTYLEDGER>No</ISPARTYLEDGER>
              <AMOUNT>{line_amount:.2f}</AMOUNT>
            </ACCOUNTINGALLOCATIONS.LIST>
{rate_details_xml}
          </ALLINVENTORYENTRIES.LIST>"""
        )

    ledger_blocks = [
        f"""          <LEDGERENTRIES.LIST>
            <LEDGERNAME>{customer}</LEDGERNAME>
            <ISDEEMEDPOSITIVE>Yes</ISDEEMEDPOSITIVE>
            <ISPARTYLEDGER>Yes</ISPARTYLEDGER>
            <ISLASTDEEMEDPOSITIVE>Yes</ISLASTDEEMEDPOSITIVE>
            <AMOUNT>-{totals['grand_total']:.2f}</AMOUNT>
          </LEDGERENTRIES.LIST>"""
    ]
    if full_rate > 0:
        cgst_ledger = escape(str(tax_ledgers[0]))
        sgst_ledger = escape(str(tax_ledgers[1]))
        for ledger_name, tax_amt in (
            (cgst_ledger, totals["cgst_amount"]),
            (sgst_ledger, totals["sgst_amount"]),
        ):
            ledger_blocks.append(
                f"""          <LEDGERENTRIES.LIST>
            <LEDGERNAME>{ledger_name}</LEDGERNAME>
            <ISDEEMEDPOSITIVE>No</ISDEEMEDPOSITIVE>
            <ISPARTYLEDGER>No</ISPARTYLEDGER>
            <AMOUNT>{tax_amt:.2f}</AMOUNT>
          </LEDGERENTRIES.LIST>"""
            )

    inventory_xml = "\n".join(line_blocks)
    ledgers_xml = "\n".join(ledger_blocks)
    safe_company = escape(str(invoice.get("company") or COMPANY_NAME))
    xml_req = f"""<ENVELOPE>
  <HEADER>
    <TALLYREQUEST>Import Data</TALLYREQUEST>
  </HEADER>
  <BODY>
    <IMPORTDATA>
      <REQUESTDESC>
        <REPORTNAME>Vouchers</REPORTNAME>
        <STATICVARIABLES>
          <SVCURRENTCOMPANY>{safe_company}</SVCURRENTCOMPANY>
        </STATICVARIABLES>
      </REQUESTDESC>
      <REQUESTDATA>
        <TALLYMESSAGE xmlns:UDF="TallyUDF">
          <VOUCHER VCHTYPE="Sales" ACTION="Create" OBJVIEW="Invoice Voucher View">
            <DATE>{date_str}</DATE>
            <GSTREGISTRATIONTYPE>{gst_reg_type}</GSTREGISTRATIONTYPE>
            <STATENAME>{state_name}</STATENAME>
            <NARRATION>Invoice {invoice_number}</NARRATION>
            <PLACEOFSUPPLY>{place_of_supply}</PLACEOFSUPPLY>
            <VOUCHERTYPENAME>Sales</VOUCHERTYPENAME>
            <PARTYNAME>{customer}</PARTYNAME>
            <PARTYLEDGERNAME>{customer}</PARTYLEDGERNAME>
            <VOUCHERNUMBER>{invoice_number}</VOUCHERNUMBER>
            <REFERENCE>{invoice_number}</REFERENCE>
            <PERSISTEDVIEW>Invoice Voucher View</PERSISTEDVIEW>
            <VCHENTRYMODE>Item Invoice</VCHENTRYMODE>
            <EFFECTIVEDATE>{date_str}</EFFECTIVEDATE>
            <ISINVOICE>Yes</ISINVOICE>
{inventory_xml}
{ledgers_xml}
          </VOUCHER>
        </TALLYMESSAGE>
      </REQUESTDATA>
    </IMPORTDATA>
  </BODY>
</ENVELOPE>"""
    _verify_built_voucher_totals(xml_req, totals, invoice)
    return xml_req, totals


def create_sales_voucher(invoice: dict) -> dict:
    """Build, verify totals for, and send a Sales voucher XML request (no auto-retry)."""
    xml_req, _totals = build_sales_voucher_xml(invoice)
    return parse_import_response(_send_import(xml_req))
