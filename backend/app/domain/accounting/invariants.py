import hashlib
import json
from typing import Any

from app.core.exceptions import UnbalancedJournalException


def validate_double_entry_balance(lines: list[dict[str, Any]]) -> tuple[int, int]:
    """
    Validates double-entry invariants:
    - At least 2 lines
    - Each line has strictly positive integer amount_fils (> 0) and direction in {DEBIT, CREDIT}
    - Sum of Debits == Sum of Credits (integer minor units / fils)
    """
    if len(lines) < 2:
        raise UnbalancedJournalException(
            debit_fils=0,
            credit_fils=0,
            message="Journal entry must contain at least 2 lines.",
        )

    total_debits = 0
    total_credits = 0

    for idx, line in enumerate(lines, start=1):
        raw_amt = line.get("amount_fils")
        if isinstance(raw_amt, bool) or not isinstance(raw_amt, int) or raw_amt <= 0:
            raise UnbalancedJournalException(
                debit_fils=total_debits,
                credit_fils=total_credits,
                message=f"Line {idx} amount_fils must be a positive integer.",
            )
        direction = str(line.get("direction", "")).upper()
        if direction == "DEBIT":
            total_debits += raw_amt
        elif direction == "CREDIT":
            total_credits += raw_amt
        else:
            raise ValueError(
                f"Invalid entry line direction: {direction}. Must be 'DEBIT' or 'CREDIT'."
            )

    if total_debits != total_credits or total_debits <= 0:
        raise UnbalancedJournalException(debit_fils=total_debits, credit_fils=total_credits)

    return total_debits, total_credits


def calculate_hash_chain(previous_hash: str | None, payload: dict[str, Any]) -> str:
    """
    Calculates deterministic SHA-256 hash for immutable audit logging and voucher integrity.
    Canonical JSON serialization guarantees consistent hashing across runs.
    """
    canonical_json = json.dumps(payload, sort_keys=True, separators=(",", ":"), default=str)
    content = f"{previous_hash or '0' * 64}:{canonical_json}"
    return hashlib.sha256(content.encode("utf-8")).hexdigest()
