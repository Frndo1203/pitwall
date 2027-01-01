"""Loads one landed day into the raw tables of the warehouse. A second load of a day replaces it."""

import argparse
import json
import logging
import sys
from datetime import date
from pathlib import Path
from typing import Any

import duckdb

from acme_ingestion.contracts import CONTRACTS

log = logging.getLogger("acme.load")

COLUMN_TYPES = {str: "varchar", int: "bigint", float: "double", bool: "boolean"}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="acme_ingestion.load")
    parser.add_argument("--ds", required=True, type=date.fromisoformat, help="the day, YYYY-MM-DD")
    parser.add_argument("--landing", required=True, type=Path)
    parser.add_argument("--warehouse", required=True, type=Path)
    args = parser.parse_args(argv)

    with duckdb.connect(args.warehouse) as con:
        con.begin()  # all tables or none; leaving without a commit undoes the load
        con.execute("create schema if not exists raw")
        con.execute(
            "create table if not exists raw._dlq"
            " (source varchar, entity varchar, ds date, error varchar, record varchar)"
        )
        con.execute(
            "create table if not exists raw._received"
            " (source varchar, entity varchar, ds date, received bigint)"
        )
        con.execute("delete from raw._dlq where ds = ?", [args.ds])
        con.execute("delete from raw._received where ds = ?", [args.ds])
        for source, entity in CONTRACTS:
            _load_entity(con, args.landing, source, entity, args.ds)
        con.commit()
    return 0


def _load_entity(
    con: duckdb.DuckDBPyConnection, landing: Path, source: str, entity: str, ds: date
) -> None:
    day = Path(source, entity, f"ds={ds}")
    rows = read_rows(landing / day)
    bad = read_rows(landing / "_dlq" / day)
    received = json.loads((landing / "_received" / f"{day}.json").read_text())["received"]

    table = f"raw.{source}__{entity}"
    columns = _columns(source, entity, rows)
    con.execute(f"create table if not exists {table} (ds date)")
    for name, kind in columns.items():
        con.execute(f"alter table {table} add column if not exists {_quote(name)} {kind}")
    _check_types(con, table, rows)
    con.execute(f"delete from {table} where ds = ?", [ds])
    if rows:
        names = ", ".join(["ds", *map(_quote, columns)])
        marks = ", ".join("?" * (len(columns) + 1))
        values = [[ds, *(row.get(name) for name in columns)] for row in rows]
        con.executemany(f"insert into {table} ({names}) values ({marks})", values)

    for row in bad:
        error = row.pop("_error")
        con.execute("insert into raw._dlq values (?, ?, ?, ?, ?)", [source, entity, ds, error, json.dumps(row)])
    con.execute("insert into raw._received values (?, ?, ?, ?)", [source, entity, ds, received])
    log.info("%s ds=%s loaded=%d dlq=%d received=%d", table, ds, len(rows), len(bad), received)


def read_rows(folder: Path) -> list[dict[str, Any]]:
    return [json.loads(line) for line in (folder / "data.jsonl").read_text(encoding="utf-8").splitlines()]


def _columns(source: str, entity: str, rows: list[dict[str, Any]]) -> dict[str, str]:
    """The contract's fields, then any other field the source sent, with the type of its values."""
    contract = {name: COLUMN_TYPES[kind] for name, kind in CONTRACTS[source, entity].items()}
    columns = dict(contract)
    for row in rows:
        for name, value in row.items():
            if value is None or name in contract:
                continue
            kind = COLUMN_TYPES[type(value)]
            if columns.setdefault(name, kind) == "bigint" and kind == "double":
                columns[name] = kind  # whole numbers fit in a column of decimals
    return columns


def _check_types(con: duckdb.DuckDBPyConnection, table: str, rows: list[dict[str, Any]]) -> None:
    """DuckDB converts on insert without a warning, for example 10.5 to 10 in a bigint column."""
    # A name in another case is the same column for DuckDB.
    types = {name.lower(): kind.lower() for name, kind, *_ in con.execute(f"describe {table}").fetchall()}
    for row in rows:
        for name, value in row.items():
            if value is None:
                continue
            kind, column = COLUMN_TYPES[type(value)], types[name.lower()]
            if kind != column and (kind, column) != ("bigint", "double"):
                raise ValueError(f"{table}.{name}: the column is {column}, got {kind}")


def _quote(name: str) -> str:
    return '"' + name.replace('"', '""') + '"'


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s %(message)s")
    sys.exit(main())
