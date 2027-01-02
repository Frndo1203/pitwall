"""Runs one turn of an agent in a container that has no key and no way out but Squid. This runs on the Mac."""

import os
import subprocess
from dataclasses import dataclass
from pathlib import Path
from tempfile import TemporaryFile
from uuid import uuid4

from pitwall.docker import LOCKED, DockerError, docker, remove
from pitwall.egress import Egress

IMAGE = "pitwall-agent"
ROOT = Path(__file__).parents[2]
PLACEHOLDER = "no-key-here-squid-adds-it"  # the SDK does not start without one
TURN_SECONDS = 1_200  # the 20 minutes of an incident, for the single agent that does all of it in one turn
MAX_OUTPUT = 1_000_000  # bytes
LIMITS = [*LOCKED, "--tmpfs=/tmp:size=64m", "--memory=1g", "--memory-swap=1g", "--cpus=2", "--pids-limit=128"]
STATE = "{{.State.Status}} {{.State.ExitCode}} {{.State.OOMKilled}}"


class TurnFailed(RuntimeError):
    """The turn did not run to its end. Nothing of what it printed is in the error."""


class NotStarted(TurnFailed):
    """Nothing ran, so nothing was spent."""


@dataclass(frozen=True)
class Turn:
    exit_code: int
    output: str  # raw, and it can quote untrusted data: use `terminal.clean` before showing it


def build_image() -> None:
    docker("build", "--quiet", "--tag", IMAGE, "--file", str(ROOT / "docker/agent.Dockerfile"), str(ROOT))


def run_in_container(egress: Egress, command: list[str], readable: list[Path], writable: list[Path]) -> Turn:
    """Each path appears as `/srv/<its name>`, and nothing else of this computer does."""
    mounts = _mounts(readable, writable)
    egress.check_running()
    build_image()
    name = f"{egress.name}-turn-{uuid4().hex[:12]}"
    env = {
        "HTTPS_PROXY": egress.proxy_url,
        "SSL_CERT_FILE": "/srv/ca/egress-ca.crt",
        "ANTHROPIC_API_KEY": PLACEHOLDER,
        "HOME": "/tmp",
        "TZ": "UTC",
        "PYTHONDONTWRITEBYTECODE": "1",
    }
    options = [f"--name={name}", f"--label={egress.turn_label}", f"--network={egress.network}"]
    options += [f"--user={os.getuid()}:{os.getgid()}", *LIMITS, *(f"--env={key}={value}" for key, value in env.items())]
    options += [f"--volume={egress.ca_volume}:/srv/ca:ro", *mounts]
    # The limit is inside the container too: if this process dies, a turn must not go on making paid calls.
    limited = ["timeout", "--kill-after=5", str(TURN_SECONDS), *command]
    try:
        try:
            docker("create", *options, IMAGE, *limited)
        except DockerError as error:
            raise NotStarted(str(error)) from None
        with TemporaryFile() as output:
            try:
                start = ["docker", "start", "--attach", name]
                subprocess.run(start, stdin=subprocess.DEVNULL, stdout=output, stderr=output, timeout=TURN_SECONDS + 15)
            except subprocess.TimeoutExpired:
                raise TurnFailed(f"the turn took more than {TURN_SECONDS} seconds") from None
            output.seek(0)
            text = output.read(MAX_OUTPUT).decode("utf-8", errors="replace")
        # Asked from Docker, because the client can die while the container goes on.
        status, code, out_of_memory = docker("inspect", "--format", STATE, name).split()
        if status == "created":
            raise NotStarted("Docker could not start the container")
        if status != "exited":
            raise TurnFailed(f"the container did not run to its end: it is `{status}`")
        if out_of_memory == "true":
            raise TurnFailed("the turn used more memory than it may")
        if code in ("124", "137"):  # of `timeout`
            raise TurnFailed(f"the turn took more than {TURN_SECONDS} seconds")
        return Turn(int(code), text)
    finally:
        remove(name)


def _mounts(readable: list[Path], writable: list[Path]) -> list[str]:
    for path in (*readable, *writable):
        # A link could have been made by an agent, in an earlier turn, and lead anywhere.
        if path.is_symlink() or path.name in ("", "..", "ca") or ":" in str(path.absolute()):
            raise ValueError(f"an agent cannot get `{path}` under this name")
    may_read, may_write = ([path.resolve(strict=True) for path in paths] for paths in (readable, writable))
    for read in may_read:
        for write in may_write:
            if read.is_relative_to(write) or write.is_relative_to(read):
                raise ValueError(f"`{read}` and `{write}` overlap, so one would change the rights of the other")
    return [f"--volume={path}:/srv/{path.name}:ro" for path in may_read] + [f"--volume={path}:/srv/{path.name}:rw" for path in may_write]
