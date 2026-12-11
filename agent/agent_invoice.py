"""Prototype APA (AI-agent) invoice poster with a 15-step cap and spend logging.

DO NOT RUN against live APIs yet; API call is stubbed.
"""

import json
import os
import sys
from pathlib import Path

ROOT_DIR = Path(__file__).resolve().parent.parent
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

from log_spend import BudgetExceededError, append_spend, check_budget

MAX_STEPS = 15


def load_env_file(env_path: Path = ROOT_DIR / ".env") -> None:
    """Load key=value pairs from .env into os.environ without overwriting existing vars."""
    if not env_path.is_file():
        return
    for line in env_path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        os.environ.setdefault(key.strip(), value.strip().strip('"').strip("'"))


def call_llm_step_stub(messages: list[dict], api_key: str) -> dict:
    """Placeholder for an Anthropic Messages API call (makes zero network requests)."""
    # TODO: Replace stub with urllib.request POST to https://api.anthropic.com/v1/messages
    # using x-api-key=api_key and return {"action": "stop", "tokens": ..., "cost_usd": ...}.
    _ = (messages, api_key)
    return {
        "action": "stop",
        "reason": "STUB_NOT_IMPLEMENTED",
        "tokens": 0,
        "cost_usd": 0.0,
    }


def post_invoice(invoice: dict) -> dict:
    """Run the bounded 15-step agent loop for one invoice and log token/USD spend."""
    load_env_file()
    inv_no = str(invoice.get("invoice_number") or "")
    api_key = os.environ.get("ANTHROPIC_API_KEY", "").strip()
    if not api_key:
        return {
            "status": "error",
            "external_id": inv_no or None,
            "error_code": "MISSING_API_KEY",
            "error_message": "Set ANTHROPIC_API_KEY in environment or .env before running agent.",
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

    messages = [
        {
            "role": "user",
            "content": (
                "Post this invoice using tools, verifying customer, items, and duplicate "
                f"invoice number first:\n{json.dumps(invoice)}"
            ),
        }
    ]

    total_tokens = 0
    total_cost = 0.0
    for step in range(1, MAX_STEPS + 1):
        reply = call_llm_step_stub(messages, api_key)
        step_tokens = int(reply.get("tokens", 0))
        step_cost = float(reply.get("cost_usd", 0.0))
        total_tokens += step_tokens
        total_cost += step_cost

        if step_tokens > 0 or step_cost > 0:
            append_spend(
                what_ran=f"agent_invoice:{inv_no}:step_{step}",
                tokens=step_tokens,
                cost_usd=step_cost,
            )

        if reply.get("action") == "stop":
            return {
                "status": "error",
                "external_id": inv_no or None,
                "error_code": reply.get("reason", "STUB_STOPPED"),
                "error_message": "Prototype agent stub stopped before calling live API.",
                "cost_usd": total_cost,
            }

        # TODO: Execute tool call requested by LLM and append tool_result to messages.

    return {
        "status": "error",
        "external_id": inv_no or None,
        "error_code": "MAX_STEPS_REACHED",
        "error_message": f"Agent stopped after hitting hard cap of {MAX_STEPS} steps.",
        "cost_usd": total_cost,
    }


def main(argv: list[str]) -> int:
    """CLI entrypoint that loads an invoice JSON file and runs the agent stub."""
    if len(argv) != 2:
        print("Usage: python agent/agent_invoice.py <invoice.json>")
        return 1
    invoice = json.loads(Path(argv[1]).read_text(encoding="utf-8"))
    print(json.dumps(post_invoice(invoice), indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
