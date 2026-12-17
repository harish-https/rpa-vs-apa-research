"""Playwright (sync API) RPA prototype for creating a customer invoice in Odoo Online."""

import argparse
import json
import os
import re
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

ROOT_DIR = Path(__file__).resolve().parent.parent
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))
LOGS_DIR = ROOT_DIR / "logs"
SCREENSHOT_DIR = LOGS_DIR / "screenshots"
STORAGE_STATE_PATH = ROOT_DIR / "rpa" / "odoo_storage_state.json"
STEP_TIMEOUT_MS = 20000  # General per-step timeout (20s); never retry automatically.
LOGIN_TIMEOUT_MS = 30000  # Extended timeout (30s) for the login step only.

# ---------------------------------------------------------------------------
# Selectors config: each entry includes a short comment and live-verification status.
# ---------------------------------------------------------------------------
SELECTORS = {
    # VERIFIED LIVE (/web/login): Email input matched by accessible textbox role/name.
    "login_email": ("role_textbox", "Email"),
    # VERIFIED LIVE (/web/login): Password textbox (use role to avoid colliding with 'Show password' button).
    "login_password": ("role_textbox", "Password"),
    # VERIFIED LIVE (/web/login): Submit button on Odoo login form.
    "login_submit": ("role_button", "Log in"),
    # VERIFIED LIVE (/web/login): Error alert box shown on failed login.
    "login_alert": ("css", "p.alert.alert-danger"),
    # VERIFIED LIVE (/odoo): Top navigation bar present once authenticated.
    "navbar": ("css", ".o_main_navbar"),
    # BEST GUESS SELECTOR: Top-right user avatar / systray menu visible once logged in.
    "user_systray": ("css", ".o_user_menu, .o_menu_systray"),

    # BEST GUESS SELECTOR: Invoicing app tile on Odoo Home screen.
    "app_invoicing": ("css", ".o_home_menu a:has-text('Invoicing'), .o_app:has-text('Invoicing')"),
    # BEST GUESS SELECTOR: Top-bar 'Customers' dropdown menu button in Invoicing.
    "menu_customers": ("role_button", "Customers"),
    # BEST GUESS SELECTOR: 'Invoices' item inside the Customers dropdown menu.
    "submenu_invoices": ("role_menuitem", "Invoices"),
    # BEST GUESS SELECTOR: 'New' button on the Invoices list view control panel.
    "btn_new_invoice": ("role_button", "New"),
    # BEST GUESS SELECTOR: Customer Invoices list container.
    "invoices_list": ("css", ".o_list_view"),
    # BEST GUESS SELECTOR: Odoo modal/error dialog shown on access or server errors.
    "error_dialog": ("css", ".modal-dialog .modal-content, .o_error_dialog, .o_dialog"),
    # BEST GUESS SELECTOR: 'Discard' button to cancel an unsaved draft in dry-run mode.
    "btn_discard": ("role_button", "Discard"),

    # BEST GUESS SELECTOR: Customer Many2One autocomplete input on the invoice form.
    "customer_input": ("css", "div[name='partner_id'] input"),
    # VERIFIED LIVE (INV/26-27/0004): Customer Reference field inside the 'Other Info' tab.
    "reference_input": ("css", "div[name='ref'] input"),
    # BEST GUESS SELECTOR: Autocomplete dropdown option item for Many2One / Many2Many fields.
    "autocomplete_item": ("css", ".o-autocomplete--dropdown-menu a, .o-autocomplete--dropdown-item"),

    # BEST GUESS SELECTOR: 'Invoice Lines' tab on the customer invoice form.
    "tab_invoice_lines": ("role_tab", "Invoice Lines"),
    # VERIFIED LIVE (INV/26-27/0004): 'Other Info' tab containing Customer Reference (ref).
    "tab_other_info": ("role_tab", "Other Info"),
    # VERIFIED FROM HTML (logs/fill_lines_failed.html): Invoice Lines One2many container.
    "invoice_lines_table": ("css", "div[name='invoice_line_ids']"),
    # VERIFIED FROM HTML (logs/fill_lines_failed.html): 'Add a line' button inside the add-row cell.
    "add_a_line": ("css", "td.o_field_x2many_list_row_add button:has-text('Add a line')"),
    # VERIFIED FROM HTML (logs/fill_lines_failed.html): Data rows inside the Invoice Lines tbody (index with .nth(idx)).
    "line_rows": ("css", "tbody tr.o_data_row"),
    # VERIFIED FROM HTML (logs/fill_lines_failed.html): Description/Product cell in an invoice line row.
    "line_product_cell": ("css", "td[name='product_and_description']"),
    # VERIFIED FROM HTML (logs/fill_lines_failed.html): Product autocomplete input inside Description cell.
    "line_product_input": ("css", "td[name='product_and_description'] input.o-autocomplete--input"),
    # VERIFIED FROM HTML (logs/fill_lines_failed.html): Description textarea inside Description cell.
    "line_description_textarea": ("css", "td[name='product_and_description'] textarea.o_input"),
    # VERIFIED FROM HTML (logs/fill_lines_failed.html): Quantity cell in an invoice line row.
    "line_qty_cell": ("css", "td[name='quantity']"),
    # VERIFIED FROM HTML (logs/fill_lines_failed.html): Quantity numeric input inside Quantity cell.
    "line_qty_input": ("css", "td[name='quantity'] input.o_input"),
    # VERIFIED FROM HTML (logs/fill_lines_failed.html): Unit Price cell in an invoice line row.
    "line_price_cell": ("css", "td[name='price_unit']"),
    # VERIFIED FROM HTML (logs/fill_lines_failed.html): Unit Price numeric input inside Price cell.
    "line_price_input": ("css", "td[name='price_unit'] input.o_input"),
    # VERIFIED FROM HTML (logs/fill_lines_failed.html): Taxes cell in an invoice line row.
    "line_tax_cell": ("css", "td[name='tax_ids']"),
    # VERIFIED FROM HTML (logs/fill_lines_failed.html): Existing tax pill badges inside Taxes cell.
    "line_tax_tags": ("css", "td[name='tax_ids'] span.o_tag"),
    # VERIFIED FROM HTML (logs/fill_lines_failed.html): Label text element inside a tax pill badge.
    "line_tax_tag_text": ("css", ".o_tag_badge_text"),
    # VERIFIED FROM HTML (logs/fill_lines_failed.html): Delete button ('x') inside a tax pill badge.
    "line_tax_tag_delete": ("css", "a.o_delete"),
    # VERIFIED FROM HTML (logs/fill_lines_failed.html): Taxes autocomplete input inside Taxes cell.
    "line_tax_input": ("css", "td[name='tax_ids'] input.o-autocomplete--input"),

    # BEST GUESS SELECTOR: Odoo tax totals widget / footer table (awaiting logs/totals_page.html confirmation).
    "tax_totals_container": ("css", "div[name='tax_totals'], .oe_subtotal_footer"),
    # BEST GUESS SELECTOR: Untaxed Amount total display on the invoice footer.
    "untaxed_amount": ("css", "div[name='tax_totals'] tr:has-text('Untaxed Amount') td:last-child, .oe_subtotal_footer tr:has-text('Untaxed Amount') td:last-child, [name='amount_untaxed'], .o_tax_totals_amount_untaxed"),
    # BEST GUESS SELECTOR: Tax group rows inside Odoo's tax_totals widget.
    "tax_group_rows": ("css", "div[name='tax_totals'] tr, .oe_subtotal_footer tr"),
    # BEST GUESS SELECTOR: Tax amount display fallback inside Odoo's tax_totals widget.
    "tax_amount": ("css", "[name='amount_tax'], .o_tax_totals_group_amount"),
    # BEST GUESS SELECTOR: Grand Total display on the invoice footer.
    "total_amount": ("css", "div[name='tax_totals'] tr.oe_subtotal_footer_separator td:last-child, .oe_subtotal_footer tr.oe_subtotal_footer_separator td:last-child, div[name='tax_totals'] tr:has-text('Total') td:last-child, [name='amount_total'], .oe_subtotal_footer_separator"),

    # BEST GUESS SELECTOR: 'Confirm' button to post the draft invoice.
    "btn_confirm": ("role_button", "Confirm"),
    # BEST GUESS SELECTOR: Active 'Posted' status pill in the form statusbar.
    "status_posted": ("css", ".o_statusbar_status button[data-value='posted'][aria-checked='true'], .o_statusbar_status button[data-value='posted'].btn-primary"),
    # BEST GUESS SELECTOR: Posted invoice number heading (e.g. INV/26-27/0002).
    "posted_invoice_number": ("css", "div[name='name'] span, h1 span"),
}


def load_env_file(env_path: Path = ROOT_DIR / ".env") -> None:
    """Load key=value pairs from .env when unset or empty in the environment."""
    if not env_path.is_file():
        return
    for line in env_path.read_text(encoding="utf-8-sig").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        k = key.strip()
        v = value.strip().strip('"').strip("'")
        if not os.environ.get(k, "").strip():
            os.environ[k] = v


def _resolve_locator(scope, selector_spec: tuple[str, str]):
    """Convert a (kind, value) selector entry into a Playwright Locator."""
    kind, value = selector_spec
    if kind == "role_textbox":
        return scope.get_by_role("textbox", name=value)
    if kind == "role_button":
        return scope.get_by_role("button", name=value)
    if kind == "role_menuitem":
        return scope.get_by_role("menuitem", name=value)
    if kind == "role_tab":
        return scope.get_by_role("tab", name=value)
    if kind == "role_button_or_text":
        return scope.get_by_role("button", name=value).or_(scope.get_by_text(value, exact=True))
    if kind == "css":
        return scope.locator(value)
    raise ValueError(f"Unsupported selector kind: {kind}")


def _result(
    status: str,
    external_id: str | None = None,
    total: float | None = None,
    error_code: str | None = None,
    error_message: str | None = None,
    used_force: bool = False,
    error_codes: list[str] | None = None,
) -> dict:
    """Build the standardized JSON output dictionary."""
    out = {
        "status": status,
        "external_id": external_id,
        "total": total,
        "error_code": error_code,
        "error_message": error_message,
    }
    if error_codes is not None:
        out["error_codes"] = error_codes
    if used_force:
        out["used_force"] = True
    return out


def _save_screenshot(page, invoice_ref: str, step_name: str) -> str:
    """Save a PNG screenshot for a key step or error under logs/screenshots/."""
    SCREENSHOT_DIR.mkdir(parents=True, exist_ok=True)
    safe_ref = re.sub(r"[^A-Za-z0-9_-]+", "_", invoice_ref or "unknown")
    ts = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    out_path = SCREENSHOT_DIR / f"{safe_ref}_{step_name}_{ts}.png"
    page.screenshot(path=str(out_path), full_page=True)
    return str(out_path)


def _save_named_screenshot(page, filename: str) -> tuple[str | None, str | None]:
    """Save a full-page screenshot under logs/screenshots/<filename>; never raises."""
    try:
        if page.is_closed():
            return None, "screenshot unavailable: page closed"
        SCREENSHOT_DIR.mkdir(parents=True, exist_ok=True)
        out_path = SCREENSHOT_DIR / filename
        page.screenshot(path=str(out_path), full_page=True)
        return str(out_path), None
    except Exception as exc:
        if "closed" in str(exc).lower():
            return None, "screenshot unavailable: page closed"
        return None, f"screenshot unavailable: {exc}"


def _save_element_html(page, filename: str, selector_key: str | None = None) -> str:
    """Save element (or form/body fallback) HTML to logs/<filename>; never raises."""
    out_path = LOGS_DIR / filename
    try:
        if page.is_closed():
            return "html unavailable: page closed"
        LOGS_DIR.mkdir(parents=True, exist_ok=True)
        if selector_key:
            loc = _resolve_locator(page, SELECTORS[selector_key])
            if loc.count() > 0:
                html = loc.nth(0).evaluate("e => e.outerHTML")
                out_path.write_text(html, encoding="utf-8")
                return str(out_path)
        html = page.locator(".o_form_view, body").nth(0).evaluate("e => e.outerHTML")
        out_path.write_text(html, encoding="utf-8")
        return str(out_path)
    except Exception as exc:
        if "closed" in str(exc).lower():
            return "html unavailable: page closed"
        return f"html unavailable: {exc}"


def _save_invoice_lines_html(page) -> str:
    """Save Invoice Lines HTML (or form fallback) to logs/fill_lines_failed.html; never raises."""
    return _save_element_html(page, "fill_lines_failed.html", selector_key="invoice_lines_table")


def _save_totals_html(page) -> str:
    """Save the invoice form HTML to logs/totals_page.html; never raises."""
    return _save_element_html(page, "totals_page.html", selector_key=None)


def _handle_step_failure(page, inv_ref: str, current_step: str, error_code: str, verb: str, exc: Exception) -> dict:
    """Capture step-specific <step>_failed.png and details without ever raising."""
    if current_step == "login":
        STORAGE_STATE_PATH.unlink(missing_ok=True)
    safe_step = re.sub(r"[^A-Za-z0-9_-]+", "_", current_step or "unknown")
    try:
        shot_path, shot_note = _save_named_screenshot(page, f"{safe_step}_failed.png")
    except Exception:
        shot_path, shot_note = None, "screenshot unavailable: page closed"

    try:
        details = _collect_page_details(page, include_alerts=True)
    except Exception:
        details = "url='<unavailable>', title='<unavailable>', alerts='none'"

    extras = [details]
    if shot_note:
        extras.append(shot_note)
    elif shot_path:
        extras.append(f"screenshot={shot_path}")

    if current_step == "fill_lines":
        try:
            html_info = _save_invoice_lines_html(page)
        except Exception:
            html_info = "html unavailable: page closed"
        extras.append(f"html={html_info}")

    _ = inv_ref
    msg = f"{verb} during '{current_step}' ({', '.join(extras)}): {exc}"
    return _result("error", None, None, error_code, msg)


def _collect_page_details(page, include_alerts: bool = True) -> str:
    """Collect current URL, page title, and optional visible alert/error text without secrets."""
    try:
        current_url = page.url
    except Exception:
        current_url = "<unavailable>"
    try:
        page_title = page.title()
    except Exception:
        page_title = "<unavailable>"
    if not include_alerts:
        return f"url={current_url!r}, title={page_title!r}"
    alerts: list[str] = []
    try:
        loc = page.locator(".modal-dialog .modal-content, .o_error_dialog, .o_dialog, .alert, [role='alert'], .text-danger")
        for idx in range(loc.count()):
            item = loc.nth(idx)
            if item.is_visible():
                txt = " ".join(item.inner_text().split())
                if txt and txt not in alerts:
                    alerts.append(txt)
    except Exception:
        pass
    alert_summary = "; ".join(alerts) if alerts else "none"
    return f"url={current_url!r}, title={page_title!r}, alerts={alert_summary!r}"


def _parse_money(text: str) -> float | None:
    """Parse amounts like 'Rs 600.00', '₹ 1,250.50', or '600.00' into a rounded float."""
    cleaned = re.sub(r"\s+", " ", text or "").replace(",", "").strip()
    match = re.search(r"-?\d+(?:\.\d+)?", cleaned)
    return round(float(match.group(0)), 2) if match else None


def _select_autocomplete(page, input_loc, value: str) -> None:
    """Type into an Odoo autocomplete input and click the matching dropdown option."""
    input_loc.click(timeout=STEP_TIMEOUT_MS)
    input_loc.fill(value, timeout=STEP_TIMEOUT_MS)
    option = _resolve_locator(page, SELECTORS["autocomplete_item"]).filter(has_text=value).first
    option.wait_for(state="visible", timeout=STEP_TIMEOUT_MS)
    option.click(timeout=STEP_TIMEOUT_MS)


def _pick_exact_autocomplete(page, product_name: str) -> None:
    """Wait for the autocomplete dropdown and click the option matching product_name exactly."""
    exact_re = re.compile(rf"^\s*{re.escape(product_name)}\s*$")
    option = _resolve_locator(page, SELECTORS["autocomplete_item"]).filter(has_text=exact_re).first
    option.wait_for(state="visible", timeout=STEP_TIMEOUT_MS)
    option.click(timeout=STEP_TIMEOUT_MS)


def _read_row_price_and_subtotal(row) -> tuple[float | None, float | None]:
    """Read current unit price and amount subtotal from an invoice line row safely."""
    price_val: float | None = None
    subtotal_val: float | None = None
    try:
        price_input = _resolve_locator(row, SELECTORS["line_price_input"])
        if price_input.count() > 0 and price_input.is_visible():
            price_val = _parse_money(price_input.input_value(timeout=2000))
        else:
            price_cell = _resolve_locator(row, SELECTORS["line_price_cell"])
            if price_cell.count() > 0:
                price_val = _parse_money(price_cell.inner_text(timeout=2000))
    except Exception:
        price_val = None

    try:
        subtotal_cell = row.locator("td[name='price_subtotal']")
        if subtotal_cell.count() > 0:
            subtotal_val = _parse_money(subtotal_cell.inner_text(timeout=2000))
    except Exception:
        subtotal_val = None

    return price_val, subtotal_val


def _select_line_product(page, row, product_name: str) -> tuple[bool, bool, str]:
    """Activate Description cell, pick product, wait for price/amount update and two matching 300ms-apart reads."""
    prod_cell = _resolve_locator(row, SELECTORS["line_product_cell"])
    textarea = _resolve_locator(row, SELECTORS["line_description_textarea"])
    prod_input = _resolve_locator(row, SELECTORS["line_product_input"])

    if not prod_input.is_visible():
        try:
            prod_cell.click(timeout=STEP_TIMEOUT_MS)
        except Exception:
            textarea.click(timeout=STEP_TIMEOUT_MS)
        prod_input.wait_for(state="visible", timeout=STEP_TIMEOUT_MS)

    pre_price, pre_subtotal = _read_row_price_and_subtotal(row)

    prod_input.focus(timeout=STEP_TIMEOUT_MS)
    if prod_input.input_value(timeout=STEP_TIMEOUT_MS):
        page.keyboard.press("Control+A")
        page.keyboard.press("Backspace")
    prod_input.press_sequentially(product_name, delay=30, timeout=STEP_TIMEOUT_MS)

    # Wait explicitly for the dropdown option matching product_name to become visible, then click it.
    _pick_exact_autocomplete(page, product_name)

    # Wait up to STEP_TIMEOUT_MS (20s) for Odoo onchange to update price/amount and stabilize product text.
    deadline = time.monotonic() + (STEP_TIMEOUT_MS / 1000.0)
    last_prod = ""
    while time.monotonic() < deadline:
        cur_price, cur_subtotal = _read_row_price_and_subtotal(row)
        row_updated = (
            (cur_price is not None and cur_price != pre_price)
            or (cur_subtotal is not None and cur_subtotal != pre_subtotal)
        )
        if row_updated:
            try:
                val1 = _read_line_values(row)["description"].strip()
            except Exception:
                val1 = ""
            if val1:
                last_prod = val1
                remaining_ms = int((deadline - time.monotonic()) * 1000)
                if remaining_ms < 300:
                    break
                page.wait_for_timeout(300)
                try:
                    val2 = _read_line_values(row)["description"].strip()
                except Exception:
                    val2 = ""
                cur_price2, cur_subtotal2 = _read_row_price_and_subtotal(row)
                if val2:
                    last_prod = val2
                if val2 and val1 == val2 and (cur_price2, cur_subtotal2) == (cur_price, cur_subtotal):
                    return False, True, val2
        page.wait_for_timeout(200)
    return False, False, last_prod


def _read_line_values(row) -> dict:
    """Read back description, quantity, price, and tax badge labels from one invoice line row."""
    desc_text = ""
    textarea = _resolve_locator(row, SELECTORS["line_description_textarea"])
    if textarea.count() > 0:
        desc_text = textarea.input_value(timeout=STEP_TIMEOUT_MS).strip()
    if not desc_text:
        prod_input = _resolve_locator(row, SELECTORS["line_product_input"])
        if prod_input.count() > 0:
            desc_text = prod_input.input_value(timeout=STEP_TIMEOUT_MS).strip()
    if not desc_text:
        desc_text = " ".join(_resolve_locator(row, SELECTORS["line_product_cell"]).inner_text(timeout=STEP_TIMEOUT_MS).split())

    qty_input = _resolve_locator(row, SELECTORS["line_qty_input"])
    if qty_input.count() > 0 and qty_input.is_visible():
        qty_raw = qty_input.input_value(timeout=STEP_TIMEOUT_MS)
    else:
        qty_raw = _resolve_locator(row, SELECTORS["line_qty_cell"]).inner_text(timeout=STEP_TIMEOUT_MS)

    price_input = _resolve_locator(row, SELECTORS["line_price_input"])
    if price_input.count() > 0 and price_input.is_visible():
        price_raw = price_input.input_value(timeout=STEP_TIMEOUT_MS)
    else:
        price_raw = _resolve_locator(row, SELECTORS["line_price_cell"]).inner_text(timeout=STEP_TIMEOUT_MS)

    tags_loc = _resolve_locator(row, SELECTORS["line_tax_tags"])
    taxes: list[str] = []
    for t_idx in range(tags_loc.count()):
        txt = " ".join(
            _resolve_locator(tags_loc.nth(t_idx), SELECTORS["line_tax_tag_text"])
            .inner_text(timeout=STEP_TIMEOUT_MS)
            .split()
        )
        if txt:
            taxes.append(txt)

    return {
        "description": desc_text,
        "quantity": _parse_money(qty_raw),
        "unit_price": _parse_money(price_raw),
        "taxes": taxes,
    }


def _sync_line_taxes(page, row, desired_tax: str) -> None:
    """Remove any tax tag other than desired_tax, then add desired_tax if not present."""
    desired_fold = desired_tax.strip().casefold()
    tags_loc = _resolve_locator(row, SELECTORS["line_tax_tags"])

    # Remove non-matching tax badges (e.g. default '5% GST S') safely from index 0.
    for _ in range(10):
        removed = False
        for t_idx in range(tags_loc.count()):
            tag = tags_loc.nth(t_idx)
            txt = " ".join(
                _resolve_locator(tag, SELECTORS["line_tax_tag_text"])
                .inner_text(timeout=STEP_TIMEOUT_MS)
                .split()
            )
            if txt.casefold() != desired_fold:
                _resolve_locator(tag, SELECTORS["line_tax_tag_delete"]).click(timeout=STEP_TIMEOUT_MS)
                page.wait_for_timeout(200)
                removed = True
                break
        if not removed:
            break

    if not desired_tax:
        return

    current_taxes = [
        " ".join(
            _resolve_locator(tags_loc.nth(i), SELECTORS["line_tax_tag_text"])
            .inner_text(timeout=STEP_TIMEOUT_MS)
            .split()
        ).casefold()
        for i in range(tags_loc.count())
    ]
    if desired_fold not in current_taxes:
        tax_cell = _resolve_locator(row, SELECTORS["line_tax_cell"])
        tax_input = _resolve_locator(row, SELECTORS["line_tax_input"])
        if not tax_input.is_visible():
            tax_cell.click(timeout=STEP_TIMEOUT_MS)
            tax_input.wait_for(state="visible", timeout=STEP_TIMEOUT_MS)
        _select_autocomplete(page, tax_input, desired_tax)
        page.keyboard.press("Tab")


def _read_first_matching_money(page, candidate_selectors: tuple[str, ...]) -> tuple[float | None, str | None]:
    """Try candidate CSS selectors in order and return (parsed_float, selector_used)."""
    for sel in candidate_selectors:
        loc = page.locator(sel)
        if loc.count() == 0:
            continue
        for idx in range(loc.count()):
            item = loc.nth(idx)
            try:
                if not item.is_visible():
                    continue
                val = _parse_money(item.inner_text(timeout=1000))
                if val is not None:
                    return val, sel
            except Exception:
                continue
    return None, None


def _read_screen_totals(page) -> tuple[float | None, float | None, float | None, dict[str, str | None]]:
    """Read untaxed, tax, and grand total from the invoice form and track selectors used."""
    untaxed_candidates = (
        "div[name='tax_totals'] tr:has-text('Untaxed Amount') td:last-child",
        ".oe_subtotal_footer tr:has-text('Untaxed Amount') td:last-child",
        "[name='amount_untaxed']",
        ".o_tax_totals_amount_untaxed",
    )
    total_candidates = (
        "div[name='tax_totals'] tr.oe_subtotal_footer_separator td:last-child",
        ".oe_subtotal_footer tr.oe_subtotal_footer_separator td:last-child",
        "div[name='tax_totals'] tr:has-text('Total') td:last-child",
        "[name='amount_total']",
        ".oe_subtotal_footer_separator",
    )

    untaxed, u_sel = _read_first_matching_money(page, untaxed_candidates)
    total, tot_sel = _read_first_matching_money(page, total_candidates)

    tax: float | None = None
    tax_sel: str | None = None
    # First check explicit tax rows in tax_totals table (between Untaxed Amount and Total).
    rows_loc = _resolve_locator(page, SELECTORS["tax_group_rows"])
    if rows_loc.count() > 0:
        tax_sum = 0.0
        found_tax_row = False
        for idx in range(rows_loc.count()):
            row = rows_loc.nth(idx)
            try:
                if not row.is_visible():
                    continue
                row_txt = " ".join(row.inner_text(timeout=1000).split())
            except Exception:
                continue
            low = row_txt.casefold()
            if not row_txt or "untaxed" in low or low.startswith("total") or "paid on" in low or "amount due" in low:
                continue
            cells = row.locator("td")
            if cells.count() >= 2:
                val = _parse_money(cells.last.inner_text(timeout=1000))
                if val is not None:
                    tax_sum = round(tax_sum + val, 2)
                    found_tax_row = True
        if found_tax_row:
            tax = tax_sum
            tax_sel = SELECTORS["tax_group_rows"][1]

    if tax is None:
        tax, tax_sel = _read_first_matching_money(page, ("[name='amount_tax']", ".o_tax_totals_group_amount"))

    selectors_used = {"untaxed": u_sel, "tax": tax_sel, "total": tot_sel}
    return untaxed, tax, total, selectors_used


def _wait_for_stable_totals(page, timeout_ms: int = STEP_TIMEOUT_MS) -> tuple[float | None, float | None, float | None, dict[str, str | None]]:
    """Poll up to timeout_ms until untaxed > 0 and identical totals are read twice, 500ms apart."""
    deadline = time.monotonic() + (timeout_ms / 1000.0)
    last_read: tuple[float | None, float | None, float | None, dict[str, str | None]] = (None, None, None, {})
    while time.monotonic() < deadline:
        u1, t1, tot1, sels1 = _read_screen_totals(page)
        last_read = (u1, t1, tot1, sels1)
        if u1 is not None and u1 > 0 and t1 is not None and tot1 is not None:
            page.wait_for_timeout(500)
            u2, t2, tot2, sels2 = _read_screen_totals(page)
            last_read = (u2, t2, tot2, sels2)
            if u2 is not None and u2 > 0 and (u2, t2, tot2) == (u1, t1, tot1):
                print(
                    f"TOTALS_SELECTOR_USED: untaxed={sels2['untaxed']!r}, "
                    f"tax={sels2['tax']!r}, total={sels2['total']!r}"
                )
                return u2, t2, tot2, sels2
        page.wait_for_timeout(300)
    return last_read


def _launch_browser(playwright, headed: bool = False):
    """Launch Chromium, falling back to system Chrome if bundled shell is absent."""
    kwargs = {"headless": not headed, "slow_mo": 250 if headed else 0}
    try:
        return playwright.chromium.launch(**kwargs)
    except Exception as exc:
        if "Executable doesn't exist" in str(exc):
            return playwright.chromium.launch(**kwargs, channel="chrome")
        raise


def _normalize_invoice_payload(invoice: dict) -> tuple[list[dict], float, float, float]:
    """Normalize either Odoo-style ('lines') or shared ('items') invoice JSON with shared total math."""
    from agent.odoo_readonly import compute_invoice_totals, format_odoo_tax_label

    raw_lines = invoice.get("lines")
    if raw_lines:
        lines = list(raw_lines)
        expected_untaxed, expected_tax, computed_total = compute_invoice_totals(invoice)
        expected_total = round(float(invoice.get("total", computed_total)), 2)
        return lines, expected_untaxed, expected_tax, expected_total

    raw_items = invoice.get("items") or []
    tax_rate = float(invoice.get("tax_rate") or 0.0)
    tax_label = format_odoo_tax_label(tax_rate)
    lines = [
        {
            "product": item.get("name"),
            "quantity": item.get("qty"),
            "unit_price": item.get("rate"),
            "tax": item.get("tax", tax_label),
        }
        for item in raw_items
    ]
    expected_untaxed, expected_tax, computed_total = compute_invoice_totals(invoice)
    expected_total = round(float(invoice.get("total", computed_total)), 2)
    return lines, expected_untaxed, expected_tax, expected_total


def _run_pre_creation_checks(invoice: dict, inv_ref: str | None) -> dict | None:
    """Run local field checks + read-only Odoo existence & duplicate checks before opening New."""
    from agent.odoo_readonly import (
        OdooReadError,
        customer_exists,
        find_invoices,
        find_invoices_by_reference,
        open_readonly_session,
        products_exist,
        tax_rate_configured,
        validate_invoice_fields,
    )

    field_report = validate_invoice_fields(invoice)
    if not field_report["valid"]:
        codes = field_report["error_codes"]
        return _result(
            "rejected",
            inv_ref,
            None,
            field_report["error_code"],
            f"Local validation failed: {', '.join(codes)}.",
            error_codes=codes,
        )

    customer = str(invoice.get("customer") or "").strip()
    item_names = [str(it.get("name") or "").strip() for it in invoice.get("items", [])]
    tax_rate = float(invoice.get("tax_rate") or 0.0)
    expected_total = float(field_report["expected_total"])

    try:
        with open_readonly_session() as session:
            if not customer_exists(customer, session=session):
                return _result(
                    "rejected",
                    inv_ref,
                    None,
                    "UNKNOWN_CUSTOMER",
                    f"Customer '{customer}' not found in Odoo.",
                    error_codes=["UNKNOWN_CUSTOMER"],
                )

            item_map = products_exist(item_names, session=session)
            missing = [name for name, found in item_map.items() if not found]
            if missing:
                return _result(
                    "rejected",
                    inv_ref,
                    None,
                    "MISSING_ITEM",
                    f"Items not found in Odoo: {', '.join(missing)}.",
                    error_codes=["MISSING_ITEM"],
                )

            tax_ok, tax_label = tax_rate_configured(tax_rate, session=session)
            if not tax_ok:
                return _result(
                    "rejected",
                    inv_ref,
                    None,
                    "INVALID_TAX_RATE",
                    f"Tax '{tax_label}' for tax_rate={tax_rate} is not configured as a Sales tax in Odoo.",
                    error_codes=["INVALID_TAX_RATE"],
                )

            dup_matches = find_invoices(customer, expected_total, session=session)
            if dup_matches:
                return _result(
                    "rejected",
                    inv_ref,
                    None,
                    "POSSIBLE_DUPLICATE",
                    f"Matching invoice(s) already exist in Odoo for '{customer}' with total {expected_total:.2f}.",
                    error_codes=["POSSIBLE_DUPLICATE"],
                )

            ref_matches = find_invoices_by_reference(inv_ref or "", session=session)
            if ref_matches:
                return _result(
                    "rejected",
                    inv_ref,
                    None,
                    "REFERENCE_EXISTS",
                    f"Existing Odoo invoice/draft already has Customer Reference '{inv_ref}'.",
                    error_codes=["REFERENCE_EXISTS"],
                )
    except OdooReadError as exc:
        return _result("unknown", inv_ref, None, exc.error_code, str(exc))

    return None


def create_odoo_invoice(invoice: dict, headed: bool = False, dry_run: bool = False) -> dict:
    """Run pre-creation validation, then fill, verify, and optionally confirm an Odoo invoice."""
    load_env_file()
    missing_vars = [
        name for name in ("ODOO_URL", "ODOO_USER", "ODOO_PASSWORD") if not os.environ.get(name, "").strip()
    ]
    inv_ref = str(invoice.get("invoice_number") or "").strip() or None

    if missing_vars:
        return _result(
            "error",
            inv_ref,
            None,
            "MISSING_CREDENTIALS",
            f"Missing or empty credential variables: {', '.join(missing_vars)}.",
        )

    precheck_failure = _run_pre_creation_checks(invoice, inv_ref)
    if precheck_failure is not None:
        return precheck_failure

    try:
        lines, expected_untaxed, expected_tax, expected_total = _normalize_invoice_payload(invoice)
    except (TypeError, ValueError, KeyError) as exc:
        return _result("rejected", inv_ref, None, "INVALID_INPUT", f"Invalid line items in JSON: {exc}", error_codes=["INVALID_INPUT"])

    if not inv_ref or not invoice.get("customer") or not lines:
        return _result("rejected", inv_ref, None, "INVALID_INPUT", "JSON must include invoice_number, customer, and lines/items.", error_codes=["INVALID_INPUT"])

    try:
        from playwright.sync_api import TimeoutError as PlaywrightTimeoutError
        from playwright.sync_api import sync_playwright
    except ImportError:
        return _result(
            "error",
            inv_ref,
            None,
            "PLAYWRIGHT_NOT_INSTALLED",
            "Playwright is not installed. Run 'pip install playwright' and 'python -m playwright install chromium'.",
        )

    odoo_url = os.environ["ODOO_URL"].strip()
    odoo_user = os.environ["ODOO_USER"].strip()
    odoo_password = os.environ["ODOO_PASSWORD"].strip()

    current_step = "launch"
    with sync_playwright() as p:
        browser = _launch_browser(p, headed=headed)
        context_kwargs = (
            {"storage_state": str(STORAGE_STATE_PATH)} if STORAGE_STATE_PATH.is_file() else {}
        )
        context = browser.new_context(**context_kwargs)
        page = context.new_page()
        page.set_default_timeout(STEP_TIMEOUT_MS)
        try:
            # Step 1: Log in (30s timeout for login only)
            current_step = "login"
            page.goto(odoo_url, wait_until="domcontentloaded", timeout=LOGIN_TIMEOUT_MS)
            email_loc = _resolve_locator(page, SELECTORS["login_email"]).first
            pwd_loc = _resolve_locator(page, SELECTORS["login_password"]).first
            systray_loc = _resolve_locator(page, SELECTORS["user_systray"]).first
            alert_loc = _resolve_locator(page, SELECTORS["login_alert"]).first

            email_loc.or_(systray_loc).wait_for(state="visible", timeout=LOGIN_TIMEOUT_MS)
            if email_loc.is_visible():
                email_loc.fill(odoo_user, timeout=LOGIN_TIMEOUT_MS)
                pwd_loc.fill(odoo_password, timeout=LOGIN_TIMEOUT_MS)

                if not email_loc.input_value(timeout=STEP_TIMEOUT_MS).strip():
                    STORAGE_STATE_PATH.unlink(missing_ok=True)
                    return _result(
                        "error",
                        None,
                        None,
                        "LOGIN_FIELD_EMPTY",
                        "Login field 'email' is empty after filling.",
                    )
                if not pwd_loc.input_value(timeout=STEP_TIMEOUT_MS):
                    STORAGE_STATE_PATH.unlink(missing_ok=True)
                    return _result(
                        "error",
                        None,
                        None,
                        "LOGIN_FIELD_EMPTY",
                        "Login field 'password' is empty after filling.",
                    )

                pwd_type = (pwd_loc.get_attribute("type", timeout=STEP_TIMEOUT_MS) or "").strip().lower()
                if pwd_type == "password":
                    _save_named_screenshot(page, "login_before_submit.png")

                _resolve_locator(page, SELECTORS["login_submit"]).click(timeout=LOGIN_TIMEOUT_MS)

            deadline = time.monotonic() + (LOGIN_TIMEOUT_MS / 1000.0)
            while True:
                try:
                    if alert_loc.is_visible():
                        STORAGE_STATE_PATH.unlink(missing_ok=True)
                        _shot, shot_note = _save_named_screenshot(page, "login_failed.png")
                        details = _collect_page_details(page, include_alerts=True)
                        note = f", {shot_note}" if shot_note else ""
                        return _result("error", None, None, "LOGIN_FAILED", f"Login failed ({details}{note})")
                    if "/web/login" not in page.url or systray_loc.is_visible():
                        break
                except Exception:
                    if "/web/login" not in page.url:
                        break
                if time.monotonic() >= deadline:
                    raise PlaywrightTimeoutError(
                        f"Timed out waiting for redirect off /web/login or user systray within {LOGIN_TIMEOUT_MS}ms"
                    )
                page.wait_for_timeout(250)
            STORAGE_STATE_PATH.parent.mkdir(parents=True, exist_ok=True)
            context.storage_state(path=str(STORAGE_STATE_PATH))
            _save_screenshot(page, inv_ref, "01_logged_in")

            # Step 2: Go to /odoo/customer-invoices, wait for the list, click New, wait for Customer
            current_step = "navigate_to_new_invoice"
            base_url = odoo_url.rstrip("/")
            page.goto(f"{base_url}/odoo/customer-invoices", wait_until="domcontentloaded", timeout=STEP_TIMEOUT_MS)
            list_loc = _resolve_locator(page, SELECTORS["invoices_list"]).first
            err_dlg_loc = _resolve_locator(page, SELECTORS["error_dialog"]).first
            list_loc.or_(err_dlg_loc).wait_for(state="visible", timeout=STEP_TIMEOUT_MS)
            if err_dlg_loc.is_visible() and not list_loc.is_visible():
                _shot, shot_note = _save_named_screenshot(page, "navigate_to_new_invoice_failed.png")
                details = _collect_page_details(page, include_alerts=True)
                note = f", {shot_note}" if shot_note else ""
                return _result("error", None, None, "NAVIGATE_FAILED", f"Failed at 'navigate_to_new_invoice' ({details}{note})")

            _resolve_locator(page, SELECTORS["btn_new_invoice"]).first.click(timeout=STEP_TIMEOUT_MS)
            cust_loc = _resolve_locator(page, SELECTORS["customer_input"]).first
            cust_loc.or_(err_dlg_loc).wait_for(state="visible", timeout=STEP_TIMEOUT_MS)
            if err_dlg_loc.is_visible() and not cust_loc.is_visible():
                _shot, shot_note = _save_named_screenshot(page, "navigate_to_new_invoice_failed.png")
                details = _collect_page_details(page, include_alerts=True)
                note = f", {shot_note}" if shot_note else ""
                return _result("error", None, None, "NAVIGATE_FAILED", f"Failed opening New invoice form ({details}{note})")
            _save_screenshot(page, inv_ref, "02_new_invoice_form")

            # Step 3: Fill Customer and fail-closed Customer Reference on Other Info tab
            current_step = "fill_header"
            _select_autocomplete(page, _resolve_locator(page, SELECTORS["customer_input"]).first, str(invoice["customer"]))

            current_step = "fill_reference"
            try:
                other_tab = _resolve_locator(page, SELECTORS["tab_other_info"]).first
                other_tab.wait_for(state="visible", timeout=STEP_TIMEOUT_MS)
                other_tab.click(timeout=STEP_TIMEOUT_MS)

                ref_loc = _resolve_locator(page, SELECTORS["reference_input"]).first
                ref_loc.wait_for(state="visible", timeout=STEP_TIMEOUT_MS)
                ref_loc.fill(inv_ref, timeout=STEP_TIMEOUT_MS)
                page.keyboard.press("Tab")
                page.wait_for_timeout(200)

                actual_ref = ref_loc.input_value(timeout=STEP_TIMEOUT_MS).strip()
                if actual_ref != inv_ref:
                    _save_named_screenshot(page, "reference_not_set_failed.png")
                    return _result(
                        "error",
                        None,
                        None,
                        "REFERENCE_NOT_SET",
                        f"Customer Reference read-back mismatch: got {actual_ref!r}, expected {inv_ref!r}.",
                    )

                lines_tab = _resolve_locator(page, SELECTORS["tab_invoice_lines"]).first
                lines_tab.wait_for(state="visible", timeout=STEP_TIMEOUT_MS)
                lines_tab.click(timeout=STEP_TIMEOUT_MS)
            except Exception as exc:
                _save_named_screenshot(page, "reference_not_set_failed.png")
                return _result(
                    "error",
                    None,
                    None,
                    "REFERENCE_NOT_SET",
                    f"Failed setting/verifying Customer Reference on 'Other Info' tab: {exc}",
                )

            # Step 4: Fill lines using existing blank row for line 1 and 'Add a line' for lines 2+
            current_step = "fill_lines"
            used_force = False
            lines_table = _resolve_locator(page, SELECTORS["invoice_lines_table"])
            rows_loc = _resolve_locator(lines_table, SELECTORS["line_rows"])
            for idx, line in enumerate(lines):
                while rows_loc.count() <= idx:
                    _resolve_locator(lines_table, SELECTORS["add_a_line"]).click(timeout=STEP_TIMEOUT_MS)
                    page.wait_for_timeout(250)
                row = rows_loc.nth(idx)
                row.wait_for(state="visible", timeout=STEP_TIMEOUT_MS)

                expected_prod = str(line["product"]).strip()
                line_used_force, prod_settled, settled_desc = _select_line_product(page, row, expected_prod)
                if line_used_force:
                    used_force = True

                # Fail closed if the product cell never settled (2 matching reads 300ms apart) or mismatches.
                if not prod_settled or expected_prod.casefold() not in settled_desc.casefold():
                    _save_named_screenshot(page, "fill_lines_failed.png")
                    _save_invoice_lines_html(page)
                    err_msg = (
                        f"Line {idx + 1} product cell did not settle within {STEP_TIMEOUT_MS // 1000}s: "
                        f"got {settled_desc!r}, expected {expected_prod!r}."
                        if not prod_settled
                        else f"Line {idx + 1} product cell mismatch after picking: "
                        f"got {settled_desc!r}, expected {expected_prod!r}."
                    )
                    return _result(
                        "error",
                        None,
                        None,
                        "LINE_VERIFICATION_FAILED",
                        err_msg,
                        used_force=used_force,
                    )

                qty_cell = _resolve_locator(row, SELECTORS["line_qty_cell"])
                qty_cell.click(timeout=STEP_TIMEOUT_MS)
                qty_input = _resolve_locator(row, SELECTORS["line_qty_input"])
                qty_input.wait_for(state="visible", timeout=STEP_TIMEOUT_MS)
                qty_input.fill(str(line["quantity"]), timeout=STEP_TIMEOUT_MS)

                price_cell = _resolve_locator(row, SELECTORS["line_price_cell"])
                price_cell.click(timeout=STEP_TIMEOUT_MS)
                price_input = _resolve_locator(row, SELECTORS["line_price_input"])
                price_input.wait_for(state="visible", timeout=STEP_TIMEOUT_MS)
                price_input.fill(str(line["unit_price"]), timeout=STEP_TIMEOUT_MS)

                tax_name = str(line.get("tax") or "").strip()
                _sync_line_taxes(page, row, tax_name)
                page.wait_for_timeout(250)

                # Read back this line immediately and stop if anything differs from JSON.
                actual = _read_line_values(row)
                diffs: list[str] = []
                expected_qty = round(float(line["quantity"]), 2)
                expected_price = round(float(line["unit_price"]), 2)
                if expected_prod.casefold() not in actual["description"].casefold():
                    diffs.append(f"description={actual['description']!r} (expected {expected_prod!r})")
                if actual["quantity"] != expected_qty:
                    diffs.append(f"quantity={actual['quantity']} (expected {expected_qty})")
                if actual["unit_price"] != expected_price:
                    diffs.append(f"price={actual['unit_price']} (expected {expected_price})")
                expected_taxes = [tax_name] if tax_name else []
                if [t.casefold() for t in actual["taxes"]] != [t.casefold() for t in expected_taxes]:
                    diffs.append(f"taxes={actual['taxes']!r} (expected {expected_taxes!r})")

                if diffs:
                    _save_named_screenshot(page, "fill_lines_failed.png")
                    _save_invoice_lines_html(page)
                    return _result(
                        "error",
                        None,
                        None,
                        "LINE_VERIFICATION_FAILED",
                        f"Line {idx + 1} read-back mismatch: {'; '.join(diffs)}",
                        used_force=used_force,
                    )

            _save_screenshot(page, inv_ref, "03_lines_filled")

            # Step 5: Wait up to 20s for visible, stable totals, then verify BEFORE Confirm
            current_step = "verify_pre_confirm_totals"
            ui_untaxed, ui_tax, ui_total, _sels = _wait_for_stable_totals(page, timeout_ms=STEP_TIMEOUT_MS)
            if ui_untaxed is None or ui_untaxed <= 0 or ui_tax is None or ui_total is None:
                _save_named_screenshot(page, "verify_pre_confirm_totals_failed.png")
                html_path = _save_totals_html(page)
                return _result(
                    "error",
                    None,
                    ui_total,
                    "TOTALS_UNREADABLE",
                    f"Could not read stable invoice totals within {STEP_TIMEOUT_MS // 1000}s "
                    f"(untaxed={ui_untaxed}, tax={ui_tax}, total={ui_total}; html={html_path}).",
                    used_force=used_force,
                )

            from agent.odoo_readonly import TOTAL_TOLERANCE

            if (
                abs(ui_untaxed - expected_untaxed) > TOTAL_TOLERANCE
                or abs(ui_tax - expected_tax) > TOTAL_TOLERANCE
                or abs(ui_total - expected_total) > TOTAL_TOLERANCE
            ):
                _save_screenshot(page, inv_ref, "99_total_mismatch")
                return _result(
                    "error",
                    None,
                    ui_total,
                    "TOTAL_MISMATCH",
                    f"Pre-Confirm totals mismatch: screen untaxed={ui_untaxed}, tax={ui_tax}; "
                    f"expected untaxed={expected_untaxed}, tax={expected_tax}. Stopped without confirming.",
                    used_force=used_force,
                )

            if dry_run:
                _save_screenshot(page, inv_ref, "04_dry_run_verified")
                discard = _resolve_locator(page, SELECTORS["btn_discard"]).first
                if discard.count() > 0 and discard.is_visible():
                    discard.click(timeout=STEP_TIMEOUT_MS)
                return _result("dry_run", None, ui_total, None, None, used_force=used_force)

            # Step 6: Click Confirm and verify posted invoice number + total
            current_step = "confirm_invoice"
            _resolve_locator(page, SELECTORS["btn_confirm"]).first.click(timeout=STEP_TIMEOUT_MS)
            _resolve_locator(page, SELECTORS["status_posted"]).first.wait_for(state="visible", timeout=STEP_TIMEOUT_MS)
            _save_screenshot(page, inv_ref, "04_confirmed")

            current_step = "readback_posted"
            posted_no_loc = _resolve_locator(page, SELECTORS["posted_invoice_number"]).first
            posted_no = posted_no_loc.inner_text(timeout=STEP_TIMEOUT_MS).strip()
            _u, _t, confirmed_total, _rsels = _wait_for_stable_totals(page, timeout_ms=STEP_TIMEOUT_MS)
            if not posted_no or posted_no.lower() == "draft" or confirmed_total != expected_total:
                return _result(
                    "error",
                    posted_no or None,
                    confirmed_total,
                    "READBACK_MISMATCH",
                    f"Post-Confirm read-back mismatch: invoice_number={posted_no!r}, "
                    f"total={confirmed_total}, expected_total={expected_total}.",
                    used_force=used_force,
                )

            return _result("success", posted_no, confirmed_total, None, None, used_force=used_force)

        except PlaywrightTimeoutError as exc:
            return _handle_step_failure(page, inv_ref, current_step, "TIMEOUT", "Timed out", exc)
        except Exception as exc:
            return _handle_step_failure(page, inv_ref, current_step, "RPA_ERROR", "Failed", exc)
        finally:
            try:
                context.close()
            except Exception:
                pass
            try:
                browser.close()
            except Exception:
                pass


def main(argv: list[str]) -> int:
    """CLI entrypoint for posting or dry-running an Odoo invoice JSON via Playwright."""
    parser = argparse.ArgumentParser(description="Create an Odoo Online customer invoice via Playwright.")
    parser.add_argument("invoice_json", help="Path to the Odoo invoice JSON file.")
    parser.add_argument("--headed", action="store_true", help="Run Chromium visibly so you can watch.")
    parser.add_argument("--dry-run", action="store_true", help="Fill and verify totals without clicking Confirm.")
    args = parser.parse_args(argv[1:])

    path = Path(args.invoice_json)
    if not path.is_file():
        print(json.dumps(_result("error", None, None, "FILE_NOT_FOUND", f"File not found: {path}"), indent=2))
        return 1

    invoice = json.loads(path.read_text(encoding="utf-8"))
    output = create_odoo_invoice(invoice, headed=args.headed, dry_run=args.dry_run)
    print(json.dumps(output, indent=2))
    return 0 if output["status"] in ("success", "dry_run") else 1


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
