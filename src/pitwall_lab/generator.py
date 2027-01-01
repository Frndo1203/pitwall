"""Simulated days of Acme's business, as its billing and CRM systems would report them.

Everything comes from one `random.Random(seed)`, read in a fixed order, one day after the other.
So the same seed gives the same bytes, and a longer run starts with the same days as a shorter one.
"""

import json
from dataclasses import dataclass
from datetime import UTC, date, datetime, time, timedelta
from pathlib import Path
from random import Random
from typing import Any

Record = dict[str, Any]
Day = dict[tuple[str, str], list[Record]]  # (source, entity) -> records changed that day

FIRST_DAY_CUSTOMERS = 30
CURRENCIES = ["USD", "EUR", "BRL"]
INDUSTRIES = ["education", "health", "logistics", "retail", "software"]
NAME_STARTS = ["Amber", "Cobalt", "Juniper", "Maple", "Quartz", "Velvet"]
NAME_ENDS = ["Anchor", "Compass", "Garden", "Lantern", "Orchard", "Parcel"]


@dataclass(frozen=True)
class SourceState:
    days: dict[date, Day]

    def write(self, out_dir: Path) -> None:
        root = out_dir / "sources"
        root.mkdir(parents=True)  # fails if it exists: days of two runs must never mix
        for day, entities in self.days.items():
            for (source, entity), records in entities.items():
                folder = root / source / entity
                folder.mkdir(parents=True, exist_ok=True)
                lines = "".join(json.dumps(record, sort_keys=True) + "\n" for record in records)
                (folder / f"{day}.jsonl").write_text(lines, encoding="utf-8", newline="\n")


def simulate(seed: int, days: int, start: date) -> SourceState:
    rng = Random(seed)
    customer_ids: list[str] = []
    invoice_count = 0
    result: dict[date, Day] = {}
    for offset in range(days):
        day = start + timedelta(days=offset)
        accounts: list[Record] = []
        customers: list[Record] = []
        invoices: list[Record] = []

        # Sales creates the account, billing the customer, and only then come invoices. Each
        # has its own hours of the day, so no row points to something that does not exist yet.
        new_customers = FIRST_DAY_CUSTOMERS if offset == 0 else rng.randint(1, 3)
        account_times = _times(rng, day, new_customers, 0, 4)
        customer_times = _times(rng, day, new_customers, 4, 8)
        for account_time, customer_time in zip(account_times, customer_times, strict=True):
            number = len(customer_ids) + 1
            account_id, customer_id = f"acc_{number:05}", f"cus_{number:05}"
            customer_ids.append(customer_id)
            accounts.append(
                {"id": account_id, "updated_at": account_time, "industry": rng.choice(INDUSTRIES)}
            )
            customers.append(
                {
                    "id": customer_id,
                    "updated_at": customer_time,
                    "company_name": f"{rng.choice(NAME_STARTS)} {rng.choice(NAME_ENDS)}",
                    "crm_account_id": account_id,
                }
            )

        for invoice_time in _times(rng, day, rng.randint(30, 50), 8, 24):
            invoice_count += 1
            amount = rng.randrange(4_900, 129_001, 100)
            invoices.append(
                {
                    "id": f"inv_{invoice_count:06}",
                    "updated_at": invoice_time,
                    "customer_id": rng.choice(customer_ids),
                    "amount": amount,
                    "currency": rng.choice(CURRENCIES),
                    "tax_amount": amount // 10,
                }
            )

        result[day] = {
            ("crm", "accounts"): accounts,
            ("billing", "customers"): customers,
            ("billing", "invoices"): invoices,
        }
    return SourceState(result)


def _times(rng: Random, day: date, count: int, from_hour: int, to_hour: int) -> list[str]:
    """`count` moments of the day in order, in UTC, between two hours."""
    midnight = datetime.combine(day, time(), tzinfo=UTC)
    seconds = sorted(rng.randrange(from_hour * 3600, to_hour * 3600) for _ in range(count))
    return [(midnight + timedelta(seconds=s)).isoformat() for s in seconds]
