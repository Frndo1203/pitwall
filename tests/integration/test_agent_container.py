"""A turn in its container: the official SDK works, and the key is not there. Needs Docker. Fake key, fake server."""

import json
import os
import subprocess
import sys
from pathlib import Path
from time import monotonic, sleep

import pytest

from egress_helpers import HERE, KEY, NAME, PYTHON
from pitwall import agent_container
from pitwall.agent_container import PLACEHOLDER, TurnFailed, run_in_container
from pitwall.docker import docker, remove
from pitwall.egress import Egress, EgressError, FakeApi

pytestmark = pytest.mark.integration


@pytest.fixture
def folders(tmp_path: Path) -> tuple[Path, Path]:
    """Evidence that the agent may read, next to a label that it may not, and a folder for its answer."""
    (tmp_path / "evidence").mkdir()
    (tmp_path / "evidence" / "log.txt").write_text("36 rows refused")
    (tmp_path / "label.json").write_text("what really happened")
    (tmp_path / "out").mkdir()
    return tmp_path / "evidence", tmp_path / "out"


def turns_left(egress: Egress) -> list[str]:
    return docker("ps", "--all", "--filter", f"label={egress.turn_label}", "--format", "{{.Names}}").split()


def test_a_turn_with_the_official_sdk(egress: Egress, fake_api: FakeApi, folders: tuple[Path, Path]) -> None:
    evidence, out = folders
    turn = run_in_container(egress, ["python", "/srv/sdk_turn.py"], [evidence, HERE / "sdk_turn.py"], [out])
    assert turn.exit_code == 7, turn.output
    found = json.loads(turn.output)

    assert found["reply"] == "hello from the fake API"
    request = json.loads([line for line in docker("logs", fake_api.network).splitlines() if line.startswith("{")][-1])
    headers = [(name.lower(), value) for name, value in request["headers"]]
    assert [value for name, value in headers if name == "x-api-key"] == [KEY]
    assert PLACEHOLDER not in str(headers)

    # Nothing secret, and nothing that was not listed.
    assert KEY not in turn.output
    assert found["env"]["ANTHROPIC_API_KEY"] == PLACEHOLDER
    assert found["srv"] == ["ca", "evidence", "out", "sdk_turn.py"]
    assert "36 rows refused" in found["text"] and "what really happened" not in found["text"]
    assert found["sockets"] == [] and found["lab"] == []
    assert not [name for name in found["names"] if "label" in name or name.startswith("/build")]
    assert found["modules"] == {"pitwall": True, "pitwall_lab": False, "duckdb": False, "fastapi": False}
    assert [path for path, yes in found["can write"].items() if yes] == ["/srv/out/x"]
    assert (out / "x").read_text() == "x"
    assert found["uid"] == os.getuid() != 0
    assert turns_left(egress) == []


def test_the_image_has_no_file_of_the_computer_that_it_did_not_ask_for() -> None:
    agent_container.build_image()
    found = docker("run", "--rm", "--network=none", agent_container.IMAGE, "find", "/opt/pitwall", "-type", "f").split()
    assert "/opt/pitwall/pitwall/turns.py" in found and {Path(file).suffix for file in found} == {".py", ".md"}
    assert "missing" in docker("run", "--rm", "--network=none", agent_container.IMAGE, "sh", "-c", "command -v uv || echo missing")


def test_the_limits_of_a_turn(egress: Egress) -> None:
    script = """
import pathlib, resource
status = dict(line.split(":", 1) for line in pathlib.Path("/proc/self/status").read_text().splitlines())
print(int(status["CapEff"], 16), int(status["CapBnd"], 16), int(status["NoNewPrivs"]))
print(*(pathlib.Path("/sys/fs/cgroup", name).read_text().split()[0] for name in ("memory.max", "memory.swap.max", "pids.max", "cpu.max")))
print(resource.getrlimit(resource.RLIMIT_CORE)[0])
"""
    turn = run_in_container(egress, ["python", "-c", script], [], [])
    assert turn.output.split("\n")[:3] == ["0 0 1", f"{2**30} 0 128 200000", "0"]


@pytest.mark.parametrize(
    "command, error",
    [
        (["sleep", "60"], "more than 2 seconds"),
        (["sh", "-c", "trap '' TERM; while true; do sleep 1; done"], "more than 2 seconds"),
        (["python", "-c", "x = bytearray(2 * 10**9)"], "more memory"),
    ],
    ids=["too long", "does not want to stop", "too much memory"],
)
def test_a_turn_that_goes_too_far_is_stopped(egress: Egress, monkeypatch, command: list[str], error: str) -> None:
    monkeypatch.setattr(agent_container, "TURN_SECONDS", 2)
    with pytest.raises(TurnFailed, match=error):
        run_in_container(egress, command, [], [])
    assert turns_left(egress) == []


def test_the_time_limit_holds_when_our_own_process_dies(egress: Egress) -> None:
    script = (
        "from pitwall import agent_container as a; from pitwall.egress import Egress; a.TURN_SECONDS = 4; "
        f"a.run_in_container(Egress({egress.name!r}), ['sleep', '100'], [], [])"
    )
    process = subprocess.Popen([sys.executable, "-c", script], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    running = ["ps", "--filter", f"label={egress.turn_label}", "--format", "{{.Names}}"]
    while not docker(*running):
        assert process.poll() is None
        sleep(0.1)
    process.kill()
    process.wait()
    deadline = monotonic() + 15
    while docker(*running):
        assert monotonic() < deadline, "the turn goes on"
        sleep(0.2)
    remove(*turns_left(egress))


def test_stop_ends_the_turns_too(fake_api: FakeApi) -> None:
    egress = Egress.start(lambda: KEY, f"{NAME}-turns", fake_api)
    docker("run", "--detach", f"--label={egress.turn_label}", f"--network={egress.network}", PYTHON, "sleep", "60")
    egress.stop()
    assert turns_left(egress) == []


def test_without_squid_there_is_no_turn(fake_api: FakeApi) -> None:
    with pytest.raises(EgressError, match="pitwall egress start"):
        run_in_container(Egress(f"{NAME}-none"), ["true"], [], [])
    egress = Egress.start(lambda: KEY, f"{NAME}-dead", fake_api)
    try:
        docker("kill", egress.name)
        with pytest.raises(EgressError, match="pitwall egress start"):
            run_in_container(egress, ["true"], [], [])
    finally:
        egress.stop()
    assert f"{NAME}-none" not in docker("volume", "ls")


def test_a_command_that_does_not_exist(egress: Egress) -> None:
    assert run_in_container(egress, ["no-such-command"], [], []).exit_code == 127


@pytest.mark.parametrize("readable, writable", [(["a/in"], ["a"]), (["a"], ["a/in"]), (["a"], ["a"])])
def test_a_path_inside_another_is_refused(tmp_path: Path, readable: list[str], writable: list[str]) -> None:
    """Otherwise the agent could change, through one of them, what it may only read through the other."""
    (tmp_path / "a/in").mkdir(parents=True)
    with pytest.raises(ValueError, match="overlap"):
        run_in_container(Egress(f"{NAME}-none"), ["true"], [tmp_path / p for p in readable], [tmp_path / p for p in writable])


def test_a_path_that_is_missing_or_a_link_or_hides_the_ca_is_refused(tmp_path: Path) -> None:
    nowhere = Egress(f"{NAME}-none")
    with pytest.raises(FileNotFoundError):
        run_in_container(nowhere, ["true"], [tmp_path / "missing"], [])
    (tmp_path / "ca").mkdir()
    (tmp_path / "link").symlink_to("ca")
    for name in ("ca", "link", "..", "a:b"):
        with pytest.raises(ValueError, match="under this name"):
            run_in_container(nowhere, ["true"], [tmp_path / name], [])
