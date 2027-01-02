"""The hidden check: a green gate is not proof. Only the harness runs this, and no agent sees the result."""

import json
from collections import Counter
from datetime import timedelta
from pathlib import Path

from pitwall_lab.incident import FAILURE_DAY, run_clean_days
from pitwall_lab.pipeline import ACME, run_day
from pitwall_lab.sandbox import ACME_IMAGE, copy_command, run_container


def run_reference(seed: int, work_dir: Path) -> None:
    """The same days, as if nothing had ever broken."""
    run_clean_days(work_dir, seed)
    for ds in (FAILURE_DAY, FAILURE_DAY + timedelta(days=1)):
        if not run_day(work_dir, ds).ok:
            raise RuntimeError(f"the reference run is red on {ds}")


def tables_match(work_dir: Path, reference_dir: Path) -> bool:
    """True if every final table has the same columns, types and rows. Each folder holds a `warehouse.duckdb`."""
    return _final_tables(work_dir) == _final_tables(reference_dir)


def _final_tables(folder: Path) -> dict[str, tuple[dict[str, str], Counter[str]]]:
    command = copy_command("/tmp/copy.duckdb", ACME / "dbt")
    code, output = run_container(ACME_IMAGE, command, {folder.resolve(): "/srv/warehouse:ro"})
    if code:
        raise RuntimeError(f"cannot read the tables of {folder}: {output[-300:]}")
    content = json.loads(output)
    return {
        name: (content["types"][name], Counter(json.dumps(row, sort_keys=True) for row in rows))
        for name, rows in content["rows"].items()
        if name.startswith("analytics.")
    }
