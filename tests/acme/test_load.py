"""The load of one day into the raw tables, and the replay of rows from the dead-letter queue."""

import json
from pathlib import Path

import duckdb
import pytest

from acme_ingestion import load, replay
from acme_ingestion.contracts import CONTRACTS
from acme_ingestion.extract import write_day

DS = "2026-01-02"
GOOD = {"id": "inv_1", "updated_at": "2026-01-02T10:00:00+00:00", "customer_id": "cus_1"}
GOOD |= {"amount": 100, "currency": "USD"}
OLD_ERROR = {"_error": "amount: expected int, got str"}


@pytest.fixture
def landing(tmp_path: Path) -> Path:
    for source, entity in CONTRACTS:
        write_day(tmp_path / "landing", source, entity, DS, [], [])
        path = tmp_path / "landing" / "_received" / source / entity / f"ds={DS}.json"
        path.parent.mkdir(parents=True)
        path.write_text('{"received": 0}')
    return tmp_path / "landing"


def run_load(landing: Path) -> None:
    args = ["--ds", DS, "--landing", str(landing), "--warehouse", str(landing / "test.duckdb")]
    assert load.main(args) == 0


def run_replay(landing: Path) -> None:
    args = ["--source", "billing", "--entity", "invoices", "--ds", DS, "--landing", str(landing)]
    assert replay.main(args) == 0


def invoices(landing: Path, good: list[dict], bad: list[dict]) -> None:
    write_day(landing, "billing", "invoices", DS, good, bad)


def query(landing: Path, statement: str) -> list[tuple]:
    with duckdb.connect(landing / "test.duckdb") as con:
        return con.execute(statement).fetchall()


def test_dlq_rows_keep_the_error_and_the_original_row(landing: Path) -> None:
    bad = GOOD | {"amount": "100"}
    invoices(landing, [], [bad | OLD_ERROR])
    run_load(landing)
    [(source, entity, ds, error, record)] = query(
        landing, "select source, entity, ds::varchar, error, record from raw._dlq"
    )
    assert (source, entity, ds, error) == ("billing", "invoices", DS, OLD_ERROR["_error"])
    assert json.loads(record) == bad


def test_a_second_load_of_a_day_replaces_the_first(landing: Path) -> None:
    invoices(landing, [GOOD], [GOOD | OLD_ERROR])
    run_load(landing)
    invoices(landing, [GOOD | {"id": "inv_2"}], [])
    run_load(landing)
    assert query(landing, "select id from raw.billing__invoices") == [("inv_2",)]
    assert query(landing, "select count(*) from raw._dlq") == [(0,)]
    assert query(landing, "select count(*) from raw._received") == [(3,)]


def test_a_new_field_becomes_a_new_column(landing: Path) -> None:
    invoices(landing, [GOOD], [])
    run_load(landing)
    # The name comes from outside, so it must stay a name and never turn into SQL.
    odd = 'x" int); drop table raw._dlq; --'
    invoices(landing, [GOOD | {"tax": None, odd: 5}, GOOD | {"id": "inv_2", "tax": 7}], [])
    run_load(landing)
    quoted = odd.replace('"', '""')
    rows = query(landing, f'select id, tax, "{quoted}" from raw.billing__invoices order by id')
    assert rows == [("inv_1", None, 5), ("inv_2", 7, None)]
    assert query(landing, "select count(*) from raw._dlq") == [(0,)]


@pytest.mark.parametrize(
    "change, error",
    [
        ({"tax_amount": 10.5}, "tax_amount: the column is bigint, got double"),
        ({"tax_amount": "10"}, "tax_amount: the column is bigint, got varchar"),
        ({"currency": 978}, "currency: the column is varchar, got bigint"),
    ],
    ids=["would be rounded", "would be converted", "a contract field"],
)
def test_a_value_of_another_type_is_refused(landing: Path, change: dict, error: str) -> None:
    """DuckDB would convert it without a word: 10.5 to 10, or the number 978 to the text '978'."""
    invoices(landing, [GOOD | {"tax_amount": 10}], [])
    run_load(landing)
    invoices(landing, [GOOD | {"tax_amount": 10} | change], [])
    with pytest.raises(ValueError, match=error):
        run_load(landing)


def test_a_whole_number_fits_a_column_of_decimals(landing: Path) -> None:
    for rate in (10.5, 10):
        invoices(landing, [GOOD | {"rate": rate}], [])
        run_load(landing)
    assert query(landing, "select rate from raw.billing__invoices") == [(10.0,)]


@pytest.mark.parametrize("rates", [(10, 10.5), (10.5, 10)], ids=["whole first", "decimal first"])
def test_the_order_of_the_rows_does_not_choose_the_type(landing: Path, rates: tuple) -> None:
    invoices(landing, [GOOD | {"id": f"inv_{i}", "rate": rate} for i, rate in enumerate(rates)], [])
    run_load(landing)
    assert query(landing, "select rate from raw.billing__invoices order by id") == [(rate,) for rate in rates]


def test_a_column_name_in_another_case_is_the_same_column(landing: Path) -> None:
    for name in ("note", "Note"):
        invoices(landing, [GOOD | {name: name}], [])
        run_load(landing)
    assert query(landing, "select note from raw.billing__invoices") == [("Note",)]


def test_a_failed_load_changes_nothing(landing: Path) -> None:
    invoices(landing, [GOOD], [])
    run_load(landing)
    invoices(landing, [], [])
    (landing / "_received" / "crm" / "accounts" / f"ds={DS}.json").unlink()
    with pytest.raises(FileNotFoundError):
        run_load(landing)
    assert query(landing, "select id from raw.billing__invoices") == [("inv_1",)]


def test_replay_moves_valid_rows_out_of_the_dlq(landing: Path, read_jsonl) -> None:
    fixed = GOOD | {"id": "inv_2"}  # the contract accepts it now
    still_bad = GOOD | {"id": "inv_3", "amount": "100"}
    invoices(landing, [GOOD], [fixed | {"_error": "an old reason"}, still_bad | OLD_ERROR])
    day = f"billing/invoices/ds={DS}/data.jsonl"
    for _ in range(2):  # a second replay changes nothing
        run_replay(landing)
        assert read_jsonl(landing / day) == [GOOD, fixed]
        assert read_jsonl(landing / "_dlq" / day) == [still_bad | OLD_ERROR]


def test_replay_after_a_crash_does_not_duplicate(landing: Path, read_jsonl) -> None:
    """A crash between the two files leaves a row in both. The next replay must not land it twice."""
    invoices(landing, [GOOD], [GOOD | OLD_ERROR])
    run_replay(landing)
    assert read_jsonl(landing / f"billing/invoices/ds={DS}/data.jsonl") == [GOOD]
