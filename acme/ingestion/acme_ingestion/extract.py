"""Lands one day of one entity. Rows that break the contract go to the dead-letter queue (DLQ)."""

import argparse
import json
import logging
import sys
from datetime import date
from pathlib import Path
from typing import Any

import httpx2

from acme_ingestion.contracts import CONTRACTS, apply_contract
from acme_ingestion.http_client import fetch_day, open_client

log = logging.getLogger("acme.extract")


def main(argv: list[str] | None = None, client: httpx2.Client | None = None) -> int:
    parser = argparse.ArgumentParser(prog="acme_ingestion.extract")
    parser.add_argument("--source", required=True)
    parser.add_argument("--entity", required=True)
    parser.add_argument("--ds", required=True, type=date.fromisoformat, help="the day, YYYY-MM-DD")
    parser.add_argument("--landing", required=True, type=Path)
    args = parser.parse_args(argv)
    if (args.source, args.entity) not in CONTRACTS:
        parser.error(f"no contract for {args.source}/{args.entity}")

    client = client or open_client(args.source)
    rows = fetch_day(client, args.source, args.entity, args.ds, args.landing)
    good, bad = apply_contract(args.source, args.entity, rows)
    write_day(args.landing, args.source, args.entity, args.ds, good, bad)
    log.info("%s/%s ds=%s extracted=%d dlq=%d", args.source, args.entity, args.ds, len(rows), len(bad))
    return 0


def write_day(
    landing: Path, source: str, entity: str, ds: date, good: list[dict], bad: list[dict]
) -> None:
    """Both files are always rewritten, so a second run of a day replaces the first one."""
    day = Path(source, entity, f"ds={ds}")
    _write(landing / day, good)
    _write(landing / "_dlq" / day, bad)


def _write(folder: Path, rows: list[dict[str, Any]]) -> None:
    folder.mkdir(parents=True, exist_ok=True)
    lines = "".join(json.dumps(row, sort_keys=True) + "\n" for row in rows)
    (folder / "data.jsonl").write_text(lines, encoding="utf-8")


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s %(message)s")
    logging.getLogger("httpx2").setLevel(logging.WARNING)  # one line per page is too much
    sys.exit(main())
