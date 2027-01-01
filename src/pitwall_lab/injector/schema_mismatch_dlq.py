"""The source starts sending a contract field in another type."""

import json
from datetime import date
from pathlib import Path

import duckdb


def apply(work_dir: Path, params: dict[str, str], ds: date) -> None:
    change = {name: params[name] for name in ("source", "entity", "field")}
    change |= {"type": params["new_type"], "effective_from": str(ds)}
    path = work_dir / "source_systems" / "config" / "source_behavior.json"
    path.write_text(json.dumps({"field_types": [change]}))


def expected_failure(params: dict[str, str]) -> set[str]:
    return {"assert_invoices_complete"}


def took_effect(work_dir: Path, params: dict[str, str], ds: date) -> bool:
    """The day's queue holds rows that were refused because of this field."""
    query = "select error from raw._dlq where source = ? and entity = ? and ds = ?"
    with duckdb.connect(work_dir / "warehouse.duckdb", read_only=True) as con:
        errors = con.execute(query, [params["source"], params["entity"], ds]).fetchall()
    return any(error.startswith(f"{params['field']}:") for (error,) in errors)
