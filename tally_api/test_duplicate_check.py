"""Read-only test for TallyPrime voucher duplicate lookup via voucher_exists()."""

import sys

try:
    from tally_api import tally_client
except ImportError:
    import tally_client

CHECK_CASES = [
    ("INV-001", False),
    ("5", True),
]
VOUCHER_DATE = "20260401"


def main() -> int:
    """Check sample voucher numbers on 20260401 without writing anything to Tally."""
    exit_code = 0
    for voucher_no, expected in CHECK_CASES:
        try:
            actual = tally_client.voucher_exists(voucher_no, VOUCHER_DATE)
            status = "PASS" if actual is expected else "MISMATCH"
            print(f"[{status}] voucher_exists({voucher_no!r}, {VOUCHER_DATE!r}) -> {actual} (expected {expected})")
        except tally_client.DuplicateCheckError as exc:
            print(f"[DUPLICATE_CHECK_FAILED] {voucher_no!r}: {exc}", file=sys.stderr)
            exit_code = 1
        except tally_client.TallyConnectionError as exc:
            print(f"[CONNECTION_ERROR] {voucher_no!r}: {exc}", file=sys.stderr)
            exit_code = 1
    return exit_code


if __name__ == "__main__":
    raise SystemExit(main())
