"""Prototype APA (AI-agent) invoice poster with a 15-step cap and spend logging."""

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

ROOT_DIR = Path(__file__).resolve().parent.parent
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

from log_spend import BudgetExceededError, append_spend, check_budget

MODEL = "gemini-3.5-flash-lite"
BACKUP_MODEL = "gemini-3.1-flash-lite"
MAX_STEPS = 15
CALL_TIMEOUT_SECONDS = 20
MAIN_MODEL_ATTEMPTS = 2
BACKUP_MODEL_ATTEMPTS = 1
ALLOWED_ACTIONS = {"check_invoice_fields", "stop"}
AGENT_STORE_PATH = ROOT_DIR / "data" / "posted_invoices_agent.json"

SYSTEM_INSTRUCTION = (
    "You are an invoice validation assistant. "
    "Reply with a single raw JSON object ONLY (no markdown, no code fences, no extra text) "
    'matching exactly: {"action": "...", "reason": "..."}. '
    'The "action" field MUST be either "check_invoice_fields" or "stop". '
    'First choose "check_invoice_fields" to inspect the invoice fields locally. '
    "Once the fields have been checked and look valid (or if something is invalid), "
    'choose "stop" with a clear short reason.'
)


class LLMUnavailableError(RuntimeError):
    """Raised when both the main and backup Gemini models fail."""


def _is_number(value: object) -> bool:
    """Return True if value is a finite int/float (excluding bool)."""
    return (
        isinstance(value, (int, float))
        and not isinstance(value, bool)
        and math.isfinite(float(value))
    )


def _add_error(errors: list[str], code: str) -> None:
    """Append an error code once while preserving order."""
    if code not in errors:
        errors.append(code)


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


def _check_and_mark_pending(
    invoice: dict,
    total: float,
    store_path: Path = AGENT_STORE_PATH,
) -> tuple[bool, str, dict | None]:
    """Check local duplicate store; if new, record key with state 'pending'."""
    idem_key = compute_idempotency_key(invoice, total)
    store = load_agent_store(store_path)
    existing = store.get(idem_key)
    if existing is not None:
        return True, idem_key, existing

    store[idem_key] = {
        "state": "pending",
        "invoice_number": str(invoice.get("invoice_number") or "").strip(),
        "customer": str(invoice.get("customer") or "").strip(),
        "date": str(invoice.get("date") or "").strip(),
        "total": round(float(total), 2),
        "timestamp": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
    }
    save_agent_store(store, store_path)
    return False, idem_key, None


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
    """Strictly validate invoice JSON fields locally without posting to Odoo or Tally."""
    errors: list[str] = []
    item_issues: list[dict] = []

    customer = invoice.get("customer")
    if not isinstance(customer, str) or not customer.strip():
        _add_error(errors, "CUSTOMER_MISSING")

    for field, code in (
        ("invoice_number", "INVOICE_NUMBER_MISSING"),
        ("date", "DATE_MISSING"),
        ("sales_ledger", "SALES_LEDGER_MISSING"),
        ("tax_rate", "TAX_RATE_MISSING"),
        ("tax_ledgers", "TAX_LEDGERS_MISSING"),
    ):
        if invoice.get(field) in (None, "", []):
            _add_error(errors, code)

    items = invoice.get("items")
    computed_total = 0.0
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
            qty_ok = _is_number(qty)
            if not qty_ok:
                _add_error(errors, "QTY_INVALID")
                item_issues.append({"index": idx, "error": "QTY_INVALID"})
                all_items_numeric = False
            elif float(qty) <= 0:
                _add_error(errors, "QTY_NOT_POSITIVE")
                item_issues.append({"index": idx, "qty": qty, "error": "QTY_NOT_POSITIVE"})

            rate = item.get("rate")
            rate_ok = _is_number(rate)
            if not rate_ok:
                _add_error(errors, "RATE_INVALID")
                item_issues.append({"index": idx, "error": "RATE_INVALID"})
                all_items_numeric = False
            elif float(rate) < 0:
                _add_error(errors, "RATE_NEGATIVE")
                item_issues.append({"index": idx, "rate": rate, "error": "RATE_NEGATIVE"})

            if qty_ok and rate_ok:
                computed_total += float(qty) * float(rate)

    if "total" in invoice and invoice["total"] is not None:
        given_total = invoice["total"]
        if not _is_number(given_total):
            _add_error(errors, "TOTAL_INVALID")
        elif all_items_numeric and abs(float(given_total) - computed_total) > 1e-2:
            _add_error(errors, "TOTAL_MISMATCH")

    return {
        "valid": len(errors) == 0,
        "error_codes": errors,
        "item_issues": item_issues,
        "computed_subtotal": round(computed_total, 2),
        "item_count": len(items) if isinstance(items, list) else 0,
    }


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


def post_invoice(invoice: dict) -> dict:
    """Run the bounded 15-step agent loop for one invoice and log token/USD spend."""
    load_dotenv(ROOT_DIR / ".env")
    inv_no = str(invoice.get("invoice_number") or "")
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
                "Inspect this invoice and decide the next action.\n"
                f"Invoice JSON:\n{json.dumps(invoice)}"
            ),
        }
    ]

    total_tokens = 0
    total_cost = 0.0
    duplicate_checked = False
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
        messages.append({"role": "assistant", "content": json.dumps(parsed)})

        if action == "check_invoice_fields":
            field_report = check_invoice_fields(invoice)
            if not field_report["valid"]:
                return {
                    "status": "rejected",
                    "external_id": inv_no or None,
                    "model": step_res["model"],
                    "error_codes": field_report["error_codes"],
                    "item_issues": field_report["item_issues"],
                    "steps": step,
                    "tokens": total_tokens,
                    "cost_usd": total_cost,
                }
            if not duplicate_checked:
                dup_total = (
                    float(invoice["total"])
                    if "total" in invoice and invoice["total"] is not None
                    else field_report["computed_subtotal"]
                )
                is_dup, idem_key, existing_entry = _check_and_mark_pending(invoice, dup_total)
                duplicate_checked = True
                if is_dup:
                    return {
                        "status": "duplicate_blocked",
                        "external_id": inv_no or None,
                        "model": step_res["model"],
                        "idempotency_key": idem_key,
                        "existing_state": (existing_entry or {}).get("state"),
                        "steps": step,
                        "tokens": total_tokens,
                        "cost_usd": total_cost,
                    }
            messages.append(
                {
                    "role": "user",
                    "content": (
                        "Tool result for check_invoice_fields:\n"
                        f"{json.dumps(field_report)}\n"
                        "Duplicate check passed (recorded locally as pending).\n"
                        'Now reply with {"action": "stop", "reason": "..."}.'
                    ),
                }
            )
        elif action == "stop":
            # Deterministic code is always final judge; never let model override failed checks.
            field_report = check_invoice_fields(invoice)
            if not field_report["valid"]:
                return {
                    "status": "rejected",
                    "external_id": inv_no or None,
                    "model": step_res["model"],
                    "error_codes": field_report["error_codes"],
                    "item_issues": field_report["item_issues"],
                    "model_reason": reason,
                    "steps": step,
                    "tokens": total_tokens,
                    "cost_usd": total_cost,
                }
            if not duplicate_checked:
                dup_total = (
                    float(invoice["total"])
                    if "total" in invoice and invoice["total"] is not None
                    else field_report["computed_subtotal"]
                )
                is_dup, idem_key, existing_entry = _check_and_mark_pending(invoice, dup_total)
                duplicate_checked = True
                if is_dup:
                    return {
                        "status": "duplicate_blocked",
                        "external_id": inv_no or None,
                        "model": step_res["model"],
                        "idempotency_key": idem_key,
                        "existing_state": (existing_entry or {}).get("state"),
                        "model_reason": reason,
                        "steps": step,
                        "tokens": total_tokens,
                        "cost_usd": total_cost,
                    }
            return {
                "status": "stopped",
                "external_id": inv_no or None,
                "model": step_res["model"],
                "reason": reason,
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
    if len(argv) != 2:
        print("Usage: python agent/agent_invoice.py <invoice.json>")
        return 1
    invoice = json.loads(Path(argv[1]).read_text(encoding="utf-8"))
    print(json.dumps(post_invoice(invoice), indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
