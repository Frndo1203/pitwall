"""The single agent's tools, with a small bundle and a copy of Acme's code. No AI."""

import json
import shutil
from datetime import date
from decimal import Decimal
from pathlib import Path
from typing import get_args

import pytest

from pitwall.agents.loop import ToolError
from pitwall.agents.single import PROMPT, Answer, EditFile, Nothing, ReadFile, Workspace, solve
from pitwall.git import git
from pitwall.llm import RecordedLLM
from pitwall.patch_policy import check_patch
from pitwall.solo import _cost, commit_edits, read_plain_file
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


@pytest.mark.parametrize("file", ["../evidence/warehouse/table_counts.json", "/etc/hosts", "dbt", "nothing.py"])
def test_it_reads_nothing_outside_the_code(workspace: Workspace, file: str) -> None:
    with pytest.raises(ToolError, match="not a file of the code"):
        run(workspace, "read_code", ReadFile(file=file))
    with pytest.raises(ToolError):
        run(workspace, "read_evidence", ReadFile(file=f"../code/{CONTRACTS}"))


@pytest.mark.parametrize(
    "file", ["ingestion/acme_ingestion/http_client.py", "dbt/tests/assert_invoices_complete.sql", "dbt/models/../tests/x.sql", "../x.sql"]
)
def test_it_edits_only_the_list(workspace: Workspace, file: str) -> None:
    for old in ("", "import"):
        with pytest.raises(ToolError, match="may not edit"):
            run(workspace, "edit_code", EditFile(file=file, old=old, new="x"))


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
    with pytest.raises(ValueError, match="human_step"):
        answer(resolution_types=["retry_wait"])


def test_the_prompt_and_the_tools_give_nothing_away(workspace: Workspace) -> None:
    """Not that the problem was planted, and not which one it is."""
    text = PROMPT.read_text() + json.dumps([tool.to_dict() for tool in (*workspace.tools(), workspace.finish())])
    text = text.replace('"default"', "")  # a word of JSON Schema
    text = text.replace(json.dumps(list(get_args(Category)))[1:-1], "")  # every category is listed, so none stands out
    words = ["fault", "inject", "planted", "synthetic", "label", "benchmark", "amount", "currency", "as text"]
    words += [template.id for template in load_catalog(ROOT / "faults/catalog.yaml")]
    assert [word for word in words if word in text.lower()] == []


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


@pytest.mark.parametrize("said", [{}, {"cost": None}, {"cost": "-1"}, {"cost": "NaN"}, {"cost": "cheap"}])
def test_a_cost_that_cannot_be_is_counted_as_all_of_it(said: dict) -> None:
    assert _cost(said, Decimal("0.50")) == Decimal("0.50")
    assert _cost({"cost": "0.12"}, Decimal("0.50")) == Decimal("0.12")
