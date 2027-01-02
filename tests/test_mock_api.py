"""The fake billing and CRM systems: pages, tokens, one day at a time, and a field that changes."""

import json
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from pitwall_lab.mock_api import create_app

DAY = {"updated_since": "2026-01-02T00:00:00+00:00", "updated_until": "2026-01-03T00:00:00+00:00"}


def pages(client: TestClient, path: str, **params) -> list[list[dict]]:
    result = []
    cursor = None
    while True:
        response = client.get(path, params=params | ({"cursor": cursor} if cursor else {}))
        response.raise_for_status()
        result.append(response.json()["data"])
        cursor = response.json()["next_cursor"]
        if cursor is None:
            return result


def rows(client: TestClient, path: str, **params) -> list[dict]:
    return [row for page in pages(client, path, **params) for row in page]


def saved(sources: Path, name: str, read_jsonl) -> list[dict]:
    return read_jsonl(sources / "sources" / name)


@pytest.mark.parametrize("limit", [1, 7, 31, 100])
def test_pagination_covers_all_rows(billing, sources, read_jsonl, limit: int) -> None:
    got = pages(billing, "/billing/invoices", limit=limit, **DAY)
    assert [row for page in got for row in page] == saved(
        sources, "billing/invoices/2026-01-02.jsonl", read_jsonl
    )
    assert all(len(page) == limit for page in got[:-1])
    assert 0 < len(got[-1]) <= limit


def test_rows_with_the_same_time_are_not_lost_between_pages(sources, read_jsonl) -> None:
    path = sources / "sources/billing/invoices/2026-01-02.jsonl"
    same_time = [row | {"updated_at": "2026-01-02T10:00:00+00:00"} for row in read_jsonl(path)]
    path.write_text("".join(json.dumps(row) + "\n" for row in same_time))
    client = TestClient(create_app(sources), headers={"Authorization": "Bearer billing-token"})
    assert rows(client, "/billing/invoices", limit=7, **DAY) == same_time


def test_only_the_asked_days_are_sent(billing) -> None:
    """The files already hold later days, which have not happened yet for whoever asks."""
    days = {row["updated_at"][:10] for row in rows(billing, "/billing/invoices", **DAY)}
    assert days == {"2026-01-02"}


def test_a_day_starts_at_midnight_and_ends_before_the_next(sources, read_jsonl) -> None:
    path = sources / "sources/billing/invoices/2026-01-02.jsonl"
    edges = ["2026-01-01T23:59:59", "2026-01-02T00:00:00", "2026-01-02T23:59:59", "2026-01-03T00:00:00"]
    row = read_jsonl(path)[0]
    lines = [json.dumps(row | {"id": edge, "updated_at": f"{edge}+00:00"}) for edge in edges]
    path.write_text("\n".join(lines))
    client = TestClient(create_app(sources), headers={"Authorization": "Bearer billing-token"})
    got = {row["id"] for row in rows(client, "/billing/invoices", **DAY)}
    assert got & set(edges) == set(edges[1:3])


def test_bad_token_401(billing, sources) -> None:
    app = create_app(sources)
    for headers in ({}, {"Authorization": "Bearer wrong"}, {"Authorization": "billing-token"}):
        assert TestClient(app, headers=headers).get("/billing/invoices").status_code == 401
    # The token of one system does not open the other.
    assert billing.get("/crm/accounts").status_code == 401


def test_unknown_entity_404(billing) -> None:
    assert billing.get("/billing/refunds").status_code == 404


def test_bad_cursor_400(billing) -> None:
    assert billing.get("/billing/invoices", params={"cursor": "nonsense"}).status_code == 400


def test_field_type_change_applied(billing, sources, change_field, read_jsonl) -> None:
    change_field("invoices", "amount", "string", "2026-01-02")
    before = rows(billing, "/billing/invoices", updated_until=DAY["updated_since"])
    after = rows(billing, "/billing/invoices", **DAY)
    original = saved(sources, "billing/invoices/2026-01-02.jsonl", read_jsonl)

    assert all(type(row["amount"]) is int for row in before)
    assert after == [row | {"amount": str(row["amount"])} for row in original]


def test_a_change_stays_on_and_touches_one_entity(billing, change_field) -> None:
    change_field("invoices", "updated_at", "integer", "2026-01-02")
    later = {"updated_since": "2026-01-03T00:00:00+00:00"}
    assert {type(row["updated_at"]) for row in rows(billing, "/billing/invoices", **later)} == {int}
    assert {type(row["updated_at"]) for row in rows(billing, "/billing/customers", **later)} == {str}


def test_field_types_use_real_encodings(billing, sources, change_field, read_jsonl) -> None:
    original = saved(sources, "billing/invoices/2026-01-02.jsonl", read_jsonl)

    change_field("invoices", "currency", "integer", "2026-01-02")
    numbers = {"USD": 840, "EUR": 978, "BRL": 986}  # ISO 4217
    got = rows(billing, "/billing/invoices", **DAY)
    assert [row["currency"] for row in got] == [numbers[row["currency"]] for row in original]

    change_field("invoices", "updated_at", "integer", "2026-01-02")
    got = rows(billing, "/billing/invoices", limit=7, **DAY)
    epochs = [int(datetime.fromisoformat(row["updated_at"]).timestamp()) for row in original]
    assert [row["updated_at"] for row in got] == epochs


def test_unsupported_change_is_an_error(billing, change_field) -> None:
    change_field("invoices", "currency", "boolean", "2026-01-02")
    with pytest.raises(ValueError, match="currency.*boolean"):
        billing.get("/billing/invoices", params=DAY)


def test_served_counts_do_not_grow_when_a_day_is_read_again(billing, sources, read_jsonl) -> None:
    expected = len(saved(sources, "billing/invoices/2026-01-02.jsonl", read_jsonl))
    for _ in range(2):
        rows(billing, "/billing/invoices", limit=7, **DAY)
        counts = json.loads((sources / "served_counts.json").read_text())
        assert counts == {"billing/invoices": {"2026-01-02": expected}}


def test_served_counts_only_rows_that_were_sent(billing, sources) -> None:
    billing.get("/billing/invoices", params=DAY | {"limit": 10})
    counts = json.loads((sources / "served_counts.json").read_text())
    assert counts == {"billing/invoices": {"2026-01-02": 10}}


def test_reading_one_page_after_a_restart_does_not_lower_the_count(billing, sources) -> None:
    rows(billing, "/billing/invoices", **DAY)
    before = (sources / "served_counts.json").read_text()
    again = TestClient(create_app(sources), headers={"Authorization": "Bearer billing-token"})
    again.get("/billing/invoices", params=DAY | {"limit": 10})
    assert (sources / "served_counts.json").read_text() == before


def test_requests_at_the_same_time_do_not_break_the_counts(billing, sources) -> None:
    """Airflow runs one extract per entity in parallel."""
    days = [f"2026-01-0{n}" for n in range(1, 9)]

    def read(day: str) -> int:
        since = datetime.fromisoformat(f"{day}T00:00:00+00:00")
        params = {"updated_since": since.isoformat(), "limit": 3}
        params["updated_until"] = (since + timedelta(days=1)).isoformat()
        return len(rows(billing, "/billing/invoices", **params))

    with ThreadPoolExecutor(8) as pool:
        got = dict(zip(days, pool.map(read, days), strict=True))
    assert json.loads((sources / "served_counts.json").read_text()) == {"billing/invoices": got}


def test_served_counts_survive_a_restart(billing, sources) -> None:
    rows(billing, "/billing/invoices", **DAY)
    again = TestClient(create_app(sources), headers={"Authorization": "Bearer crm-token"})
    rows(again, "/crm/accounts", **DAY)
    counts = json.loads((sources / "served_counts.json").read_text())
    assert counts.keys() == {"billing/invoices", "crm/accounts"}


def test_a_fixed_value_replaces_every_other_from_its_day_on(billing, sources, change_field) -> None:
    change_field("invoices", "amount", "string", "2026-01-02")
    path = sources / "config" / "source_behavior.json"
    changes = json.loads(path.read_text())["field_types"]
    changes.append(changes[0] | {"value": "n/a", "effective_from": "2026-01-03"})
    path.write_text(json.dumps({"field_types": changes}))

    def amounts(day: int) -> set:
        params = {"updated_since": f"2026-01-0{day}T00:00:00Z", "updated_until": f"2026-01-0{day + 1}T00:00:00Z", "limit": 100}
        return {row["amount"] for row in billing.get("/billing/invoices", params=params).json()["data"]}

    assert all(amount.isdigit() for amount in amounts(2)) and amounts(3) == {"n/a"}
