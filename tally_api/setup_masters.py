"""Create required TallyPrime masters (ledgers and stock items) if missing."""

import sys

try:
    from tally_api import tally_client
except ImportError:
    import tally_client


def ensure_ledger(name: str, parent: str) -> None:
    """Create the ledger under its parent group if it does not already exist."""
    if tally_client.ledger_exists(name):
        print(f"OK (exists): Ledger '{name}'")
        return
    res = tally_client.create_ledger(name, parent)
    print(f"Created Ledger '{name}' ({parent}): CREATED={res['CREATED']} ERRORS={res['ERRORS']} LINEERROR={res['LINEERROR']}")


def ensure_stock_item(name: str, unit: str) -> None:
    """Create the stock item with the given unit if it does not already exist."""
    if tally_client.stock_item_exists(name):
        print(f"OK (exists): Stock Item '{name}'")
        return
    res = tally_client.create_stock_item(name, unit)
    print(f"Created Stock Item '{name}' ({unit}): CREATED={res['CREATED']} ERRORS={res['ERRORS']} LINEERROR={res['LINEERROR']}")


def main() -> int:
    """Ensure all test masters exist in TallyPrime company 'Test C1'."""
    try:
        ensure_ledger("Test Customer One", "Sundry Debtors")
        ensure_ledger("Sales", "Sales Accounts")
        for item_name in ("Item A", "Item B", "Item C"):
            ensure_stock_item(item_name, "Nos")
        return 0
    except tally_client.TallyConnectionError as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
