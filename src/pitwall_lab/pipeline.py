"""Runs Acme's day in the lab, with the same commands that the DAG will run.

A lab is one folder:
- `acme/`: a copy of Acme's code, so a patch never touches the original
- `source_systems/`: what the mock API reads
- `landing/`, `warehouse.duckdb`: what Acme writes
- `logs/<ds>/<task>.log`, `dbt_target/`: what a run leaves behind
"""

import json
import os
import shutil
import signal
import subprocess
import sys
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager, suppress
from dataclasses import dataclass
from datetime import date
from pathlib import Path
from threading import Thread
from time import sleep

import duckdb
import uvicorn

from pitwall_lab.generator import simulate
from pitwall_lab.mock_api import create_app

ACME = Path(__file__).parents[2] / "acme"
LEFTOVERS = ("__pycache__", ".DS_Store", ".venv", ".user.yml", "target", "logs")  # of a run by hand
TOKENS = {"billing": "billing-token", "crm": "crm-token"}
TASK_SECONDS = 120
ENTITIES = [("billing", "invoices"), ("billing", "customers"), ("crm", "accounts")]


@dataclass(frozen=True)
class DayResult:
    ok: bool
    failed: set[str]  # dbt models and checks, or the task that failed before dbt could run them


def create_lab(work_dir: Path, seed: int, days: int, start: date) -> None:
    shutil.copytree(ACME, work_dir / "acme", ignore=shutil.ignore_patterns(*LEFTOVERS))
    source_systems = work_dir / "source_systems"
    simulate(seed, days, start).write(source_systems)
    (source_systems / "config").mkdir()
    (source_systems / "config" / "tokens.json").write_text(json.dumps(TOKENS))


def run_day(work_dir: Path, ds: date) -> DayResult:
    failed = ingest(work_dir, ds) or build(work_dir, ds)
    return DayResult(ok=not failed, failed=failed)


def ingest(work_dir: Path, ds: date) -> set[str]:
    """Extracts every entity at the same time, then loads the day. Returns the tasks that failed."""

    def extract(table: tuple[str, str]) -> set[str]:
        source, entity = table
        args = ["--source", source, "--entity", entity, "--ds", str(ds), "--landing", "landing"]
        env = {f"ACME_{source.upper()}_URL": url, f"ACME_{source.upper()}_TOKEN": TOKENS[source]}
        return _run(work_dir, ds, f"extract_{source}_{entity}", ["acme_ingestion.extract", *args], env)

    with _source_api(work_dir / "source_systems") as url, ThreadPoolExecutor() as pool:
        failed = set().union(*pool.map(extract, ENTITIES))
    return failed or _load(work_dir, ds)


def replay(work_dir: Path, source: str, entity: str, ds: date) -> set[str]:
    """Lands the queued rows that the current contract accepts, and loads the day again."""
    args = ["--source", source, "--entity", entity, "--ds", str(ds), "--landing", "landing"]
    return _run(work_dir, ds, "replay", ["acme_ingestion.replay", *args]) or _load(work_dir, ds)


def build(work_dir: Path, ds: date) -> set[str]:
    """Runs dbt's models and checks. Returns the ones that failed."""
    results = work_dir / "dbt_target" / "run_results.json"
    results.unlink(missing_ok=True)  # dbt writes none when it cannot start
    args = ["build", "--project-dir", "acme/dbt", "--profiles-dir", "acme/dbt"]
    env = {
        "ACME_WAREHOUSE": str(work_dir.resolve() / "warehouse.duckdb"),
        "DBT_TARGET_PATH": str(work_dir.resolve() / "dbt_target"),
        "DBT_LOG_PATH": str(work_dir.resolve() / "logs"),
    }
    stopped = _run(work_dir, ds, "dbt_build", ["dbt.cli.main", *args], env)
    if not results.exists():
        return {"dbt_build"}
    return failed_nodes(results.read_text(), ACME / "dbt") or stopped


def failed_nodes(results: str, project: Path, folders: tuple[str, ...] = ("models", "tests")) -> set[str]:
    """The project's models and checks that failed in dbt's `run_results.json`, or are not in it."""
    # A unique_id is `<type>.<project>.<name>`.
    status = {node["unique_id"].split(".")[2]: node["status"] for node in json.loads(results)["results"]}
    failed = {name for name, result in status.items() if result in ("error", "fail", "warn")}
    # dbt still exits 0 when a model or a check is gone. The original says what has to run.
    expected = {path.stem for folder in folders for path in (project / folder).glob("*.sql")}
    return failed | (expected - status.keys())


def _load(work_dir: Path, ds: date) -> set[str]:
    args = ["--ds", str(ds), "--landing", "landing", "--warehouse", "warehouse.duckdb"]
    failed = _run(work_dir, ds, "load", ["acme_ingestion.load", *args])
    return failed or (set() if _is_loaded(work_dir, ds) else {"load"})


def _is_loaded(work_dir: Path, ds: date) -> bool:
    """The dbt check compares counts, so it says nothing about a day without them."""
    try:
        with duckdb.connect(work_dir / "warehouse.duckdb", read_only=True) as con:
            counted = con.execute("select source, entity from raw._received where ds = ?", [ds]).fetchall()
    except duckdb.Error:  # no warehouse or no table yet
        return False
    return set(counted) >= set(ENTITIES)


def _run(
    work_dir: Path, ds: date, task: str, module: list[str], env: dict[str, str] | None = None
) -> set[str]:
    """Runs one task and keeps its log. Returns the task's name if it failed."""
    log = work_dir / "logs" / str(ds) / f"{task}.log"
    log.parent.mkdir(parents=True, exist_ok=True)
    # Only these variables: Acme's code must not see the secrets of whoever runs the lab.
    clean_env = {
        "PATH": os.environ["PATH"],
        "PYTHONPATH": str(work_dir.resolve() / "acme" / "ingestion"),
        "PYTHONDONTWRITEBYTECODE": "1",
        "TZ": "UTC",
        "NO_PROXY": "127.0.0.1",  # the mock API; on macOS, the proxy can also come from the system settings
    }
    with (
        log.open("w") as output,
        subprocess.Popen(
            [sys.executable, "-m", *module],
            cwd=work_dir,
            env=clean_env | (env or {}),
            stdout=output,
            stderr=subprocess.STDOUT,
            start_new_session=True,
        ) as process,
    ):
        try:
            return set() if process.wait(TASK_SECONDS) == 0 else {task}
        except subprocess.TimeoutExpired:
            return {task}
        finally:  # the task's own children too
            with suppress(ProcessLookupError, PermissionError):
                os.killpg(process.pid, signal.SIGKILL)


@contextmanager
def _source_api(data_dir: Path) -> Iterator[str]:
    """Serves the mock API on a free local port, and yields its address."""
    server = uvicorn.Server(uvicorn.Config(create_app(data_dir), port=0, log_level="warning"))
    thread = Thread(target=server.run)
    thread.start()
    try:
        while not server.started:
            if not thread.is_alive():
                raise RuntimeError("the mock API did not start")
            sleep(0.01)
        port = server.servers[0].sockets[0].getsockname()[1]
        yield f"http://127.0.0.1:{port}"
    finally:
        server.should_exit = True
        thread.join()
