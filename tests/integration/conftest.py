"""Squid with a fake key, in front of a fake API on a closed network."""

from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from time import sleep

import pytest

from egress_helpers import HERE, KEY, NAME, PYTHON, certificate
from pitwall.docker import CLOSED, docker, remove
from pitwall.egress import Egress, FakeApi


@contextmanager
def run_fake_api(folder: Path, name: str, script: Path | None = None) -> Iterator[FakeApi]:
    ca = certificate(folder / "tls")
    docker("network", "create", *CLOSED, name)
    try:
        mounts = [f"--volume={folder / 'tls'}:/srv/tls:ro", f"--volume={HERE / 'fake_api.py'}:/srv/fake_api.py:ro"]
        mounts += [f"--volume={script}:/srv/script.jsonl:ro"] if script else []
        options = [f"--name={name}", f"--network={name}", "--network-alias=api.anthropic.com", *mounts]
        docker("run", "--detach", *options, PYTHON, "python", "/srv/fake_api.py")
        while "ready" not in docker("logs", name):
            sleep(0.1)
        yield FakeApi(name, ca)
    finally:
        remove(name, networks=(name,))


@pytest.fixture(scope="module")
def fake_api(tmp_path_factory) -> Iterator[FakeApi]:
    with run_fake_api(tmp_path_factory.mktemp("api"), f"{NAME}-api") as api:
        yield api


@pytest.fixture
def scripted_egress(tmp_path: Path, request) -> Iterator[Egress]:
    """Squid in front of an API that gives the replies of a recording."""
    name = f"{NAME}-script"
    with run_fake_api(tmp_path, f"{name}-api", HERE.parent / "recordings" / request.param) as api:
        egress = Egress.start(lambda: KEY, name, api)
        try:
            yield egress
        finally:
            egress.stop()


@pytest.fixture(scope="module")
def egress(fake_api: FakeApi) -> Iterator[Egress]:
    egress = Egress.start(lambda: KEY, NAME, fake_api)
    yield egress
    egress.stop()
