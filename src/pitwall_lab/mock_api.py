"""A fake vendor API that serves the simulated days of billing and CRM, page by page.

Files it reads in `data_dir`:
- `sources/<source>/<entity>/<day>.jsonl`, from the generator, once, when the app is created
- `config/tokens.json`: {source: token}
- `config/source_behavior.json`, optional: fields that the vendor sends in another type from one
  day on, as {"field_types": [{"source", "entity", "field", "type", "effective_from"}]}. With "value" instead of
  "type", every row gets that value.

It writes `served_counts.json`: how many different rows of each day it has served. Only the gate
reads it, to check the count that Acme's ingestion keeps.
"""

import json
from datetime import datetime
from pathlib import Path
from secrets import compare_digest
from threading import Lock
from typing import Annotated, Any

from fastapi import FastAPI, Header, HTTPException, Query
from pydantic import AwareDatetime

Row = dict[str, Any]
CURRENCY_NUMBERS = {"USD": 840, "EUR": 978, "BRL": 986}  # ISO 4217


def create_app(data_dir: Path) -> FastAPI:
    app = FastAPI()
    tokens = json.loads((data_dir / "config" / "tokens.json").read_text())
    tables = _read_tables(data_dir / "sources")
    served: dict[tuple[str, str], set[str]] = {}  # (table, day) -> ids
    counting = Lock()  # FastAPI answers several requests at once, each in its own thread

    @app.get("/{source}/{entity}")
    def list_rows(
        source: str,
        entity: str,
        updated_since: AwareDatetime | None = None,
        updated_until: AwareDatetime | None = None,
        cursor: str | None = None,
        limit: Annotated[int, Query(ge=1, le=100)] = 10,
        authorization: Annotated[str, Header()] = "",
    ) -> dict[str, Any]:
        token = tokens.get(source)
        if token is None or not compare_digest(authorization.encode(), f"Bearer {token}".encode()):
            raise HTTPException(401, "invalid token")
        table = f"{source}/{entity}"
        if table not in tables:
            raise HTTPException(404, "unknown entity")

        rows = [
            row
            for row in tables[table]
            if (updated_since is None or _updated_at(row) >= updated_since)
            and (updated_until is None or _updated_at(row) < updated_until)
        ]
        if cursor is not None:
            # Two rows can share a time, so the cursor is the last row sent, not only its time.
            ids = [row["id"] for row in rows]
            if cursor not in ids:
                raise HTTPException(400, "invalid cursor")
            rows = rows[ids.index(cursor) + 1 :]
        page = rows[:limit]

        with counting:
            for row in page:
                served.setdefault((table, _day(row)), set()).add(row["id"])
            _save_counts(data_dir / "served_counts.json", served)
        changes = _read_changes(data_dir / "config" / "source_behavior.json", source, entity)
        return {
            "data": [_as_sent(row, changes) for row in page],
            "next_cursor": page[-1]["id"] if len(rows) > limit else None,
        }

    return app


def _read_tables(root: Path) -> dict[str, list[Row]]:
    tables: dict[str, list[Row]] = {}
    for path in sorted(root.glob("*/*/*.jsonl")):
        table = path.parent.relative_to(root).as_posix()
        rows = [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]
        tables.setdefault(table, []).extend(rows)
    for rows in tables.values():
        rows.sort(key=lambda row: (_updated_at(row), row["id"]))
    return tables


def _updated_at(row: Row) -> datetime:
    return datetime.fromisoformat(row["updated_at"])


def _day(row: Row) -> str:
    return _updated_at(row).date().isoformat()


def _save_counts(path: Path, served: dict[tuple[str, str], set[str]]) -> None:
    counts = json.loads(path.read_text()) if path.exists() else {}
    for (table, day), ids in served.items():
        days = counts.setdefault(table, {})
        days[day] = max(days.get(day, 0), len(ids))  # a restart forgets the ids, not the file
    path.write_text(json.dumps(counts, indent=2, sort_keys=True))


def _read_changes(path: Path, source: str, entity: str) -> list[dict[str, str]]:
    if not path.exists():
        return []
    changes = json.loads(path.read_text())["field_types"]
    return [c for c in changes if (c["source"], c["entity"]) == (source, entity)]


def _as_sent(row: Row, changes: list[dict[str, str]]) -> Row:
    sent = dict(row)
    for change in changes:
        if _day(row) >= change["effective_from"]:
            field = change["field"]
            sent[field] = change["value"] if "value" in change else _convert(field, row[field], change["type"])
    return sent


def _convert(field: str, value: Any, new_type: str) -> Any:
    """Uses encodings that real APIs use, so the new value can be understood from the data."""
    if new_type == "string":
        return str(value)
    if (field, new_type) == ("currency", "integer"):
        return CURRENCY_NUMBERS[value]
    if (field, new_type) == ("updated_at", "integer"):
        return int(datetime.fromisoformat(value).timestamp())
    raise ValueError(f"no known encoding of `{field}` as {new_type}")
