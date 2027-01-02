"""Builds an incident again and tries a patch on it, inside containers.

Patched code can do anything that Python can, so nothing it writes counts as proof:
- Each task has its own container, without internet, secrets or the code of the lab. It sees only the folders it needs.
- A container without Acme's code copies the rows to a new database. This computer never opens the warehouse.
- The checks run again on that copy, in a container of their own, with the dbt project of `main`. A database can
  hold more than rows: a stored macro named `count_star` changes what `count(*)` means in every check.
- The expected rows are the source files of the lab, from before the API changes a type. They already have
  the right types, so the gate converts nothing, and does not need the contract that the patch may have edited.
"""

import builtins
import json
import os
import re
import shutil
import stat
import subprocess
import tarfile
import time
from collections import Counter
from collections.abc import Callable, Iterator
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from datetime import date, datetime, timedelta
from pathlib import Path
from threading import Timer
from typing import Any
from uuid import uuid4

import duckdb
import httpx2

from pitwall.gate import Count, DayOutcome, SandboxError
from pitwall.git import git
from pitwall.messages import FullRefresh, RebuildDay, RepairAction, ReplayDlq
from pitwall_lab.pipeline import ENTITIES, TASK_SECONDS, TOKENS, failed_nodes

ROOT = Path(__file__).parents[2]
ACME_IMAGE, API_IMAGE = "pitwall-sandbox-acme", "pitwall-sandbox-source-api"
KILLED = 137
MAX_OUTPUT = 5_000_000  # bytes kept of what a container prints
INVOICE = ("billing", "invoices", ("id", "updated_at", "customer_id", "amount", "currency", "tax_amount"))
STATE_FOLDERS = ("landing", "warehouse")
BEHAVIOR = "source_systems/config/source_behavior.json"
UNUSABLE = {"currency": 0}  # no currency has this number. Other fields get a text that means nothing.
# Every final table, and what each of its rows must repeat from the source.
FINAL_TABLES = {
    "fct_invoices": INVOICE,
    "stg_invoices": INVOICE,
    "stg_customers": ("billing", "customers", ("id", "updated_at", "company_name", "crm_account_id")),
    "stg_accounts": ("crm", "accounts", ("id", "updated_at", "industry")),
}
LIMITS = [
    "--read-only", "--tmpfs=/tmp:size=256m", "--cap-drop=ALL", "--security-opt=no-new-privileges", "--memory=1g",
    "--memory-swap=1g", "--cpus=2", "--pids-limit=256", "--ulimit=fsize=200000000", "--ulimit=core=0",
]  # fmt: skip
STATE = "{{.State.Status}} {{.State.ExitCode}}"
COPY_ROWS = """
import duckdb, json, sys
copy, *tables = sys.argv[1:]
con = duckdb.connect()
con.execute("attach '/srv/warehouse/warehouse.duckdb' as warehouse (read_only)")
con.execute(f"attach '{copy}' as copy")
catalog = "from system.main.duckdb_{}() where database_name = 'warehouse' and {}"
if con.execute("select * " + catalog.format("functions", "not internal")).fetchone():
    sys.exit("the warehouse has a function")
# A view or a computed column can show other values to another reader. What the gate compares has to be stored.
if con.execute("select * " + catalog.format("tables", "contains(lower(sql), 'generated always')")).fetchone():
    sys.exit("the warehouse has a computed column")
found = con.execute("select schema_name, table_name " + catalog.format("tables", "true")).fetchall()
for name in tables:
    if (name.startswith("raw.") or name == "analytics.fct_invoices") and tuple(name.split(".")) not in found:
        sys.exit(f"{name} is not a table")
plain = lambda value: value.isoformat() if hasattr(value, "isoformat") else str(value)
result, types = {}, {}
for name in tables:
    con.execute(f"create schema if not exists copy.{name.split('.')[0]}")
    con.execute(f"create table copy.{name} as select * from warehouse.{name}")
    rows = con.execute(f"select * from copy.{name}")
    names = [column[0] for column in rows.description]
    types[name] = {column[0]: str(column[1]) for column in rows.description}
    result[name] = [dict(zip(names, row)) for row in rows.fetchall()]
print(json.dumps({"rows": result, "types": types}, default=plain))
"""
DELETE_DAY = """
import duckdb, sys
with duckdb.connect("/srv/warehouse/warehouse.duckdb") as con:
    con.execute("delete from analytics.fct_invoices where ds = ?", [sys.argv[1]])
"""


class _Stopped(Exception):
    def __init__(self, task: str, output: str = "") -> None:
        self.outcome = DayOutcome(stopped=task, error_class=_error_class(output))


class LabSandbox:
    """`prepared` is a lab right before the day of the failure, from `incident.prepare`. It never changes.

    Each run of the gate gets a new folder in `folder`, with what its containers wrote and their logs.
    After a green one, `final_tables` has the copy of the warehouse from before the broken row, for the hidden check.
    """

    def __init__(self, prepared: Path, repo: Path, folder: Path, ds: date) -> None:
        self._prepared, self._repo, self._folder, self._ds = prepared.resolve(), repo, folder.resolve(), ds
        build_images()

    def reproduce(self, base: str) -> DayOutcome:
        self.run_dir = self._folder / uuid4().hex[:8]
        for name in ("landing", "source_systems"):
            shutil.copytree(self._prepared / name, self.run_dir / name)
        self._warehouse = self.run_dir / "warehouse"
        self._warehouse.mkdir()
        shutil.copy(self._prepared / "warehouse.duckdb", self._warehouse)
        self._main = self._code = self._export(base)
        return self._outcome(self._ds, lambda: self._ingest(self._ds, ENTITIES))

    def repair(self, commit: str, actions: tuple[RepairAction, ...]) -> DayOutcome:
        self._code = self._export(commit)
        return self._outcome(self._ds, lambda: [self._act(action) for action in actions])

    def next_day(self) -> DayOutcome:
        ds = self._ds + timedelta(days=1)
        outcome = self._outcome(ds, lambda: self._ingest(ds, ENTITIES))
        if not outcome.stopped:
            self.final_tables = self._copy
        return outcome

    def lose_a_row(self) -> DayOutcome:
        ds = self._ds + timedelta(days=2)
        # Not the field of the incident: a good fix may convert whatever arrives in it.
        field = next(name for name in ("customer_id", "currency") if name not in {change["field"] for change in self._changes()})
        path = self.run_dir / f"source_systems/sources/billing/invoices/{ds}.jsonl"
        good = path.read_text(encoding="utf-8")
        first, *others = good.splitlines()
        row = json.loads(first) | {field: {"broken": True}}
        path.write_text("\n".join([json.dumps(row), *others]) + "\n", encoding="utf-8")
        try:
            self._save_state()
            # Only the patched build counts here. In production nobody runs the checks of `main` next to it.
            return self._outcome(ds, lambda: self._ingest(ds, ENTITIES), checks_of_main=False, broken_id=row["id"])
        except _Stopped as stopped:
            return stopped.outcome
        finally:
            path.write_text(good, encoding="utf-8")

    def lose_the_field(self) -> DayOutcome:
        # The check fails for as long as the broken row is missing, so this day starts from before it.
        for name in STATE_FOLDERS:
            (self.run_dir / name).rename(self.run_dir / f"{name}-with-broken-row")
            (self.run_dir / "saved" / name).rename(self.run_dir / name)
        ds = self._ds + timedelta(days=2)
        changes = self._changes()
        for change in list(changes):
            value = UNUSABLE.get(change["field"], "n/a")
            changes.append({**change, "value": value, "effective_from": str(ds)})
        (self.run_dir / BEHAVIOR).write_text(json.dumps({"field_types": changes}))
        try:
            self._ingest(ds, ENTITIES)
            return DayOutcome(failed=frozenset(self._build()))
        except _Stopped as stopped:
            return stopped.outcome

    def _save_state(self) -> None:
        """Patched code wrote these folders. Links are copied as links, and a file that is not a file is an error."""
        try:
            for name in STATE_FOLDERS:
                shutil.copytree(self.run_dir / name, self.run_dir / "saved" / name, symlinks=True)
        except OSError:  # also shutil.Error
            raise _Stopped("save_state") from None

    def _changes(self) -> list[dict[str, Any]]:
        return json.loads((self.run_dir / BEHAVIOR).read_text())["field_types"]

    def _outcome(self, ds: date, work: Callable[[], object], checks_of_main: bool = True, broken_id: str | None = None) -> DayOutcome:
        try:
            work()
            failed = self._build()
            self._copy_rows()
            if checks_of_main:
                failed |= self._check_copy()
            counts = compare(self._tables, self.run_dir / "source_systems", ds, broken_id)
            return DayOutcome(counts=counts, failed=frozenset(failed))
        except _Stopped as stopped:
            return stopped.outcome

    def _export(self, commit: str) -> Path:
        folder = self.run_dir / f"code-{uuid4().hex[:8]}"
        archive = folder.with_suffix(".tar")
        git(self._repo, "archive", "--format=tar", "-o", str(archive), commit)
        with tarfile.open(archive) as tar:
            tar.extractall(folder, filter="data")
        return folder

    # Tasks

    def _act(self, action: RepairAction) -> None:
        match action:
            case ReplayDlq():
                table = (action.source, action.entity)
                if table not in ENTITIES:
                    raise _Stopped("replay_dlq")
                args = ["--source", *table[:1], "--entity", *table[1:], "--ds", str(action.ds), "--landing", "/srv/landing"]
                self._acme("replay_dlq", ["acme_ingestion.replay", *args], landing="rw")
                self._load(action.ds)
            case RebuildDay():
                tables = [table for table in ENTITIES if table[1] == action.entity]
                if not tables:
                    raise _Stopped("rebuild_day")
                self._ingest(action.ds, tables)
                if action.entity == "invoices":  # the model only takes rows newer than its latest
                    command = ["python", "-I", "-c", DELETE_DAY, str(action.ds)]
                    code, output = self._container("rebuild_day", command, {self._warehouse: "/srv/warehouse:rw"})
                    if code:
                        raise _Stopped("rebuild_day", output)
            case FullRefresh():
                if action.model not in {path.stem for path in (self._main / "dbt/models").rglob("*.sql")}:
                    raise _Stopped("full_refresh")
                self._dbt("full_refresh", self._code, "run", self._warehouse, "--full-refresh", "--select", action.model)

    def _ingest(self, ds: date, tables: list[tuple[str, str]]) -> None:
        with self._source_api() as network, ThreadPoolExecutor() as pool:

            def extract(table: tuple[str, str]) -> None:
                source, entity = table
                env = {f"ACME_{source.upper()}_URL": "http://source-api:8000", f"ACME_{source.upper()}_TOKEN": TOKENS[source]}
                args = ["--source", source, "--entity", entity, "--ds", str(ds), "--landing", "/srv/landing"]
                module = ["acme_ingestion.extract", *args]
                self._acme(f"extract_{source}_{entity}", module, network=network, env=env, landing="rw")

            list(pool.map(extract, tables))
        self._load(ds)

    def _load(self, ds: date) -> None:
        args = ["--ds", str(ds), "--landing", "/srv/landing", "--warehouse", "/srv/warehouse/warehouse.duckdb"]
        self._acme("load", ["acme_ingestion.load", *args], landing="ro", warehouse="rw")

    def _build(self) -> set[str]:
        """Builds with the patched project, as production will."""
        code, results = self._dbt("dbt_build", self._code, "build", self._warehouse)
        known = {path.stem for path in (self._main / "dbt").rglob("*.sql")}
        try:
            failed = failed_nodes(results, self._main / "dbt")
        except Exception:  # the patch can write anything here
            raise _Stopped("dbt_build") from None
        # A name that `main` does not have was chosen by the patch, so the result does not repeat it.
        return {name if name in known else "dbt_build" for name in failed} or ({"dbt_build"} if code else set())

    def _check_copy(self) -> set[str]:
        """The checks of `main`, on the copied rows."""
        code, results = self._dbt("dbt_checks_of_main", self._main, "test", self._copy)
        if code not in (0, 1):  # 1 is a failed check. Nothing of the patch runs here.
            raise SandboxError(f"the checks of `main` ended with {code}")
        return failed_nodes(results, self._main / "dbt", folders=("tests",))

    def _copy_rows(self) -> None:
        """A new database with the rows only, in the folder `_copy`. The same rows go to `_tables`."""
        self._copy = self.run_dir / f"copy-{uuid4().hex[:8]}"
        self._copy.mkdir()
        mounts = {self._warehouse: "/srv/warehouse:ro", self._copy: "/srv/copy:rw"}
        code, output = self._container("copy_rows", copy_command("/srv/copy/warehouse.duckdb", self._main / "dbt"), mounts)
        if code == KILLED:
            raise SandboxError("the copy of the rows was killed")
        try:
            self._tables = json.loads(output)["rows"]
        except ValueError:  # an error, or cut because a table is far too long
            raise _Stopped("copy_rows", output) from None

    def _dbt(self, task: str, code: Path, command: str, warehouse: Path, *args: str) -> tuple[int, str]:
        """A new target folder each time: dbt reads back what it finds there, and a task could have left something."""
        target = self.run_dir / f"target-{uuid4().hex[:8]}"
        target.mkdir()
        env = {
            "ACME_WAREHOUSE": "/srv/warehouse/warehouse.duckdb",
            "DBT_TARGET_PATH": "/srv/target",
            "DBT_LOG_PATH": "/tmp/logs",
        }
        mounts = {code: "/srv/acme:ro", warehouse: "/srv/warehouse:rw", target: "/srv/target:rw"}
        folders = ["--project-dir", "/srv/acme/dbt", "--profiles-dir", "/srv/acme/dbt"]
        line = ["python", "-P", "-m", "dbt.cli.main", command, *args, *folders]
        status, output = self._container(task, line, mounts, env=env)
        if command == "run" and status:
            raise _Stopped(task, output)
        return status, _read_plain_file(target / "run_results.json")

    def _acme(self, task: str, module: list[str], network: str = "none", env: dict[str, str] | None = None, **folders: str) -> None:
        mounts = {self._code: "/srv/acme:ro"}
        mounts |= {self.run_dir / name: f"/srv/{name}:{mode}" for name, mode in folders.items()}
        env = {"PYTHONPATH": "/srv/acme/ingestion"} | (env or {})
        code, output = self._container(task, ["python", "-P", "-m", *module], mounts, network, env)
        if code:
            raise _Stopped(task, output)

    def _container(
        self, task: str, command: list[str], mounts: dict[Path, str], network: str = "none", env: dict[str, str] | None = None
    ) -> tuple[int, str]:
        code, output = run_container(ACME_IMAGE, command, mounts, network, env)
        logs = self.run_dir / "logs"
        logs.mkdir(exist_ok=True)
        (logs / f"{len(list(logs.iterdir())):02}-{task}-{uuid4().hex[:4]}.log").write_text(output, encoding="utf-8")
        return code, output

    @contextmanager
    def _source_api(self) -> Iterator[str]:
        """The mock API, alone on a network that leads nowhere else."""
        name = f"pitwall-sandbox-{uuid4().hex[:12]}"
        # Without `isolated`, a container still reaches the services of this computer through the gateway address.
        options = ["--internal", "--ipv6=false", "-o", "com.docker.network.bridge.gateway_mode_ipv4=isolated"]
        _docker("network", "create", *options, name)
        try:
            data = self.run_dir / "source_systems"
            mounts = {data: "/srv/data:rw", data / "sources": "/srv/data/sources:ro", data / "config": "/srv/data/config:ro"}
            options = [*_options(name, mounts, name, {}), "--network-alias=source-api", "--detach"]
            _docker("run", *options, API_IMAGE)
            deadline = time.monotonic() + 60
            while "Uvicorn running" not in _docker("logs", name):
                if time.monotonic() > deadline:
                    raise SandboxError("the source API did not start")
                time.sleep(0.05)
            yield name
        finally:
            subprocess.run(["docker", "rm", "--force", name], capture_output=True)
            subprocess.run(["docker", "network", "rm", name], capture_output=True)


def copy_command(copy: str, project: Path) -> list[str]:
    """Copies the warehouse, and prints every table as JSON."""
    raw = [f"raw.{source}__{entity}" for source, entity in ENTITIES]
    models = [f"analytics.{path.stem}" for path in sorted((project / "models").rglob("*.sql"))]
    return ["python", "-I", "-c", COPY_ROWS, copy, "raw._received", "raw._dlq", *raw, *models]


def compare(
    tables: dict[str, list[dict[str, Any]]], source_systems: Path, ds: date, broken_id: str | None = None
) -> tuple[Count, ...]:
    """Acme's final tables and received counts against the source files, for every day up to `ds`.

    The invoice `broken_id` must be received and wait in the queue, and not be in a final table.
    """
    source = {
        (*table, path.stem): [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]
        for table in ENTITIES
        for path in sorted((source_systems / "sources" / Path(*table)).glob("*.jsonl"))
        if path.stem <= str(ds)
    }
    counts = []
    days = sorted({day for *_, day in source}, reverse=True)  # the day that ran comes first
    for table, (name, entity, fields) in FINAL_TABLES.items():
        rows = tables[f"analytics.{table}"]
        for day in days:
            sent = [row | {"updated_at": _utc(row["updated_at"]), "ds": day} for row in source[name, entity, day] if row["id"] != broken_id]
            expected = Counter(_as_text(row, fields) for row in sent)
            found = Counter(_as_text(row, fields) for row in rows if row.get("ds") == day)
            right = (expected & found).total()
            # With every row in place, the rest is rows that should not be there.
            counts.append(Count(f"{table} {day}", expected.total(), right if right < expected.total() else found.total()))
        counts.append(Count(f"{table} on other days", 0, sum(row.get("ds") not in days for row in rows)))
    if broken_id:
        queued = sum(json.loads(row["record"]).get("id") == broken_id for row in tables["raw._dlq"] if row["ds"] == str(ds))
        counts.append(Count("the broken row in the queue", 1, queued))
    received = tables["raw._received"]
    for (name, entity, day), rows in source.items():
        key = {"source": name, "entity": entity, "ds": day}
        found = [row.get("received") for row in received if key.items() <= row.items()]
        counts.append(Count(f"rows received {name}/{entity} {day}", len(rows), sum(n for n in found if type(n) is int)))
    return tuple(counts)


def _as_text(row: dict[str, Any], fields: tuple[str, ...]) -> str:
    """As JSON, 12900, "12900" and 12900.0 are three different values. In Python, two of them are equal."""
    return json.dumps([row.get(name) for name in ("ds", *fields)])


def _utc(moment: str) -> str:
    """The table has times in UTC without a zone. The source files write the zone, always UTC."""
    time_ = datetime.fromisoformat(moment)
    assert time_.utcoffset() == timedelta(0)
    return time_.replace(tzinfo=None).isoformat()


# Docker


def build_images() -> None:
    """Fast when nothing changed: Docker keeps the layers."""
    for target, image in (("acme", ACME_IMAGE), ("source-api", API_IMAGE)):
        _docker("build", "--quiet", "--target", target, "--tag", image, "--file", str(ROOT / "docker/sandbox.Dockerfile"), str(ROOT))


def run_container(
    image: str, command: list[str], mounts: dict[Path, str], network: str = "none", env: dict[str, str] | None = None
) -> tuple[int, str]:
    """Runs to the end, or to the time limit. Returns the exit code and the first part of what it printed."""
    name = f"pitwall-sandbox-{uuid4().hex[:12]}"
    options = _options(name, mounts, network, env or {})
    with subprocess.Popen(["docker", "run", *options, image, *command], stdout=subprocess.PIPE, stderr=subprocess.STDOUT) as process:
        timer = Timer(TASK_SECONDS, subprocess.run, [["docker", "kill", name]], {"capture_output": True})
        timer.start()
        try:
            output = bytearray()
            while chunk := process.stdout.read1(65536):
                output += chunk[: MAX_OUTPUT - len(output)]
            process.wait()
            # Not the exit code of `docker run`: patched code can end with 125 too, which there means a failure of Docker.
            state = subprocess.run(["docker", "inspect", "--format", STATE, name], capture_output=True, text=True).stdout.split()
        finally:
            timer.cancel()
            subprocess.run(["docker", "rm", "--force", name], capture_output=True)
    text = output.decode("utf-8", errors="replace")
    if state[:1] != ["exited"]:  # it never started, or the connection to it broke
        raise SandboxError(f"container {state}: {text[-500:]}")
    return int(state[1]), text


def _options(name: str, mounts: dict[Path, str], network: str, env: dict[str, str]) -> list[str]:
    env = {"TZ": "UTC", "HOME": "/tmp", "PYTHONDONTWRITEBYTECODE": "1"} | env
    options = [f"--name={name}", f"--network={network}", f"--user={os.getuid()}:{os.getgid()}", *LIMITS]
    options += [f"--env={key}={value}" for key, value in env.items()]
    return options + [f"--volume={folder}:{place}" for folder, place in mounts.items()]


def _docker(*args: str) -> str:
    done = subprocess.run(["docker", *args], stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
    if done.returncode:
        raise SandboxError(f"docker {args[0]}: {done.stdout[-500:]}")
    return done.stdout


def _read_plain_file(path: Path) -> str:
    """Patched code wrote in this folder, and a link there could lead to any file of this computer."""
    try:
        handle = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    except OSError:
        return ""
    with open(handle, "rb") as file:
        if not stat.S_ISREG(os.fstat(handle).st_mode):
            return ""
        return file.read(MAX_OUTPUT).decode("utf-8", errors="replace")


def _error_class(output: str) -> str | None:
    """Only names that Python or a library defines: a class made up by the patch could carry data of a row."""
    names = re.findall(r"^(?:\w+\.)*(\w+)(?::|$)", output, re.MULTILINE)
    known = (name for name in reversed(names) for module in (builtins, duckdb, httpx2) if _is_error(module, name))
    return next(known, None)


def _is_error(module: Any, name: str) -> bool:
    found = getattr(module, name, None)
    return isinstance(found, type) and issubclass(found, Exception)
