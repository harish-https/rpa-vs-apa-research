"""Prototype APA (AI-agent) invoice poster with a 15-step cap and spend logging."""

import argparse
from contextlib import ExitStack, nullcontext
import hashlib
import json
import math
import os
import sys
from datetime import datetime, timezone
from pathlib import Path

from dotenv import load_dotenv
from google import genai
from google.genai import types
from playwright.sync_api import TimeoutError as PlaywrightTimeoutError
from playwright.sync_api import sync_playwright

ROOT_DIR = Path(__file__).resolve().parent.parent
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

from agent.odoo_readonly import (
    STEP_TIMEOUT_MS,
    OdooReadError,
    _launch_browser,
    _open_list_and_wait,
    _open_odoo_page,
    _parse_money,
    compute_invoice_totals,
    customer_exists,
    find_invoices,
    find_invoices_by_reference,
    open_readonly_session,
    products_exist,
    tax_rate_configured,
    validate_invoice_fields,
)
from log_spend import BudgetExceededError, append_spend, check_budget
import rpa.odoo_invoice_playwright as odoo_pw
from rpa.odoo_invoice_playwright import (
    SELECTORS,
    STORAGE_STATE_PATH,
    _normalize_invoice_payload,
    _read_screen_totals,
    _resolve_locator,
    create_odoo_invoice,
)

MODEL = "gemini-3.5-flash-lite"
BACKUP_MODEL = "gemini-3.1-flash-lite"
MAX_STEPS = 15
CALL_TIMEOUT_SECONDS = 45
FIRST_LOGIN_TIMEOUT_MS = 40000
MAIN_MODEL_ATTEMPTS = 2
BACKUP_MODEL_ATTEMPTS = 1
ALLOWED_ACTIONS = {
    "check_invoice_fields",
    "check_customer",
    "check_items",
    "find_existing_invoice",
    "dry_run_invoice",
    "stop",
}
AGENT_STORE_PATH = ROOT_DIR / "data" / "posted_invoices_agent.json"
PRE_CONFIRM_ERROR_CODES = {
    "MISSING_CREDENTIALS",
    "INVALID_INPUT",
    "PLAYWRIGHT_NOT_INSTALLED",
    "LOGIN_FIELD_EMPTY",
    "LOGIN_FAILED",
    "NAVIGATE_FAILED",
    "REFERENCE_NOT_SET",
    "LINE_VERIFICATION_FAILED",
    "TOTALS_UNREADABLE",
    "TOTAL_MISMATCH",
    "CUSTOMER_MISSING",
    "INVOICE_NUMBER_MISSING",
    "DATE_MISSING",
    "SALES_LEDGER_MISSING",
    "TAX_RATE_MISSING",
    "TAX_LEDGERS_MISSING",
    "ITEMS_MISSING_OR_EMPTY",
    "ITEM_INVALID",
    "ITEM_NAME_MISSING",
    "QTY_INVALID",
    "QTY_NOT_POSITIVE",
    "RATE_INVALID",
    "RATE_NEGATIVE",
    "TOTAL_INVALID",
    "INVALID_TAX_RATE",
    "UNKNOWN_CUSTOMER",
    "MISSING_ITEM",
    "POSSIBLE_DUPLICATE",
    "REFERENCE_EXISTS",
    "ODOO_TIMEOUT",
    "ODOO_LOGIN_FAILED",
    "ODOO_NAVIGATION_FAILED",
    "ODOO_ERROR",
}
PRE_CONFIRM_STEP_TAGS = (
    "during 'launch'",
    "during 'login'",
    "during 'navigate_to_new_invoice'",
    "during 'fill_header'",
    "during 'fill_reference'",
    "during 'fill_lines'",
    "during 'verify_pre_confirm_totals'",
)

# Allow 40s for the login/initial page load step in odoo_invoice_playwright; keep all else 20s.
odoo_pw.LOGIN_TIMEOUT_MS = FIRST_LOGIN_TIMEOUT_MS

SYSTEM_INSTRUCTION = (
    "You are an invoice validation assistant. "
    "Reply with a single raw JSON object ONLY (no markdown, no code fences, no extra text) "
    'matching exactly: {"action": "...", "reason": "..."}. '
    'The "action" field MUST be one of: '
    '"check_invoice_fields", "check_customer", "check_items", "find_existing_invoice", "dry_run_invoice", "stop". '
    "Follow this exact order: "
    "(1) check_invoice_fields, "
    "(2) check_customer, "
    "(3) check_items, "
    "(4) find_existing_invoice, "
    "(5) dry_run_invoice, "
    "(6) stop once done (or stop immediately if any check fails). Never confirm or post."
)


class LLMUnavailableError(RuntimeError):
    """Raised when both the main and backup Gemini models fail."""


def compute_idempotency_key(invoice: dict, total: float) -> str:
    """Return SHA-256 hex digest of customer + invoice_number + date + formatted total."""
    customer = str(invoice.get("customer") or "").strip()
    inv_no = str(invoice.get("invoice_number") or "").strip()
    inv_date = str(invoice.get("date") or "").strip()
    raw = f"{customer}|{inv_no}|{inv_date}|{float(total):.2f}"
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def load_agent_store(store_path: Path = AGENT_STORE_PATH) -> dict:
    """Load the local agent idempotency store JSON mapping key -> state metadata."""
    if not store_path.is_file():
        return {}
    text = store_path.read_text(encoding="utf-8").strip()
    return json.loads(text) if text else {}


def save_agent_store(store: dict, store_path: Path = AGENT_STORE_PATH) -> None:
    """Persist the local agent idempotency store JSON cleanly to disk."""
    store_path.parent.mkdir(parents=True, exist_ok=True)
    store_path.write_text(json.dumps(store, indent=2) + "\n", encoding="utf-8")


def _check_local_duplicate(
    invoice: dict,
    total: float,
    store_path: Path = AGENT_STORE_PATH,
) -> tuple[bool, str, dict | None]:
    """Read-only check against local idempotency store; never writes a key here."""
    idem_key = compute_idempotency_key(invoice, total)
    store = load_agent_store(store_path)
    existing = store.get(idem_key)
    return (existing is not None), idem_key, existing


def mark_pending_key(
    invoice: dict,
    total: float,
    store_path: Path = AGENT_STORE_PATH,
) -> str:
    """Persist a 'pending' idempotency key immediately before clicking Confirm."""
    idem_key = compute_idempotency_key(invoice, total)
    store = load_agent_store(store_path)
    store[idem_key] = {
        "state": "pending",
        "invoice_number": str(invoice.get("invoice_number") or "").strip(),
        "customer": str(invoice.get("customer") or "").strip(),
        "date": str(invoice.get("date") or "").strip(),
        "total": round(float(total), 2),
        "timestamp": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
    }
    save_agent_store(store, store_path)
    return idem_key


def mark_posted_key(
    idem_key: str,
    external_id: str,
    total: float,
    store_path: Path = AGENT_STORE_PATH,
) -> None:
    """Update an existing 'pending' key to 'posted' after Odoo read-back confirms."""
    store = load_agent_store(store_path)
    entry = dict(store.get(idem_key) or {})
    entry["state"] = "posted"
    entry["external_id"] = external_id
    entry["total"] = round(float(total), 2)
    entry["posted_timestamp"] = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    store[idem_key] = entry
    save_agent_store(store, store_path)


def release_pending_key(idem_key: str, store_path: Path = AGENT_STORE_PATH) -> None:
    """Delete a 'pending' key when a run fails before Confirm was ever clicked."""
    store = load_agent_store(store_path)
    if idem_key in store:
        del store[idem_key]
        save_agent_store(store, store_path)


def _format_conversation(messages: list[dict]) -> str:
    """Format message history into a clean prompt string for interactions.create."""
    parts = []
    for msg in messages:
        role = str(msg.get("role", "user")).upper()
        content = str(msg.get("content", ""))
        parts.append(f"[{role}]\n{content}")
    return "\n\n".join(parts)


def _extract_usage(reply: object) -> tuple[int, int, int]:
    """Extract (input_tokens, output_tokens, total_tokens) from an Interaction reply."""
    usage = getattr(reply, "usage", None)
    if usage is None:
        return 0, 0, 0

    input_tokens = int(getattr(usage, "total_input_tokens", 0) or 0)
    output_tokens = int(getattr(usage, "total_output_tokens", 0) or 0)
    thought_tokens = int(getattr(usage, "total_thought_tokens", 0) or 0)
    total_tokens = int(
        getattr(usage, "total_tokens", 0) or (input_tokens + output_tokens + thought_tokens)
    )
    return input_tokens, output_tokens, total_tokens


def _parse_and_validate_reply(raw_text: str) -> dict:
    """Validate strict JSON reply and allowed action set."""
    cleaned = (raw_text or "").strip()
    if not cleaned:
        raise ValueError("Empty model reply")

    parsed = json.loads(cleaned)
    if not isinstance(parsed, dict):
        raise ValueError("Model reply JSON must be an object")

    action = parsed.get("action")
    reason = parsed.get("reason")
    if not isinstance(action, str) or action not in ALLOWED_ACTIONS:
        raise ValueError(f"Invalid action: {action!r}")
    if not isinstance(reason, str) or not reason.strip():
        raise ValueError("Missing or non-string 'reason' field")

    return {"action": action, "reason": reason.strip()}


def check_invoice_fields(invoice: dict) -> dict:
    """Strictly validate invoice JSON fields locally using shared validation rules."""
    return validate_invoice_fields(invoice)


def call_llm_step(messages: list[dict], client: genai.Client) -> dict:
    """Call Gemini via interactions.create with failover and strict JSON validation."""
    prompt_text = _format_conversation(messages)
    plan = [(MODEL, MAIN_MODEL_ATTEMPTS), (BACKUP_MODEL, BACKUP_MODEL_ATTEMPTS)]
    failures: list[str] = []

    for model_name, max_attempts in plan:
        for attempt in range(1, max_attempts + 1):
            try:
                reply = client.interactions.create(
                    model=model_name,
                    system_instruction=SYSTEM_INSTRUCTION,
                    input=prompt_text,
                    timeout=CALL_TIMEOUT_SECONDS,
                )
                input_tokens, output_tokens, total_tokens = _extract_usage(reply)
                return {
                    "model": model_name,
                    "raw_text": reply.output_text or "",
                    "input_tokens": input_tokens,
                    "output_tokens": output_tokens,
                    "tokens": total_tokens,
                    "cost_usd": 0.0,
                }
            except Exception as exc:
                msg = f"{model_name} (attempt {attempt}/{max_attempts}): {type(exc).__name__}: {exc}"
                print(f"[LLM failure] {msg}", file=sys.stderr, flush=True)
                failures.append(msg)

    raise LLMUnavailableError("All model attempts failed: " + " | ".join(failures))


def _expected_odoo_total(invoice: dict, subtotal: float) -> float:
    """Compute expected Odoo grand total using shared calculation and rounding."""
    _ = subtotal
    _untaxed, _tax, total = compute_invoice_totals(invoice)
    return total


def _idempotency_total(invoice: dict, subtotal: float) -> float:
    """Return consistent grand total used for local idempotency keys."""
    if "total" in invoice and invoice["total"] is not None:
        return round(float(invoice["total"]), 2)
    return _expected_odoo_total(invoice, subtotal)


def _ensure_first_odoo_login(timeout_ms: int = FIRST_LOGIN_TIMEOUT_MS) -> None:
    """Authenticate once using up to 40s for the first Odoo page load and login only."""
    odoo_pw.load_env_file()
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
                page.goto(odoo_url, wait_until="domcontentloaded", timeout=timeout_ms)
                email_loc = _resolve_locator(page, SELECTORS["login_email"]).first
                pwd_loc = _resolve_locator(page, SELECTORS["login_password"]).first
                systray_loc = _resolve_locator(page, SELECTORS["user_systray"]).first
                alert_loc = _resolve_locator(page, SELECTORS["login_alert"]).first

                email_loc.or_(systray_loc).wait_for(state="visible", timeout=timeout_ms)
                if email_loc.is_visible():
                    email_loc.fill(odoo_user, timeout=timeout_ms)
                    pwd_loc.fill(odoo_password, timeout=timeout_ms)
                    _resolve_locator(page, SELECTORS["login_submit"]).click(timeout=timeout_ms)

                    alert_loc.or_(systray_loc).wait_for(state="visible", timeout=timeout_ms)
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
                raise OdooReadError("ODOO_TIMEOUT", f"Timed out during initial Odoo login: {exc}") from exc
            except Exception as exc:
                STORAGE_STATE_PATH.unlink(missing_ok=True)
                raise OdooReadError("ODOO_LOGIN_FAILED", f"Initial Odoo login error: {exc}") from exc
        finally:
            try:
                context.close()
            except Exception:
                pass
            try:
                browser.close()
            except Exception:
                pass


def _search_invoices_by_reference(inv_ref: str, session: tuple | None = None) -> list[dict]:
    """Read-only search of /odoo/customer-invoices by Customer Reference."""
    return find_invoices_by_reference(inv_ref, session=session)


def _readback_posted_invoice(posted_no: str) -> dict:
    """Open posted invoice read-only in Odoo and read number, status, total, and Customer Reference."""
    target_no = (posted_no or "").strip()
    try:
        with _open_odoo_page() as (page, base_url):
            _open_list_and_wait(page, f"{base_url}/odoo/customer-invoices")
            sb = page.locator(".o_searchview_input").first
            sb.wait_for(state="visible", timeout=STEP_TIMEOUT_MS)
            page.wait_for_timeout(400)
            sb.click(timeout=STEP_TIMEOUT_MS)
            sb.fill(target_no, timeout=STEP_TIMEOUT_MS)
            page.wait_for_timeout(400)
            num_opt = (
                page.locator(".o_searchview_autocomplete li, .o_searchview_autocomplete .o-dropdown-item")
                .filter(has_text="Search Number for:")
                .first
            )
            if num_opt.count() > 0 and num_opt.is_visible():
                num_opt.click(timeout=STEP_TIMEOUT_MS)
            else:
                sb.press("Enter", timeout=STEP_TIMEOUT_MS)

            row_loc = page.locator("tr.o_data_row", has_text=target_no).first
            row_loc.wait_for(state="visible", timeout=STEP_TIMEOUT_MS)
            row_loc.click(timeout=STEP_TIMEOUT_MS)
            page.locator(".o_form_view").first.wait_for(state="visible", timeout=STEP_TIMEOUT_MS)
            page.wait_for_timeout(600)

            num_loc = _resolve_locator(page, SELECTORS["posted_invoice_number"]).first
            read_number = num_loc.inner_text(timeout=STEP_TIMEOUT_MS).strip()

            active_status_loc = page.locator(
                ".o_statusbar_status button[aria-checked='true'], .o_statusbar_status button.btn-primary"
            ).first
            active_status_loc.wait_for(state="visible", timeout=STEP_TIMEOUT_MS)
            read_status = " ".join(active_status_loc.inner_text(timeout=STEP_TIMEOUT_MS).split())

            _untaxed, _tax, read_total, _sels = _read_screen_totals(page)
            if read_total is None:
                tot_loc = page.locator("div[name='tax_totals'] tr:has-text('Total') td:last-child").first
                tot_loc.wait_for(state="visible", timeout=STEP_TIMEOUT_MS)
                read_total = _parse_money(tot_loc.inner_text(timeout=STEP_TIMEOUT_MS))

            other_tab = _resolve_locator(page, SELECTORS["tab_other_info"]).first
            other_tab.wait_for(state="visible", timeout=STEP_TIMEOUT_MS)
            other_tab.click(timeout=STEP_TIMEOUT_MS)
            ref_loc = _resolve_locator(page, SELECTORS["reference_input"]).first
            ref_loc.wait_for(state="visible", timeout=STEP_TIMEOUT_MS)
            read_ref = ref_loc.input_value(timeout=STEP_TIMEOUT_MS).strip()

            return {
                "number": read_number,
                "status": read_status,
                "total": read_total,
                "reference": read_ref,
            }
    except OdooReadError:
        raise
    except PlaywrightTimeoutError as exc:
        raise OdooReadError("ODOO_TIMEOUT", f"Timed out reading back posted invoice '{target_no}': {exc}") from exc
    except Exception as exc:
        raise OdooReadError("ODOO_ERROR", f"Error reading back posted invoice '{target_no}': {exc}") from exc


def _safe_find_drafts(inv_ref: str) -> list[dict]:
    """Best-effort read-only lookup of any Draft invoice left behind with reference inv_ref."""
    try:
        matches = _search_invoices_by_reference(inv_ref)
        return [m for m in matches if str(m.get("status", "")).casefold() == "draft"]
    except Exception:
        return []


def _run_local_and_dup_stage(
    invoice: dict,
    inv_no: str,
    model_name: str,
    step: int,
    total_tokens: int,
    total_cost: float,
    state: dict,
) -> dict | None:
    """Run local field checks, then local duplicate check; return stop dict on failure."""
    if not state["local_checked"]:
        field_report = check_invoice_fields(invoice)
        state["field_report"] = field_report
        state["local_checked"] = True
        if not field_report["valid"]:
            return {
                "status": "rejected",
                "external_id": inv_no or None,
                "model": model_name,
                "error_code": field_report["error_code"],
                "error_codes": field_report["error_codes"],
                "item_issues": field_report["item_issues"],
                "steps": step,
                "tokens": total_tokens,
                "cost_usd": total_cost,
            }

    if not state["duplicate_checked"]:
        field_report = state["field_report"]
        dup_total = _idempotency_total(invoice, field_report["computed_subtotal"])
        is_dup, idem_key, existing_entry = _check_local_duplicate(invoice, dup_total)
        state["duplicate_checked"] = True
        if is_dup:
            return {
                "status": "duplicate_blocked",
                "source": "local",
                "external_id": inv_no or None,
                "error_code": "DUPLICATE_BLOCKED",
                "error_codes": ["DUPLICATE_BLOCKED"],
                "model": model_name,
                "idempotency_key": idem_key,
                "existing_state": (existing_entry or {}).get("state"),
                "existing_external_id": (existing_entry or {}).get("external_id"),
                "steps": step,
                "tokens": total_tokens,
                "cost_usd": total_cost,
            }
    return None


def _get_shared_odoo_session(state: dict) -> tuple:
    """Open and cache ONE read-only Odoo browser session for all pre-checks in this run."""
    session = state.get("odoo_session")
    if session is None:
        stack = state.get("session_stack")
        if stack is None:
            stack = ExitStack()
            state["session_stack"] = stack
        session = stack.enter_context(open_readonly_session())
        state["odoo_session"] = session
    return session


def _close_shared_odoo_session(state: dict) -> None:
    """Close the shared read-only Odoo browser session cleanly if open."""
    stack = state.pop("session_stack", None)
    state["odoo_session"] = None
    if stack is not None:
        try:
            stack.close()
        except Exception:
            pass


def _run_odoo_customer_stage(
    invoice: dict,
    inv_no: str,
    model_name: str,
    step: int,
    total_tokens: int,
    total_cost: float,
    state: dict,
) -> tuple[dict | None, dict]:
    """Run read-only Odoo customer check; return (stop_dict_or_None, small_json_payload)."""
    customer = str(invoice.get("customer") or "").strip()
    if state["customer_checked"]:
        return None, {"customer": customer, "exists": True}
    try:
        session = _get_shared_odoo_session(state)
        exists = customer_exists(customer, session=session)
    except OdooReadError as exc:
        return (
            {
                "status": "unknown",
                "external_id": inv_no or None,
                "model": model_name,
                "error_code": exc.error_code,
                "error_message": str(exc),
                "steps": step,
                "tokens": total_tokens,
                "cost_usd": total_cost,
            },
            {},
        )
    payload = {"customer": customer, "exists": exists}
    if not exists:
        return (
            {
                "status": "rejected",
                "external_id": inv_no or None,
                "model": model_name,
                "error_code": "UNKNOWN_CUSTOMER",
                "error_codes": ["UNKNOWN_CUSTOMER"],
                "error_message": f"Customer '{customer}' not found in Odoo.",
                "odoo_result": payload,
                "steps": step,
                "tokens": total_tokens,
                "cost_usd": total_cost,
            },
            payload,
        )
    state["customer_checked"] = True
    return None, payload


def _run_odoo_items_stage(
    invoice: dict,
    inv_no: str,
    model_name: str,
    step: int,
    total_tokens: int,
    total_cost: float,
    state: dict,
) -> tuple[dict | None, dict]:
    """Run read-only Odoo products and configured tax checks; return (stop_dict_or_None, small_json_payload)."""
    item_names = [str(it.get("name") or "").strip() for it in invoice.get("items", [])]
    tax_rate = float(invoice.get("tax_rate") or 0.0)
    if state["items_checked"]:
        return None, {"items": {n: True for n in item_names}, "missing_items": [], "tax_configured": True}
    try:
        session = _get_shared_odoo_session(state)
        item_map = products_exist(item_names, session=session)
        missing = [name for name, found in item_map.items() if not found]
        if missing:
            payload = {"items": item_map, "missing_items": missing}
            return (
                {
                    "status": "rejected",
                    "external_id": inv_no or None,
                    "model": model_name,
                    "error_code": "MISSING_ITEM",
                    "error_codes": ["MISSING_ITEM"],
                    "error_message": f"Items not found in Odoo: {', '.join(missing)}.",
                    "odoo_result": payload,
                    "steps": step,
                    "tokens": total_tokens,
                    "cost_usd": total_cost,
                },
                payload,
            )
        tax_ok, tax_label = tax_rate_configured(tax_rate, session=session)
    except OdooReadError as exc:
        return (
            {
                "status": "unknown",
                "external_id": inv_no or None,
                "model": model_name,
                "error_code": exc.error_code,
                "error_message": str(exc),
                "steps": step,
                "tokens": total_tokens,
                "cost_usd": total_cost,
            },
            {},
        )
    payload = {
        "items": item_map,
        "missing_items": [],
        "tax_rate": tax_rate,
        "tax_label": tax_label,
        "tax_configured": tax_ok,
    }
    if not tax_ok:
        return (
            {
                "status": "rejected",
                "external_id": inv_no or None,
                "model": model_name,
                "error_code": "INVALID_TAX_RATE",
                "error_codes": ["INVALID_TAX_RATE"],
                "error_message": f"Tax '{tax_label}' for tax_rate={tax_rate} is not configured as a Sales tax in Odoo.",
                "odoo_result": payload,
                "steps": step,
                "tokens": total_tokens,
                "cost_usd": total_cost,
            },
            payload,
        )
    state["items_checked"] = True
    return None, payload


def _run_odoo_invoice_stage(
    invoice: dict,
    inv_no: str,
    model_name: str,
    step: int,
    total_tokens: int,
    total_cost: float,
    state: dict,
) -> tuple[dict | None, dict]:
    """Run read-only Odoo invoice lookup; return (stop_dict_or_None, small_json_payload)."""
    customer = str(invoice.get("customer") or "").strip()
    expected_total = _expected_odoo_total(invoice, state["field_report"]["computed_subtotal"])
    if state["odoo_dup_checked"]:
        return None, {"customer": customer, "total": expected_total, "existing_invoices": []}
    try:
        session = _get_shared_odoo_session(state)
        matches = find_invoices(customer, expected_total, session=session)
    except OdooReadError as exc:
        return (
            {
                "status": "unknown",
                "external_id": inv_no or None,
                "model": model_name,
                "error_code": exc.error_code,
                "error_message": str(exc),
                "steps": step,
                "tokens": total_tokens,
                "cost_usd": total_cost,
            },
            {},
        )
    payload = {"customer": customer, "total": expected_total, "existing_invoices": matches}
    state["odoo_dup_checked"] = True
    if matches:
        return (
            {
                "status": "possible_duplicate",
                "source": "odoo",
                "external_id": inv_no or None,
                "error_code": "POSSIBLE_DUPLICATE",
                "error_codes": ["POSSIBLE_DUPLICATE"],
                "model": model_name,
                "requires_human_approval": True,
                "message": (
                    "Matching invoice(s) already exist in Odoo for this customer and total; "
                    "a human must approve before posting."
                ),
                "existing_invoices": matches,
                "steps": step,
                "tokens": total_tokens,
                "cost_usd": total_cost,
            },
            payload,
        )
    return None, payload


def post_invoice(invoice: dict, approve_ref: str | None = None, checks_only: bool = False) -> dict:
    """Run the bounded 15-step agent loop for one invoice with gated Odoo posting."""
    load_dotenv(ROOT_DIR / ".env")
    inv_no = str(invoice.get("invoice_number") or "").strip()
    api_key = os.environ.get("GEMINI_API_KEY", "").strip()
    if not api_key:
        return {
            "status": "error",
            "external_id": inv_no or None,
            "error_code": "MISSING_API_KEY",
            "error_message": "Set GEMINI_API_KEY in environment or .env before running agent.",
            "cost_usd": 0.0,
        }

    try:
        check_budget()
    except BudgetExceededError as exc:
        return {
            "status": "error",
            "external_id": inv_no or None,
            "error_code": "BUDGET_EXCEEDED",
            "error_message": str(exc),
            "cost_usd": 0.0,
        }

    client = genai.Client(
        api_key=api_key,
        http_options=types.HttpOptions(
            timeout=CALL_TIMEOUT_SECONDS * 1000,
            retry_options=types.HttpRetryOptions(attempts=1),
        ),
    )

    messages = [
        {
            "role": "user",
            "content": (
                "Inspect this invoice and run the validation actions in order "
                "(check_invoice_fields -> check_customer -> check_items -> find_existing_invoice -> dry_run_invoice -> stop).\n"
                f"Invoice JSON:\n{json.dumps(invoice)}"
            ),
        }
    ]

    state = {
        "local_checked": False,
        "duplicate_checked": False,
        "session_stack": None,
        "odoo_session": None,
        "customer_checked": False,
        "items_checked": False,
        "odoo_dup_checked": False,
        "odoo_ref_checked": False,
        "field_report": None,
    }
    try:
        return _run_agent_loop(invoice, inv_no, client, messages, state, approve_ref, checks_only=checks_only)
    finally:
        _close_shared_odoo_session(state)


def _run_agent_loop(
    invoice: dict,
    inv_no: str,
    client,
    messages: list[dict],
    state: dict,
    approve_ref: str | None,
    checks_only: bool = False,
) -> dict:
    """Execute up to MAX_STEPS agent steps using a single shared read-only Odoo session."""
    total_tokens = 0
    total_cost = 0.0
    for step in range(1, MAX_STEPS + 1):
        try:
            step_res = call_llm_step(messages, client)
        except LLMUnavailableError as exc:
            return {
                "status": "error",
                "external_id": inv_no or None,
                "error_code": "LLM_UNAVAILABLE",
                "error_message": str(exc),
                "tokens": total_tokens,
                "cost_usd": total_cost,
            }

        input_tokens = int(step_res.get("input_tokens", 0))
        output_tokens = int(step_res.get("output_tokens", 0))
        step_tokens = int(step_res.get("tokens", 0))
        step_cost = float(step_res.get("cost_usd", 0.0))
        total_tokens += step_tokens
        total_cost += step_cost

        if step_tokens > 0 or step_cost > 0:
            append_spend(
                what_ran=f"agent_invoice:{inv_no}:step_{step}:{step_res['model']}",
                tokens=step_tokens,
                cost_usd=step_cost,
                input_tokens=input_tokens,
                output_tokens=output_tokens,
            )

        try:
            parsed = _parse_and_validate_reply(step_res["raw_text"])
        except Exception as exc:
            return {
                "status": "error",
                "external_id": inv_no or None,
                "error_code": "BAD_MODEL_REPLY",
                "error_message": f"{type(exc).__name__}: {exc}",
                "raw_reply": step_res["raw_text"],
                "tokens": total_tokens,
                "cost_usd": total_cost,
            }

        action = parsed["action"]
        reason = parsed["reason"]
        model_name = step_res["model"]
        messages.append({"role": "assistant", "content": json.dumps(parsed)})

        # Order: 1. local checks -> 2. local duplicate check -> 3. Odoo checks
        stop_res = _run_local_and_dup_stage(
            invoice, inv_no, model_name, step, total_tokens, total_cost, state
        )
        if stop_res is not None:
            return stop_res

        if action == "check_invoice_fields":
            messages.append(
                {
                    "role": "user",
                    "content": (
                        "Tool result (JSON):\n"
                        f"{json.dumps({'check_invoice_fields': state['field_report'], 'local_duplicate': 'clear'})}\n"
                        'Next, call "check_customer".'
                    ),
                }
            )
            continue

        if action == "check_customer":
            stop_res, payload = _run_odoo_customer_stage(
                invoice, inv_no, model_name, step, total_tokens, total_cost, state
            )
            if stop_res is not None:
                return stop_res
            messages.append(
                {
                    "role": "user",
                    "content": (
                        "Tool result (JSON):\n"
                        f"{json.dumps({'check_customer': payload})}\n"
                        'Next, call "check_items".'
                    ),
                }
            )
            continue

        if action == "check_items":
            stop_res, _ = _run_odoo_customer_stage(
                invoice, inv_no, model_name, step, total_tokens, total_cost, state
            )
            if stop_res is not None:
                return stop_res
            stop_res, payload = _run_odoo_items_stage(
                invoice, inv_no, model_name, step, total_tokens, total_cost, state
            )
            if stop_res is not None:
                return stop_res
            messages.append(
                {
                    "role": "user",
                    "content": (
                        "Tool result (JSON):\n"
                        f"{json.dumps({'check_items': payload})}\n"
                        'Next, call "find_existing_invoice".'
                    ),
                }
            )
            continue

        if action == "find_existing_invoice":
            stop_res, _ = _run_odoo_customer_stage(
                invoice, inv_no, model_name, step, total_tokens, total_cost, state
            )
            if stop_res is not None:
                return stop_res
            stop_res, _ = _run_odoo_items_stage(
                invoice, inv_no, model_name, step, total_tokens, total_cost, state
            )
            if stop_res is not None:
                return stop_res
            stop_res, payload = _run_odoo_invoice_stage(
                invoice, inv_no, model_name, step, total_tokens, total_cost, state
            )
            if stop_res is not None:
                return stop_res
            messages.append(
                {
                    "role": "user",
                    "content": (
                        "Tool result (JSON):\n"
                        f"{json.dumps({'find_existing_invoice': payload})}\n"
                        'All pre-checks passed. Next, call "dry_run_invoice".'
                    ),
                }
            )
            continue

        if action in ("dry_run_invoice", "stop"):
            for stage_fn in (
                _run_odoo_customer_stage,
                _run_odoo_items_stage,
                _run_odoo_invoice_stage,
            ):
                stop_res, _ = stage_fn(
                    invoice, inv_no, model_name, step, total_tokens, total_cost, state
                )
                if stop_res is not None:
                    return stop_res

            # Exact search by Customer Reference in Odoo (blocks on ANY invoice, including Draft)
            if not state["odoo_ref_checked"]:
                try:
                    session = _get_shared_odoo_session(state)
                    ref_matches = _search_invoices_by_reference(inv_no, session=session)
                except OdooReadError as exc:
                    return {
                        "status": "unknown",
                        "external_id": inv_no or None,
                        "model": model_name,
                        "error_code": exc.error_code,
                        "error_message": str(exc),
                        "steps": step,
                        "tokens": total_tokens,
                        "cost_usd": total_cost,
                    }
                state["odoo_ref_checked"] = True
                if ref_matches:
                    return {
                        "status": "reference_exists",
                        "external_id": inv_no or None,
                        "error_code": "REFERENCE_EXISTS",
                        "error_codes": ["REFERENCE_EXISTS"],
                        "model": model_name,
                        "existing_invoices": ref_matches,
                        "steps": step,
                        "tokens": total_tokens,
                        "cost_usd": total_cost,
                    }

            # Close shared read-only Playwright session before launching create_odoo_invoice.
            _close_shared_odoo_session(state)

            if checks_only:
                return {
                    "status": "checks_passed",
                    "external_id": inv_no or None,
                    "customer": str(invoice.get("customer") or "").strip(),
                    "expected_total": _expected_odoo_total(invoice, state["field_report"]["computed_subtotal"]),
                    "model": model_name,
                    "steps": step,
                    "tokens": total_tokens,
                    "cost_usd": total_cost,
                }

            _lines, expected_untaxed, expected_tax, expected_total = _normalize_invoice_payload(invoice)

            # Code-only approval gate: model can never turn approval on.
            is_approved = approve_ref is not None and approve_ref.strip() == inv_no
            if not is_approved:
                # Without --approve-ref: keep dry run + awaiting_approval behaviour.
                dry_res = create_odoo_invoice(invoice, headed=False, dry_run=True)
                screen_total = dry_res.get("total")
                if dry_res.get("error_code") == "TOTAL_MISMATCH":
                    return {
                        "status": "totals_mismatch",
                        "confirm_clicked": False,
                        "external_id": inv_no or None,
                        "model": model_name,
                        "expected": {
                            "untaxed": expected_untaxed,
                            "tax": expected_tax,
                            "total": expected_total,
                        },
                        "screen_total": screen_total,
                        "error_message": dry_res.get("error_message"),
                        "draft_left": _safe_find_drafts(inv_no),
                        "steps": step,
                        "tokens": total_tokens,
                        "cost_usd": total_cost,
                    }
                if dry_res.get("status") != "dry_run":
                    return {
                        "status": "error",
                        "confirm_clicked": False,
                        "external_id": inv_no or None,
                        "model": model_name,
                        "error_code": dry_res.get("error_code") or "DRY_RUN_FAILED",
                        "error_message": dry_res.get("error_message"),
                        "draft_left": _safe_find_drafts(inv_no),
                        "steps": step,
                        "tokens": total_tokens,
                        "cost_usd": total_cost,
                    }
                if screen_total is None or abs(float(screen_total) - expected_total) > 1e-2:
                    return {
                        "status": "totals_mismatch",
                        "confirm_clicked": False,
                        "external_id": inv_no or None,
                        "model": model_name,
                        "expected": {
                            "untaxed": expected_untaxed,
                            "tax": expected_tax,
                            "total": expected_total,
                        },
                        "screen_total": screen_total,
                        "draft_left": _safe_find_drafts(inv_no),
                        "steps": step,
                        "tokens": total_tokens,
                        "cost_usd": total_cost,
                    }
                return {
                    "status": "awaiting_approval",
                    "confirm_clicked": False,
                    "customer": str(invoice.get("customer") or "").strip(),
                    "reference": inv_no,
                    "total": round(float(screen_total), 2),
                    "expected": {
                        "untaxed": expected_untaxed,
                        "tax": expected_tax,
                        "total": expected_total,
                    },
                    "draft_left": _safe_find_drafts(inv_no),
                    "message": f"Re-run with --approve-ref {inv_no} to confirm and post.",
                    "model": model_name,
                    "steps": step,
                    "tokens": total_tokens,
                    "cost_usd": total_cost,
                }

            # Approved (--approve-ref): ONE browser session (no dry run first).
            # Write 'pending' key before running; release it if failure occurs before Confirm.
            idem_total = _idempotency_total(invoice, state["field_report"]["computed_subtotal"])
            idem_key = mark_pending_key(invoice, idem_total)

            post_res = create_odoo_invoice(invoice, headed=False, dry_run=False)
            post_err_code = post_res.get("error_code")
            post_err_msg = str(post_res.get("error_message") or "")
            if post_res.get("status") != "success":
                is_pre_confirm = (
                    post_err_code in PRE_CONFIRM_ERROR_CODES
                    or any(tag in post_err_msg for tag in PRE_CONFIRM_STEP_TAGS)
                )
                if is_pre_confirm:
                    release_pending_key(idem_key)
                    return {
                        "status": "totals_mismatch" if post_err_code == "TOTAL_MISMATCH" else "error",
                        "confirm_clicked": False,
                        "external_id": post_res.get("external_id"),
                        "reference": inv_no,
                        "key_state": "released",
                        "error_code": post_err_code or "PRE_CONFIRM_FAILED",
                        "error_message": post_err_msg,
                        "draft_left": _safe_find_drafts(inv_no),
                        "model": model_name,
                        "steps": step,
                        "tokens": total_tokens,
                        "cost_usd": total_cost,
                    }

                # Confirm was clicked or outcome is unclear: keep key 'pending' and never retry.
                return {
                    "status": "unknown",
                    "confirm_clicked": True,
                    "external_id": post_res.get("external_id"),
                    "reference": inv_no,
                    "idempotency_key": idem_key,
                    "key_state": "pending",
                    "error_code": post_err_code or "UNKNOWN",
                    "error_message": post_err_msg,
                    "message": f"Post-Confirm outcome unclear. Check Odoo manually by Customer Reference '{inv_no}'.",
                    "model": model_name,
                    "steps": step,
                    "tokens": total_tokens,
                    "cost_usd": total_cost,
                }

            posted_no = str(post_res.get("external_id") or "").strip()
            try:
                readback = _readback_posted_invoice(posted_no)
            except OdooReadError as exc:
                return {
                    "status": "unknown",
                    "confirm_clicked": True,
                    "external_id": posted_no or None,
                    "reference": inv_no,
                    "idempotency_key": idem_key,
                    "key_state": "pending",
                    "error_code": exc.error_code,
                    "error_message": str(exc),
                    "message": f"Timed out or failed reading back posted invoice. Check Odoo manually by Customer Reference '{inv_no}'.",
                    "model": model_name,
                    "steps": step,
                    "tokens": total_tokens,
                    "cost_usd": total_cost,
                }

            expected_readback = {
                "number": posted_no,
                "status": "Posted",
                "total": expected_total,
                "reference": inv_no,
            }
            all_match = (
                bool(posted_no)
                and readback.get("number") == posted_no
                and str(readback.get("status") or "").casefold() == "posted"
                and readback.get("total") is not None
                and abs(float(readback["total"]) - expected_total) < 0.01
                and readback.get("reference") == inv_no
            )
            if not all_match:
                return {
                    "status": "posted_mismatch",
                    "confirm_clicked": True,
                    "external_id": posted_no or None,
                    "idempotency_key": idem_key,
                    "key_state": "pending",
                    "expected": expected_readback,
                    "actual": readback,
                    "model": model_name,
                    "steps": step,
                    "tokens": total_tokens,
                    "cost_usd": total_cost,
                }

            mark_posted_key(idem_key, posted_no, readback["total"])
            return {
                "status": "posted",
                "confirm_clicked": True,
                "external_id": posted_no,
                "reference": readback["reference"],
                "odoo_status": readback["status"],
                "total": readback["total"],
                "idempotency_key": idem_key,
                "key_state": "posted",
                "model": model_name,
                "steps": step,
                "tokens": total_tokens,
                "cost_usd": total_cost,
            }

    return {
        "status": "error",
        "external_id": inv_no or None,
        "error_code": "MAX_STEPS_REACHED",
        "error_message": f"Agent stopped after hitting hard cap of {MAX_STEPS} steps.",
        "tokens": total_tokens,
        "cost_usd": total_cost,
    }


def main(argv: list[str]) -> int:
    """CLI entrypoint that loads an invoice JSON file and runs the agent."""
    parser = argparse.ArgumentParser(description="Validate and optionally post an invoice with Gemini + Odoo.")
    parser.add_argument("invoice_json", help="Path to the invoice JSON file.")
    parser.add_argument(
        "--approve-ref",
        default=None,
        help="Explicit human approval matching the JSON invoice_number to Confirm and post.",
    )
    parser.add_argument(
        "--checks-only",
        action="store_true",
        help="Run all checks up to and including Odoo reference search, then stop with status 'checks_passed'.",
    )
    args = parser.parse_args(argv[1:])
    invoice = json.loads(Path(args.invoice_json).read_text(encoding="utf-8"))
    print(json.dumps(post_invoice(invoice, approve_ref=args.approve_ref, checks_only=args.checks_only), indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
