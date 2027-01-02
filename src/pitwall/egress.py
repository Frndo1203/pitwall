"""The way out of the agents' network: Squid, which adds the API key to the one request that it allows.

This runs on the Mac. The key goes from the Keychain straight into the memory of Squid's container. It is never
an argument, an environment variable or a file on a disk, and no error here quotes it.
"""

import re
import time
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Self

from pitwall.docker import CLOSED, LOCKED, DockerError, docker, remove

IMAGE = "pitwall-egress"
FOLDER = Path(__file__).parents[2] / "docker" / "squid"
KEY = re.compile(r"[A-Za-z0-9_-]{20,300}")  # anything else could end the line in Squid's configuration
MEMORY = "/run/squid:size=16m,mode=0700,uid=13,gid=13"  # 13 is the user `proxy` in Debian


class EgressError(RuntimeError):
    pass


@dataclass(frozen=True)
class FakeApi:
    """For the tests: a closed network with a server that answers as the API, and the CA that signed it."""

    network: str
    ca: Path


@dataclass(frozen=True)
class Egress:
    name: str = "pitwall-egress"

    @property
    def network(self) -> str:
        """The agents' network. Nothing but Squid can be reached from it."""
        return f"{self.name}-agents"

    @property
    def proxy_url(self) -> str:
        return "http://squid:3128"

    @property
    def ca_volume(self) -> str:
        """Holds `egress-ca.crt`, which the agents have to trust, and nothing else."""
        return f"{self.name}-ca"

    @property
    def turn_label(self) -> str:
        """On every container of an agent's turn, so that none is left behind."""
        return f"pitwall-turn={self.name}"

    @classmethod
    def start(cls, read_key: Callable[[], str], name: str = "pitwall-egress", fake_api: FakeApi | None = None) -> Self:
        """With `fake_api`, Squid has no way to the internet either."""
        key = read_key().strip()
        if not KEY.fullmatch(key):
            raise EgressError("the key is missing or is not a key")
        docker("build", "--quiet", "--tag", IMAGE, str(FOLDER))

        egress = cls(name)
        if agents := egress._agents():
            raise EgressError(f"still on the network: {', '.join(agents)}")
        egress.stop()  # what an older start left behind
        try:
            egress._start(key, fake_api)
        except BaseException:
            egress.stop()
            raise
        return egress

    def _start(self, key: str, fake_api: FakeApi | None) -> None:
        docker("network", "create", *CLOSED, self.network)
        outside = fake_api.network if fake_api else self._outside
        if not fake_api:
            docker("network", "create", "--ipv6=false", self._outside)
        limits = [*LOCKED, "--memory=256m", "--memory-swap=256m", "--pids-limit=64", f"--tmpfs={MEMORY}"]
        options = [f"--name={self.name}", f"--network={outside}", f"--volume={self.ca_volume}:/srv/ca", *limits]
        docker("run", "--detach", *options, IMAGE)
        docker("network", "connect", "--alias=squid", self.network, self.name)
        self._wait_for("waiting for the key")
        if fake_api:
            self._put("upstream_ca.pem", fake_api.ca.read_text())
        self._put("key.conf", f'request_header_add X-Api-Key "{key}" api\n')
        self._wait_for("Accepting SSL bumped")

    def _put(self, file: str, content: str) -> None:
        """Through the input of the command. Renamed at the end, so Squid never reads half a file."""
        script = f"umask 077; cat > /run/squid/{file}.part && mv /run/squid/{file}.part /run/squid/{file}"
        docker("exec", "--interactive", self.name, "sh", "-c", script, stdin=content)

    def _wait_for(self, line: str) -> None:
        deadline = time.monotonic() + 30
        while line not in docker("logs", self.name):
            running = docker("inspect", "--format", "{{.State.Running}}", self.name).strip()
            if running != "true" or time.monotonic() > deadline:
                raise EgressError("Squid did not start")
            time.sleep(0.1)

    def stop(self) -> None:
        """The key and the CA's private key disappear with the container, and then every turn of an agent goes too.
        Raises if something could not be removed, for example the network, while another container is on it."""
        turns = docker("ps", "--all", "--filter", f"label={self.turn_label}", "--format", "{{.Names}}").split()
        remove(self.name, *turns, networks=(self.network, self._outside), volumes=(self.ca_volume,))

    def check_running(self) -> None:
        try:
            running = docker("inspect", "--format", "{{.State.Running}}", self.name).strip() == "true"
        except DockerError as error:
            if "no such" not in str(error).lower():
                raise
            running = False
        if not running:
            raise EgressError("Squid is not running. Start it with `pitwall egress start`")

    def _agents(self) -> list[str]:
        """The containers that run on the agents' network, without Squid."""
        names = docker("ps", "--filter", f"network={self.network}", "--format", "{{.Names}}").splitlines()
        return sorted(set(names) - {self.name})

    @property
    def _outside(self) -> str:
        return f"{self.name}-outside"
