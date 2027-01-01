"""What the rest of the lab relies on: same seed, same bytes, and data that makes sense."""

import hashlib
import json
from datetime import date, datetime, timedelta
from pathlib import Path

import pytest

from pitwall_lab.generator import simulate

START = date(2026, 1, 1)
ENTITIES = {("billing", "invoices"), ("billing", "customers"), ("crm", "accounts")}


def files(root: Path) -> dict[str, bytes]:
    return {str(p.relative_to(root)): p.read_bytes() for p in root.rglob("*") if p.is_file()}


def rows(seed: int, source: str, entity: str) -> list[dict]:
    days = simulate(seed, 7, START).days
    return [row for day in days.values() for row in day[source, entity]]


def test_same_seed_identical_files(tmp_path: Path) -> None:
    simulate(42, 7, START).write(tmp_path / "a")
    simulate(42, 7, START).write(tmp_path / "b")
    assert files(tmp_path / "a") == files(tmp_path / "b")


def test_output_of_one_seed_is_pinned(tmp_path: Path) -> None:
    """Two runs in one process can agree by luck. A saved hash also covers other processes.

    Changing the generator on purpose changes this hash, and every saved incident with it.
    """
    simulate(42, 7, START).write(tmp_path)
    digest = hashlib.sha256()
    for name, content in sorted(files(tmp_path).items()):
        digest.update(name.encode() + content)
    assert digest.hexdigest() == "18211d7989a199461a498cce9f091c00bb3c883e19396c6ce9ddf08f565fbfc3"


def test_files_hold_exactly_the_simulated_rows(tmp_path: Path) -> None:
    state = simulate(42, 7, START)
    state.write(tmp_path)
    for day, entities in state.days.items():
        for (source, entity), records in entities.items():
            text = (tmp_path / "sources" / source / entity / f"{day}.jsonl").read_text()
            assert [json.loads(line) for line in text.splitlines()] == records


def test_different_seed_differs(tmp_path: Path) -> None:
    simulate(42, 7, START).write(tmp_path / "a")
    simulate(43, 7, START).write(tmp_path / "b")
    a, b = files(tmp_path / "a"), files(tmp_path / "b")
    assert a.keys() == b.keys()
    assert all(a[name] != b[name] for name in a)


def test_one_file_per_entity_and_day(tmp_path: Path) -> None:
    simulate(42, 7, START).write(tmp_path)
    assert files(tmp_path).keys() == {
        f"sources/{source}/{entity}/{START + timedelta(days=n)}.jsonl"
        for source, entity in ENTITIES
        for n in range(7)
    }


def test_a_longer_run_keeps_the_earlier_days() -> None:
    """The gate needs one more day without changing the days that already ran."""
    short, long = simulate(42, 6, START).days, simulate(42, 7, START).days
    assert list(long.items())[:6] == list(short.items())


def test_write_refuses_to_mix_with_an_earlier_run(tmp_path: Path) -> None:
    simulate(42, 7, START).write(tmp_path)
    before = files(tmp_path)
    with pytest.raises(FileExistsError):
        simulate(43, 2, START).write(tmp_path)
    assert files(tmp_path) == before


@pytest.mark.parametrize("seed", range(20))
def test_every_customer_has_one_account(seed: int) -> None:
    linked = [customer["crm_account_id"] for customer in rows(seed, "billing", "customers")]
    accounts = [account["id"] for account in rows(seed, "crm", "accounts")]
    assert sorted(linked) == sorted(accounts)
    assert len(set(accounts)) == len(accounts)


@pytest.mark.parametrize("seed", range(20))
def test_an_account_exists_before_its_customer(seed: int) -> None:
    created = {account["id"]: account["updated_at"] for account in rows(seed, "crm", "accounts")}
    for customer in rows(seed, "billing", "customers"):
        assert created[customer["crm_account_id"]] < customer["updated_at"]


@pytest.mark.parametrize("seed", range(20))
def test_every_invoice_has_a_customer(seed: int) -> None:
    created = {c["id"]: c["updated_at"] for c in rows(seed, "billing", "customers")}
    for invoice in rows(seed, "billing", "invoices"):
        assert created[invoice["customer_id"]] < invoice["updated_at"]


@pytest.mark.parametrize("seed", range(20))
def test_every_day_has_invoices(seed: int) -> None:
    for day in simulate(seed, 7, START).days.values():
        assert 30 <= len(day["billing", "invoices"]) <= 50


@pytest.mark.parametrize("seed", range(20))
def test_every_row_is_in_the_file_of_its_own_day(seed: int) -> None:
    for day, entities in simulate(seed, 7, START).days.items():
        assert entities.keys() == ENTITIES
        for records in entities.values():
            times = [datetime.fromisoformat(record["updated_at"]) for record in records]
            assert {time.date() for time in times} <= {day}
            assert all(time.utcoffset() == timedelta(0) for time in times)
            assert times == sorted(times)


def test_fields_and_ids() -> None:
    fields = {
        ("billing", "invoices"): {"customer_id", "amount", "currency", "tax_amount"},
        ("billing", "customers"): {"company_name", "crm_account_id"},
        ("crm", "accounts"): {"industry"},
    }
    for (source, entity), expected in fields.items():
        records = rows(42, source, entity)
        assert all(record.keys() == expected | {"id", "updated_at"} for record in records)
        assert len({record["id"] for record in records}) == len(records)


def test_money_is_whole_cents() -> None:
    for invoice in rows(42, "billing", "invoices"):
        assert type(invoice["amount"]) is int and type(invoice["tax_amount"]) is int
        assert 4_900 <= invoice["amount"] <= 129_000
        assert invoice["tax_amount"] * 10 == invoice["amount"]


def test_invoices_vary() -> None:
    invoices = rows(42, "billing", "invoices")
    assert {invoice["currency"] for invoice in invoices} == {"USD", "EUR", "BRL"}
    assert len({invoice["customer_id"] for invoice in invoices}) > 20
    assert len({invoice["amount"] for invoice in invoices}) > 100
