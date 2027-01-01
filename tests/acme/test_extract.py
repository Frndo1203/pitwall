"""Acme's ingestion of one day: good rows are landed, bad rows go to the DLQ, all are counted."""

import json
import logging
from pathlib import Path

import httpx2
import pytest

from acme_ingestion.contracts import find_error
from acme_ingestion.extract import main
from acme_ingestion.http_client import open_client

INVOICES = "billing/invoices/ds=2026-01-02"


@pytest.fixture
def run(billing, tmp_path: Path):
    def extract(ds: str = "2026-01-02", entity: str = "invoices") -> Path:
        landing = tmp_path / "landing"
        args = ["--source", "billing", "--entity", entity, "--ds", ds, "--landing", str(landing)]
        assert main(args, billing) == 0
        return landing

    return extract


@pytest.fixture
def source_rows(sources: Path, read_jsonl) -> list[dict]:
    return read_jsonl(sources / "sources/billing/invoices/2026-01-02.jsonl")


def files(root: Path) -> dict[str, bytes]:
    return {str(p.relative_to(root)): p.read_bytes() for p in root.rglob("*") if p.is_file()}


def test_normal_day_lands_every_row(run, source_rows, read_jsonl, caplog) -> None:
    caplog.set_level(logging.INFO)
    landing = run()
    assert read_jsonl(landing / INVOICES / "data.jsonl") == source_rows
    assert read_jsonl(landing / "_dlq" / INVOICES / "data.jsonl") == []
    assert f"extracted={len(source_rows)} dlq=0" in caplog.text


def test_contract_violation_goes_to_dlq_and_exits_zero(
    run, source_rows, change_field, read_jsonl, caplog
) -> None:
    caplog.set_level(logging.INFO)
    change_field("invoices", "amount", "string", "2026-01-02")
    landing = run()
    assert read_jsonl(landing / INVOICES / "data.jsonl") == []
    assert read_jsonl(landing / "_dlq" / INVOICES / "data.jsonl") == [
        row | {"amount": str(row["amount"]), "_error": "amount: expected int, got str"}
        for row in source_rows
    ]
    assert f"extracted={len(source_rows)} dlq={len(source_rows)}" in caplog.text


@pytest.mark.parametrize(
    "field, new_type, error",
    [
        ("currency", "integer", "currency: expected str, got int"),
        ("updated_at", "integer", "updated_at: expected str, got int"),
    ],
)
def test_other_contract_fields_are_checked(
    run, change_field, read_jsonl, field: str, new_type: str, error: str
) -> None:
    change_field("invoices", field, new_type, "2026-01-02")
    bad = read_jsonl(run() / "_dlq" / INVOICES / "data.jsonl")
    assert bad and {row["_error"] for row in bad} == {error}


@pytest.mark.parametrize(
    "table, field",
    [
        *((("billing", "invoices"), f) for f in ("id", "updated_at", "customer_id", "amount", "currency")),
        *((("billing", "customers"), f) for f in ("id", "updated_at", "crm_account_id")),
        *((("crm", "accounts"), f) for f in ("id", "updated_at")),
    ],
)
def test_every_contract_field_is_required(sources, read_jsonl, table: tuple[str, str], field: str) -> None:
    row = read_jsonl(sources / "sources" / "/".join(table) / "2026-01-02.jsonl")[0]
    assert find_error(*table, row) is None
    del row[field]
    assert find_error(*table, row) == f"{field}: missing"


def test_only_the_bad_rows_of_a_day_go_to_the_dlq(tmp_path: Path, read_jsonl) -> None:
    good = {"id": "inv_1", "updated_at": "2026-01-02T10:00:00+00:00", "customer_id": "cus_1"}
    good |= {"amount": 100, "currency": "USD"}
    missing = {name: value for name, value in good.items() if name != "currency"}
    page = {"data": [good, missing, good | {"amount": True}], "next_cursor": None}
    transport = httpx2.MockTransport(lambda request: httpx2.Response(200, json=page))
    args = ["--source", "billing", "--entity", "invoices", "--ds", "2026-01-02"]
    main([*args, "--landing", str(tmp_path)], httpx2.Client(transport=transport, base_url="http://x"))

    assert read_jsonl(tmp_path / INVOICES / "data.jsonl") == [good]
    errors = [row["_error"] for row in read_jsonl(tmp_path / "_dlq" / INVOICES / "data.jsonl")]
    assert errors == ["currency: missing", "amount: expected int, got bool"]


def test_received_count_includes_dlq_rows(run, sources, source_rows, change_field) -> None:
    change_field("invoices", "amount", "string", "2026-01-02")
    received = json.loads((run() / "_received" / f"{INVOICES}.json").read_text())
    assert received == {"received": len(source_rows)}
    served = json.loads((sources / "served_counts.json").read_text())
    assert served["billing/invoices"]["2026-01-02"] == received["received"]


def test_rerun_of_a_day_does_not_duplicate(run) -> None:
    first = files(run())
    assert files(run()) == first


def test_rerun_after_the_source_recovers_empties_the_dlq(
    run, sources, source_rows, change_field, read_jsonl
) -> None:
    change_field("invoices", "amount", "string", "2026-01-02")
    run()
    (sources / "config" / "source_behavior.json").unlink()
    landing = run()
    assert read_jsonl(landing / INVOICES / "data.jsonl") == source_rows
    assert read_jsonl(landing / "_dlq" / INVOICES / "data.jsonl") == []


def test_each_day_has_its_own_files(run) -> None:
    before = files(run("2026-01-02"))
    after = files(run("2026-01-03"))
    assert len(after) == 2 * len(before)
    assert before.items() <= after.items()


def test_a_failed_page_writes_nothing(tmp_path: Path) -> None:
    def answer(request: httpx2.Request) -> httpx2.Response:
        if "cursor" in request.url.params:
            return httpx2.Response(500)
        return httpx2.Response(200, json={"data": [{"id": "inv_1"}], "next_cursor": "next"})

    client = httpx2.Client(transport=httpx2.MockTransport(answer), base_url="http://x")
    args = ["--source", "billing", "--entity", "invoices", "--ds", "2026-01-02"]
    with pytest.raises(httpx2.HTTPStatusError):
        main([*args, "--landing", str(tmp_path)], client)
    assert files(tmp_path) == {}


def test_asks_for_exactly_one_utc_day(tmp_path: Path) -> None:
    asked = []

    def answer(request: httpx2.Request) -> httpx2.Response:
        asked.append(dict(request.url.params))
        return httpx2.Response(200, json={"data": [], "next_cursor": None})

    client = httpx2.Client(transport=httpx2.MockTransport(answer), base_url="http://x")
    args = ["--source", "billing", "--entity", "invoices", "--ds", "2026-01-31"]
    main([*args, "--landing", str(tmp_path)], client)
    assert asked == [
        {"updated_since": "2026-01-31T00:00:00+00:00", "updated_until": "2026-02-01T00:00:00+00:00"}
    ]


def test_client_takes_address_and_token_from_the_environment(monkeypatch) -> None:
    monkeypatch.setenv("ACME_BILLING_URL", "http://billing.test")
    monkeypatch.setenv("ACME_BILLING_TOKEN", "abc")
    with open_client("billing") as client:
        assert client.base_url == "http://billing.test"
        assert client.headers["Authorization"] == "Bearer abc"


def test_customers_land_the_same_way(run, sources, read_jsonl) -> None:
    landing = run(entity="customers")
    expected = read_jsonl(sources / "sources/billing/customers/2026-01-02.jsonl")
    assert read_jsonl(landing / "billing/customers/ds=2026-01-02/data.jsonl") == expected
