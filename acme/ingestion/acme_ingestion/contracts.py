"""The fields Acme depends on, and their types. Other fields pass through unchecked."""

from typing import Any

CONTRACTS: dict[tuple[str, str], dict[str, type]] = {
    ("billing", "invoices"): {
        "id": str,
        "updated_at": str,
        "customer_id": str,
        "amount": int,  # cents
        "currency": str,
    },
    ("billing", "customers"): {"id": str, "updated_at": str, "crm_account_id": str},
    ("crm", "accounts"): {"id": str, "updated_at": str},
}


def find_error(source: str, entity: str, row: dict[str, Any]) -> str | None:
    """Describes the first broken field of a row, or returns None if the row is good."""
    for field, expected in CONTRACTS[source, entity].items():
        if field not in row:
            return f"{field}: missing"
        found = type(row[field])  # not isinstance: True is also an int
        if found is not expected:
            return f"{field}: expected {expected.__name__}, got {found.__name__}"
    return None
