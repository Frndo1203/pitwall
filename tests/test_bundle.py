"""A bundle holds the evidence of an incident, always the same bytes, and never the answer."""

import hashlib
import json
import re
import shutil
import sys
from pathlib import Path

import duckdb
import pytest

from pitwall.evidence import Evidence
from pitwall_lab import incident
from pitwall_lab.bundle import _clean, _dlq, _without_run, bundle_hash, save_incident, snapshot
from pitwall_lab.incident import FaultSpec
from pitwall_lab.label import Label, load_catalog, make_label

CATALOG = load_catalog(Path(__file__).parents[1] / "faults" / "catalog.yaml")
TEMPLATE = next(t for t in CATALOG if t.id == "schema_mismatch_dlq")
DEV = TEMPLATE.pools["dev"]
# The bundle of the first dev entry with seed 7, on any computer. It changes when Acme's code, the generator, dbt
# or the bundle changes. Then put the new one here: agent runs recorded on the old bundle no longer compare.
PINNED = "ab994586e961f64598d685fa8f81cd818104687a2e2ae98846639ad3a0b0a75e"


def spec(params: dict) -> FaultSpec:
    return FaultSpec(template=TEMPLATE.id, params=params, seed=7, split="dev")


@pytest.fixture(scope="module")
def saved(clean_lab: Path, tmp_path_factory) -> dict[str, Path]:
    """The three dev incidents, saved. By field."""
    folders = {}
    for params in DEV:
        folder = tmp_path_factory.mktemp(params["field"])
        lab = Path(shutil.copytree(clean_lab, folder / "lab"))
        incident.plant(spec(params), lab)
        incident.run_failure_day(spec(params), lab)
        save_incident(spec(params), TEMPLATE, lab, folder / "saved")
        folders[params["field"]] = folder / "saved"
    return folders


def text_of(bundle: Path) -> str:
    """Everything an agent can read, file names included."""
    files = [path for path in bundle.rglob("*") if path.is_file()]
    return "\n".join(f"{path.relative_to(bundle)}\n{path.read_text()}" for path in files)


def test_same_seed_same_hash(saved: dict[str, Path], tmp_path: Path) -> None:
    """A second incident, built from nothing in another folder, behind a link and with an accent."""
    (tmp_path / "José").mkdir()
    (tmp_path / "link").symlink_to("José")
    lab = tmp_path / "link" / "lab"
    incident.create(spec(DEV[0]), lab)
    snapshot(lab, tmp_path / "bundle")
    first = saved[DEV[0]["field"]] / "bundle"
    assert Evidence(tmp_path / "bundle").list_files() == Evidence(first).list_files()
    for file in Evidence(first).list_files():
        assert (tmp_path / "bundle" / file).read_text() == (first / file).read_text(), file
    assert bundle_hash(tmp_path / "bundle") == bundle_hash(first)
    files = {file: hashlib.sha256((first / file).read_bytes()).hexdigest()[:12] for file in Evidence(first).list_files()}
    assert bundle_hash(first) == PINNED, files


def test_the_hash_sees_every_change(tmp_path: Path) -> None:
    def hash_of(files: dict[str, str]) -> str:
        folder = tmp_path / str(len(list(tmp_path.iterdir())))
        for name, text in files.items():
            (folder / name).parent.mkdir(parents=True, exist_ok=True)
            (folder / name).write_text(text)
        return bundle_hash(folder)

    base = hash_of({"a": "1", "b/c": "2"})
    assert hash_of({"b/c": "2", "a": "1"}) == base
    others = [{"a": "1", "b/c": "3"}, {"a": "1", "b/d": "2"}, {"a": "1"}, {"a": "1b/c2"}, {"a": "1", "b/c": "2", "e": ""}]
    assert base not in {hash_of(files) for files in others}


def test_different_incidents_have_different_bundles(saved: dict[str, Path]) -> None:
    assert len({bundle_hash(folder / "bundle") for folder in saved.values()}) == len(DEV)


def test_bundle_has_no_label_words(saved: dict[str, Path]) -> None:
    words = ["fault", "inject", "planted", "label", "pitwall", "mock", "simulat", "expected_fix", "origin_layer"]
    words += [template.id for template in CATALOG] + [template.category for template in CATALOG]
    for folder in saved.values():
        text = text_of(folder / "bundle").lower()
        assert [word for word in words if word in text] == []


def test_bundle_says_nothing_about_the_run(saved: dict[str, Path]) -> None:
    for folder in saved.values():
        text = text_of(folder / "bundle")
        for trace in (str(Path.home()), str(folder.parent), "127.0.0.1", "\x1b", "billing-token", "crm-token"):
            assert trace not in text
        assert re.findall(r"\d+\.\d+ ?s\b|^\d\d:\d\d:\d\d ", text, re.MULTILINE) == []


def test_every_label_evidence_path_exists(saved: dict[str, Path]) -> None:
    for folder in saved.values():
        label = Label.model_validate_json((folder / "label.json").read_text())
        assert label.evidence == TEMPLATE.evidence
        for pattern in label.evidence:
            found = list((folder / "bundle").glob(pattern))
            assert found and all(path.stat().st_size for path in found), pattern


def test_the_cause_can_be_found_in_the_bundle(saved: dict[str, Path]) -> None:
    """The quotes that a good diagnosis would use, for `amount` sent as text."""
    evidence = Evidence(saved["amount"] / "bundle")
    rows = evidence.read("warehouse/dlq_samples.jsonl").splitlines()
    assert evidence.contains("airflow/logs/extract_billing_invoices.log", f"extracted={len(rows)} dlq={len(rows)}")
    assert {json.loads(row)["error"] for row in rows} == {"amount: expected int, got str"}
    assert evidence.contains("warehouse/table_counts.json", '"raw.billing__invoices 2026-01-08": 0')
    assert evidence.contains("warehouse/table_counts.json", '"analytics.fct_invoices 2026-01-08": 0')
    assert evidence.contains("warehouse/information_schema.json", '"amount": "BIGINT"')
    assert evidence.contains("airflow/logs/dbt_build.log", "FAIL 1 assert_invoices_complete")
    before = [json.loads(row) for row in evidence.read("warehouse/previous_day_samples.jsonl").splitlines()]
    amounts = [row["record"]["amount"] for row in before if row["table"] == "raw.billing__invoices"]
    assert len(amounts) == 10 and {type(amount) for amount in amounts} == {int}


def test_the_queue_has_a_fixed_order() -> None:
    with duckdb.connect() as con:
        con.execute("create schema raw")
        con.execute("create table raw._dlq (source varchar, entity varchar, ds date, error varchar, record varchar)")
        for number in (3, 1, 2):
            row = json.dumps({"id": number})
            con.execute("insert into raw._dlq values ('crm', 'accounts', '2026-01-08', 'bad', ?)", [row])
        assert [row["record"]["id"] for row in _dlq(con, "2026-01-08")] == [1, 2, 3]


def test_the_log_of_a_failed_task_shows_no_folder_of_the_computer(tmp_path: Path) -> None:
    (tmp_path / "real").mkdir()
    (tmp_path / "link").symlink_to("real")
    log = (
        "<frozen runpy>:128: RuntimeWarning: 'dbt.cli.main' found in sys.modules\n"
        f'File "{tmp_path.resolve()}/real/acme/load.py", line 3\n'
        f'File "{tmp_path}/link/acme/load.py", line 3\n'
        f'File "{sys.prefix}/lib/httpx.py", line 9\n'
        "404 for http://127.0.0.1:61234/invoices\n"
    )
    assert _clean(log, tmp_path / "link") == (
        'File "/srv/acme/acme/load.py", line 3\n'
        'File "/srv/acme/acme/load.py", line 3\n'
        'File "/usr/lib/httpx.py", line 9\n'
        "404 for http://source-api/invoices\n"
    )


def test_a_folder_inside_the_other_is_replaced_whole(tmp_path: Path, monkeypatch) -> None:
    """On macOS, /var/lab is a link to /private/var/lab."""
    monkeypatch.setattr(Path, "resolve", lambda self: Path(f"/private{self}"))
    assert _clean("/private/var/lab/a /var/lab/b", Path("/var/lab")) == "/srv/acme/a /srv/acme/b"


def test_a_column_named_like_a_run_detail_stays() -> None:
    node = {"created_at": 1.5, "columns": {"created_at": {"data_type": "date"}}}
    assert _without_run(node) == {"columns": {"created_at": {"data_type": "date"}}}


def test_a_day_that_stopped_before_dbt_has_no_results_of_another_day(clean_lab: Path, tmp_path: Path) -> None:
    lab = Path(shutil.copytree(clean_lab, tmp_path / "lab"))
    (lab / "source_systems/sources/crm/accounts").rename(lab / "gone")
    assert incident.run_day(lab, incident.FAILURE_DAY).failed == {"extract_crm_accounts"}
    snapshot(lab, tmp_path / "bundle")
    evidence = Evidence(tmp_path / "bundle")
    assert not [file for file in evidence.list_files() if file.startswith("dbt/")]
    assert evidence.contains("warehouse/table_counts.json", '"raw.crm__accounts 2026-01-08": 0')


def test_git_reads_acmes_history_whatever_the_caller_has_set(clean_lab: Path, tmp_path: Path, monkeypatch) -> None:
    (tmp_path / "config").write_text("[core]\n\tabbrev = 12\n")
    monkeypatch.setenv("GIT_DIR", str(Path(__file__).parents[1] / ".git"))  # git sets it when it runs a hook
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", str(tmp_path / "config"))
    snapshot(clean_lab, tmp_path / "bundle")
    log = Evidence(tmp_path / "bundle").read("git/acme.log")
    assert re.match("[0-9a-f]{7} Acme Data 2026-01-01 Daily pipeline\n", log)


def test_a_frozen_bundle_is_never_rewritten(saved: dict[str, Path], clean_lab: Path) -> None:
    with pytest.raises(FileExistsError):
        snapshot(clean_lab, saved["amount"] / "bundle")


def test_a_label_needs_an_entry_of_the_catalog() -> None:
    with pytest.raises(ValueError, match="not in the `dev` pool"):
        make_label(TEMPLATE, DEV[0] | {"field": "currency"}, 7, "dev")
    with pytest.raises(ValueError, match="test_variation"):
        make_label(TEMPLATE, DEV[0], 7, "test_variation")


def test_the_incident_id_hides_the_cause() -> None:
    ids = [make_label(TEMPLATE, params, seed, "dev").incident_id for params in DEV for seed in (1, 2)]
    assert len(set(ids)) == 6
    assert all(re.fullmatch("[0-9a-f]{8}", id) for id in ids)
