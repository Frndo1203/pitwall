"""A bundle holds the evidence of an incident, always the same bytes, and never the answer."""

import json
import re
import shutil
from pathlib import Path

import pytest

from pitwall.evidence import Evidence
from pitwall_lab import incident
from pitwall_lab.bundle import bundle_hash, save_incident, snapshot
from pitwall_lab.incident import FaultSpec
from pitwall_lab.label import Label, load_catalog, make_label

CATALOG = load_catalog(Path(__file__).parents[1] / "faults" / "catalog.yaml")
TEMPLATE = next(t for t in CATALOG if t.id == "schema_mismatch_dlq")
DEV = TEMPLATE.pools["dev"]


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
    """A second incident, built from nothing in another folder."""
    lab = tmp_path / "a folder with another name"
    incident.create(spec(DEV[0]), lab)
    snapshot(lab, tmp_path / "bundle")
    first = saved[DEV[0]["field"]] / "bundle"
    assert Evidence(tmp_path / "bundle").list_files() == Evidence(first).list_files()
    for file in Evidence(first).list_files():
        assert (tmp_path / "bundle" / file).read_text() == (first / file).read_text(), file
    assert bundle_hash(tmp_path / "bundle") == bundle_hash(first)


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
        text = text_of(folder / "bundle").lower().replace('columns.setdefault', "")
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
