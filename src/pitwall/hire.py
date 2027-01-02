"""The Mac's side of one turn: sets the money aside, starts the container, and reads what came back without trusting it."""

import json
import os
import re
import stat
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any

from pydantic import BaseModel, ConfigDict, Field

from pitwall.agent_container import NotStarted, TurnFailed, build_image, run_in_container
from pitwall.agents.loop import REASONS
from pitwall.budget import Budget, BudgetExceeded
from pitwall.egress import Egress
from pitwall.git import git

MAX_FILE = 2_000_000  # bytes


@dataclass(frozen=True)
class Came:
    answer: dict[str, Any] | None
    gave_up: str | None
    cost: Decimal
    calls: int
    tool_calls: int


def take_turn(
    task: dict[str, Any], work_dir: Path, readable: list[str], writable: list[str], budget: Budget, account: str, egress: Egress
) -> Came:
    """`work_dir` holds the folders that the turn gets, by name, and keeps what it wrote."""
    amount = budget.left(account)
    if not amount:
        raise BudgetExceeded(f"nothing is left for `{account}`")
    egress.check_running()  # before the money is set aside
    build_image()
    out, file = work_dir / "out", work_dir / "task.json"
    out.mkdir()
    file.write_text(json.dumps(task | {"provider": "anthropic", "amount": str(amount)}), encoding="utf-8")

    reservation = budget.reserve(account, amount)  # all of it, until the turn says what it used
    may_read, may_write = [work_dir / name for name in readable], [work_dir / name for name in writable]
    try:
        turn = run_in_container(egress, ["python", "-m", "pitwall.agents.turn"], [*may_read, file], [*may_write, out])
    except NotStarted:
        budget.settle(reservation, Decimal(0))
        raise
    (work_dir / "turn.log").write_text(turn.output, encoding="utf-8")
    if turn.exit_code:
        raise TurnFailed(f"the turn ended with code {turn.exit_code}. See turn.log in its folder")
    try:
        result = _Result.model_validate_json(read_plain_file(out / "result.json"))
    except (ValueError, OSError):  # what it cost is unknown, so all of it stays counted
        raise TurnFailed("the turn left no result that can be read. See its folder") from None
    cost = cost_of(result.cost, amount)
    budget.settle(reservation, cost)
    if result.broken:
        raise TurnFailed(reason_of(result.gave_up))
    gave_up = None if result.answer is not None else reason_of(result.gave_up)
    return Came(result.answer, gave_up, cost, result.calls, result.tool_calls)


class _Result(BaseModel):
    model_config = ConfigDict(strict=True)

    answer: dict[str, Any] | None
    gave_up: str | None
    broken: bool = False
    cost: str
    calls: int = Field(ge=0, le=1_000)
    tool_calls: int = Field(ge=0, le=1_000)


def reason_of(said: str | None) -> str:
    """Only reasons that our code can give. Anything else could be a message from the evidence to whoever reads it."""
    known = said in REASONS or re.fullmatch(r"the API answered \d{3}( \([a-z_]{1,40}\))?|no answer from the API: [A-Za-z]{1,40}", said or "")
    return said if known else "the turn gave no reason that we know"


def check_out(repo: Path, commit: str, folder: Path) -> None:
    """The files of a commit in a new folder. The repository does not notice."""
    folder.mkdir(parents=True)
    index = {"GIT_INDEX_FILE": str(folder.resolve().parent / "checkout-index")}
    git(repo, f"--work-tree={folder.resolve()}", "checkout", commit, "--", ".", env=index)


def read_plain_file(path: Path) -> str:
    """Of a folder that an agent could write. A link there could lead to any file of this computer."""
    handle = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with open(handle, "rb") as file:
        found = os.fstat(handle)
        if not stat.S_ISREG(found.st_mode) or found.st_size > MAX_FILE:
            raise ValueError(f"`{path.name}` is not a plain file, or is too large")
        return file.read().decode("utf-8")


def cost_of(said: str, amount: Decimal) -> Decimal:
    """A turn that says something impossible about its cost is counted at all it could have spent."""
    try:
        cost = Decimal(said)
    except InvalidOperation:
        return amount
    return cost if cost.is_finite() and 0 <= cost <= amount else amount


def copy_bundle(bundle: Path, evidence: Path) -> None:
    """The folder has a name that says nothing, and the label that sits next to the bundle stays behind."""
    for path in sorted(bundle.rglob("*")):
        if path.is_file() and not path.is_symlink():
            target = evidence / path.relative_to(bundle)
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(path.read_bytes())
