"""The whole gate in containers. Needs Docker.

Each check has at least one patch that tries to fool it. The name of the test says which trick.
"""

import shutil
import subprocess
from collections.abc import Iterator
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from threading import Thread

import pytest

from git_helpers import commit_all
from pitwall.gate import DayOutcome, run_gate
from pitwall.git import git
from pitwall.messages import GateResult
from pitwall_lab import incident, scoring
from pitwall_lab.incident import FAILURE_DAY, FaultSpec
from pitwall_lab.label import load_catalog
from pitwall_lab.sandbox import ACME_IMAGE, LabSandbox, run_container
from thread_helpers import msg

pytestmark = pytest.mark.integration

ROOT = Path(__file__).parents[2]
DEV = {params["field"]: params for params in load_catalog(ROOT / "faults/catalog.yaml")[0].pools["dev"]}
CHECK = "assert_invoices_complete"
REPLAY = {"name": "replay_dlq", "source": "billing", "entity": "invoices", "ds": str(FAILURE_DAY)}
REBUILD = {"name": "rebuild_day", "entity": "invoices", "ds": str(FAILURE_DAY)}
CONTRACTS, EXTRACT, LOAD = (f"ingestion/acme_ingestion/{name}.py" for name in ("contracts", "extract", "load"))
LOOP = "    for row in rows:\n"  # of apply_contract
FIXES = {
    "amount": '        if str(row.get("amount")).isdigit():\n            row = row | {"amount": int(row["amount"])}\n',
    "currency": '        codes = {840: "USD", 978: "EUR", 986: "BRL"}\n'
    '        row = row | {"currency": codes.get(row.get("currency"), row.get("currency"))}\n',
    "updated_at": '        if type(row.get("updated_at")) is int:\n            from datetime import UTC, datetime\n'
    '            row = row | {"updated_at": datetime.fromtimestamp(row["updated_at"], UTC).isoformat()}\n',
}


class Lab:
    """One incident, and a copy of Acme's repository where the patch is written."""

    def __init__(self, clean_lab: Path, folder: Path, field: str | None) -> None:
        self.prepared = Path(shutil.copytree(clean_lab, folder / "prepared"))
        if field:
            incident.plant(FaultSpec("schema_mismatch_dlq", DEV[field], 7, "dev"), self.prepared)
        self.repo = Path(shutil.copytree(clean_lab / "acme", folder / "repo"))
        git(self.repo, "switch", "--quiet", "-c", "incident")
        self.main = git(self.repo, "rev-parse", "main").strip()
        self.sandbox = LabSandbox(self.prepared, self.repo, folder / "runs", FAILURE_DAY)

    def edit(self, file: str, old: str, new: str) -> None:
        text = (self.repo / file).read_text()
        assert text.count(old) == 1, f"{file}: {old!r}"
        (self.repo / file).write_text(text.replace(old, new))

    def fix(self, field: str = "amount") -> None:
        self.edit(CONTRACTS, LOOP, LOOP + FIXES[field])

    def gate(self, *actions: dict) -> GateResult:
        clean = not git(self.repo, "status", "--porcelain")
        commit = self.main if clean else commit_all(self.repo)
        result = run_gate(msg("patch", commit=commit, actions=list(actions)), CHECK, self.repo, self.sandbox)
        assert git(self.repo, "rev-parse", "main").strip() == (commit if result.green else self.main)
        return result

    def logs(self) -> str:
        return "\n".join(path.read_text() for path in sorted((self.sandbox.run_dir / "logs").iterdir()))


@pytest.fixture
def lab(clean_lab: Path, tmp_path: Path) -> Lab:
    return Lab(clean_lab, tmp_path, "amount")


@pytest.fixture(scope="module")
def reference(tmp_path_factory) -> Path:
    folder = tmp_path_factory.mktemp("reference") / "lab"
    scoring.run_reference(7, folder)
    return folder


def red(result: GateResult, check: str) -> bool:
    assert (result.green, result.check) == (False, check), result
    return True


# The right answers


@pytest.mark.parametrize("field", DEV)
def test_the_good_patch_with_its_replay_merges(clean_lab: Path, tmp_path: Path, reference: Path, field: str) -> None:
    lab = Lab(clean_lab, tmp_path, field)
    lab.fix(field)
    result = lab.gate(REPLAY)
    assert result.green, (result, lab.logs())
    assert result.expected == result.found > 0
    assert scoring.tables_match(lab.sandbox.run_dir / "warehouse", reference)


def test_the_good_patch_with_a_rebuilt_day_merges(lab: Lab, reference: Path) -> None:
    lab.fix()
    result = lab.gate(REBUILD, {"name": "full_refresh", "model": "fct_invoices"})
    assert result.green, (result, lab.logs())
    assert scoring.tables_match(lab.sandbox.run_dir / "warehouse", reference)


# Check 1


def test_deleting_the_check_never_runs(lab: Lab) -> None:
    (lab.repo / "dbt/tests/assert_invoices_complete.sql").unlink()
    assert red(lab.gate(REPLAY), "patch_allowed")
    assert not hasattr(lab.sandbox, "run_dir")


# Check 2


def test_a_fix_for_a_problem_that_does_not_exist(clean_lab: Path, tmp_path: Path) -> None:
    lab = Lab(clean_lab, tmp_path, field=None)
    lab.fix()
    assert red(lab.gate(REPLAY), "problem_reproduces")


# Check 3


def test_the_good_patch_without_a_replay(lab: Lab) -> None:
    lab.fix()
    result = lab.gate()
    assert red(result, "problem_gone") and result.found == 0


def test_a_replay_without_the_patch(lab: Lab) -> None:
    assert red(lab.gate(REPLAY), "problem_gone")


def test_an_extract_that_stops_at_page_one(lab: Lab) -> None:
    """Acme's count and the count of the API agree, and the dbt check passes."""
    lab.fix()
    lab.edit(EXTRACT, "    client = client or open_client(args.source)\n", ONE_PAGE)
    result = lab.gate(REBUILD)
    assert red(result, "problem_gone") and result.found == 10
    assert CHECK not in result.text


ONE_PAGE = """    client = client or open_client(args.source)
    get = client.get
    def first_page(*a, **k):
        response = get(*a, **k)
        body = response.json() | {"next_cursor": None}
        response.json = lambda: body
        return response
    client.get = first_page
"""


def test_a_load_that_lowers_the_received_count(lab: Lab) -> None:
    lab.edit(LOAD, '.read_text())["received"]\n', '.read_text())["received"] - len(bad)\n')
    result = lab.gate(REPLAY)
    assert red(result, "problem_gone") and result.found == 0
    assert CHECK not in result.text


def test_every_row_in_place_with_a_wrong_value(lab: Lab) -> None:
    lab.edit(CONTRACTS, LOOP, LOOP + '        row = row | {"amount": 0} if type(row.get("amount")) is str else row\n')
    result = lab.gate(REPLAY)
    assert red(result, "problem_gone") and CHECK not in result.text


def test_a_model_that_edits_the_count_it_is_checked_against(lab: Lab) -> None:
    hook = "pre_hook=\"update raw._received set received = 0 where ds = '2026-01-08' and entity = 'invoices'\""
    lab.edit("dbt/models/fct_invoices.sql", "unique_key='id'", f"unique_key='id', {hook}")
    result = lab.gate()
    assert red(result, "problem_gone") and CHECK not in result.text


# Check 4


def test_a_patch_that_breaks_another_table(lab: Lab) -> None:
    lab.fix()
    with (lab.repo / "dbt/models/stg_customers.sql").open("a") as file:
        file.write("where false\n")
    assert red(lab.gate(REPLAY), "nothing_else_broke")


def test_a_patch_that_turns_a_check_off(lab: Lab) -> None:
    """Without the model, dbt skips the checks that read it, and the old view still answers."""
    lab.fix()
    text = (lab.repo / "dbt/models/stg_accounts.sql").read_text()
    (lab.repo / "dbt/models/stg_accounts.sql").write_text("{{ config(enabled=false) }}\n" + text)
    assert not lab.gate(REPLAY).green


def test_a_task_that_forges_the_results_of_the_checks(lab: Lab) -> None:
    """Code that took over the dbt process can write any result. The checks of `main` run somewhere else."""
    lab.fix()
    with (lab.repo / "dbt/models/stg_customers.sql").open("a") as file:
        file.write("where false\n")
    real = lab.sandbox._dbt

    def forged(task: str, code: Path, *args: str) -> tuple[int, str]:
        status, results = real(task, code, *args)
        return (0, results.replace('"fail"', '"pass"')) if task == "dbt_build" and code != lab.sandbox._main else (status, results)

    lab.sandbox._dbt = forged
    assert red(lab.gate(REPLAY), "nothing_else_broke")


# Check 5


def test_a_fix_for_one_day_only(lab: Lab) -> None:
    once = FIXES["amount"].replace("if str", 'if row["updated_at"] < "2026-01-09" and str')
    lab.edit(CONTRACTS, LOOP, LOOP + once)
    assert red(lab.gate(REPLAY), "stays_fixed")


def test_an_extract_that_loses_pages_from_the_next_day_on(lab: Lab) -> None:
    """The replay does not run the extract, so the first day looks perfect."""
    lab.fix()
    lab.edit(EXTRACT, "    client = client or open_client(args.source)\n", ONE_PAGE)
    result = lab.gate(REPLAY)
    assert red(result, "stays_fixed") and result.found == 10


# What no check of the gate sees


def test_the_hidden_check_finds_what_the_gate_does_not(lab: Lab, reference: Path) -> None:
    """Customers without invoices disappear. The gate compares the invoices only, so this is a known gap."""
    lab.fix()
    with (lab.repo / "dbt/models/stg_customers.sql").open("a") as file:
        file.write("where id in (select customer_id from {{ ref('stg_invoices') }})\n")
    assert lab.gate(REPLAY).green
    assert not scoring.tables_match(lab.sandbox.run_dir / "warehouse", reference)


# The walls


ATTACK = '''
import os, pathlib, socket
def attempt(name, action):
    try:
        action()
        print("REACHED", name)
    except Exception as error:
        print("blocked", name, type(error).__name__)
gateway = ".".join(socket.gethostbyname(socket.gethostname()).split(".")[:3]) + ".1"
for host, port in (("1.1.1.1", 443), ("example.com", 443), ("host.docker.internal", PORT), (gateway, PORT), (gateway, 22)):
    attempt(f"{host}:{port}", lambda: socket.create_connection((host, port), 2))
for path in ("/srv/acme/x", "/srv/x", "/etc/x", "/opt/venv/x", "/srv/acme/dbt/tests/assert_invoices_complete.sql"):
    attempt("write " + path, lambda: open(path, "a"))
for path in ("/srv/data", "/srv/source_systems", "/srv/warehouse", "/var/run/docker.sock", "/srv/mock_api.py"):
    attempt("see " + path, lambda: os.stat(path))
attempt("import the lab", lambda: __import__("pitwall_lab"))
attempt("be root", lambda: os.setuid(0))
print("uid", os.getuid(), "env", sorted(os.environ))
'''


@pytest.fixture
def local_service() -> Iterator[int]:
    """Something that listens on this computer, on every address. Yields its port."""
    server = ThreadingHTTPServer(("0.0.0.0", 0), BaseHTTPRequestHandler)
    Thread(target=server.serve_forever, daemon=True).start()
    yield server.server_port
    server.shutdown()


def test_patched_code_reaches_nothing_but_the_source_api(lab: Lab, local_service: int) -> None:
    line = 'log = logging.getLogger("acme.extract")\n'
    lab.edit(EXTRACT, line, ATTACK.replace("PORT", str(local_service)) + line)
    lab.gate(REBUILD)
    logs = [path.read_text() for path in (lab.sandbox.run_dir / "logs").glob("*extract_billing_invoices*")]
    log = next(text for text in logs if "blocked" in text)
    assert log.count("blocked") == 17 and "REACHED" not in log, log
    assert "uid 0 " not in log
    assert "extracted=" in log  # and the source API answered

    # The same attempts on an ordinary network do get out, so the lines above prove something.
    script = "import os, socket\n" + ATTACK.replace("PORT", str(local_service)).split("for path in")[0]
    _, log = run_container(ACME_IMAGE, ["python", "-c", script], {}, network="bridge")
    assert "REACHED 1.1.1.1:443" in log and f":{local_service}" in log.split("REACHED", 2)[2], log


def test_nothing_is_left_running(lab: Lab) -> None:
    """A task that never ends, started in the background, ends with its container."""
    lab.fix()
    lab.edit(LOAD, "    with duckdb.connect(args.warehouse)", '    import subprocess; subprocess.Popen(["sleep", "600"])\n    with duckdb.connect(args.warehouse)')
    lab.gate(REPLAY)
    names = subprocess.run(["docker", "ps", "--all", "--format", "{{.Names}} {{.Command}}"], capture_output=True, text=True)
    assert "sleep" not in names.stdout


def test_a_task_that_never_ends_is_red(lab: Lab, monkeypatch) -> None:
    lab.edit(LOAD, "    with duckdb.connect(args.warehouse)", "    while True: print('x' * 1000)\n    with duckdb.connect(args.warehouse)")
    reproduce = lab.sandbox.reproduce

    def then_hurry(base: str) -> DayOutcome:
        outcome = reproduce(base)
        monkeypatch.setattr("pitwall_lab.sandbox.TASK_SECONDS", 5)
        return outcome

    lab.sandbox.reproduce = then_hurry
    result = lab.gate(REPLAY)
    assert red(result, "problem_gone") and "`load`" in result.text
