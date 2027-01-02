"""The single agent's tools, with a small bundle and a copy of Acme's code. No AI."""

import json
import os
import shutil
from datetime import date
from decimal import Decimal
from hashlib import sha256
from pathlib import Path
from types import SimpleNamespace
from typing import get_args
from uuid import uuid4

import pytest

from pitwall import hire, solo
from pitwall.agent_container import Turn, TurnFailed
from pitwall.agents.loop import NO_ANSWER, ToolError
from pitwall.agents.prompts import prompt_of
from pitwall.agents.single import Answer, Workspace, solve
from pitwall.agents.tools import EditFile, Nothing, ReadFile
from pitwall.budget import Budget, BudgetExceeded
from pitwall.egress import Egress, EgressError
from pitwall.git import git
from pitwall.llm import RecordedLLM
from pitwall.patch_policy import check_patch
from pitwall.hire import cost_of, read_plain_file
from pitwall.solo import commit_edits
from pitwall.vocabulary import Category
from pitwall_lab.incident import start_history
from pitwall_lab.label import load_catalog
from pitwall_lab.pipeline import ACME, LEFTOVERS

ROOT = Path(__file__).parents[1]
CONTRACTS = "ingestion/acme_ingestion/contracts.py"


@pytest.fixture
def code(tmp_path: Path) -> Path:
    return Path(shutil.copytree(ACME, tmp_path / "code", ignore=shutil.ignore_patterns(*LEFTOVERS)))


@pytest.fixture
def evidence(tmp_path: Path) -> Path:
    for name, text in {
        "warehouse/dlq_samples.jsonl": '{"error": "amount: expected int, got str"}\n',
        "warehouse/table_counts.json": "{}\n",
        "warehouse/previous_day_samples.jsonl": "{}\n",
    }.items():
        (tmp_path / "evidence" / name).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / "evidence" / name).write_text(text)
    return tmp_path / "evidence"


@pytest.fixture
def workspace(evidence: Path, code: Path) -> Workspace:
    return Workspace(evidence, code)


def run(workspace: Workspace, name: str, arguments) -> str:
    return next(tool for tool in workspace.tools() if tool.name == name).run(arguments)


def test_a_recorded_turn_ends_with_an_answer_and_a_changed_file(evidence: Path, code: Path) -> None:
    llm = RecordedLLM(ROOT / "tests/recordings/single_amount.jsonl")
    llm._replies = [r | {"usage": {}} for r in llm._replies]  # the file has the names of the API
    result = solve(llm, evidence, code, "`dbt_build` failed.", date(2026, 1, 8), Decimal("0.50"))
    assert result.gave_up is None and result.tool_calls == 7
    assert result.answer.resolution_types == ["code_fix", "data_backfill"]
    assert 'int(row["amount"])' in (code / CONTRACTS).read_text()


def test_it_sees_the_code_and_what_it_may_edit(workspace: Workspace) -> None:
    files = run(workspace, "list_code", Nothing()).splitlines()
    assert f"{CONTRACTS} (you may edit this)" in files and "ingestion/acme_ingestion/http_client.py" in files
    assert "def find_error" in run(workspace, "read_code", ReadFile(file=CONTRACTS))


@pytest.mark.parametrize("file", ["../evidence/warehouse/table_counts.json", "/etc/hosts", "dbt", "nothing.py", "a\0b", "x" * 5_000])
def test_it_reads_nothing_outside_the_code(workspace: Workspace, file: str) -> None:
    with pytest.raises(ToolError, match="not a file of the code"):
        run(workspace, "read_code", ReadFile(file=file))
    with pytest.raises(ToolError):
        run(workspace, "read_evidence", ReadFile(file=f"../code/{CONTRACTS}"))
    if not file.startswith("../evidence"):  # from the evidence, this one leads back into it
        with pytest.raises(ToolError):
            run(workspace, "read_evidence", ReadFile(file=file))


@pytest.mark.parametrize(
    "file", ["ingestion/acme_ingestion/http_client.py", "dbt/tests/assert_invoices_complete.sql", "dbt/models/../tests/x.sql", "../x.sql"]
)
def test_it_edits_only_the_list(workspace: Workspace, file: str) -> None:
    for old in ("", "import"):
        with pytest.raises(ToolError, match="may not edit"):
            run(workspace, "edit_code", EditFile(file=file, old=old, new="x"))


def test_a_part_of_a_file_says_that_it_is_a_part(workspace: Workspace, evidence: Path) -> None:
    (evidence / "long.txt").write_text("\n".join(map(str, range(1, 501))))
    (evidence / "wide.txt").write_text("x" * 30_000)
    assert run(workspace, "read_evidence", ReadFile(file="long.txt")).endswith("\n200\n[lines 1 to 200 of 500]")
    assert run(workspace, "read_evidence", ReadFile(file="long.txt", offset=498)) == "499\n500\n[lines 499 to 500 of 500]"
    assert run(workspace, "read_evidence", ReadFile(file="wide.txt")).endswith("x\n[cut here: 10000 more characters in these lines]")
    assert "[" not in run(workspace, "read_evidence", ReadFile(file="warehouse/table_counts.json"))


def test_an_edit_needs_a_text_that_is_there_once(workspace: Workspace, code: Path) -> None:
    for old in ("no such text", "return"):
        with pytest.raises(ToolError, match="must be there once"):
            run(workspace, "edit_code", EditFile(file=CONTRACTS, old=old, new="x"))
    with pytest.raises(ToolError, match="exists"):
        run(workspace, "edit_code", EditFile(file=CONTRACTS, old="", new="x"))
    run(workspace, "edit_code", EditFile(file="dbt/models/staging/new.sql", old="", new="select 1\n"))
    assert (code / "dbt/models/staging/new.sql").read_text() == "select 1\n"


def answer(**changes) -> Answer:
    base = {
        "summary": "s",
        "category": "schema_drift.contract_field_changed",
        "origin_layer": "ingestion",
        "resolution_types": ["data_backfill"],
        "evidence": [{"file": "warehouse/dlq_samples.jsonl", "quote": "expected int, got str"}],
    }
    return Answer.model_validate(base | changes)


def test_the_answer_is_checked(workspace: Workspace) -> None:
    check = workspace.finish().run
    assert check(answer()) == "accepted"
    for file, quote in (("warehouse/dlq_samples.jsonl", "invented"), ("nothing.txt", "x"), ("../label.json", "x")):
        with pytest.raises(ToolError):
            check(answer(evidence=[{"file": file, "quote": quote}]))
    with pytest.raises(ToolError, match="changed no code"):
        check(answer(resolution_types=["code_fix"]))
    run(workspace, "edit_code", EditFile(file=CONTRACTS, old="def find_error", new="def  find_error"))
    with pytest.raises(ToolError, match="not in resolution_types"):
        check(answer())
    with pytest.raises(ValueError, match="human_step is needed here"):
        answer(resolution_types=["retry_wait"])
    answer(resolution_types=["retry_wait"], human_step={"action": "run it again in an hour", "target": "extract"})


def test_the_prompt_and_the_tools_give_nothing_away(workspace: Workspace) -> None:
    """Not that the problem was planted, and not which one it is."""
    text = prompt_of("single", 40, 1_140) + json.dumps([tool.to_dict() for tool in (*workspace.tools(), workspace.finish())])
    text = text.replace('"default"', "")  # a word of JSON Schema
    text = text.replace(json.dumps(list(get_args(Category)))[1:-1], "")  # every category is listed, so none stands out
    words = ["fault", "inject", "planted", "synthetic", "label", "benchmark", "amount", "currency", "as text", "contracts.py"]
    words += [template.id for template in load_catalog(ROOT / "faults/catalog.yaml")]
    assert [word for word in words if word in text.lower()] == []


@pytest.mark.parametrize("agent", ["investigator", "single"])
@pytest.mark.parametrize(
    "definition",
    [
        "- Only the evidence files, saved when the task failed, count as evidence. A code file does not.",
        "To replay the rows of a dead-letter queue is a `data_backfill`.",
    ],
    ids=["what counts as evidence", "a replay is a backfill"],
)
def test_every_agent_gets_the_two_definitions(agent: str, definition: str) -> None:
    """Without them, a model lost answers in block 9 that were right otherwise."""
    assert definition in " ".join(prompt_of(agent, 40, 1_140).split())


def test_the_prompt_does_not_change_by_accident() -> None:
    """Runs compare only with runs of the same prompt. To change it is fine, but then say so in LEARNING.md."""
    assert sha256(prompt_of("single", 40, 1_140).encode()).hexdigest()[:16] == "e2dc805504de6953"


# The Mac's side


@pytest.fixture
def repo(code: Path, tmp_path: Path) -> Path:
    folder = Path(shutil.copytree(code, tmp_path / "repo"))
    start_history(folder)
    return folder


def test_edits_become_one_commit_and_the_repository_stays_as_it_is(repo: Path, code: Path) -> None:
    base = git(repo, "rev-parse", "main").strip()
    assert commit_edits(repo, base, code) == base  # nothing changed
    (code / CONTRACTS).write_text("x = 1\n")
    (code / "dbt/models/new.sql").write_text("select 1\n")
    (code / "dbt/models/stg_accounts.sql").unlink()
    (code / "dbt/tests/assert_invoices_complete.sql").unlink()  # not on the list, so it does not go along
    (code / "secret.txt").write_text("x")
    commit = commit_edits(repo, base, code)
    changed = git(repo, "diff", "--name-status", base, commit).split()
    assert changed == ["A", "dbt/models/new.sql", "D", "dbt/models/stg_accounts.sql", "M", CONTRACTS]
    assert check_patch(repo, base, commit) == []
    assert git(repo, "status", "--porcelain") == "" and git(repo, "rev-parse", "HEAD").strip() == base


def test_a_link_in_the_edited_code_is_not_followed(repo: Path, code: Path, tmp_path: Path) -> None:
    (tmp_path / "secret").write_text("secret")
    (code / CONTRACTS).unlink()
    (code / CONTRACTS).symlink_to(tmp_path / "secret")
    with pytest.raises(OSError):
        commit_edits(repo, git(repo, "rev-parse", "main").strip(), code)
    with pytest.raises(OSError):
        read_plain_file(code / CONTRACTS)


@pytest.mark.parametrize("said", ["-1", "NaN", "Infinity", "cheap", "", "0.51"])
def test_a_cost_that_cannot_be_is_counted_as_all_of_it(said: str) -> None:
    assert cost_of(said, Decimal("0.50")) == Decimal("0.50")
    assert cost_of("0.12", Decimal("0.50")) == Decimal("0.12")


# A whole turn, with a container that only pretends


@pytest.fixture
def solve_with(monkeypatch, repo: Path, evidence: Path, tmp_path: Path):
    budget = Budget(tmp_path / "ledger.jsonl")

    def run(result: dict | None, exit_code: int = 0, edit: bool = False):
        def container(egress, command, readable, writable) -> Turn:
            assert budget.left("a") == 0  # set aside before the turn starts
            code, out = writable
            assert sorted(path.name for path in readable) == ["evidence", "task.json"]
            if edit:
                (code / CONTRACTS).write_text("x = 1\n")
            if result is not None:
                (out / "result.json").write_text(json.dumps({"cost": "0.10", "calls": 2, "tool_calls": 3, "gave_up": None} | result))
            return Turn(exit_code, "log")

        monkeypatch.setattr(hire, "run_in_container", container)
        monkeypatch.setattr(hire, "build_image", lambda: None)
        egress = SimpleNamespace(check_running=lambda: None)
        return solo.solve_alone("a", "failed", date(2026, 1, 8), evidence, repo, tmp_path / f"work-{uuid4().hex}", budget, egress, "claude-haiku-5-5")

    run.budget = budget
    return run


GOOD = answer(resolution_types=["code_fix"]).model_dump(mode="json")


def test_a_turn_becomes_a_diagnosis_and_a_patch(solve_with) -> None:
    solved = solve_with({"answer": GOOD}, edit=True)
    assert solved.diagnosis.category == GOOD["category"] and solved.patch.commit and solved.cost == Decimal("0.10")
    assert solve_with.budget.left("a") == Decimal("0.40")


def test_a_turn_without_an_answer(solve_with) -> None:
    solved = solve_with({"answer": None, "gave_up": NO_ANSWER})
    assert (solved.patch, solved.gave_up) == (None, NO_ANSWER) and solve_with.budget.left("a") == Decimal("0.40")


@pytest.mark.parametrize(
    "result, options",
    [
        ({"answer": GOOD}, {"exit_code": 1, "edit": True}),
        ({"answer": GOOD | {"evidence": [{"file": "warehouse/dlq_samples.jsonl", "quote": "invented"}]}}, {"edit": True}),
        ({"answer": GOOD}, {"edit": False}),
        ({"answer": answer().model_dump(mode="json")}, {"edit": True}),
    ],
    ids=["it crashed", "a quote that is not there", "code_fix without code", "code without code_fix"],
)
def test_what_comes_back_is_checked_again(solve_with, result: dict, options: dict) -> None:
    with pytest.raises(TurnFailed):
        solve_with(result, **options)


def test_a_turn_that_says_nothing_keeps_the_money(solve_with) -> None:
    with pytest.raises(TurnFailed, match="no result"):
        solve_with(None)
    assert solve_with.budget.left("a") == 0
    with pytest.raises(BudgetExceeded, match="nothing is left"):
        solve_with({"answer": None})


def test_without_squid_no_money_is_set_aside(repo: Path, evidence: Path, tmp_path: Path) -> None:
    budget = Budget(tmp_path / "ledger.jsonl")
    with pytest.raises(EgressError):
        solo.solve_alone("a", "f", date(2026, 1, 8), evidence, repo, tmp_path / "work", budget, Egress("pitwall-test-none"), "claude-haiku-5-5")
    assert budget.left("a") == Decimal("0.50")


def test_a_huge_file_or_a_pipe_is_not_read(tmp_path: Path) -> None:
    (tmp_path / "huge").write_bytes(b"x" * (hire.MAX_FILE + 1))
    with pytest.raises(ValueError, match="not a plain file"):
        read_plain_file(tmp_path / "huge")
    os.mkfifo(tmp_path / "pipe")
    with pytest.raises(ValueError, match="not a plain file"):
        read_plain_file(tmp_path / "pipe")


def test_the_copy_of_the_evidence_follows_no_link(tmp_path: Path) -> None:
    (tmp_path / "bundle").mkdir()
    (tmp_path / "label.json").write_text("what really happened")
    (tmp_path / "bundle/a.txt").write_text("a")
    (tmp_path / "bundle/link.txt").symlink_to("../label.json")
    hire.copy_bundle(tmp_path / "bundle", tmp_path / "copy")
    assert [path.name for path in (tmp_path / "copy").iterdir()] == ["a.txt"]
