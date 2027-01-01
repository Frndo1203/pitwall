import json
from datetime import date
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from pitwall_lab.generator import simulate
from pitwall_lab.incident import run_clean_days
from pitwall_lab.mock_api import create_app

START = date(2026, 1, 1)


@pytest.fixture(scope="session")
def clean_lab(tmp_path_factory) -> Path:
    """Six clean days of an incident with seed 7, once. Each test changes its own copy."""
    lab = tmp_path_factory.mktemp("incident") / "lab"
    run_clean_days(lab, seed=7)
    return lab


@pytest.fixture
def sources(tmp_path: Path) -> Path:
    """Eight simulated days, and the tokens that the source systems accept."""
    data_dir = tmp_path / "source_systems"
    simulate(42, 8, START).write(data_dir)
    (data_dir / "config").mkdir()
    tokens = {"billing": "billing-token", "crm": "crm-token"}
    (data_dir / "config" / "tokens.json").write_text(json.dumps(tokens))
    return data_dir


@pytest.fixture
def billing(sources: Path) -> TestClient:
    return TestClient(create_app(sources), headers={"Authorization": "Bearer billing-token"})


@pytest.fixture
def change_field(sources: Path):
    """Makes the billing API send a field in another type, from one day on."""

    def change(entity: str, field: str, new_type: str, effective_from: str) -> None:
        entry = {"source": "billing", "entity": entity, "field": field}
        entry |= {"type": new_type, "effective_from": effective_from}
        path = sources / "config" / "source_behavior.json"
        path.write_text(json.dumps({"field_types": [entry]}))

    return change


@pytest.fixture
def read_jsonl():
    return lambda path: [json.loads(line) for line in path.read_text().splitlines()]
