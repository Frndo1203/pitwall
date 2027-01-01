"""Acme's ingestion on a normal day and on a day when billing changes the type of `amount`.

Run with `uv run python examples/ingest_two_days.py`. No AI, no network, no cost.
"""

import json
import sys
import tempfile
from datetime import date
from pathlib import Path

from fastapi.testclient import TestClient

from pitwall_lab.generator import simulate
from pitwall_lab.mock_api import create_app

sys.path.insert(0, str(Path(__file__).parents[1] / "acme" / "ingestion"))
from acme_ingestion.extract import main  # noqa: E402

CHANGE = {"source": "billing", "entity": "invoices", "field": "amount"}
CHANGE |= {"type": "string", "effective_from": "2026-01-08"}

with tempfile.TemporaryDirectory() as folder:
    data, landing = Path(folder, "source"), Path(folder, "landing")
    simulate(42, 8, date(2026, 1, 1)).write(data)
    (data / "config").mkdir()
    (data / "config" / "tokens.json").write_text('{"billing": "demo"}')
    (data / "config" / "source_behavior.json").write_text(json.dumps({"field_types": [CHANGE]}))
    billing = TestClient(create_app(data), headers={"Authorization": "Bearer demo"})

    for ds in ("2026-01-07", "2026-01-08"):
        args = ["--source", "billing", "--entity", "invoices", "--ds", ds]
        exit_code = main([*args, "--landing", str(landing)], billing)
        name = f"billing/invoices/ds={ds}"
        received = json.loads((landing / "_received" / f"{name}.json").read_text())["received"]
        good = (landing / name / "data.jsonl").read_text().splitlines()
        bad = (landing / "_dlq" / name / "data.jsonl").read_text().splitlines()
        print(f"{ds}: received={received} landed={len(good)} dlq={len(bad)} exit={exit_code}")
        row = json.loads((good or bad)[0])
        print(f"  first row: amount={row['amount']!r} error={row.get('_error')}")
