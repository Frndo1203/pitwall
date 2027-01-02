"""The order of the six checks, and what the Fixer gets to read. The sandbox is a fake one."""

import shutil
from pathlib import Path

import pytest

from git_helpers import commit_all
from pitwall.gate import Count, DayOutcome, SandboxError, merge, run_gate
from pitwall.git import git
from pitwall_lab.incident import start_history
from pitwall_lab.pipeline import ACME, LEFTOVERS
from thread_helpers import msg

CHECK = "assert_invoices_complete"
FULL = Count("fct_invoices", 41, 41)
SHORT = Count("fct_invoices", 41, 10)
BROKEN = DayOutcome(counts=(Count("fct_invoices", 41, 0),), failed=frozenset({CHECK}))
GREEN = DayOutcome(counts=(FULL,))
RINGS = DayOutcome(counts=(FULL,), failed=frozenset({CHECK}))  # without the broken row, nothing else is missing
LOUD = DayOutcome(failed=frozenset({"stg_invoices"}))


class FakeSandbox:
    def __init__(self, *outcomes: DayOutcome) -> None:
        self.outcomes, self.calls = list(outcomes), []

    def _next(self, call: str) -> DayOutcome:
        self.calls.append(call)
        return self.outcomes.pop(0)

    def reproduce(self, base: str) -> DayOutcome:
        return self._next("reproduce")

    def repair(self, commit: str, actions: tuple) -> DayOutcome:
        return self._next("repair")

    def next_day(self) -> DayOutcome:
        return self._next("next_day")

    def lose_a_row(self) -> DayOutcome:
        return self._next("lose_a_row")

    def lose_the_field(self) -> DayOutcome:
        return self._next("lose_the_field")


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    folder = Path(shutil.copytree(ACME, tmp_path / "acme", ignore=shutil.ignore_patterns(*LEFTOVERS)))
    start_history(folder)
    git(folder, "switch", "--quiet", "-c", "incident")
    return folder


@pytest.fixture
def good(repo: Path) -> str:
    with (repo / "ingestion/acme_ingestion/contracts.py").open("a") as file:
        file.write("# fixed\n")
    return commit_all(repo)


def main_of(repo: Path) -> str:
    return git(repo, "rev-parse", "main").strip()


def test_green_merges_this_exact_commit(repo: Path, good: str) -> None:
    sandbox = FakeSandbox(BROKEN, GREEN, GREEN, RINGS, LOUD)
    result = run_gate(msg("patch", commit=good[:7]), CHECK, repo, sandbox)
    assert (result.green, result.check, result.expected, result.found) == (True, CHECK, 41, 41)
    assert main_of(repo) == good
    assert sandbox.calls == ["reproduce", "repair", "next_day", "lose_a_row", "lose_the_field"]


@pytest.mark.parametrize(
    "outcomes, check, numbers",
    [
        ([GREEN], "problem_reproduces", (None, None)),
        ([BROKEN, BROKEN], "problem_gone", (41, 0)),
        ([BROKEN, DayOutcome(stopped="load", error_class="KeyError")], "problem_gone", (None, None)),
        ([BROKEN, DayOutcome(counts=(FULL, SHORT))], "problem_gone", (41, 10)),
        ([BROKEN, DayOutcome(counts=(FULL,), failed=frozenset({"stg_accounts"}))], "nothing_else_broke", (None, None)),
        ([BROKEN, GREEN, BROKEN], "stays_fixed", (41, 0)),
        ([BROKEN, GREEN, DayOutcome(counts=(FULL,), failed=frozenset({"stg_accounts"}))], "stays_fixed", (None, None)),
        ([BROKEN, GREEN, DayOutcome(stopped="load")], "stays_fixed", (None, None)),
        ([BROKEN, GREEN, DayOutcome(counts=(SHORT,))], "stays_fixed", (41, 10)),
        ([BROKEN, GREEN, GREEN, GREEN], "check_still_works", (None, None)),
        ([BROKEN, GREEN, GREEN, BROKEN], "check_still_works", (41, 0)),
        ([BROKEN, GREEN, GREEN, LOUD], "check_still_works", (None, None)),
        ([BROKEN, GREEN, GREEN, DayOutcome(counts=(FULL,), failed=frozenset({CHECK, "stg_accounts"}))], "check_still_works", (None, None)),
        ([BROKEN, GREEN, GREEN, RINGS, DayOutcome()], "check_still_works", (None, None)),
        ([BROKEN, GREEN, GREEN, DayOutcome(stopped="load")], "check_still_works", (None, None)),
    ],
)
def test_the_first_failure_stops_the_gate(repo: Path, good: str, outcomes: list, check: str, numbers: tuple) -> None:
    before = main_of(repo)
    sandbox = FakeSandbox(*outcomes)
    result = run_gate(msg("patch", commit=good), CHECK, repo, sandbox)
    assert (result.green, result.check, (result.expected, result.found)) == (False, check, numbers)
    assert main_of(repo) == before
    assert sandbox.outcomes == []


def test_the_fixer_gets_the_error_class(repo: Path, good: str) -> None:
    sandbox = FakeSandbox(BROKEN, DayOutcome(stopped="load", error_class="KeyError"))
    assert run_gate(msg("patch", commit=good), CHECK, repo, sandbox).error_class == "KeyError"


def test_a_sandbox_that_compared_nothing_is_an_error_not_a_green(repo: Path, good: str) -> None:
    with pytest.raises(ValueError, match="compared nothing"):
        run_gate(msg("patch", commit=good), CHECK, repo, FakeSandbox(BROKEN, DayOutcome()))


def test_main_that_cannot_run_is_not_the_fault_of_the_patch(repo: Path, good: str) -> None:
    with pytest.raises(SandboxError, match="load"):
        run_gate(msg("patch", commit=good), CHECK, repo, FakeSandbox(DayOutcome(stopped="load")))


def test_a_patch_that_deletes_the_check_never_reaches_the_sandbox(repo: Path) -> None:
    (repo / "dbt/tests/assert_invoices_complete.sql").unlink()
    sandbox = FakeSandbox()
    result = run_gate(msg("patch", commit=commit_all(repo)), CHECK, repo, sandbox)
    assert (result.green, result.check, sandbox.calls) == (False, "patch_allowed", [])


def test_an_unknown_commit_is_red(repo: Path) -> None:
    result = run_gate(msg("patch", commit="c0ffee1"), CHECK, repo, FakeSandbox())
    assert (result.green, result.check) == (False, "patch_allowed")


def test_a_branch_named_like_a_hash_is_not_the_commit(repo: Path, good: str) -> None:
    git(repo, "branch", "c0ffee1", good)
    result = run_gate(msg("patch", commit="c0ffee1"), CHECK, repo, FakeSandbox())
    assert result.text == "the commit does not exist"


def test_main_that_moved_during_the_run_stays(repo: Path, good: str) -> None:
    class Moving(FakeSandbox):
        def next_day(self) -> DayOutcome:
            git(repo, "switch", "--quiet", "main")
            (repo / "other.txt").write_text("x")
            self.moved_to = commit_all(repo)
            return super().next_day()

    sandbox = Moving(BROKEN, GREEN, GREEN, RINGS, DayOutcome(stopped="load"))
    result = run_gate(msg("patch", commit=good), CHECK, repo, sandbox)
    assert (result.green, result.check) == (False, "main_unchanged")
    assert main_of(repo) == sandbox.moved_to


def test_merge_compares_before_it_moves(repo: Path, good: str) -> None:
    base = main_of(repo)
    assert not merge(repo, good, good)
    assert main_of(repo) == base
    assert merge(repo, base, good)
    assert main_of(repo) == good
