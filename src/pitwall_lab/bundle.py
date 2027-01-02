"""Freezes what an on-call engineer could look at after a failure, in the layout of the catalog header.

The same incident always gives the same bytes: everything that changes from run to run (times,
durations, run ids, folders, ports) is removed.
"""

import hashlib
import json
import re
import sys
from datetime import date
from pathlib import Path
from typing import Any

import duckdb

from pitwall.git import git
from pitwall_lab.incident import FaultSpec
from pitwall_lab.label import FaultTemplate, make_label

DLQ_ROWS = 50
PREVIOUS_DAY_ROWS = 10  # per table

NOISE = [
    (re.compile(r"\x1b\[[0-9;]*m"), ""),  # colours
    (re.compile(r"^\d\d:\d\d:\d\d  ?", re.MULTILINE), ""),
    (re.compile(r"^<frozen runpy>.*\n", re.MULTILINE), ""),
    (re.compile(r"^Unable to do partial parsing.*\n", re.MULTILINE), ""),  # depends on the folder
    (re.compile(r"\d+ hours \d+ minutes and \d+\.\d+ seconds \(\d+\.\d+s\)"), "<time>"),
    (re.compile(r"\bin \d+\.\d+s\b"), "in <time>"),
    (re.compile(r"http://127\.0\.0\.1:\d+"), "http://source-api"),
]
# Parts of dbt's files that describe the run or the computer, not the pipeline.
RUN_KEYS = {"created_at", "generated_at", "invocation_id", "invocation_started_at", "user_id", "run_started_at"}
RUN_KEYS |= {"timing", "thread_id", "execution_time", "elapsed_time", "args", "env"}
RUN_KEYS |= {"extra_ctes", "extra_ctes_injected"}  # dbt's own notes while it compiles


def save_incident(spec: FaultSpec, template: FaultTemplate, work_dir: Path, out_dir: Path) -> None:
    """Writes `bundle/`, which the agents read, and `label.json` next to it, which they never see."""
    label = make_label(template, spec.params, spec.seed, spec.split)
    snapshot(work_dir, out_dir / "bundle")
    (out_dir / "label.json").write_text(label.to_json())


def snapshot(work_dir: Path, bundle_dir: Path) -> None:
    """The evidence of the last day that ran."""
    bundle_dir.mkdir(parents=True)  # fails if it exists: a frozen bundle never changes
    ds = max(path.name for path in (work_dir / "logs").iterdir() if path.is_dir())

    def write(name: str, text: str) -> None:
        path = bundle_dir / name
        path.parent.mkdir(exist_ok=True, parents=True)
        path.write_text(_clean(text, work_dir), encoding="utf-8", newline="\n")

    for log in (work_dir / "logs" / ds).glob("*.log"):
        write(f"airflow/logs/{log.name}", log.read_text(encoding="utf-8", errors="replace"))

    for name, keys in (
        ("manifest.json", ("metadata", "nodes", "sources", "parent_map", "child_map")),
        ("run_results.json", ("metadata", "results")),
    ):
        path = work_dir / "dbt_target" / name
        if (work_dir / "logs" / ds / "dbt_build.log").exists() and path.exists():  # else, of an older day
            content = json.loads(path.read_text(encoding="utf-8"))
            write(f"dbt/{name}", _json(_without_run({key: content[key] for key in keys})))

    with duckdb.connect(work_dir / "warehouse.duckdb", read_only=True) as con:
        tables = _columns(con)
        write("warehouse/information_schema.json", _json(tables))
        write("warehouse/table_counts.json", _json(_counts(con, tables, ds)))
        write("warehouse/dlq_samples.jsonl", _jsonl(_dlq(con, ds)))
        write("warehouse/previous_day_samples.jsonl", _jsonl(_previous_day(con, tables, ds)))

    history = ["--no-color", "--abbrev=7", "--date=short", "--format=%h %an %ad %s", "--name-status"]
    write("git/acme.log", git(work_dir / "acme", "log", *history))


def bundle_hash(bundle_dir: Path) -> str:
    digest = hashlib.sha256()
    for path in sorted(path for path in bundle_dir.rglob("*") if path.is_file()):
        for part in (path.relative_to(bundle_dir).as_posix().encode(), path.read_bytes()):
            digest.update(len(part).to_bytes(8) + part)
    return digest.hexdigest()


def _clean(text: str, work_dir: Path) -> str:
    # The longer path first, because it can contain the other: /private/var/lab and /var/lab.
    for folder in sorted({str(work_dir.resolve()), str(work_dir.absolute())}, key=len, reverse=True):
        text = text.replace(folder, "/srv/acme")
    for folder in (sys.prefix, sys.base_prefix):  # in the traceback of a failed task
        text = text.replace(folder, "/usr")
    for pattern, replacement in NOISE:
        text = pattern.sub(replacement, text)
    return text


def _without_run(value: Any) -> Any:
    if isinstance(value, dict):
        return {key: item if key == "columns" else _without_run(item) for key, item in value.items() if key not in RUN_KEYS}
    if isinstance(value, list):
        return [_without_run(item) for item in value]
    return value


def _columns(con: duckdb.DuckDBPyConnection) -> dict[str, dict[str, str]]:
    rows = con.execute(
        """select table_schema || '.' || table_name, column_name, data_type
           from information_schema.columns where table_schema in ('raw', 'analytics')
           order by 1, ordinal_position"""
    ).fetchall()
    tables: dict[str, dict[str, str]] = {}
    for table, column, kind in rows:
        tables.setdefault(table, {})[column] = kind
    return tables


def _counts(con: duckdb.DuckDBPyConnection, tables: dict[str, Any], ds: str) -> dict[str, int]:
    """Rows per table and day, one per line. A day without rows is a 0, not a missing line."""
    counts = {}
    for table in tables:
        if table == "raw._received":
            continue  # its rows are counts themselves
        rows = con.execute(
            f"""select d.ds, count(t.ds) from (select ds from raw._received union select ?::date) d
                left join {table} t using (ds) group by d.ds order by d.ds""",
            [ds],
        ).fetchall()
        counts |= {f"{table} {day}": count for day, count in rows}
    return counts


def _dlq(con: duckdb.DuckDBPyConnection, ds: str) -> list[dict[str, Any]]:
    rows = con.execute(
        f"""select source, entity, error, record from raw._dlq where ds = ?
            order by source, entity, record limit {DLQ_ROWS}""",
        [ds],
    ).fetchall()
    return [
        {"source": source, "entity": entity, "error": error, "record": json.loads(record)}
        for source, entity, error, record in rows
    ]


def _previous_day(con: duckdb.DuckDBPyConnection, tables: dict[str, Any], ds: str) -> list[dict[str, Any]]:
    samples = []
    for table in tables:
        if not table.startswith("raw.") or table.startswith("raw._"):
            continue
        rows = con.execute(
            f"""select * exclude (ds) from {table}
                where ds = (select max(ds) from raw._received where ds < ?)
                order by id limit {PREVIOUS_DAY_ROWS}""",
            [ds],
        )
        names = [column[0] for column in rows.description]
        samples += [{"table": table, "record": dict(zip(names, row, strict=True))} for row in rows.fetchall()]
    return samples


def _json(value: Any) -> str:
    return json.dumps(value, indent=2, sort_keys=True, ensure_ascii=False) + "\n"


def _jsonl(rows: list[dict[str, Any]]) -> str:
    return "".join(json.dumps(row, ensure_ascii=False) + "\n" for row in rows)
