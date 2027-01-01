"""The agents read the bundle through this class, so it must not show anything else."""

from pathlib import Path

import pytest

from pitwall.evidence import Evidence, OutsideBundle


@pytest.fixture
def evidence(tmp_path: Path) -> Evidence:
    (tmp_path / "label.json").write_text("the answer")
    bundle = tmp_path / "bundle"
    (bundle / "dbt").mkdir(parents=True)
    (bundle / "log.txt").write_text("one\ntwo\nthree\nfour\n")
    (bundle / "dbt" / "run.json").write_text('{"status": "fail"}')
    (bundle / "link.json").symlink_to("../label.json")
    (bundle / "folder").symlink_to("..")
    return Evidence(bundle)


def test_lists_only_the_files_of_the_bundle(evidence: Evidence) -> None:
    assert evidence.list_files() == ["dbt/run.json", "log.txt"]


def test_reads_a_few_lines_at_a_time(evidence: Evidence) -> None:
    assert evidence.read("log.txt", offset=1, limit=2) == "two\nthree"
    assert evidence.read("log.txt").startswith("one\ntwo")
    assert evidence.read("log.txt", offset=99) == ""


@pytest.mark.parametrize("offset, limit", [(-1, 5), (0, 0), (0, -1)])
def test_refuses_a_senseless_range(evidence: Evidence, offset: int, limit: int) -> None:
    with pytest.raises(ValueError):
        evidence.read("log.txt", offset, limit)


@pytest.mark.parametrize("escape", ["../label.json", "dbt/../../label.json", "link.json", "folder/label.json", "ABSOLUTE"])
def test_path_escape_refused(evidence: Evidence, tmp_path: Path, escape: str) -> None:
    file = str(tmp_path / "label.json") if escape == "ABSOLUTE" else escape
    with pytest.raises(OutsideBundle):
        evidence.read(file)
    with pytest.raises(OutsideBundle):
        evidence.contains(file, "the answer")


def test_finds_only_the_exact_quote(evidence: Evidence) -> None:
    assert evidence.contains("dbt/run.json", '"status": "fail"')
    assert not evidence.contains("dbt/run.json", "status: fail")
    assert not evidence.contains("log.txt", "")
    assert not evidence.contains("log.txt", "\n")


@pytest.mark.parametrize("file", ["nope.json", "dbt", ""])
def test_a_missing_file_is_an_error_that_hides_the_computer(evidence: Evidence, tmp_path: Path, file: str) -> None:
    with pytest.raises(FileNotFoundError) as error:
        evidence.read(file)
    assert str(tmp_path) not in str(error.value)


def test_a_very_long_line_is_cut(evidence: Evidence, tmp_path: Path) -> None:
    (tmp_path / "bundle" / "log.txt").write_text("x" * 20_005)
    assert evidence.read("log.txt") == "x" * 20_000 + "\n[cut here: 5 more characters]"
