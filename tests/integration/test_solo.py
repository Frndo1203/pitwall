"""The single agent from the incident to the gate, with replies written by hand. Needs Docker. Fake key, no AI."""

import shutil
from decimal import Decimal
from pathlib import Path

import pytest

from pitwall.budget import Budget
from pitwall.egress import Egress
from pitwall.gate import run_gate
from pitwall.git import git
from pitwall.solo import solve_alone
from pitwall_lab import incident
from pitwall_lab.bundle import snapshot
from pitwall_lab.incident import FAILURE_DAY, FaultSpec
from pitwall_lab.label import load_catalog
from pitwall_lab.sandbox import LabSandbox

pytestmark = pytest.mark.integration

AMOUNT = load_catalog(Path(__file__).parents[2] / "faults/catalog.yaml")[0].pools["dev"][0]
CHECK = "assert_invoices_complete"


@pytest.mark.parametrize("scripted_egress", ["single_amount.jsonl"], indirect=True)
def test_from_the_incident_to_the_merge(clean_lab: Path, tmp_path: Path, scripted_egress: Egress) -> None:
    spec = FaultSpec("schema_mismatch_dlq", AMOUNT, 7, "dev")
    prepared = Path(shutil.copytree(clean_lab, tmp_path / "prepared"))
    incident.plant(spec, prepared)
    lab = Path(shutil.copytree(prepared, tmp_path / "lab"))
    incident.run_failure_day(spec, lab)
    snapshot(lab, tmp_path / "saved/bundle")
    repo = lab / "acme"
    budget = Budget(tmp_path / "ledger.jsonl")

    solved = solve_alone(
        "7f3a", f"`{CHECK}` failed.", FAILURE_DAY, tmp_path / "saved/bundle", repo, tmp_path / "work", budget, scripted_egress, "claude-sonnet-5-6"
    )
    assert solved.gave_up is None, (tmp_path / "work/turn.log").read_text()
    assert (solved.calls, solved.tool_calls) == (4, 7)
    assert solved.cost == Decimal("0.02295") == budget.month_total(f"{budget._now():%Y-%m}")
    assert git(repo, "status", "--porcelain") == ""

    result = run_gate(solved.patch, CHECK, repo, LabSandbox(prepared, repo, tmp_path / "runs", FAILURE_DAY))
    assert result.green, result
    assert git(repo, "rev-parse", "main").strip() == solved.patch.commit
