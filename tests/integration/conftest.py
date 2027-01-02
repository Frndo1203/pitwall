"""Squid with a fake key, in front of a fake API on a closed network."""

from collections.abc import Iterator
from time import sleep

import pytest

from egress_helpers import HERE, KEY, NAME, PYTHON, certificate
from pitwall.docker import CLOSED, docker, remove
from pitwall.egress import Egress, FakeApi


@pytest.fixture(scope="module")
def fake_api(tmp_path_factory) -> Iterator[FakeApi]:
    tls = tmp_path_factory.mktemp("tls") / "tls"
    ca = certificate(tls)
    name = f"{NAME}-api"
    docker("network", "create", *CLOSED, name)
    try:
        mounts = [f"--volume={tls}:/srv/tls:ro", f"--volume={HERE / 'fake_api.py'}:/srv/fake_api.py:ro"]
        options = [f"--name={name}", f"--network={name}", "--network-alias=api.anthropic.com", *mounts]
        docker("run", "--detach", *options, PYTHON, "python", "/srv/fake_api.py")
        while "ready" not in docker("logs", name):
            sleep(0.1)
        yield FakeApi(name, ca)
    finally:
        remove(name, networks=(name,))


@pytest.fixture(scope="module")
def egress(fake_api: FakeApi) -> Iterator[Egress]:
    egress = Egress.start(lambda: KEY, NAME, fake_api)
    yield egress
    egress.stop()
