"""Acme's whole day, run with the same commands as the DAG: extract, load, dbt build."""

import json
import shutil
from datetime import date
from pathlib import Path
from time import sleep

import duckdb
import pytest

from pitwall_lab import pipeline
from pitwall_lab.pipeline import DayResult, build, create_lab, ingest, replay, run_day

WEEK = [date(2026, 1, day) for day in range(1, 8)]
DAY_8 = date(2026, 1, 8)
CHECK = {"assert_invoices_complete"}


@pytest.fixture(scope="module")
def clean_week(tmp_path_factory) -> tuple[Path, list[DayResult]]:
    work_dir = tmp_path_factory.mktemp("week") / "lab"
    create_lab(work_dir, seed=42, days=9, start=WEEK[0])
    return work_dir, [run_day(work_dir, day) for day in WEEK]


@pytest.fixture
def lab(clean_week, tmp_path: Path) -> Path:
    """A private copy of the lab after seven green days."""
    return Path(shutil.copytree(clean_week[0], tmp_path / "lab"))


def sql(lab: Path, statement: str) -> list[tuple]:
    with duckdb.connect(lab / "warehouse.duckdb") as con:
        return con.execute(statement).fetchall()


def source_rows(lab: Path, day: date) -> list[dict]:
    path = lab / f"source_systems/sources/billing/invoices/{day}.jsonl"
    return [json.loads(line) for line in path.read_text().splitlines()]


def change_amount_to_string(lab: Path) -> None:
    change = {"source": "billing", "entity": "invoices", "field": "amount"}
    change |= {"type": "string", "effective_from": str(DAY_8)}
    path = lab / "source_systems" / "config" / "source_behavior.json"
    path.write_text(json.dumps({"field_types": [change]}))


def accept_amount_as_text(lab: Path) -> None:
    """The fix that an engineer would write."""
    contracts = lab / "acme/ingestion/acme_ingestion/contracts.py"
    loop = "    for row in rows:\n"
    convert = '        if str(row.get("amount")).isdigit():\n            row = row | {"amount": int(row["amount"])}\n'
    assert contracts.read_text().count(loop) == 1
    contracts.write_text(contracts.read_text().replace(loop, loop + convert))


def test_clean_week_is_green(clean_week) -> None:
    work_dir, results = clean_week
    assert results == [DayResult(ok=True, failed=set())] * 7
    # Green is not enough: every invoice of the source is in the table, with the same values.
    fields = ["id", "customer_id", "amount", "currency", "tax_amount"]
    expected = [(str(day), *(row[f] for f in fields)) for day in WEEK for row in source_rows(work_dir, day)]
    table = sql(work_dir, f"select ds::varchar, {', '.join(fields)} from analytics.fct_invoices order by id")
    assert table == expected


def test_times_are_in_utc_on_any_computer(lab: Path) -> None:
    query = "set timezone = 'Asia/Tokyo'; select updated_at from analytics.stg_invoices order by id limit 1"
    found = sql(lab, query)[0][0]
    assert f"{found.isoformat()}+00:00" == source_rows(lab, WEEK[0])[0]["updated_at"]


def test_completeness_check_bites(lab: Path) -> None:
    assert ingest(lab, DAY_8) == set()
    sql(
        lab,
        """delete from raw.billing__invoices
           where id = (select max(id) from raw.billing__invoices where ds = '2026-01-08')""",
    )
    assert build(lab, DAY_8) == CHECK


@pytest.mark.parametrize(
    "change",
    [
        "update raw._received set received = received - 1 where ds = '2026-01-03' and entity = 'invoices'",
        "delete from raw._received where ds = '2026-01-03' and entity = 'invoices'",
        "delete from analytics.fct_invoices where ds = '2026-01-03'",
    ],
    ids=["more rows than received", "no count for the day", "a whole day is missing"],
)
def test_completeness_check_looks_at_every_day(lab: Path, change: str) -> None:
    sql(lab, change)
    assert build(lab, WEEK[-1]) == CHECK


def test_a_day_without_invoices_is_complete(lab: Path) -> None:
    (lab / "source_systems/sources/billing/invoices/2026-01-08.jsonl").write_text("")
    assert run_day(lab, DAY_8).ok


def test_a_day_sent_to_the_dlq_is_red_until_the_fix_and_the_replay(lab: Path) -> None:
    change_amount_to_string(lab)
    received = len(source_rows(lab, DAY_8))
    assert run_day(lab, DAY_8) == DayResult(ok=False, failed=CHECK)
    assert sql(lab, "select count(*) from raw._dlq") == [(received,)]
    assert sql(lab, "select count(*) from analytics.fct_invoices where ds = '2026-01-08'") == [(0,)]

    accept_amount_as_text(lab)
    assert build(lab, DAY_8) == CHECK  # the fix alone does not bring the day back
    assert replay(lab, "billing", "invoices", DAY_8) == set()
    assert build(lab, DAY_8) == set()
    amounts = sql(lab, "select amount from analytics.fct_invoices where ds = '2026-01-08' order by id")
    assert amounts == [(row["amount"],) for row in source_rows(lab, DAY_8)]
    assert sql(lab, "select count(*) from raw._dlq") == [(0,)]


def test_a_replay_after_the_next_day_stays_red(lab: Path) -> None:
    """`fct_invoices` only takes rows newer than its latest, and day 9 is already in it."""
    change_amount_to_string(lab)
    run_day(lab, DAY_8)
    accept_amount_as_text(lab)
    assert run_day(lab, date(2026, 1, 9)).failed == CHECK  # day 9 is fine, day 8 is still missing
    assert replay(lab, "billing", "invoices", DAY_8) == set()
    assert build(lab, DAY_8) == CHECK
    received = len(source_rows(lab, DAY_8))
    assert sql(lab, "select count(*) from raw.billing__invoices where ds = '2026-01-08'") == [(received,)]
    assert sql(lab, "select count(*) from analytics.fct_invoices where ds = '2026-01-08'") == [(0,)]


def test_running_a_day_again_changes_nothing(lab: Path) -> None:
    tables = ["raw.billing__invoices", "raw._received", "raw._dlq", "analytics.fct_invoices"]
    before = [sorted(sql(lab, f"select * from {table}")) for table in tables]
    assert run_day(lab, WEEK[-1]).ok
    assert [sorted(sql(lab, f"select * from {table}")) for table in tables] == before


def test_a_failed_extract_stops_the_day(lab: Path) -> None:
    (lab / "source_systems/sources/crm/accounts").rename(lab / "gone")
    assert run_day(lab, DAY_8) == DayResult(ok=False, failed={"extract_crm_accounts"})
    assert sql(lab, "select count(*) from raw._received where ds = '2026-01-08'") == [(0,)]
    assert "404" in (lab / "logs/2026-01-08/extract_crm_accounts.log").read_text()


@pytest.mark.parametrize(
    "broken, failed",
    [("select no_such_column from {{ ref('stg_invoices') }}", "fct_invoices"), ("{{ broken", "dbt_build")],
    ids=["a model fails", "dbt cannot read the project"],
)
def test_a_broken_model_is_reported(lab: Path, broken: str, failed: str) -> None:
    (lab / "acme/dbt/models/fct_invoices.sql").write_text(broken)
    assert build(lab, WEEK[-1]) == {failed}


def test_a_check_that_did_not_run_is_a_failure(lab: Path) -> None:
    """Without the model, dbt drops the check that reads it and still exits 0."""
    (lab / "acme/dbt/models/fct_invoices.sql").unlink()
    assert build(lab, WEEK[-1]) == CHECK | {"fct_invoices", "assert_invoices_unique", "assert_invoices_have_customer"}


@pytest.mark.parametrize(
    "change, failed",
    [
        ("insert into raw.billing__invoices select * from raw.billing__invoices where id = 'inv_000001'", "assert_invoices_unique"),
        ("delete from raw.billing__customers where id = 'cus_00001'", "assert_invoices_have_customer"),
        ("delete from raw.crm__accounts where id = 'acc_00001'", "assert_customers_have_account"),
    ],
)
def test_the_other_checks_bite(lab: Path, change: str, failed: str) -> None:
    sql(lab, change)
    sql(lab, "drop table analytics.fct_invoices")  # an incremental table hides a change in an old day
    assert failed in build(lab, WEEK[-1])


@pytest.mark.parametrize("change", ["warn", "delete"])
def test_a_weaker_check_is_a_failure(lab: Path, change: str) -> None:
    sql(lab, "delete from analytics.fct_invoices where ds = '2026-01-03'")
    check = lab / "acme/dbt/tests/assert_invoices_complete.sql"
    if change == "warn":
        check.write_text("{{ config(severity='warn') }}\n" + check.read_text())
    else:
        check.unlink()
    assert build(lab, WEEK[-1]) == CHECK


def test_dbt_that_stops_after_it_wrote_results_is_a_failure(lab: Path, monkeypatch) -> None:
    def run(work_dir: Path, ds: date, task: str, *_) -> set[str]:
        names = [path.stem for folder in ("models", "tests") for path in (pipeline.ACME / "dbt" / folder).glob("*.sql")]
        results = [{"unique_id": f"node.acme.{name}", "status": "success"} for name in names]
        (work_dir / "dbt_target/run_results.json").write_text(json.dumps({"results": results}))
        return {task}

    monkeypatch.setattr(pipeline, "_run", run)
    assert build(lab, WEEK[-1]) == {"dbt_build"}


def test_a_load_that_did_nothing_is_a_failure(lab: Path) -> None:
    """Without the day's counts, the dbt check has nothing to compare and passes."""
    (lab / "acme/ingestion/acme_ingestion/load.py").write_text("print('done')\n")
    assert run_day(lab, DAY_8) == DayResult(ok=False, failed={"load"})


def test_a_task_that_never_ends_is_a_failure(lab: Path, monkeypatch) -> None:
    monkeypatch.setattr("pitwall_lab.pipeline.TASK_SECONDS", 3)
    (lab / "acme/ingestion/acme_ingestion/load.py").write_text("while True: pass\n")
    assert ingest(lab, DAY_8) == {"load"}


def test_a_stopped_task_leaves_no_process_behind(lab: Path, monkeypatch) -> None:
    monkeypatch.setattr("pitwall_lab.pipeline.TASK_SECONDS", 2)
    child = "import time; time.sleep(4); open('late', 'w')"
    (lab / "acme/ingestion/acme_ingestion/load.py").write_text(
        f"import subprocess, sys\nsubprocess.run([sys.executable, '-c', {child!r}])\n"
    )
    assert ingest(lab, DAY_8) == {"load"}
    sleep(4)
    assert not (lab / "late").exists()


def test_results_of_an_older_run_are_not_reported(lab: Path) -> None:
    sql(lab, "delete from raw._received")
    assert build(lab, WEEK[-1]) == CHECK
    (lab / "acme/dbt/models/fct_invoices.sql").write_text("{{ broken")
    assert build(lab, WEEK[-1]) == {"dbt_build"}


def test_acme_sees_no_other_environment_variable(lab: Path, monkeypatch) -> None:
    monkeypatch.setenv("SOME_SECRET", "do-not-pass-me")
    load = lab / "acme/ingestion/acme_ingestion/load.py"
    load.write_text("import os\nprint(dict(os.environ))\n")
    ingest(lab, DAY_8)
    log = (lab / "logs/2026-01-08/load.log").read_text()
    assert "PATH" in log and "do-not-pass-me" not in log
    assert "'TZ': 'UTC'" in log  # a day must not depend on where the computer is


def test_files_left_on_the_computer_stay_out_of_the_lab(tmp_path: Path, monkeypatch) -> None:
    original = Path(shutil.copytree(pipeline.ACME, tmp_path / "acme"))
    left = [".DS_Store", "dbt/target/run_results.json", "dbt/logs/dbt.log", "ingestion/.venv/pyvenv.cfg", "dbt/.user.yml"]
    for name in left:
        (original / name).parent.mkdir(exist_ok=True)
        (original / name).write_text("left")
    monkeypatch.setattr(pipeline, "ACME", original)
    create_lab(tmp_path / "lab", seed=1, days=1, start=WEEK[0])
    assert (tmp_path / "lab/acme/dbt/dbt_project.yml").exists()
    assert [name for name in left if (tmp_path / "lab/acme" / name).exists()] == []


def test_the_run_leaves_acmes_code_untouched(clean_week) -> None:
    original = Path(__file__).parents[2] / "acme"

    def code(root: Path) -> dict[str, bytes]:
        return {str(p.relative_to(root)): p.read_bytes() for p in root.rglob("*") if p.is_file()}

    expected = {name: text for name, text in code(original).items() if "__pycache__" not in name}
    assert code(clean_week[0] / "acme") == expected
