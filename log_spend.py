"""Append spend entries to spend_log.csv and enforce a $20 USD safety cap."""

import argparse
import csv
from datetime import datetime, timezone
from pathlib import Path

DEFAULT_LOG_PATH = Path(__file__).resolve().parent / "spend_log.csv"
MAX_BUDGET_USD = 20.0
COLUMNS = ["date", "what_ran", "tokens", "cost_usd", "running_total"]


class BudgetExceededError(RuntimeError):
    """Raised when an LLM run would exceed the $20.00 safety budget."""


def get_running_total(log_path: Path = DEFAULT_LOG_PATH) -> float:
    """Return the latest cumulative spend in USD from spend_log.csv."""
    if not log_path.exists():
        return 0.0
    total = 0.0
    with log_path.open("r", newline="", encoding="utf-8") as fh:
        for row in csv.DictReader(fh):
            val = (row.get("running_total") or "").strip()
            if val:
                total = float(val)
    return round(total, 6)


def check_budget(projected_cost_usd: float = 0.0, log_path: Path = DEFAULT_LOG_PATH) -> float:
    """Stop if current or projected running_total would exceed MAX_BUDGET_USD ($20)."""
    current = get_running_total(log_path)
    projected = round(current + float(projected_cost_usd), 6)
    if projected > MAX_BUDGET_USD or (current >= MAX_BUDGET_USD and projected_cost_usd >= 0):
        if current >= MAX_BUDGET_USD and projected_cost_usd == 0:
            raise BudgetExceededError(
                f"Spend cap reached: running_total=${current:.4f} >= ${MAX_BUDGET_USD:.2f}. Halting LLM run."
            )
        if projected > MAX_BUDGET_USD:
            raise BudgetExceededError(
                f"Spend cap exceeded: current=${current:.4f} + ${projected_cost_usd:.4f} = "
                f"${projected:.4f} > ${MAX_BUDGET_USD:.2f}. Halting LLM run."
            )
    return current


def append_spend(
    what_ran: str,
    tokens: int,
    cost_usd: float,
    log_path: Path = DEFAULT_LOG_PATH,
) -> float:
    """Validate budget cap and append a new row to spend_log.csv."""
    current = check_budget(projected_cost_usd=cost_usd, log_path=log_path)
    new_total = round(current + float(cost_usd), 6)

    write_header = not log_path.exists() or log_path.stat().st_size == 0
    with log_path.open("a", newline="", encoding="utf-8") as fh:
        writer = csv.DictWriter(fh, fieldnames=COLUMNS)
        if write_header:
            writer.writeheader()
        writer.writerow(
            {
                "date": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
                "what_ran": what_ran,
                "tokens": int(tokens),
                "cost_usd": f"{float(cost_usd):.6f}",
                "running_total": f"{new_total:.6f}",
            }
        )
    return new_total


def main() -> int:
    """CLI entrypoint to manually log a spend entry."""
    parser = argparse.ArgumentParser(description="Append a row to spend_log.csv.")
    parser.add_argument("--what", required=True, help="Description of what ran.")
    parser.add_argument("--tokens", type=int, default=0, help="Total tokens used.")
    parser.add_argument("--cost", type=float, default=0.0, help="Cost in USD.")
    args = parser.parse_args()

    total = append_spend(args.what, args.tokens, args.cost)
    print(f"Logged '{args.what}': tokens={args.tokens}, cost=${args.cost:.6f}, running_total=${total:.6f}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
