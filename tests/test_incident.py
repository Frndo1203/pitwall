"""An incident is six clean days, then a day that fails in exactly the expected way."""

import json
import shutil
import subprocess
from datetime import date
from pathlib import Path

import duckdb
import pytest

from pitwall_lab import incident
from pitwall_lab.incident import FaultSpec, InvalidIncident, create, prepare, run_failure_day
from pitwall_lab.injector import schema_mismatch_dlq
from pitwall_lab.label import load_catalog
from pitwall_lab.pipeline import DayResult

CATALOG = {t.id: t for t in load_catalog(Path(__file__).parents[1] / "faults" / "catalog.yaml")}
DEV = CATALOG["schema_mismatch_dlq"].pools["dev"]
CHECK = {"assert_invoices_complete"}


def spec(params: dict, template: str = "schema_mismatch_dlq") -> FaultSpec:
    return FaultSpec(template=template, params=params, seed=7, split="dev")


@pytest.fixture(scope="module")
def clean_lab(tmp_path_factory) -> Path:
    """Six clean days, once. Each test changes its own copy."""
    lab = tmp_path_factory.mktemp("incident") / "lab"
    incident.run_clean_days(lab, seed=7)
    return lab


@pytest.fixture
def lab(clean_lab: Path, tmp_path: Path) -> Path:
    return Path(shutil.copytree(clean_lab, tmp_path / "lab"))


def count(lab: Path, table: str, day: date) -> int:
    with duckdb.connect(lab / "warehouse.duckdb", read_only=True) as con:
        return con.execute(f"select count(*) from {table} where ds = ?", [day]).fetchone()[0]


@pytest.mark.parametrize("params", DEV, ids=lambda params: params["field"])
def test_each_dev_entry_fails_as_expected(lab: Path, params: dict) -> None:
    day = incident.FAILURE_DAY
    incident.plant(spec(params), lab)
    run_failure_day(spec(params), lab)  # raises if anything else fails

    # Extract and load ended well, and every row of the day sits in the queue.
    rows = len((lab / f"source_systems/sources/billing/invoices/{day}.jsonl").read_text().splitlines())
    assert count(lab, "raw._dlq", day) == rows > 0
    assert count(lab, "raw.billing__invoices", day) == 0
    log = (lab / f"logs/{day}/extract_billing_invoices.log").read_text()
    assert f"extracted={rows} dlq={rows}" in log


def test_create_runs_the_whole_incident(tmp_path: Path, monkeypatch) -> None:
    days = []

    def run_day(work_dir: Path, ds: date) -> DayResult:
        days.append(ds)
        planted = (work_dir / "source_systems/config/source_behavior.json").exists()
        return DayResult(ok=not planted, failed=CHECK if planted else set())

    monkeypatch.setattr(incident, "run_day", run_day)
    monkeypatch.setattr(schema_mismatch_dlq, "took_effect", lambda *_: True)
    assert create(spec(DEV[0]), tmp_path / "lab") == date(2026, 1, 8)
    assert days == [date(2026, 1, day) for day in range(2, 9)]
    behavior = json.loads((tmp_path / "lab/source_systems/config/source_behavior.json").read_text())
    assert behavior["field_types"][0]["effective_from"] == "2026-01-08"  # older days stay as they were
    assert (tmp_path / "lab/source_systems/sources/billing/invoices/2026-01-09.jsonl").exists()  # for the gate


def test_a_change_that_does_nothing_is_not_an_incident(lab: Path) -> None:
    same = spec({"source": "billing", "entity": "invoices", "field": "currency", "new_type": "string"})
    incident.plant(same, lab)
    with pytest.raises(InvalidIncident, match="nothing failed"):
        run_failure_day(same, lab)


def test_another_failure_is_not_this_incident(lab: Path) -> None:
    incident.plant(spec(DEV[0]), lab)
    (lab / "source_systems/sources/crm/accounts").rename(lab / "gone")
    with pytest.raises(InvalidIncident, match="extract_crm_accounts"):
        run_failure_day(spec(DEV[0]), lab)


def test_the_right_check_with_another_cause_is_not_this_incident(lab: Path) -> None:
    same = spec({"source": "billing", "entity": "invoices", "field": "currency", "new_type": "string"})
    incident.plant(same, lab)
    with duckdb.connect(lab / "warehouse.duckdb") as con:
        con.execute("delete from raw._received where ds = '2026-01-04' and entity = 'invoices'")
    with pytest.raises(InvalidIncident, match="not because of the change"):
        run_failure_day(same, lab)


def test_the_expected_failure_next_to_another_is_refused(tmp_path: Path, monkeypatch) -> None:
    failed = CHECK | {"stg_accounts"}
    monkeypatch.setattr(incident, "run_day", lambda *_: DayResult(ok=False, failed=failed))
    monkeypatch.setattr(schema_mismatch_dlq, "took_effect", lambda *_: True)
    with pytest.raises(InvalidIncident, match="stg_accounts"):
        run_failure_day(spec(DEV[0]), tmp_path)


def test_a_week_that_is_not_clean_is_refused(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setattr(incident, "run_day", lambda *_: DayResult(ok=False, failed={"load"}))
    with pytest.raises(InvalidIncident, match="2026-01-02.*load"):
        prepare(spec(DEV[0]), tmp_path / "lab")


def test_an_unknown_template_is_refused_before_any_work(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="no_such_template"):
        prepare(spec({}, "no_such_template"), tmp_path / "lab")
    assert not (tmp_path / "lab").exists()


def test_acmes_code_has_its_own_history(clean_lab: Path) -> None:
    def git(*args: str) -> str:
        done = subprocess.run(["git", *args], cwd=clean_lab / "acme", capture_output=True, text=True, check=True)
        return done.stdout.strip()

    assert Path(git("rev-parse", "--show-toplevel")).samefile(clean_lab / "acme")
    assert git("branch", "--show-current") == "main"
    assert git("status", "--porcelain") == ""  # six days ran and left nothing behind
    assert len(set(git("log", "--format=%at %ct").split())) == 1  # the commit date is fixed too
    assert git("log", "--format=%an <%ae> %as %s") == (
        "Acme Data <data@acme.example> 2026-01-01 Daily pipeline"
    )


def test_the_same_code_gives_the_same_commit(tmp_path: Path) -> None:
    def commit(name: str) -> str:
        shutil.copytree(Path(__file__).parents[1] / "acme" / "dbt", tmp_path / name)
        incident.start_history(tmp_path / name)
        args = ["git", "rev-parse", "HEAD"]
        return subprocess.run(args, cwd=tmp_path / name, capture_output=True, text=True, check=True).stdout

    assert commit("first") == commit("second")
