"""Read-only Odoo Online helpers using Playwright (reuses rpa.odoo_invoice_playwright login/session).

Hard rules:
- Strictly read-only: only opens lists, types in the search box, and reads results.
- Never clicks New, Save, Confirm, Post, Delete, or Reset to Draft.
- No automatic retries; 20-second timeout on every step.
- Failures raise OdooReadError with a clear error code (never guessing "not found").
"""

from contextlib import contextmanager
import os
import re
import sys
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
                page.goto(odoo_url, wait_until="domcontentloaded", timeout=STEP_TIMEOUT_MS)
                email_loc = _resolve_locator(page, SELECTORS["login_email"]).first
                pwd_loc = _resolve_locator(page, SELECTORS["login_password"]).first
                systray_loc = _resolve_locator(page, SELECTORS["user_systray"]).first
                alert_loc = _resolve_locator(page, SELECTORS["login_alert"]).first

                email_loc.or_(systray_loc).wait_for(state="visible", timeout=STEP_TIMEOUT_MS)
                if email_loc.is_visible():
                    email_loc.fill(odoo_user, timeout=STEP_TIMEOUT_MS)
                    pwd_loc.fill(odoo_password, timeout=STEP_TIMEOUT_MS)
                    _resolve_locator(page, SELECTORS["login_submit"]).click(timeout=STEP_TIMEOUT_MS)

                    # Wait for either login error alert or successful redirect off /web/login
                    alert_loc.or_(systray_loc).wait_for(state="visible", timeout=STEP_TIMEOUT_MS)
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
    except OdooReadError:
        raise
    except PlaywrightTimeoutError as exc:
        raise OdooReadError("ODOO_TIMEOUT", f"Timed out loading {url}: {exc}") from exc
    except Exception as exc:
        raise OdooReadError("ODOO_NAVIGATION_FAILED", f"Failed loading {url}: {exc}") from exc


def _clear_last_search_facet(page) -> None:
    """Remove the most recent search facet via Backspace in the search input."""
    sb = page.locator(".o_searchview_input").first
    if page.locator(".o_searchview_facet").count() > 0:
        sb.click(timeout=STEP_TIMEOUT_MS)
        sb.press("Backspace", timeout=STEP_TIMEOUT_MS)
        page.wait_for_timeout(150)
        sb.press("Backspace", timeout=STEP_TIMEOUT_MS)
        page.wait_for_timeout(400)


def _search_in_list(page, query: str, clear_previous: bool = False) -> None:
    """Type query into Odoo's search box, submit with Enter, and wait for view settle."""
    if clear_previous:
        _clear_last_search_facet(page)
    sb = page.locator(".o_searchview_input").first
    sb.wait_for(state="visible", timeout=STEP_TIMEOUT_MS)
    page.wait_for_timeout(400)
    prev_facets = page.locator(".o_searchview_facet").count()
    sb.click(timeout=STEP_TIMEOUT_MS)
    sb.fill(query, timeout=STEP_TIMEOUT_MS)
    page.wait_for_timeout(250)
    sb.press("Enter", timeout=STEP_TIMEOUT_MS)

    # Wait briefly for search facet count to update
    deadline_ms = 5000
    waited = 0
    while waited < deadline_ms:
        if page.locator(".o_searchview_facet").count() > prev_facets:
            break
        page.wait_for_timeout(200)
        waited += 200

    page.locator("tr.o_data_row, .o_nocontent_help, .o_kanban_record").first.wait_for(
        state="attached", timeout=STEP_TIMEOUT_MS
    )
    page.wait_for_timeout(800)


def customer_exists(name: str) -> bool:
    """Return True if customer `name` exists in Odoo; raise OdooReadError on failure/timeout."""
    target = (name or "").strip()
    if not target:
        return False

    with _open_odoo_page() as (page, base_url):
        _open_list_and_wait(page, f"{base_url}/odoo/customers")
        try:
            list_switch = page.locator("button.o_switch_view.o_list").first
            if list_switch.count() > 0 and page.locator(".o_list_view").count() == 0:
                list_switch.click(timeout=STEP_TIMEOUT_MS)
                page.locator(".o_list_view").first.wait_for(state="visible", timeout=STEP_TIMEOUT_MS)

            _search_in_list(page, target)

            if page.locator(".o_nocontent_help").count() > 0 and page.locator("tr.o_data_row").count() == 0:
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


def products_exist(names: list[str]) -> dict[str, bool]:
    """Return {name: True/False} for each product in Odoo; raise OdooReadError on failure/timeout."""
    results: dict[str, bool] = {}
    clean_names = [str(n or "").strip() for n in names if str(n or "").strip()]
    if not clean_names:
        return results

    with _open_odoo_page() as (page, base_url):
        _open_list_and_wait(page, f"{base_url}/odoo/customer-products")
        try:
            list_switch = page.locator("button.o_switch_view.o_list").first
            if list_switch.count() > 0 and page.locator(".o_list_view").count() == 0:
                list_switch.click(timeout=STEP_TIMEOUT_MS)
                page.locator(".o_list_view").first.wait_for(state="visible", timeout=STEP_TIMEOUT_MS)

            for idx, prod_name in enumerate(clean_names):
                if prod_name in results:
                    continue
                _search_in_list(page, prod_name, clear_previous=(idx > 0))

                if page.locator(".o_nocontent_help").count() > 0 and page.locator("tr.o_data_row").count() == 0:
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


def find_invoices(customer: str, total: float) -> list[dict]:
    """Return existing Odoo invoices matching (customer, total) as [{number, status, total}]."""
    target_customer = (customer or "").strip()
    target_total = round(float(total), 2)

    with _open_odoo_page() as (page, base_url):
        _open_list_and_wait(page, f"{base_url}/odoo/customer-invoices")
        try:
            _search_in_list(page, target_customer)

            if page.locator(".o_nocontent_help").count() > 0 and page.locator("tr.o_data_row").count() == 0:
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
