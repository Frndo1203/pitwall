"""Check 1 of the gate: which changes the Fixer may make at all. Reads git only, and runs nothing."""

from pathlib import Path

from pitwall.git import git, git_bytes

EDITABLE = {f"ingestion/acme_ingestion/{name}.py" for name in ("extract", "contracts", "load")}
MAX_CHANGED_LINES = 80
PLAIN_FILE = "100644"
DELETED = "000000"


def check_patch(repo: Path, base: str, commit: str) -> list[str]:
    """What is wrong with the patch. `base` and `commit` are full hashes."""
    if commit == base:
        return []  # no change of code: the repair is only actions
    problems = []
    # Commits in between would reach `main` too, and nobody would have looked at them.
    if git(repo, "rev-list", "--parents", "-n", "1", commit).split()[1:] != [base]:
        problems.append("the patch must be a single commit on top of `main`")

    diff = ["diff-tree", "-r", "-z", "--no-renames", "--no-ext-diff", "--no-textconv"]
    parts = git(repo, *diff, "--raw", "--no-abbrev", base, commit).split("\0")[:-1]
    for change, path in zip(parts[::2], parts[1::2], strict=True):
        _, mode, _, blob, _ = change.split()
        if not is_editable(path):
            problems.append(f"{path}: not on the list of editable files")
        elif mode not in (PLAIN_FILE, DELETED):
            problems.append(f"{path}: must be a plain file")
        elif mode == PLAIN_FILE and _hides_lines(repo, blob):
            problems.append(f"{path}: has characters that hide lines, or is not text")

    numbers = git(repo, *diff, "--numstat", base, commit).split("\0")[:-1]
    # `-` is a file that is not text, which is already refused above.
    changed = sum(int(count) for line in numbers for count in line.split("\t")[:2] if count != "-")
    if changed > MAX_CHANGED_LINES:
        problems.append(f"{changed} changed lines, and the limit is {MAX_CHANGED_LINES}")
    return problems


def is_editable(path: str) -> bool:
    return path in EDITABLE or (path.startswith("dbt/models/") and path.endswith(".sql"))


def _hides_lines(repo: Path, blob: str) -> bool:
    """Git ends a line at \\n only. Python also ends one at \\r or \\f, so one line for git could be a whole program."""
    try:
        text = git_bytes(repo, "cat-file", "blob", blob).decode("utf-8")
    except UnicodeDecodeError:
        return True
    return "\0" in text or len(text.splitlines()) != len(text.removesuffix("\n").split("\n")) * bool(text)
