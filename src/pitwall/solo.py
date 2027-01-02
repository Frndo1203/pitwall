"""The Mac's side of the single agent: gives it an amount and a copy of the code, and turns what comes back into a
diagnosis and a commit. Nothing that the container wrote is trusted to be what it should be."""

import json
import os
import stat
from dataclasses import dataclass
from datetime import date
from decimal import Decimal, InvalidOperation
from pathlib import Path

from pitwall.agent_container import TurnFailed, build_image, run_in_container
from pitwall.agents.single import Answer
from pitwall.budget import Budget, BudgetExceeded
from pitwall.egress import Egress
from pitwall.evidence import Evidence
from pitwall.git import git
from pitwall.messages import Diagnosis, Patch, parse
from pitwall.patch_policy import is_editable

MAX_FILE = 2_000_000  # bytes
COMMITTER = {f"GIT_{role}_{key}": value for role in ("AUTHOR", "COMMITTER") for key, value in (("NAME", "Pitwall"), ("EMAIL", "pitwall@acme.example"))}  # fmt: skip


@dataclass(frozen=True)
class Solved:
    diagnosis: Diagnosis | None
    patch: Patch | None
    gave_up: str | None
    cost: Decimal
    calls: int = 0
    tool_calls: int = 0


def solve_alone(
    account: str, symptom: str, ds: date, bundle: Path, repo: Path, work_dir: Path, budget: Budget, egress: Egress, model: str
) -> Solved:
    """`work_dir` is new, and keeps what the agent saw and did. `account` is the name in the ledger: the incident, or the
    incident and the model when several solve the same one, because each has the limit for itself."""
    amount = budget.left(account)
    if not amount:
        raise BudgetExceeded(f"nothing is left for `{account}`")
    egress.check_running()  # before the money is set aside
    build_image()
    base = git(repo, "rev-parse", "--verify", "refs/heads/main^{commit}").strip()
    code, out, task = work_dir / "code", work_dir / "out", work_dir / "task.json"
    for folder in (code, out):
        folder.mkdir(parents=True)
    git(repo, f"--work-tree={code.resolve()}", "checkout", base, "--", ".", env={"GIT_INDEX_FILE": str(work_dir.resolve() / "checkout-index")})
    evidence = work_dir / "evidence"
    _copy_bundle(bundle, evidence)
    task.write_text(json.dumps({"provider": "anthropic", "model": model, "symptom": symptom, "ds": str(ds), "amount": str(amount)}))

    reservation = budget.reserve(account, amount)  # all of it, until the turn says what it used
    turn = run_in_container(egress, ["python", "-m", "pitwall.agents.turn"], [evidence, task], [code, out])
    (work_dir / "turn.log").write_text(turn.output, encoding="utf-8")
    if turn.exit_code:
        raise TurnFailed(f"the turn ended with code {turn.exit_code}. See turn.log in its folder")
    result = json.loads(read_plain_file(out / "result.json"))
    cost = _cost(result, amount)
    budget.settle(reservation, cost)
    numbers = {"cost": cost, "calls": int(result["calls"]), "tool_calls": int(result["tool_calls"])}
    if result["answer"] is None:
        return Solved(None, None, str(result["gave_up"])[:200], **numbers)

    answer = Answer.model_validate(result["answer"])
    if not all(Evidence(bundle).contains(quote.file, quote.quote) for quote in answer.evidence):
        raise TurnFailed("the answer quotes something that is not in the evidence")
    diagnosis = parse(
        {"type": "diagnosis", "from": "investigator", "text": answer.summary}
        | answer.model_dump(mode="json", include={"category", "origin_layer", "resolution_types", "evidence", "human_step"})
    )
    commit = commit_edits(repo, base, code)
    if (commit != base) != ("code_fix" in answer.resolution_types):
        raise TurnFailed("the changed code and the answer do not say the same")
    actions = [action.model_dump(mode="json") for action in answer.actions]
    patch = parse({"type": "patch", "from": "fixer", "text": answer.summary, "commit": commit, "actions": actions})
    return Solved(diagnosis, patch, None, **numbers)


def commit_edits(repo: Path, base: str, code: Path) -> str:
    """One commit on top of `base` with the changed files that the agent may edit. No branch, index or file of the
    repository changes. Returns `base` if nothing changed."""
    env = {"GIT_INDEX_FILE": str(code.resolve().parent / "commit-index")} | COMMITTER
    git(repo, "read-tree", base, env=env)
    before = set(git(repo, "ls-tree", "-r", "-z", "--name-only", base).split("\0")[:-1])
    after = {path.relative_to(code).as_posix() for path in code.rglob("*") if is_editable(path.relative_to(code).as_posix())}
    for name in sorted(after):
        staged = code.resolve().parent / "blob"
        staged.write_text(read_plain_file(code / name), encoding="utf-8")
        blob = git(repo, "hash-object", "-w", "--no-filters", str(staged)).strip()
        git(repo, "update-index", "--add", "--cacheinfo", f"100644,{blob},{name}", env=env)
    for name in sorted(name for name in before - after if is_editable(name)):
        git(repo, "update-index", "--force-remove", name, env=env)
    tree = git(repo, "write-tree", env=env).strip()
    if tree == git(repo, "rev-parse", f"{base}^{{tree}}").strip():
        return base
    return git(repo, "commit-tree", tree, "-p", base, "-m", "Repair the daily pipeline", env=env).strip()


def read_plain_file(path: Path) -> str:
    """Of a folder that an agent could write. A link there could lead to any file of this computer."""
    handle = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with open(handle, "rb") as file:
        found = os.fstat(handle)
        if not stat.S_ISREG(found.st_mode) or found.st_size > MAX_FILE:
            raise ValueError(f"`{path.name}` is not a plain file, or is too large")
        return file.read().decode("utf-8")


def _cost(result: dict, amount: Decimal) -> Decimal:
    """A turn that says something impossible about its cost is counted at all it could have spent."""
    try:
        cost = Decimal(result["cost"])
    except (KeyError, TypeError, InvalidOperation):
        return amount
    return cost if cost.is_finite() and cost >= 0 else amount


def _copy_bundle(bundle: Path, evidence: Path) -> None:
    """The folder has a name that says nothing, and the label that sits next to the bundle stays behind."""
    for path in sorted(bundle.rglob("*")):
        if path.is_file() and not path.is_symlink():
            target = evidence / path.relative_to(bundle)
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(path.read_bytes())
