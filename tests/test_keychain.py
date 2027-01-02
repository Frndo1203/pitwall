"""The key leaves the Keychain only as the return value: never in an error, an argument or the environment."""

import secrets
import subprocess
import sys
from pathlib import Path

import pytest

from pitwall import cli, docker, keychain
from pitwall.docker import DockerError
from pitwall.egress import Egress, EgressError
from pitwall.keychain import ACCOUNT, KeyMissing, read_key

FAKE = f"fake-{secrets.token_hex(24)}"


@pytest.fixture
def security(tmp_path: Path, monkeypatch):
    """A `security` command of our own, so these tests also run without a Keychain."""

    def install(script: str) -> None:
        (tmp_path / "security").write_text(f"#!/bin/sh\n{script}\n")
        (tmp_path / "security").chmod(0o755)
        monkeypatch.setenv("PATH", str(tmp_path), prepend=":")

    return install


def test_the_key_comes_back_without_the_line_end(security) -> None:
    security(f'[ "$*" = "find-generic-password -s some-entry -a {ACCOUNT} -w" ] && echo {FAKE}')
    assert read_key("some-entry") == FAKE


@pytest.mark.parametrize("script", [f"echo {FAKE}; echo {FAKE} >&2; exit 44", "exit 0"], ids=["fails", "is empty"])
def test_a_missing_key_gives_a_clear_error_without_the_output(security, script: str) -> None:
    security(script)
    with pytest.raises(KeyMissing, match="Keychain entry `some-entry`") as error:
        read_key("some-entry")
    assert FAKE not in str(error.value) and error.value.__cause__ is None


def test_a_computer_without_a_keychain(monkeypatch, tmp_path: Path) -> None:
    monkeypatch.setenv("PATH", str(tmp_path))
    with pytest.raises(KeyMissing, match="has none"):
        read_key("some-entry")


@pytest.mark.skipif(sys.platform != "darwin", reason="needs the macOS Keychain")
def test_the_real_keychain_with_a_fake_key() -> None:
    """An entry of its own, removed at the end. The real one is never read."""
    entry = ["-s", f"pitwall-test-{secrets.token_hex(4)}", "-a", ACCOUNT]
    subprocess.run(["security", "add-generic-password", *entry, "-w", FAKE], check=True, capture_output=True)
    try:
        assert read_key(entry[1]) == FAKE
    finally:
        subprocess.run(["security", "delete-generic-password", *entry], check=True, capture_output=True)
    with pytest.raises(KeyMissing):
        read_key(entry[1])


def test_the_key_is_never_an_argument_or_in_the_environment(monkeypatch) -> None:
    """Every command that the start of Squid runs is written down. The key is in the input of one, and nowhere else."""
    calls = []

    def run(command: list[str], **options) -> subprocess.CompletedProcess:
        calls.append((command, options))
        answers = {"logs": "waiting for the key\nAccepting SSL bumped", "inspect": "true"}
        return subprocess.CompletedProcess(command, 0, answers.get(command[1], ""), "")

    monkeypatch.setattr(docker.subprocess, "run", run)
    Egress.start(lambda: FAKE, "pitwall-test")
    assert sum(FAKE in (options.get("input") or "") for _, options in calls) == 1
    assert not [command for command, options in calls if FAKE in str(command) or "env" in options]


def test_the_command_starts_and_stops(monkeypatch, capsys) -> None:
    done = []
    monkeypatch.setattr(Egress, "start", lambda read: done.append(read))
    monkeypatch.setattr(Egress, "stop", lambda self: done.append(self.name))
    assert cli.main(["egress", "start"]) == cli.main(["egress", "stop"]) == 0
    assert done == [keychain.read_key, "pitwall-egress"]


def test_the_command_reports_what_went_wrong(monkeypatch, capsys) -> None:
    for error in (KeyMissing("no key"), EgressError("not a key"), DockerError("no Docker")):

        def start(read, error: Exception = error) -> None:
            raise error

        monkeypatch.setattr(Egress, "start", start)
        assert cli.main(["egress", "start"]) == 1
        assert capsys.readouterr().err == f"pitwall: {error}\n"


def test_an_error_of_docker_never_quotes_the_key(security, tmp_path: Path) -> None:
    (tmp_path / "docker").write_text("#!/bin/sh\necho it failed >&2\nexit 1\n")
    (tmp_path / "docker").chmod(0o755)
    security("exit 0")  # puts our folder first in the path
    with pytest.raises(DockerError) as error:
        docker.docker("exec", "x", stdin=FAKE)
    assert str(error.value) == "docker exec: it failed"
