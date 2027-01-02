"""Check 1 of the gate: which changes the Fixer may make at all. Reads git only, and runs nothing."""

import re
import subprocess
import unicodedata
from pathlib import Path
from tempfile import TemporaryDirectory

from pitwall.git import git, git_bytes

EDITABLE = {f"ingestion/acme_ingestion/{name}.py" for name in ("extract", "contracts", "load")}
# Small letters only: for the disk of a Mac, `Extra.sql` and `extra.sql` are one file, and the gate would test just one.
MODEL = re.compile(r"dbt/models/(?:[a-z0-9_]+/)*[a-z0-9_]+\.sql")
MAX_CHANGED_LINES = 80
MAX_LINE = 300  # characters, so that a line is something a person can read
PLAIN_FILE = "100644"
DELETED = "000000"


def check_patch(repo: Path, base: str, commit: str) -> list[str]:
    """What is wrong with the patch. `base` and `commit` are full hashes."""
    if commit == base:
        return []  # no change of code: the repair is only actions
    if not _is_well_formed(repo, commit):
        return ["the commit has a folder that git itself would never write"]
    problems = []
    # Commits in between would reach `main` too, and nobody would have looked at them.
    if git(repo, "rev-list", "--parents", "-n", "1", commit).split()[1:] != [base]:
        problems.append("the patch must be a single commit on top of `main`")

    diff = ["diff-tree", "-r", "-z", "--no-renames", "--no-ext-diff", "--no-textconv"]
    parts = git(repo, *diff, "--raw", "--no-abbrev", base, commit).split("\0")[:-1]
    for change, path in zip(parts[::2], parts[1::2], strict=True):
        _, mode, _, blob, _ = change.split()
        shown = repr(path[:100])
        if not is_editable(path):
            problems.append(f"{shown}: not on the list of editable files")
        elif mode not in (PLAIN_FILE, DELETED):
            problems.append(f"{shown}: must be a plain file")
        elif mode == PLAIN_FILE and not _is_readable(repo, blob):
            problems.append(f"{shown}: has very long lines or hidden characters, or is not text")

    numbers = git(repo, *diff, "--numstat", base, commit).split("\0")[:-1]
    # `-` is a file that is not text, which is already refused above.
    changed = sum(int(count) for line in numbers for count in line.split("\t")[:2] if count != "-")
    if changed > MAX_CHANGED_LINES:
        problems.append(f"{changed} changed lines, and the limit is {MAX_CHANGED_LINES}")
    return problems


def is_editable(path: str) -> bool:
    return path in EDITABLE or MODEL.fullmatch(path) is not None


def _is_well_formed(repo: Path, commit: str) -> bool:
    """Git's plumbing can store a folder that lists a name twice, a file named `..`, or one with a `/` in its name."""
    with TemporaryDirectory() as folder:
        try:
            git(repo, "read-tree", commit, env={"GIT_INDEX_FILE": f"{folder}/index"})  # refuses `..` and `.git`
        except subprocess.CalledProcessError:
            return False
    paths = git(repo, "ls-tree", "-r", "-t", "-z", "--name-only", commit).split("\0")[:-1]
    folders = {path.rpartition("/")[0] for path in paths} - {""}
    return len(set(paths)) == len(paths) and folders <= set(paths)


def _is_readable(repo: Path, blob: str) -> bool:
    """A person must be able to read the patch. Git ends a line at \\n only, and Python also at \\r or \\f,
    so one line for git could be a whole program."""
    try:
        text = git_bytes(repo, "cat-file", "blob", blob).decode("utf-8")
    except UnicodeDecodeError:
        return False
    lines = text.removesuffix("\n").split("\n") if text else []
    return all(map(_is_visible, text)) and lines == text.splitlines() and all(len(line) <= MAX_LINE for line in lines)


def _is_visible(char: str) -> bool:
    """A list of what may appear. Unicode has too many invisible characters, and they can spell a hidden message."""
    if char.isascii():
        return char.isprintable() or char in "\n\t"
    if unicodedata.category(char)[0] in "PSN":  # punctuation, symbols and digits
        return char != "\u2800"  # an empty braille cell
    return unicodedata.name(char, "").startswith("LATIN ")
