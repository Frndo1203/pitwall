"""A turn in its container: the official SDK works, and the key is not there. Needs Docker. Fake key, fake server."""

import json
import os
from pathlib import Path

import pytest

from egress_helpers import HERE, KEY
from pitwall import agent_container
from pitwall.agent_container import PLACEHOLDER, TurnTooLong, run_in_container
from pitwall.docker import DockerError, docker
from pitwall.egress import Egress, FakeApi

pytestmark = pytest.mark.integration


@pytest.fixture
def folders(tmp_path: Path) -> tuple[Path, Path]:
    """Evidence that the agent may read, next to a label that it may not, and a folder for its answer."""
    (tmp_path / "evidence").mkdir()
    (tmp_path / "evidence" / "log.txt").write_text("36 rows refused")
    (tmp_path / "label.json").write_text("the answer")
    (tmp_path / "out").mkdir()
    return tmp_path / "evidence", tmp_path / "out"


def turns_left(egress: Egress) -> list[str]:
    return [name for name in docker("ps", "--all", "--format", "{{.Names}}").splitlines() if name.startswith(f"{egress.name}-turn")]


def test_a_turn_with_the_official_sdk(egress: Egress, fake_api: FakeApi, folders: tuple[Path, Path], capfd) -> None:
    evidence, out = folders
    script = HERE / "sdk_turn.py"
    assert run_in_container(egress, ["python", "/srv/sdk_turn.py"], [evidence, script], [out]) == 7
    found = json.loads(capfd.readouterr().out)

    assert found["reply"] == "hello from the fake API"
    request = json.loads([line for line in docker("logs", fake_api.network).splitlines() if line.startswith("{")][-1])
    headers = [(name.lower(), value) for name, value in request["headers"]]
    assert [value for name, value in headers if name == "x-api-key"] == [KEY]
    assert PLACEHOLDER not in str(headers)

    # Nothing secret, and nothing that was not listed.
    assert KEY not in json.dumps(found)
    assert found["env"]["ANTHROPIC_API_KEY"] == PLACEHOLDER
    assert found["srv"] == ["ca", "evidence", "out", "sdk_turn.py"]
    assert "36 rows refused" in found["text"] and "the answer" not in found["text"]
    assert found["sockets"] == []
    assert found["modules"] == {"pitwall": True, "pitwall_lab": False, "duckdb": False, "fastapi": False}
    assert not [file for file in found["files"] if "label" in file or "catalog" in file or "injector" in file]
    assert [path for path, yes in found["can write"].items() if yes] == ["/srv/out/x"]
    assert (out / "x").read_text() == "x"
    assert found["uid"] == os.getuid() != 0
    assert turns_left(egress) == []


def test_a_turn_that_takes_too_long_is_stopped(egress: Egress, monkeypatch) -> None:
    monkeypatch.setattr(agent_container, "TURN_SECONDS", 2)
    with pytest.raises(TurnTooLong):
        run_in_container(egress, ["sleep", "60"], [], [])
    assert turns_left(egress) == []


def test_without_squid_there_is_no_turn() -> None:
    with pytest.raises(DockerError, match="pitwall-test-none-agents not found"):
        run_in_container(Egress("pitwall-test-none"), ["true"], [], [])
    assert "pitwall-test-none" not in docker("volume", "ls")


def test_a_path_that_does_not_exist_or_hides_the_ca_is_refused(egress: Egress, tmp_path: Path) -> None:
    with pytest.raises(FileNotFoundError):
        run_in_container(egress, ["true"], [tmp_path / "missing"], [])
    assert not (tmp_path / "missing").exists()
    (tmp_path / "ca").mkdir()
    with pytest.raises(ValueError, match="under this name"):
        run_in_container(egress, ["true"], [tmp_path / "ca"], [])
