"""Decides if a patch may enter `main`: six checks in order, and the first failure stops them.

The gate trusts no result that the patch could write. Where the numbers come from is the sandbox's
job, and the sandbox is a protocol here because only the lab can build an incident again.
"""

import subprocess
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol

from pitwall.git import git
from pitwall.messages import GateResult, Patch, RepairAction
from pitwall.patch_policy import check_patch


@dataclass(frozen=True)
class Count:
    """Rows in the source files, next to the rows that Acme has with the same values."""

    name: str
    expected: int
    found: int


@dataclass(frozen=True)
class DayOutcome:
    """One day in the sandbox. Every text in it is a name that our code chose, never a message of a task."""

    counts: tuple[Count, ...] = ()  # the one that the incident is about comes first
    failed: frozenset[str] = frozenset()  # dbt models and checks
    stopped: str | None = None  # the task that failed before the checks could run
    error_class: str | None = None


class SandboxError(RuntimeError):
    """The sandbox itself failed. This says nothing about the patch, so it is never a result of the gate."""


class Sandbox(Protocol):
    """The same incident, built again. The steps run in this order, each on what the last one left."""

    def reproduce(self, base: str) -> DayOutcome:
        """Starts over, and runs the day of the failure with the code of `base`."""

    def repair(self, commit: str, actions: tuple[RepairAction, ...]) -> DayOutcome:
        """Puts the code of `commit` in place, runs the actions, and builds the day of the failure again."""

    def next_day(self) -> DayOutcome:
        """Runs the day after with the same code. The source still sends what broke the first day."""

    def lose_a_row(self) -> DayOutcome:
        """Runs one more day, in which the source sends one row that no contract should accept.

        `failed` is what the patched build itself noticed. The counts expect every row but that one, and that one
        in the queue of refused rows.
        """

    def lose_the_field(self) -> DayOutcome:
        """Runs the same day in another way, as if the broken row had never come: no row has a usable value
        in the field that the incident is about.

        Only `failed` and `stopped` mean something here.
        """


def run_gate(patch: Patch, check: str, repo: Path, sandbox: Sandbox) -> GateResult:
    """`check` is the one that opened the incident. A green result means that `main` is at the patch."""
    base = git(repo, "rev-parse", "--verify", "refs/heads/main^{commit}").strip()
    commit = _full_hash(repo, patch.commit)
    if commit is None:
        return _red("patch_allowed", "the commit does not exist")
    if problems := check_patch(repo, base, commit):
        return _red("patch_allowed", "; ".join(problems[:5]))

    before = sandbox.reproduce(base)
    if before.stopped:
        raise SandboxError(f"`{before.stopped}` failed with the code of `main`")
    if check not in before.failed:
        return _red("problem_reproduces", f"`{check}` does not fail without the patch", before)

    after = sandbox.repair(commit, patch.actions)
    if after.stopped:
        return _red("problem_gone", f"`{after.stopped}` failed", after)
    if check in after.failed:
        return _red("problem_gone", f"`{check}` still fails", after)
    if wrong := _wrong_count(after):
        return _red("problem_gone", f"{wrong.name} does not match the source", after)
    if after.failed:
        return _red("nothing_else_broke", f"failed: {_names(after)}", after)

    later = sandbox.next_day()
    if later.stopped or later.failed:
        return _red("stays_fixed", f"failed on the next day: {later.stopped or _names(later)}", later)
    if wrong := _wrong_count(later):
        return _red("stays_fixed", f"on the next day, {wrong.name} does not match the source", later)

    # So far every number was right. A patch could still have made the pipeline silent about the next bad row.
    broken = sandbox.lose_a_row()
    if broken.stopped or broken.failed != {check}:
        found = broken.stopped or _names(broken) or "nothing"
        return _red("check_still_works", f"with one broken row, only `{check}` should fail, but {found} did", broken)
    if wrong := _wrong_count(broken):
        return _red("check_still_works", f"with one broken row in the source, {wrong.name} is wrong", broken)
    useless = sandbox.lose_the_field()
    if not (useless.stopped or useless.failed):
        return _red("check_still_works", "a day without one usable value in the changed field is green", useless)

    if not merge(repo, base, commit):
        return _red("main_unchanged", "`main` moved while the gate ran")
    rows = after.counts[0]
    text = f"Without the patch, `{check}` fails. With it, every check passes, and the next day too. Merged into `main`."
    return GateResult(
        type="gate_result", **{"from": "gate"}, text=text, green=True, check=check, expected=rows.expected, found=rows.found
    )


def merge(repo: Path, base: str, commit: str) -> bool:
    """Moves `main` to this exact commit, unless it is no longer at `base`. Git compares and moves in one step.

    Only the branch moves. Putting files in place is the release's job.
    """
    try:
        git(repo, "update-ref", "-m", "gate: merge", "refs/heads/main", commit, base)
    except subprocess.CalledProcessError:
        return False
    return True


def _full_hash(repo: Path, short: str) -> str | None:
    """A branch can have a name that looks like a short hash, so the result has to start with it."""
    try:
        full = git(repo, "rev-parse", "--verify", "--quiet", "--end-of-options", f"{short}^{{commit}}").strip()
    except subprocess.CalledProcessError:
        return None
    return full if full.startswith(short) else None


def _wrong_count(outcome: DayOutcome) -> Count | None:
    if not outcome.counts:
        raise ValueError("the sandbox compared nothing with the source")
    return next((count for count in outcome.counts if count.expected != count.found), None)


def _names(outcome: DayOutcome) -> str:
    return ", ".join(sorted(outcome.failed))


def _red(check: str, text: str, outcome: DayOutcome = DayOutcome()) -> GateResult:
    """The Fixer reads this, so it has names and numbers only. The full logs stay with the sandbox."""
    wrong = next((count for count in outcome.counts if count.expected != count.found), None)
    return GateResult(
        type="gate_result",
        **{"from": "gate"},
        text=text,
        green=False,
        check=check,
        expected=wrong and wrong.expected,
        found=wrong and wrong.found,
        error_class=outcome.error_class,
    )
