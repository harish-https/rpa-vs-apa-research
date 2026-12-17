"""Read-only Odoo Online helpers using Playwright (reuses rpa.odoo_invoice_playwright login/session).

Hard rules:
- Strictly read-only: only opens lists, types in the search box, and reads results.
- Never clicks New, Save, Confirm, Post, Delete, or Reset to Draft.
- No automatic retries; 40-second timeout on first page load/login, 20-second timeout on every other step.
- Failures raise OdooReadError with a clear error code (never guessing "not found").
"""

from contextlib import contextmanager, nullcontext
import math
import os
import re
import sys
import time
from pathlib import Path

from playwright.sync_api import TimeoutError as PlaywrightTimeoutError
from playwright.sync_api import sync_playwright

ROOT_DIR = Path(__file__).resolve().parent.parent
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

from rpa.odoo_invoice_playwright import (
    SELECTORS,
    STORAGE_STATE_PATH,
    _resolve_locator,
    load_env_file,
)

STEP_TIMEOUT_MS = 20000
LOGIN_TIMEOUT_MS = 40000
TOTAL_TOLERANCE = 0.01


def _add_error(errors: list[str], code: str) -> None:
    """Append an error code once while preserving order."""
    if code not in errors:
        errors.append(code)


def is_finite_number(value: object) -> bool:
    """Return True for finite int/float values (rejecting bools, strings, NaN, and Inf)."""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return False
    return math.isfinite(float(value))


def format_odoo_tax_label(tax_rate: float) -> str:
    """Map numeric percentage rate (e.g. 18 or 0) to the Odoo Sales tax label."""
    rate = float(tax_rate)
    if rate <= 0:
        return ""
    rate_str = str(int(rate)) if rate.is_integer() else str(rate)
    return f"GST {rate_str}% (test)"


def compute_invoice_totals(invoice: dict) -> tuple[float, float, float]:
    """Compute (untaxed, tax, grand_total) with identical 2-decimal rounding across Agent and RPA."""
    raw_lines = invoice.get("lines")
    if raw_lines:
        untaxed = 0.0
        for line in raw_lines:
            qty = line.get("quantity")
            price = line.get("unit_price")
            if not is_finite_number(qty) or not is_finite_number(price):
                raise ValueError("Line quantity and unit_price must be finite numbers.")
            untaxed += float(qty) * float(price)
        expected_untaxed = round(untaxed, 2)
        tax_raw = invoice.get("tax_total", 0.0)
        if not is_finite_number(tax_raw):
            raise ValueError("tax_total must be a finite number.")
        expected_tax = round(float(tax_raw), 2)
        expected_total = round(expected_untaxed + expected_tax, 2)
        return expected_untaxed, expected_tax, expected_total

    raw_items = invoice.get("items") or []
    tax_raw = invoice.get("tax_rate", 0.0)
    if tax_raw is None:
        tax_raw = 0.0
    if not is_finite_number(tax_raw):
        raise ValueError("tax_rate must be a finite number.")
    tax_rate = float(tax_raw)

    untaxed = 0.0
    for item in raw_items:
        qty = item.get("qty")
        rate = item.get("rate")
        if not is_finite_number(qty) or not is_finite_number(rate):
            raise ValueError("Item qty and rate must be finite numbers.")
        untaxed += float(qty) * float(rate)
    expected_untaxed = round(untaxed, 2)
    expected_tax = round(expected_untaxed * (tax_rate / 100.0), 2)
    expected_total = round(expected_untaxed + expected_tax, 2)
    return expected_untaxed, expected_tax, expected_total


def validate_invoice_fields(invoice: dict) -> dict:
    """Validate required fields, finite numerics, qty/price/tax bounds, and totals consistently."""
    errors: list[str] = []
    item_issues: list[dict] = []

    if not isinstance(invoice, dict):
        return {
            "valid": False,
            "error_code": "INVALID_INPUT",
            "error_codes": ["INVALID_INPUT"],
            "item_issues": [],
            "computed_subtotal": 0.0,
            "expected_tax": 0.0,
            "expected_total": 0.0,
            "item_count": 0,
        }

    customer = invoice.get("customer")
    if not isinstance(customer, str) or not customer.strip():
        _add_error(errors, "CUSTOMER_MISSING")

    for field, code in (
        ("invoice_number", "INVOICE_NUMBER_MISSING"),
        ("date", "DATE_MISSING"),
        ("sales_ledger", "SALES_LEDGER_MISSING"),
    ):
        val = invoice.get(field)
        if not isinstance(val, str) or not val.strip():
            _add_error(errors, code)

    tax_ledgers = invoice.get("tax_ledgers")
    if not isinstance(tax_ledgers, list) or len(tax_ledgers) == 0 or not all(
        isinstance(t, str) and t.strip() for t in tax_ledgers
    ):
        _add_error(errors, "TAX_LEDGERS_MISSING")

    raw_tax_rate = invoice.get("tax_rate")
    tax_rate_ok = False
    tax_rate_val = 0.0
    if raw_tax_rate in (None, "", []):
        _add_error(errors, "TAX_RATE_MISSING")
    elif not is_finite_number(raw_tax_rate):
        _add_error(errors, "INVALID_TAX_RATE")
    else:
        tax_rate_val = float(raw_tax_rate)
        if tax_rate_val < 0.0 or tax_rate_val > 100.0:
            _add_error(errors, "INVALID_TAX_RATE")
        else:
            tax_rate_ok = True

    items = invoice.get("items")
    computed_subtotal = 0.0
    all_items_numeric = True

    if not isinstance(items, list) or len(items) == 0:
        _add_error(errors, "ITEMS_MISSING_OR_EMPTY")
        all_items_numeric = False
    else:
        for idx, item in enumerate(items):
            if not isinstance(item, dict):
                _add_error(errors, "ITEM_INVALID")
                item_issues.append({"index": idx, "error": "ITEM_INVALID"})
                all_items_numeric = False
                continue

            name = item.get("name")
            if not isinstance(name, str) or not name.strip():
                _add_error(errors, "ITEM_NAME_MISSING")
                item_issues.append({"index": idx, "error": "ITEM_NAME_MISSING"})

            qty = item.get("qty")
            qty_ok = is_finite_number(qty)
            if not qty_ok:
                _add_error(errors, "QTY_INVALID")
                item_issues.append({"index": idx, "error": "QTY_INVALID"})
                all_items_numeric = False
            elif float(qty) <= 0:
                _add_error(errors, "QTY_NOT_POSITIVE")
                item_issues.append({"index": idx, "qty": qty, "error": "QTY_NOT_POSITIVE"})

            rate = item.get("rate")
            rate_ok = is_finite_number(rate)
            if not rate_ok:
                _add_error(errors, "RATE_INVALID")
                item_issues.append({"index": idx, "error": "RATE_INVALID"})
                all_items_numeric = False
            elif float(rate) < 0:
                _add_error(errors, "RATE_NEGATIVE")
                item_issues.append({"index": idx, "rate": rate, "error": "RATE_NEGATIVE"})

            if qty_ok and rate_ok:
                computed_subtotal += float(qty) * float(rate)

    expected_untaxed = round(computed_subtotal, 2)
    expected_tax = round(expected_untaxed * (tax_rate_val / 100.0), 2) if tax_rate_ok else 0.0
    expected_total = round(expected_untaxed + expected_tax, 2)

    if "total" in invoice and invoice["total"] is not None:
        given_total = invoice["total"]
        if not is_finite_number(given_total):
            _add_error(errors, "TOTAL_INVALID")
        elif all_items_numeric and tax_rate_ok and abs(float(given_total) - expected_total) > TOTAL_TOLERANCE:
            _add_error(errors, "TOTAL_MISMATCH")

    return {
        "valid": len(errors) == 0,
        "error_code": errors[0] if errors else None,
        "error_codes": errors,
        "item_issues": item_issues,
        "computed_subtotal": expected_untaxed,
        "expected_tax": expected_tax,
        "expected_total": expected_total,
        "item_count": len(items) if isinstance(items, list) else 0,
    }


class OdooReadError(RuntimeError):
    """Raised when a read-only Odoo check fails or times out (result is unknown)."""

    def __init__(self, error_code: str, message: str) -> None:
        super().__init__(message)
        self.error_code = error_code


def _parse_money(text: str) -> float | None:
    """Parse amounts like '₹ 708.00' or '708.00' into a rounded float."""
    cleaned = re.sub(r"\s+", " ", text or "").replace(",", "").strip()
    match = re.search(r"-?\d+(?:\.\d+)?", cleaned)
    return round(float(match.group(0)), 2) if match else None


def _launch_browser(playwright):
    """Launch headless Chromium, falling back to system Chrome if bundled shell is absent."""
    try:
        return playwright.chromium.launch(headless=True)
    except Exception as exc:
        if "Executable doesn't exist" in str(exc):
            return playwright.chromium.launch(headless=True, channel="chrome")
        raise


@contextmanager
def _open_odoo_page():
    """Open an authenticated Odoo Playwright page using saved storage_state or login."""
    load_env_file()
    missing_vars = [
        name for name in ("ODOO_URL", "ODOO_USER", "ODOO_PASSWORD") if not os.environ.get(name, "").strip()
    ]
    if missing_vars:
        raise OdooReadError(
            "ODOO_MISSING_CREDENTIALS",
            f"Missing or empty Odoo credentials in environment/.env: {', '.join(missing_vars)}.",
        )

    odoo_url = os.environ["ODOO_URL"].strip().rstrip("/")
    odoo_user = os.environ["ODOO_USER"].strip()
    odoo_password = os.environ["ODOO_PASSWORD"].strip()

    with sync_playwright() as p:
        browser = _launch_browser(p)
        context_kwargs = (
            {"storage_state": str(STORAGE_STATE_PATH)} if STORAGE_STATE_PATH.is_file() else {}
        )
        context = browser.new_context(**context_kwargs)
        page = context.new_page()
        page.set_default_timeout(STEP_TIMEOUT_MS)

        try:
            try:
                page.goto(odoo_url, wait_until="domcontentloaded", timeout=LOGIN_TIMEOUT_MS)
                email_loc = _resolve_locator(page, SELECTORS["login_email"]).first
                pwd_loc = _resolve_locator(page, SELECTORS["login_password"]).first
                systray_loc = _resolve_locator(page, SELECTORS["user_systray"]).first
                alert_loc = _resolve_locator(page, SELECTORS["login_alert"]).first

                email_loc.or_(systray_loc).wait_for(state="visible", timeout=LOGIN_TIMEOUT_MS)
                if email_loc.is_visible():
                    email_loc.fill(odoo_user, timeout=LOGIN_TIMEOUT_MS)
                    pwd_loc.fill(odoo_password, timeout=LOGIN_TIMEOUT_MS)
                    _resolve_locator(page, SELECTORS["login_submit"]).click(timeout=LOGIN_TIMEOUT_MS)

                    # Wait for either login error alert or successful redirect off /web/login
                    alert_loc.or_(systray_loc).wait_for(state="visible", timeout=LOGIN_TIMEOUT_MS)
                    if alert_loc.is_visible():
                        STORAGE_STATE_PATH.unlink(missing_ok=True)
                        alert_txt = " ".join(alert_loc.inner_text(timeout=STEP_TIMEOUT_MS).split())
                        raise OdooReadError("ODOO_LOGIN_FAILED", f"Odoo login failed: {alert_txt}")
                    if "/web/login" in page.url and not systray_loc.is_visible():
                        STORAGE_STATE_PATH.unlink(missing_ok=True)
                        raise OdooReadError("ODOO_LOGIN_FAILED", "Odoo login did not leave /web/login.")

                    STORAGE_STATE_PATH.parent.mkdir(parents=True, exist_ok=True)
                    context.storage_state(path=str(STORAGE_STATE_PATH))
            except OdooReadError:
                raise
            except PlaywrightTimeoutError as exc:
                STORAGE_STATE_PATH.unlink(missing_ok=True)
                raise OdooReadError("ODOO_TIMEOUT", f"Timed out during Odoo login: {exc}") from exc
            except Exception as exc:
                if "TIMED_OUT" in str(exc).upper() or "TIMEOUT" in str(exc).upper():
                    raise OdooReadError("ODOO_TIMEOUT", f"Timed out during Odoo login: {exc}") from exc
                STORAGE_STATE_PATH.unlink(missing_ok=True)
                raise OdooReadError("ODOO_LOGIN_FAILED", f"Odoo login error: {exc}") from exc

            yield page, odoo_url
        finally:
            try:
                context.close()
            except Exception:
                pass
            try:
                browser.close()
            except Exception:
                pass


open_readonly_session = _open_odoo_page


def _list_view_snapshot(page) -> dict:
    """Capture current search facets, loading state, row texts, and empty-state visibility."""
    return page.evaluate(
        """() => {
            const isVisible = (el) => {
                if (!el) return false;
                const style = window.getComputedStyle(el);
                if (style.display === 'none' || style.visibility === 'hidden' || style.opacity === '0') {
                    return false;
                }
                const rect = el.getBoundingClientRect();
                return rect.width > 0 || rect.height > 0;
            };
            const facets = Array.from(document.querySelectorAll('.o_searchview_facet'))
                .filter(isVisible)
                .map(el => el.innerText.replace(/\\s+/g, ' ').trim());
            const loading = Array.from(document.querySelectorAll('.o_loading_indicator, .o_blockUI'))
                .some(isVisible);
            const nocontent = Array.from(document.querySelectorAll('.o_nocontent_help'))
                .some(isVisible);
            const rows = Array.from(document.querySelectorAll('tr.o_data_row'))
                .map(r => r.innerText.replace(/\\s+/g, ' ').trim());
            const kanbanCount = document.querySelectorAll('.o_kanban_record').length;
            return { facets, loading, nocontent, rows, kanbanCount };
        }"""
    )


def _attach_rpc_tracker(page):
    """Track in-flight Odoo /web/dataset/call_kw requests on `page`."""
    state = {"started": 0, "in_flight": 0, "finished": 0}
    in_flight_reqs: set[int] = set()

    def _is_odoo_rpc(req) -> bool:
        return "/web/dataset/call_kw" in req.url or "/jsonrpc" in req.url

    def on_request(req) -> None:
        if _is_odoo_rpc(req):
            in_flight_reqs.add(id(req))
            state["started"] += 1
            state["in_flight"] = len(in_flight_reqs)

    def on_done(req) -> None:
        rid = id(req)
        if rid in in_flight_reqs:
            in_flight_reqs.discard(rid)
            state["finished"] += 1
            state["in_flight"] = len(in_flight_reqs)

    page.on("request", on_request)
    page.on("requestfinished", on_done)
    page.on("requestfailed", on_done)

    def detach() -> None:
        for ev, fn in (("request", on_request), ("requestfinished", on_done), ("requestfailed", on_done)):
            try:
                page.remove_listener(ev, fn)
            except Exception:
                pass

    return state, detach


def _wait_for_view_settled(
    page,
    expected_facet_text: str | None,
    pre_snap: dict,
    rpc_state: dict,
    timeout_ms: int,
    action_label: str,
) -> None:
    """Confirm Odoo search/clear completed: facet updated, RPC finished, loading gone, view rendered."""
    deadline = time.monotonic() + (timeout_ms / 1000.0)
    expected_fold = expected_facet_text.casefold() if expected_facet_text else None
    pre_rows = pre_snap["rows"]
    pre_nocontent = pre_snap["nocontent"]
    pre_facets = pre_snap["facets"]

    saw_facet = expected_fold is None
    saw_rpc = False
    saw_dom_change = False
    settled_since: float | None = None

    while time.monotonic() < deadline:
        snap = _list_view_snapshot(page)
        facets_fold = [f.casefold() for f in snap["facets"]]

        if expected_fold is not None:
            saw_facet = any(expected_fold in f for f in facets_fold)
        else:
            saw_facet = len(snap["facets"]) < len(pre_facets)

        if rpc_state["started"] > 0 and rpc_state["in_flight"] == 0 and rpc_state["finished"] > 0:
            saw_rpc = True

        if snap["rows"] != pre_rows or snap["nocontent"] != pre_nocontent:
            saw_dom_change = True

        has_view_content = snap["nocontent"] or len(snap["rows"]) > 0
        # Confirm load completed cleanly:
        # 1) facet state matches what we triggered
        # 2) loading indicator is hidden and no call_kw RPC is in flight
        # 3) we observed the RPC complete OR DOM changed (fallback if RPC URL differed)
        # 4) either empty-state nocontent or data rows are rendered
        if saw_facet and not snap["loading"] and rpc_state["in_flight"] == 0 and (saw_rpc or saw_dom_change) and has_view_content:
            now = time.monotonic()
            if settled_since is None:
                settled_since = now
            elif now - settled_since >= 0.15:
                return
        else:
            settled_since = None

        page.wait_for_timeout(120)

    raise OdooReadError(
        "ODOO_TIMEOUT",
        f"Timed out waiting for Odoo list refresh after {action_label} within {timeout_ms}ms.",
    )


def _open_list_and_wait(page, url: str) -> None:
    """Navigate to an Odoo list route and verify it loaded cleanly (no error dialog)."""
    try:
        page.goto(url, wait_until="domcontentloaded", timeout=STEP_TIMEOUT_MS)
        search_loc = page.locator(".o_searchview_input").first
        err_loc = _resolve_locator(page, SELECTORS["error_dialog"]).first
        search_loc.or_(err_loc).wait_for(state="visible", timeout=STEP_TIMEOUT_MS)
        if err_loc.is_visible() and not search_loc.is_visible():
            err_txt = " ".join(err_loc.inner_text(timeout=STEP_TIMEOUT_MS).split())
            raise OdooReadError("ODOO_NAVIGATION_FAILED", f"Odoo error dialog at {url}: {err_txt}")
        # Wait until initial list/kanban content finishes loading before snapshot/search.
        deadline = time.monotonic() + (STEP_TIMEOUT_MS / 1000.0)
        while time.monotonic() < deadline:
            snap = _list_view_snapshot(page)
            if not snap["loading"] and (snap["nocontent"] or len(snap["rows"]) > 0 or snap["kanbanCount"] > 0):
                return
            page.wait_for_timeout(120)
        raise OdooReadError("ODOO_TIMEOUT", f"Timed out waiting for initial view data at {url}.")
    except OdooReadError:
        raise
    except PlaywrightTimeoutError as exc:
        raise OdooReadError("ODOO_TIMEOUT", f"Timed out loading {url}: {exc}") from exc
    except Exception as exc:
        raise OdooReadError("ODOO_NAVIGATION_FAILED", f"Failed loading {url}: {exc}") from exc


def _clear_last_search_facet(page, previous_query: str | None = None) -> None:
    """Remove the most recent search facet and wait for the Odoo list view to refresh."""
    facets = page.locator(".o_searchview_facet")
    if facets.count() == 0:
        return

    pre_snap = _list_view_snapshot(page)
    rpc_state, detach = _attach_rpc_tracker(page)
    try:
        remove_loc = None
        if previous_query:
            matching_facet = facets.filter(has_text=previous_query).last
            if matching_facet.count() > 0:
                candidate = matching_facet.locator(".o_facet_remove").first
                if candidate.count() > 0 and candidate.is_visible():
                    remove_loc = candidate
        if remove_loc is None:
            candidate = page.locator(".o_searchview_facet .o_facet_remove").last
            if candidate.count() > 0 and candidate.is_visible():
                remove_loc = candidate

        if remove_loc is not None:
            remove_loc.click(timeout=STEP_TIMEOUT_MS)
        else:
            sb = page.locator(".o_searchview_input").first
            sb.click(timeout=STEP_TIMEOUT_MS)
            sb.press("Backspace", timeout=STEP_TIMEOUT_MS)
            page.wait_for_timeout(120)
            if page.locator(".o_searchview_facet").count() >= len(pre_snap["facets"]):
                sb.press("Backspace", timeout=STEP_TIMEOUT_MS)

        _wait_for_view_settled(
            page,
            expected_facet_text=None,
            pre_snap=pre_snap,
            rpc_state=rpc_state,
            timeout_ms=STEP_TIMEOUT_MS,
            action_label="clearing previous search facet",
        )
    finally:
        detach()


def _search_in_list(page, query: str, previous_query: str | None = None) -> None:
    """Type query into Odoo's search box, submit with Enter, and wait for confirmed refresh."""
    if previous_query is not None:
        _clear_last_search_facet(page, previous_query=previous_query)

    sb = page.locator(".o_searchview_input").first
    sb.wait_for(state="visible", timeout=STEP_TIMEOUT_MS)
    pre_snap = _list_view_snapshot(page)
    rpc_state, detach = _attach_rpc_tracker(page)
    try:
        sb.click(timeout=STEP_TIMEOUT_MS)
        sb.fill(query, timeout=STEP_TIMEOUT_MS)
        page.wait_for_timeout(150)
        sb.press("Enter", timeout=STEP_TIMEOUT_MS)
        _wait_for_view_settled(
            page,
            expected_facet_text=query,
            pre_snap=pre_snap,
            rpc_state=rpc_state,
            timeout_ms=STEP_TIMEOUT_MS,
            action_label=f"searching '{query}'",
        )
    finally:
        detach()


def _ensure_list_view(page) -> None:
    """Switch from Kanban to List view if needed and wait for list rows to finish loading."""
    list_switch = page.locator("button.o_switch_view.o_list").first
    if list_switch.count() > 0 and page.locator(".o_list_view").count() == 0:
        list_switch.click(timeout=STEP_TIMEOUT_MS)
        page.locator(".o_list_view").first.wait_for(state="visible", timeout=STEP_TIMEOUT_MS)
    deadline = time.monotonic() + (STEP_TIMEOUT_MS / 1000.0)
    while time.monotonic() < deadline:
        snap = _list_view_snapshot(page)
        if not snap["loading"] and (snap["nocontent"] or len(snap["rows"]) > 0):
            return
        page.wait_for_timeout(120)
    raise OdooReadError("ODOO_TIMEOUT", "Timed out waiting for Odoo list view rows to load.")


def customer_exists(name: str, session: tuple | None = None) -> bool:
    """Return True if customer `name` exists in Odoo; raise OdooReadError on failure/timeout."""
    target = (name or "").strip()
    if not target:
        return False

    ctx_mgr = nullcontext(session) if session is not None else _open_odoo_page()
    with ctx_mgr as (page, base_url):
        _open_list_and_wait(page, f"{base_url}/odoo/customers")
        try:
            _ensure_list_view(page)
            _search_in_list(page, target)

            snap = _list_view_snapshot(page)
            if snap["nocontent"] and len(snap["rows"]) == 0:
                return False

            rows = page.evaluate(
                """() => Array.from(document.querySelectorAll('tr.o_data_row')).map(
                    r => Array.from(r.querySelectorAll('td.o_data_cell')).map(td => td.innerText.replace(/\\s+/g, ' ').trim())
                )"""
            )
            target_fold = target.casefold()
            for cells in rows:
                if any(cell.casefold() == target_fold for cell in cells if cell):
                    return True
            return False
        except OdooReadError:
            raise
        except PlaywrightTimeoutError as exc:
            raise OdooReadError("ODOO_TIMEOUT", f"Timed out checking customer '{target}': {exc}") from exc
        except Exception as exc:
            raise OdooReadError("ODOO_ERROR", f"Error checking customer '{target}': {exc}") from exc


def products_exist(names: list[str], session: tuple | None = None) -> dict[str, bool]:
    """Return {name: True/False} for each product in Odoo; raise OdooReadError on failure/timeout."""
    results: dict[str, bool] = {}
    unique_names: list[str] = []
    seen: set[str] = set()
    for n in names:
        clean = str(n or "").strip()
        if clean and clean not in seen:
            seen.add(clean)
            unique_names.append(clean)
    if not unique_names:
        return results

    ctx_mgr = nullcontext(session) if session is not None else _open_odoo_page()
    with ctx_mgr as (page, base_url):
        _open_list_and_wait(page, f"{base_url}/odoo/customer-products")
        try:
            _ensure_list_view(page)

            prev_query: str | None = None
            for prod_name in unique_names:
                _search_in_list(page, prod_name, previous_query=prev_query)
                prev_query = prod_name

                snap = _list_view_snapshot(page)
                if snap["nocontent"] and len(snap["rows"]) == 0:
                    results[prod_name] = False
                    continue

                rows = page.evaluate(
                    """() => Array.from(document.querySelectorAll('tr.o_data_row')).map(
                        r => Array.from(r.querySelectorAll('td.o_data_cell')).map(td => td.innerText.replace(/\\s+/g, ' ').trim())
                    )"""
                )
                target_fold = prod_name.casefold()
                results[prod_name] = any(
                    cell.casefold() == target_fold for cells in rows for cell in cells if cell
                )
            return results
        except OdooReadError:
            raise
        except PlaywrightTimeoutError as exc:
            raise OdooReadError("ODOO_TIMEOUT", f"Timed out checking products: {exc}") from exc
        except Exception as exc:
            raise OdooReadError("ODOO_ERROR", f"Error checking products: {exc}") from exc


def find_invoices(customer: str, total: float, session: tuple | None = None) -> list[dict]:
    """Return existing Odoo invoices matching (customer, total) as [{number, status, total}]."""
    target_customer = (customer or "").strip()
    target_total = round(float(total), 2)

    ctx_mgr = nullcontext(session) if session is not None else _open_odoo_page()
    with ctx_mgr as (page, base_url):
        _open_list_and_wait(page, f"{base_url}/odoo/customer-invoices")
        try:
            _search_in_list(page, target_customer)

            snap = _list_view_snapshot(page)
            if snap["nocontent"] and len(snap["rows"]) == 0:
                return []

            table_data = page.evaluate(
                """() => {
                    const headers = Array.from(document.querySelectorAll('.o_list_table thead th')).map(
                        th => th.innerText.replace(/\\s+/g, ' ').trim()
                    );
                    const rows = Array.from(document.querySelectorAll('tr.o_data_row')).map(
                        r => Array.from(r.querySelectorAll('td')).map(td => td.innerText.replace(/\\s+/g, ' ').trim())
                    );
                    return { headers, rows };
                }"""
            )

            headers = table_data["headers"]
            col_idx = {h.casefold(): i for i, h in enumerate(headers) if h}
            num_i = col_idx.get("number")
            cust_i = col_idx.get("customer")
            tot_i = col_idx.get("total")
            stat_i = col_idx.get("status")

            matches: list[dict] = []
            target_fold = target_customer.casefold()
            for cells in table_data["rows"]:
                if None in (num_i, cust_i, tot_i, stat_i):
                    continue
                if max(num_i, cust_i, tot_i, stat_i) >= len(cells):
                    continue
                row_cust = cells[cust_i]
                row_tot = _parse_money(cells[tot_i])
                if row_cust.casefold() == target_fold and row_tot is not None and abs(row_tot - target_total) < 0.01:
                    matches.append(
                        {
                            "number": cells[num_i],
                            "status": cells[stat_i],
                            "total": row_tot,
                        }
                    )
            return matches
        except OdooReadError:
            raise
        except PlaywrightTimeoutError as exc:
            raise OdooReadError("ODOO_TIMEOUT", f"Timed out searching invoices: {exc}") from exc
        except Exception as exc:
            raise OdooReadError("ODOO_ERROR", f"Error searching invoices: {exc}") from exc


def tax_rate_configured(tax_rate: float, session: tuple | None = None) -> tuple[bool, str]:
    """Return (True, label) if tax_rate==0 or its Odoo Sales tax exists in /odoo/taxes; raise on timeout/error."""
    if not is_finite_number(tax_rate):
        return False, ""
    rate = float(tax_rate)
    if rate < 0.0 or rate > 100.0:
        return False, ""
    if rate == 0.0:
        return True, ""

    target_label = format_odoo_tax_label(rate)
    ctx_mgr = nullcontext(session) if session is not None else _open_odoo_page()
    with ctx_mgr as (page, base_url):
        _open_list_and_wait(page, f"{base_url}/odoo/taxes")
        try:
            _ensure_list_view(page)
            _search_in_list(page, target_label)

            snap = _list_view_snapshot(page)
            if snap["nocontent"] and len(snap["rows"]) == 0:
                return False, target_label

            table_data = page.evaluate(
                """() => {
                    const headers = Array.from(document.querySelectorAll('.o_list_table thead th')).map(
                        th => th.innerText.replace(/\\s+/g, ' ').trim()
                    );
                    const rows = Array.from(document.querySelectorAll('tr.o_data_row')).map(
                        r => Array.from(r.querySelectorAll('td')).map(td => td.innerText.replace(/\\s+/g, ' ').trim())
                    );
                    return { headers, rows };
                }"""
            )
            headers = table_data["headers"]
            col_idx = {h.casefold(): i for i, h in enumerate(headers) if h}
            name_i = col_idx.get("tax name")
            label_i = col_idx.get("label on invoices")
            type_i = col_idx.get("tax type")

            target_fold = target_label.casefold()
            for cells in table_data["rows"]:
                tax_type = cells[type_i].casefold() if type_i is not None and type_i < len(cells) else ""
                if tax_type and tax_type != "sales":
                    continue
                tax_name = cells[name_i].casefold() if name_i is not None and name_i < len(cells) else ""
                inv_label = cells[label_i].casefold() if label_i is not None and label_i < len(cells) else ""
                if tax_name == target_fold or inv_label == target_fold:
                    return True, target_label
            return False, target_label
        except OdooReadError:
            raise
        except PlaywrightTimeoutError as exc:
            raise OdooReadError("ODOO_TIMEOUT", f"Timed out checking Odoo tax '{target_label}': {exc}") from exc
        except Exception as exc:
            raise OdooReadError("ODOO_ERROR", f"Error checking Odoo tax '{target_label}': {exc}") from exc


def apply_reference_search(page, target_ref: str) -> None:
    """Apply 'Search Reference for: <target_ref>' in Odoo's invoice list search box and confirm refresh."""
    sb = page.locator(".o_searchview_input").first
    sb.wait_for(state="visible", timeout=STEP_TIMEOUT_MS)
    pre_snap = _list_view_snapshot(page)
    rpc_state, detach = _attach_rpc_tracker(page)
    try:
        sb.click(timeout=STEP_TIMEOUT_MS)
        sb.fill(target_ref, timeout=STEP_TIMEOUT_MS)
        page.wait_for_timeout(300)

        ref_opt = (
            page.locator(".o_searchview_autocomplete li, .o_searchview_autocomplete .o-dropdown-item")
            .filter(has_text="Search Reference for:")
            .first
        )
        ref_opt.wait_for(state="visible", timeout=STEP_TIMEOUT_MS)
        ref_opt.click(timeout=STEP_TIMEOUT_MS)
        _wait_for_view_settled(
            page,
            expected_facet_text=target_ref,
            pre_snap=pre_snap,
            rpc_state=rpc_state,
            timeout_ms=STEP_TIMEOUT_MS,
            action_label=f"reference search '{target_ref}'",
        )
    finally:
        detach()


def find_invoices_by_reference(inv_ref: str, session: tuple | None = None) -> list[dict]:
    """Read-only search of /odoo/customer-invoices by exact Customer Reference."""
    target_ref = (inv_ref or "").strip()
    if not target_ref:
        return []

    ctx_mgr = nullcontext(session) if session is not None else _open_odoo_page()
    try:
        with ctx_mgr as (page, base_url):
            _open_list_and_wait(page, f"{base_url}/odoo/customer-invoices")
            apply_reference_search(page, target_ref)

            snap = _list_view_snapshot(page)
            if snap["nocontent"] and len(snap["rows"]) == 0:
                return []

            table_data = page.evaluate(
                """() => {
                    const headers = Array.from(document.querySelectorAll('.o_list_table thead th')).map(
                        th => th.innerText.replace(/\\s+/g, ' ').trim()
                    );
                    const rows = Array.from(document.querySelectorAll('tr.o_data_row')).map(
                        r => Array.from(r.querySelectorAll('td')).map(td => td.innerText.replace(/\\s+/g, ' ').trim())
                    );
                    return { headers, rows };
                }"""
            )
            headers = table_data["headers"]
            col_idx = {h.casefold(): i for i, h in enumerate(headers) if h}
            num_i = col_idx.get("number")
            cust_i = col_idx.get("customer")
            tot_i = col_idx.get("total")
            stat_i = col_idx.get("status")

            rows_out: list[dict] = []
            for idx, cells in enumerate(table_data["rows"]):
                if None in (num_i, cust_i, tot_i, stat_i):
                    continue
                if max(num_i, cust_i, tot_i, stat_i) >= len(cells):
                    continue
                rows_out.append(
                    {
                        "row_index": idx,
                        "number": cells[num_i],
                        "customer": cells[cust_i],
                        "total": _parse_money(cells[tot_i]),
                        "status": cells[stat_i],
                    }
                )

            exact_matches: list[dict] = []
            for pos, item in enumerate(rows_out):
                rows_locator = page.locator("tr.o_data_row")
                if item["row_index"] >= rows_locator.count():
                    continue
                row_loc = rows_locator.nth(item["row_index"])
                row_loc.wait_for(state="visible", timeout=STEP_TIMEOUT_MS)
                row_loc.click(timeout=STEP_TIMEOUT_MS)
                page.locator(".o_form_view").first.wait_for(state="visible", timeout=STEP_TIMEOUT_MS)
                other_tab = _resolve_locator(page, SELECTORS["tab_other_info"]).first
                other_tab.wait_for(state="visible", timeout=STEP_TIMEOUT_MS)
                other_tab.click(timeout=STEP_TIMEOUT_MS)
                ref_loc = _resolve_locator(page, SELECTORS["reference_input"]).first
                ref_loc.wait_for(state="visible", timeout=STEP_TIMEOUT_MS)
                actual_ref = ref_loc.input_value(timeout=STEP_TIMEOUT_MS).strip()
                if actual_ref == target_ref:
                    exact_matches.append(
                        {
                            "number": item["number"],
                            "customer": item["customer"],
                            "total": item["total"],
                            "status": item["status"],
                            "reference": actual_ref,
                        }
                    )
                if pos + 1 < len(rows_out):
                    _open_list_and_wait(page, f"{base_url}/odoo/customer-invoices")
                    apply_reference_search(page, target_ref)
                    for _ in range(15):
                        if page.locator("tr.o_data_row").count() > rows_out[pos + 1]["row_index"]:
                            break
                        page.wait_for_timeout(200)

            return exact_matches
    except OdooReadError:
        raise
    except PlaywrightTimeoutError as exc:
        raise OdooReadError("ODOO_TIMEOUT", f"Timed out searching reference '{target_ref}': {exc}") from exc
    except Exception as exc:
        raise OdooReadError("ODOO_ERROR", f"Error searching reference '{target_ref}': {exc}") from exc
