"""Reads one day of one entity from a source, and records how many rows arrived."""

import json
import os
from datetime import UTC, date, datetime, time, timedelta
from pathlib import Path
from typing import Any

import httpx2


def open_client(source: str) -> httpx2.Client:
    prefix = f"ACME_{source.upper()}"
    token = os.environ[f"{prefix}_TOKEN"]
    return httpx2.Client(
        base_url=os.environ[f"{prefix}_URL"], headers={"Authorization": f"Bearer {token}"}
    )


def fetch_day(
    client: httpx2.Client, source: str, entity: str, ds: date, landing: Path
) -> list[dict[str, Any]]:
    start = datetime.combine(ds, time(), tzinfo=UTC)
    params = {
        "updated_since": start.isoformat(),
        "updated_until": (start + timedelta(days=1)).isoformat(),
    }
    rows: list[dict[str, Any]] = []
    while True:
        response = client.get(f"/{source}/{entity}", params=params)
        response.raise_for_status()
        body = response.json()
        rows.extend(body["data"])
        if body["next_cursor"] is None:
            break
        params["cursor"] = body["next_cursor"]

    # Counted here, before any row is checked, so a row sent to the DLQ still counts as received.
    path = landing / "_received" / source / entity / f"ds={ds}.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"received": len(rows)}))
    return rows
