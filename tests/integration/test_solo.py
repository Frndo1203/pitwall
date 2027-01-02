"""The single agent from the incident to the gate, with replies written by hand. Needs Docker. Fake key, no AI."""

import shutil
from decimal import Decimal
from pathlib import Path

import pytest

from pitwall.budget import Budget
from pitwall.coordinator import Team
from pitwall.egress import Egress
from pitwall.gate import run_gate
from pitwall.git import git
from pitwall.solo import solve_alone
from pitwall.thread import Thread
from pitwall_lab import incident
from pitwall_lab.bundle import snapshot
from pitwall_lab.incident import FAILURE_DAY, FaultSpec
from pitwall_lab.label import load_catalog
from pitwall_lab.sandbox import LabSandbox
from thread_helpers import msg

pytestmark = pytest.mark.integration

AMOUNT = load_catalog(Path(__file__).parents[2] / "faults/catalog.yaml")[0].pools["dev"][0]
CHECK = "assert_invoices_complete"


@pytest.mark.parametrize("scripted_egress", ["investigator_amount.jsonl"], indirect=True)
def test_the_investigator_speaks_in_the_thread(clean_lab: Path, tmp_path: Path, scripted_egress: Egress) -> None:
    """Its first answer quotes a text that is not in the file. It hears that, and corrects it. Only the good one is said."""
    lab = Path(shutil.copytree(clean_lab, tmp_path / "lab"))
    spec = FaultSpec("schema_mismatch_dlq", AMOUNT, 7, "dev")
    incident.plant(spec, lab)
    incident.run_failure_day(spec, lab)
    snapshot(lab, tmp_path / "bundle")
    thread = Thread.create(tmp_path / "thread.jsonl")
    thread.post(msg("opened"))
    team = Team(tmp_path / "bundle", lab / "acme", tmp_path / "work", Budget(tmp_path / "l.jsonl"), scripted_egress, "claude-haiku-5-5", "7f3a", ("investigator",))
    message = thread.post(team.speak(thread))
    assert message.type == "diagnosis", (message, (tmp_path / "work/02-investigator/turn.log").read_text())
    assert message.evidence[0].quote == "amount: expected int, got str"
    assert thread.state.turn.owner == "reviewer" and (team.calls, team.tool_calls) == (3, 2)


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
