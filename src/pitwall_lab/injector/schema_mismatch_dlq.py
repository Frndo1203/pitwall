"""The source starts sending a contract field in another type."""

import json
from datetime import date
from pathlib import Path


def apply(work_dir: Path, params: dict[str, str], ds: date) -> None:
    change = {name: params[name] for name in ("source", "entity", "field")}
    change |= {"type": params["new_type"], "effective_from": str(ds)}
    path = work_dir / "source_systems" / "config" / "source_behavior.json"
    path.write_text(json.dumps({"field_types": [change]}))


def expected_failure(params: dict[str, str]) -> set[str]:
    return {"assert_invoices_complete"}
