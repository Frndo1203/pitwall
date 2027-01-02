"""The Mac's side of the single agent: gives it an amount and a copy of the code, and turns what comes back into a
diagnosis and a commit. Nothing that the container wrote is trusted to be what it should be."""

from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from pathlib import Path

from pitwall.agent_container import TurnFailed
from pitwall.agents.single import Answer
from pitwall.budget import Budget
from pitwall.egress import Egress
from pitwall.evidence import Evidence
from pitwall.git import git
from pitwall.hire import check_out, copy_bundle, read_plain_file, take_turn
from pitwall.messages import Diagnosis, Patch, parse
from pitwall.patch_policy import is_editable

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
    base = git(repo, "rev-parse", "--verify", "refs/heads/main^{commit}").strip()
    egress.check_running()  # before `work_dir` is used, so that a second try can have the same one
    code = work_dir / "code"
    check_out(repo, base, code)
    copy_bundle(bundle, work_dir / "evidence")
    task = {"agent": "single", "model": model, "symptom": symptom, "ds": str(ds)}
    came = take_turn(task, work_dir, ["evidence"], ["code"], budget, account, egress)
    numbers = {"cost": came.cost, "calls": came.calls, "tool_calls": came.tool_calls}
    if came.answer is None:
        return Solved(None, None, came.gave_up, **numbers)

    answer = Answer.model_validate(came.answer)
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
