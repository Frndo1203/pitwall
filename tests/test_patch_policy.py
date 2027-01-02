"""The first check of the gate: a patch outside the list never runs."""

import shutil
from collections.abc import Callable
from pathlib import Path

import pytest

from git_helpers import commit_all
from pitwall.git import git
from pitwall.patch_policy import check_patch
from pitwall_lab.incident import start_history
from pitwall_lab.pipeline import ACME, LEFTOVERS

INGESTION = "ingestion/acme_ingestion"


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    folder = Path(shutil.copytree(ACME, tmp_path / "acme", ignore=shutil.ignore_patterns(*LEFTOVERS)))
    start_history(folder)
    return folder


def problems(repo: Path, change: Callable[[], object]) -> list[str]:
    base = git(repo, "rev-parse", "HEAD").strip()
    change()
    return check_patch(repo, base, commit_all(repo))


def append(path: Path, text: str) -> Callable[[], object]:
    def change() -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("a", newline="") as file:
            file.write(text)

    return change


@pytest.mark.parametrize(
    "file",
    [*(f"{INGESTION}/{name}.py" for name in ("contracts", "extract", "load")), "dbt/models/fct_invoices.sql", "dbt/models/new/extra.sql"],
)
def test_a_listed_file_may_change(repo: Path, file: str) -> None:
    assert problems(repo, append(repo / file, "-- x\n" * 80)) == []


@pytest.mark.parametrize(
    "file",
    [
        "dbt/tests/assert_invoices_complete.sql",
        "dbt/models/sources.yml",
        "dbt/models/custom.py",
        "dbt/models.sql",
        "dbt/macros/count.sql",
        "dbt/dbt_project.yml",
        f"{INGESTION}/http_client.py",
        f"{INGESTION}/replay.py",
        f"{INGESTION}/new.py",
        "ingestion/duckdb.py",
        "dags/acme_daily.py",
        ".gitattributes",
    ],
)
def test_any_other_file_is_refused(repo: Path, file: str) -> None:
    assert problems(repo, append(repo / file, "x\n")) == [f"{file}: not on the list of editable files"]


def test_deleting_or_moving_a_check_is_refused(repo: Path) -> None:
    check = repo / "dbt/tests/assert_invoices_complete.sql"
    expected = ["dbt/tests/assert_invoices_complete.sql: not on the list of editable files"]
    # As a move, git could show only the new name, which is on the list.
    assert problems(repo, lambda: check.rename(repo / "dbt/models/moved.sql")) == expected


def test_a_link_or_a_program_is_refused(repo: Path) -> None:
    def link() -> None:
        (repo / "dbt/models/stg_accounts.sql").unlink()
        (repo / "dbt/models/stg_accounts.sql").symlink_to("/etc/passwd")
        (repo / INGESTION / "load.py").chmod(0o755)

    assert problems(repo, link) == [
        "dbt/models/stg_accounts.sql: must be a plain file",
        f"{INGESTION}/load.py: must be a plain file",
    ]


def test_81_changed_lines_are_refused(repo: Path) -> None:
    assert problems(repo, append(repo / INGESTION / "load.py", "#\n" * 81)) == ["81 changed lines, and the limit is 80"]


def test_removed_lines_count_too_and_files_add_up(repo: Path) -> None:
    def change() -> None:
        (repo / INGESTION / "contracts.py").write_text("")
        append(repo / INGESTION / "load.py", "#\n" * 41)()

    removed = len((repo / INGESTION / "contracts.py").read_text().splitlines())
    assert problems(repo, change) == [f"{removed + 41} changed lines, and the limit is 80"]


@pytest.mark.parametrize("text", ["a = 1\rb = 2\n", "a = 1\x0cb = 2\n", "a = 1\u2028b = 2\n", "\0\n"])
def test_lines_hidden_from_git_are_refused(repo: Path, text: str) -> None:
    """Git counts one line in each of these."""
    assert problems(repo, append(repo / INGESTION / "load.py", text)) == [
        f"{INGESTION}/load.py: has characters that hide lines, or is not text"
    ]


def test_bytes_that_are_not_text_are_refused(repo: Path) -> None:
    change = lambda: (repo / INGESTION / "load.py").write_bytes(b"# \xff\n")  # noqa: E731
    assert f"{INGESTION}/load.py: has characters that hide lines, or is not text" in problems(repo, change)


def test_an_empty_file_is_text(repo: Path) -> None:
    assert problems(repo, lambda: (repo / "dbt/models/stg_accounts.sql").write_text("")) == []


def test_a_commit_in_between_is_refused(repo: Path) -> None:
    """Its content would enter the history of `main` although the final difference does not show it."""
    base = git(repo, "rev-parse", "HEAD").strip()
    append(repo / "secret.txt", "x")()
    commit_all(repo)
    (repo / "secret.txt").unlink()
    append(repo / INGESTION / "load.py", "#\n")()
    assert check_patch(repo, base, commit_all(repo)) == ["the patch must be a single commit on top of `main`"]


def test_no_change_of_code_is_allowed(repo: Path) -> None:
    head = git(repo, "rev-parse", "HEAD").strip()
    assert check_patch(repo, head, head) == []
