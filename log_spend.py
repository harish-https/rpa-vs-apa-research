"""Append spend entries to spend_log.csv and enforce a $20 USD safety cap."""

import argparse
import csv
from datetime import datetime, timezone
from pathlib import Path
from typing import Optional

DEFAULT_LOG_PATH = Path(__file__).resolve().parent / "spend_log.csv"
MAX_BUDGET_USD = 20.0
INPUT_COST_PER_1M_USD = 0.30
OUTPUT_COST_PER_1M_USD = 2.50
COLUMNS = ["date", "what_ran", "tokens", "cost_usd", "equivalent_cost_usd", "running_total"]


class BudgetExceededError(RuntimeError):
    """Raised when an LLM run would exceed the $20.00 safety budget."""


def calculate_equivalent_cost_usd(input_tokens: int = 0, output_tokens: int = 0) -> float:
    """Estimate paid-tier USD cost at $0.30/1M input and $2.50/1M output tokens."""
    in_cost = (max(0, int(input_tokens)) / 1_000_000.0) * INPUT_COST_PER_1M_USD
    out_cost = (max(0, int(output_tokens)) / 1_000_000.0) * OUTPUT_COST_PER_1M_USD
    return round(in_cost + out_cost, 6)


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


def _ensure_log_header(log_path: Path) -> bool:
    """Ensure spend_log.csv has the current header; return True if header still needs writing."""
    if not log_path.exists() or log_path.stat().st_size == 0:
        return True

    with log_path.open("r", newline="", encoding="utf-8") as fh:
        rows = list(csv.reader(fh))

    if not rows:
        return True

    if rows[0] == COLUMNS:
        return False

    # Migrate legacy header (without equivalent_cost_usd) cleanly when appending
    old_header = rows[0]
    migrated_rows = []
    for raw_row in rows[1:]:
        row_map = dict(zip(old_header, raw_row))
        migrated_rows.append(
            {
                "date": row_map.get("date", ""),
                "what_ran": row_map.get("what_ran", ""),
                "tokens": row_map.get("tokens", "0"),
                "cost_usd": row_map.get("cost_usd", "0.000000"),
                "equivalent_cost_usd": row_map.get("equivalent_cost_usd", "0.000000"),
                "running_total": row_map.get("running_total", "0.000000"),
            }
        )

    with log_path.open("w", newline="", encoding="utf-8") as fh:
        writer = csv.DictWriter(fh, fieldnames=COLUMNS)
        writer.writeheader()
        writer.writerows(migrated_rows)
    return False


def append_spend(
    what_ran: str,
    tokens: int,
    cost_usd: float,
    log_path: Path = DEFAULT_LOG_PATH,
    input_tokens: int = 0,
    output_tokens: int = 0,
    equivalent_cost_usd: Optional[float] = None,
) -> float:
    """Validate budget cap and append a new row to spend_log.csv."""
    current = check_budget(projected_cost_usd=cost_usd, log_path=log_path)
    new_total = round(current + float(cost_usd), 6)
    equiv_cost = (
        calculate_equivalent_cost_usd(input_tokens, output_tokens)
        if equivalent_cost_usd is None
        else round(float(equivalent_cost_usd), 6)
    )

    write_header = _ensure_log_header(log_path)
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
                "equivalent_cost_usd": f"{equiv_cost:.6f}",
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
    parser.add_argument("--input-tokens", type=int, default=0, help="Input tokens used.")
    parser.add_argument("--output-tokens", type=int, default=0, help="Output tokens used.")
    args = parser.parse_args()

    total = append_spend(
        args.what,
        args.tokens,
        args.cost,
        input_tokens=args.input_tokens,
        output_tokens=args.output_tokens,
    )
    equiv = calculate_equivalent_cost_usd(args.input_tokens, args.output_tokens)
    print(
        f"Logged '{args.what}': tokens={args.tokens}, cost=${args.cost:.6f}, "
        f"equivalent_cost_usd=${equiv:.6f}, running_total=${total:.6f}"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
