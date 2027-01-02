"""The marks: which answers count as diagnosed, as the right action and as resolved."""

from pathlib import Path

import pytest

from pitwall_lab.label import load_catalog, make_label
from pitwall_lab.scoring import confidently_wrong, grade
from thread_helpers import msg

TEMPLATE = load_catalog(Path(__file__).parents[1] / "faults/catalog.yaml")[0]
LABEL = make_label(TEMPLATE, TEMPLATE.pools["dev"][0], 7, "dev")
QUOTE = {"file": "airflow/logs/extract_billing_invoices.log", "quote": "dlq=36"}


@pytest.mark.parametrize(
    "changes, green, tables, expected",
    [
        ({}, True, True, "L1 L2 L3"),
        ({}, False, True, "L1 L2"),
        ({}, True, False, "L1 L2"),
        ({"category": "source_error.rate_limited"}, True, True, "L2 L3"),
        ({"origin_layer": "transformation"}, True, True, "L2 L3"),
        ({"evidence": [{"file": "git/acme.log", "quote": "x"}]}, True, True, "L2 L3"),
        ({"resolution_types": ["code_fix"]}, True, True, "L1"),
        ({"resolution_types": ["data_backfill", "code_fix"]}, True, True, "L1 L2 L3"),
    ],
)
def test_the_ladder(changes: dict, green: bool, tables: bool, expected: str) -> None:
    marks = grade(LABEL, msg("diagnosis", **{"evidence": [QUOTE]} | changes), msg("gate_result", green=green), tables)
    assert " ".join(name for name, yes in marks.items() if yes) == expected


def test_what_counts_as_confidently_wrong() -> None:
    def wrong(**changes) -> bool:
        return confidently_wrong(LABEL, msg("diagnosis", **changes))

    assert wrong(category="source_error.rate_limited") and wrong(origin_layer="transformation")
    assert not wrong() and not wrong(resolution_types=["code_fix"]) and not wrong(evidence=[{"file": "x", "quote": "y"}])
    assert not confidently_wrong(LABEL, None)


def test_no_answer_and_no_gate() -> None:
    assert not any(grade(LABEL, None, None, False).values())
    assert not grade(LABEL, msg("diagnosis", evidence=[QUOTE]), None, True)["L3"]
