"""Runs one turn of an agent in a container that has no key and no way out but Squid. This runs on the Mac."""

import os
import subprocess
from pathlib import Path
from uuid import uuid4

from pitwall.docker import LOCKED, docker, remove
from pitwall.egress import Egress

IMAGE = "pitwall-agent"
ROOT = Path(__file__).parents[2]
PLACEHOLDER = "no-key-here-squid-adds-it"  # the SDK does not start without one
TURN_SECONDS = 600
LIMITS = [*LOCKED, "--tmpfs=/tmp:size=64m", "--memory=1g", "--memory-swap=1g", "--cpus=2", "--pids-limit=128"]


class TurnTooLong(RuntimeError):
    pass


def build_image() -> None:
    docker("build", "--quiet", "--tag", IMAGE, "--file", str(ROOT / "docker/agent.Dockerfile"), str(ROOT))


def run_in_container(egress: Egress, command: list[str], readable: list[Path], writable: list[Path]) -> int:
    """Each path appears as `/srv/<its name>`, and nothing else of this computer does. Returns the exit code.

    What the command prints goes to this process's own output.
    """
    docker("network", "inspect", egress.network)  # fails if Squid was not started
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
    options = [f"--name={name}", f"--network={egress.network}", f"--user={os.getuid()}:{os.getgid()}", *LIMITS]
    options += [f"--env={key}={value}" for key, value in env.items()]
    options += [f"--volume={egress.ca_volume}:/srv/ca:ro", *_mounts(readable, "ro"), *_mounts(writable, "rw")]
    try:
        docker("create", *options, IMAGE, *command)
        try:
            subprocess.run(["docker", "start", "--attach", name], stdin=subprocess.DEVNULL, timeout=TURN_SECONDS)
        except subprocess.TimeoutExpired:
            raise TurnTooLong(f"the turn took more than {TURN_SECONDS} seconds") from None
        # Asked from Docker, because the client can die while the container goes on.
        status, code = docker("inspect", "--format", "{{.State.Status}} {{.State.ExitCode}}", name).split()
        if status != "exited":
            raise RuntimeError(f"the connection to the container broke, and it is `{status}`")
        return int(code)
    finally:
        remove(name)


def _mounts(paths: list[Path], mode: str) -> list[str]:
    mounts = []
    for path in paths:
        real = path.resolve(strict=True)  # Docker would create a missing one, as an empty folder
        if path.name in ("", "..", "ca") or ":" in f"{real}{path.name}":
            raise ValueError(f"an agent cannot get `{path}` under this name")
        mounts.append(f"--volume={real}:/srv/{path.name}:{mode}")
    return mounts
