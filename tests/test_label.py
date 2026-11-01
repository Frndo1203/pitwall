from pathlib import Path

import pytest
from pydantic import ValidationError

from pitwall_lab.label import FaultTemplate, Label, load_catalog

CATALOG_PATH = Path(__file__).parents[1] / "faults" / "catalog.yaml"


def make_label(**overrides) -> Label:
    fields = {
        "incident_id": "abc123",
        "fault_template": "retry_duplicate",
        "params": {"entity": "invoices", "page": 2},
        "seed": 42,
        "split": "dev",
        "category": "duplicates.retry_reappend",
        "origin_layer": "ingestion",
        "symptom_layer": "transformation",
        "evidence": ["dbt/run_results.json"],
        "resolution_types": ["code_fix", "data_backfill"],
        "expected_fix": "Make the extract write idempotent, then rebuild the affected day.",
    }
    return Label(**{**fields, **overrides})


def make_template(**overrides) -> FaultTemplate:
    fields = {
        "id": "retry_duplicate",
        "description": "A retry re-appends a partial write.",
        "category": "duplicates.retry_reappend",
        "origin_layer": "ingestion",
        "symptom_layer": "transformation",
        "resolution_types": ["code_fix"],
        "evidence": ["dbt/run_results.json"],
        "expected_fix": "Make the extract write idempotent.",
        "params": ["page"],
        "pools": {"dev": [{"page": 2}], "test_variation": [{"page": 3}]},
    }
    return FaultTemplate(**{**fields, **overrides})


def test_cross_layer_true_when_origin_differs_from_symptom():
    assert make_label(origin_layer="ingestion", symptom_layer="transformation").cross_layer


def test_cross_layer_false_when_origin_equals_symptom():
    label = make_label(origin_layer="transformation", symptom_layer="transformation")
    assert not label.cross_layer


def test_unknown_resolution_type_rejected():
    with pytest.raises(ValidationError):
        make_label(resolution_types=["restart_everything"])


def test_empty_resolution_types_rejected():
    with pytest.raises(ValidationError):
        make_label(resolution_types=[])


def test_label_without_evidence_rejected():
    with pytest.raises(ValidationError):
        make_label(evidence=[])


def test_unknown_key_rejected():
    with pytest.raises(ValidationError):
        make_label(orgin_layer="ingestion")


def test_label_survives_json_round_trip():
    label = make_label()
    assert Label.model_validate_json(label.to_json()) == label


def test_pool_entry_with_undeclared_param_rejected():
    with pytest.raises(ValidationError, match="undeclared"):
        make_template(pools={"dev": [{"pagee": 2}]})


def test_template_without_dev_pool_rejected():
    with pytest.raises(ValidationError, match="dev"):
        make_template(pools={"test_variation": [{"page": 3}]})


def test_dev_entry_reused_in_held_out_pool_rejected():
    with pytest.raises(ValidationError, match="held-out"):
        make_template(pools={"dev": [{"page": 2}], "test_variation": [{"page": 2}]})


def test_duplicate_template_ids_rejected(tmp_path):
    entry = make_template().model_dump_json()
    catalog = tmp_path / "catalog.yaml"
    catalog.write_text(f"- {entry}\n- {entry}\n")
    with pytest.raises(ValueError, match="duplicate"):
        load_catalog(catalog)


def test_committed_catalog_is_valid():
    assert load_catalog(CATALOG_PATH)
