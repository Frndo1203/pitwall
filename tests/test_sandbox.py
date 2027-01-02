"""The parts of the sandbox that need no Docker: the comparison with the source, and what comes back from a run."""

import json
import os
from datetime import date
from pathlib import Path

import pytest

from pitwall.gate import Count
from pitwall_lab.pipeline import ENTITIES
from pitwall_lab.sandbox import _error_class, _read_plain_file, compare

DAY, BEFORE = "2026-01-08", "2026-01-07"


def invoice(number: int, day: str, **changes) -> dict:
    row = {"id": f"inv_{number}", "updated_at": f"{day}T09:00:00+00:00", "customer_id": "cus_1"}
    return row | {"amount": 12900, "currency": "USD", "tax_amount": 1290,
                  "company_name": "Amber", "crm_account_id": "acc_1", "industry": "retail"} | changes  # fmt: skip


def in_table(number: int, day: str, **changes) -> dict:
    return invoice(number, day, updated_at=f"{day}T09:00:00", ds=day) | changes


@pytest.fixture
def source(tmp_path: Path) -> Path:
    for source, entity in ENTITIES:
        folder = tmp_path / "sources" / source / entity
        folder.mkdir(parents=True)
        for day, numbers in ((BEFORE, [1]), (DAY, [2, 3]), ("2026-01-09", [4])):
            (folder / f"{day}.jsonl").write_text("".join(json.dumps(invoice(n, day)) + "\n" for n in numbers))
    return tmp_path


ROWS = [in_table(1, BEFORE), in_table(2, DAY), in_table(3, DAY)]
RECEIVED = [{"source": s, "entity": e, "ds": d, "received": n} for s, e in ENTITIES for d, n in ((BEFORE, 1), (DAY, 2))]


def tables(rows: list[dict] = ROWS, received: list[dict] = RECEIVED, **others: list[dict]) -> dict[str, list[dict]]:
    """The source of the fixture sends the same rows for every entity, so every table is right with the same ones."""
    final = {"fct_invoices": rows, "stg_invoices": ROWS, "stg_customers": ROWS, "stg_accounts": ROWS} | others
    return {"raw._received": received} | {f"analytics.{name}": content for name, content in final.items()}


def wrong(source: Path, *args, **others) -> list[Count]:
    counts = compare(tables(*args, **others), source, date.fromisoformat(DAY))
    return [count for count in counts if count.expected != count.found]


def test_equal_tables_match_and_the_day_comes_first(source: Path) -> None:
    assert wrong(source) == []
    assert compare(tables(), source, date.fromisoformat(DAY))[0] == Count(f"fct_invoices {DAY}", 2, 2)


COLUMNS = {
    "stg_invoices": ("id", "updated_at", "customer_id", "amount", "currency", "tax_amount"),
    "stg_customers": ("id", "updated_at", "company_name", "crm_account_id"),
    "stg_accounts": ("id", "updated_at", "industry"),
}


@pytest.mark.parametrize("table, field", [(table, field) for table, fields in COLUMNS.items() for field in fields])
def test_every_column_of_the_other_tables_counts(source: Path, table: str, field: str) -> None:
    assert wrong(source, **{table: [*ROWS[:2], ROWS[2] | {field: "WRONG"}]}) == [Count(f"{table} {DAY}", 2, 1)]


@pytest.mark.parametrize("table", COLUMNS)
def test_extra_and_old_rows_of_the_other_tables_count(source: Path, table: str) -> None:
    assert wrong(source, **{table: [*ROWS, ROWS[2]]}) == [Count(f"{table} {DAY}", 2, 3)]
    assert wrong(source, **{table: ROWS[1:]}) == [Count(f"{table} {BEFORE}", 1, 0)]
    assert wrong(source, **{table: [*ROWS, in_table(9, "2026-02-01")]}) == [Count(f"{table} on other days", 0, 1)]


def test_a_broken_row_is_missing_and_queued(source: Path) -> None:
    def wrong_without_inv_3(rows: list[dict], queue: list[dict]) -> list[str]:
        # In this fixture every table has the same rows, so the broken one has to be missing from each.
        content = tables(rows, stg_invoices=rows, stg_customers=rows, stg_accounts=rows) | {"raw._dlq": queue}
        counts = compare(content, source, date.fromisoformat(DAY), broken_id="inv_3")
        return [count.name for count in counts if count.expected != count.found]

    queued = [{"ds": DAY, "record": json.dumps({"id": "inv_3"})}]
    assert wrong_without_inv_3(ROWS[:2], queued) == []
    assert wrong_without_inv_3(ROWS[:2], []) == ["the broken row in the queue"]
    assert wrong_without_inv_3(ROWS[:2], [queued[0] | {"ds": BEFORE}]) == ["the broken row in the queue"]
    assert wrong_without_inv_3(ROWS, queued)[0] == f"fct_invoices {DAY}"


@pytest.mark.parametrize(
    "rows, expected",
    [
        (ROWS[:2], Count(f"fct_invoices {DAY}", 2, 1)),
        (ROWS[1:], Count(f"fct_invoices {BEFORE}", 1, 0)),
        ([*ROWS, ROWS[2]], Count(f"fct_invoices {DAY}", 2, 3)),
        ([*ROWS[:2], in_table(3, DAY, amount=0)], Count(f"fct_invoices {DAY}", 2, 1)),
        ([*ROWS[:2], in_table(3, DAY, amount="12900")], Count(f"fct_invoices {DAY}", 2, 1)),
        ([*ROWS[:2], in_table(3, DAY, amount=12900.0)], Count(f"fct_invoices {DAY}", 2, 1)),
        ([*ROWS[:2], in_table(3, DAY, updated_at=f"{DAY}T06:00:00")], Count(f"fct_invoices {DAY}", 2, 1)),
        ([*ROWS, in_table(9, "2026-02-01")], Count("fct_invoices on other days", 0, 1)),
        ([*ROWS, in_table(9, DAY) | {"ds": None}], Count("fct_invoices on other days", 0, 1)),
    ],
    ids=["lost", "lost on an old day", "twice", "wrong", "text", "decimal", "another hour", "future day", "no day"],
)
def test_every_difference_in_the_invoices_counts(source: Path, rows: list[dict], expected: Count) -> None:
    assert wrong(source, rows) == [expected]


def test_a_received_count_that_is_low_or_missing_counts(source: Path) -> None:
    low = [row | {"received": 1} if row["entity"] == "customers" else row for row in RECEIVED]
    assert wrong(source, received=low) == [Count(f"rows received billing/customers {DAY}", 2, 1)]
    assert len(wrong(source, received=[])) == 6
    assert len(wrong(source, received=[{"renamed": 1}])) == 6


def test_a_link_left_by_the_patch_is_not_followed(tmp_path: Path) -> None:
    (tmp_path / "secret").write_text("secret")
    (tmp_path / "link").symlink_to(tmp_path / "secret")
    os.mkfifo(tmp_path / "pipe")
    assert _read_plain_file(tmp_path / "secret") == "secret"
    for name in ("link", "pipe", "missing"):
        assert _read_plain_file(tmp_path / name) == ""


@pytest.mark.parametrize(
    "output, expected",
    [
        ("Traceback:\n  File x\nKeyError: 'inv_7 secret'\n", "KeyError"),
        ("Traceback:\njson.decoder.JSONDecodeError: x\nduckdb.duckdb.BinderException: y\n", "BinderException"),
        ("AssertionError\n", "AssertionError"),
        ("acme.Customer_cus_1_owes_900: x\n", None),  # a class that the patch made up
        ("all good\n", None),
    ],
)
def test_only_a_known_error_class_comes_back(output: str, expected: str | None) -> None:
    assert _error_class(output) == expected
