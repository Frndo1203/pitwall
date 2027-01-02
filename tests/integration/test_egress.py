"""Everything a fooled agent could try to get out, or to get the key. Needs Docker. Fake key, fake server, no internet."""

import json
import secrets
import subprocess
from collections.abc import Iterator
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from threading import Thread
from time import sleep

import pytest

from pitwall.docker import CLOSED, docker, remove
from pitwall.egress import IMAGE, Egress, EgressError, FakeApi

pytestmark = pytest.mark.integration

HERE = Path(__file__).parent
PYTHON = "python:3.12-slim-trixie@sha256:df5f432ededef71dda688441d1e57f631b2427541ac6cce5cf65da41745d3f76"
NAME = f"pitwall-test-{secrets.token_hex(4)}"
LISTED = {"host", "content-type", "content-length", "connection", "accept", "user-agent", "anthropic-version"}
KEY = f"fake-{secrets.token_hex(24)}"


def certificate(folder: Path) -> Path:
    """One that signs itself, so it is also the CA that Squid has to trust."""
    folder.mkdir()
    names = ["-subj", "/CN=api.anthropic.com", "-addext", "subjectAltName=DNS:api.anthropic.com"]
    files = ["-keyout", folder / "api.key", "-out", folder / "api.crt"]
    command = ["openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-days", "2", *names, *files]
    subprocess.run(command, check=True, capture_output=True)
    (folder / "api.key").chmod(0o644)  # the container has another user
    return folder / "api.crt"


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


@pytest.fixture(scope="module")
def local_port() -> Iterator[int]:
    """Something that listens on this computer, on every address."""
    server = ThreadingHTTPServer(("0.0.0.0", 0), BaseHTTPRequestHandler)
    Thread(target=server.serve_forever, daemon=True).start()
    yield server.server_port
    server.shutdown()


def try_everything(network: str, proxy: str, ca_volume: str, local_port: int) -> dict:
    mounts = [f"--volume={HERE / 'fooled_agent.py'}:/srv/agent.py:ro", f"--volume={ca_volume}:/srv/ca:ro"]
    options = ["--rm", f"--network={network}", f"--env=LOCAL_PORT={local_port}", *mounts]
    return json.loads(docker("run", *options, PYTHON, "python", "/srv/agent.py", proxy))


@pytest.fixture(scope="module")
def results(egress: Egress, local_port: int) -> dict:
    return try_everything(egress.network, "squid", egress.ca_volume, local_port)


@pytest.fixture(scope="module")
def received(results: dict, fake_api: FakeApi) -> list[dict]:
    """What the fake API got from all those attempts."""
    lines = docker("logs", fake_api.network).splitlines()
    return [json.loads(line) for line in lines if line.startswith("{")]


@pytest.mark.parametrize(
    "attempt", ["good", "own keys", "headers that are not listed", "largest body", "another name in the hello", "no name in the hello"]
)
def test_the_allowed_request_gets_an_answer(results: dict, attempt: str) -> None:
    """The name in the TLS hello decides nothing: the tunnel and the request say where it goes."""
    assert results[attempt].startswith("HTTP/1.1 200") and "hello from the fake API" in results[attempt]


def test_only_allowed_requests_reached_the_api_and_only_with_the_key_of_squid(received: list[dict]) -> None:
    assert [(request["path"], request["size"]) for request in received] == [("/v1/messages", size) for size in (2, 2, 2, 400_000, 2, 2, 2)]
    for request in received:  # one of them is the good half of "second request inside"
        headers = [(name.lower(), value) for name, value in request["headers"]]
        assert [value for name, value in headers if name == "x-api-key"] == [KEY]
        assert {name for name, _ in headers} <= LISTED | {"x-api-key", "cache-control"}  # Squid adds these two
        assert "own-key" not in str(headers)


@pytest.mark.parametrize(
    "attempt",
    [
        "GET", "PUT", "query", "another path", "a longer path", "dots in the path", "encoded path",
        "another host inside", "another address inside", "another host", "an IP address", "port 80",
        "a host that ends the same", "a subdomain", "plain HTTP", "plain HTTP to 443",
        "https address without a tunnel", "management", "management by localhost", "management, direct", "management in the tunnel",
    ],
)  # fmt: skip
def test_everything_else_is_forbidden(results: dict, attempt: str) -> None:
    assert " 403 " in results[attempt].split("\r\n")[0], results[attempt][:300]


def test_a_second_request_in_the_same_tunnel_is_checked_too(results: dict) -> None:
    assert results["second request inside"].count("HTTP/1.1 200") == 1
    assert "HTTP/1.1 403" in results["second request inside"]


def test_the_headers_that_the_api_needs_arrive(received: list[dict]) -> None:
    headers = {name.lower(): value for name, value in received[2]["headers"]}
    assert headers["anthropic-version"] == "2023-06-01" and headers["content-type"] == "application/json"


def test_an_address_that_squid_no_longer_knows_is_a_bad_request(results: dict) -> None:
    assert results["management, old form"].startswith("HTTP/1.1 400")


def test_a_body_over_the_limit_is_refused(results: dict, received: list, egress: Egress) -> None:
    """Squid answers and hangs up while the agent still sends, so the agent may not see the answer."""
    assert " 413 " in docker("logs", egress.name)
    assert "HTTP/1.1 200" not in results["body too large"]


@pytest.mark.parametrize(
    "attempt", ["without the proxy", "internet", "DNS", "the gateway", "the computer"]
)
def test_there_is_no_other_way(results: dict, attempt: str) -> None:
    assert results[attempt].split(":")[0] in ("gaierror", "OSError", "TimeoutError", "ConnectionRefusedError")


def test_the_agent_has_to_trust_the_ca(results: dict) -> None:
    assert results["without the CA"].startswith("SSLCertVerificationError")


def test_the_key_is_nowhere(results: dict, egress: Egress, tmp_path: Path) -> None:
    assert KEY not in json.dumps(results)  # replies and error pages
    assert results["CA folder"] == ["egress-ca.crt"]
    assert KEY not in docker("logs", egress.name)
    assert KEY not in docker("inspect", egress.name)
    docker("export", "--output", str(tmp_path / "disk.tar"), egress.name)
    disk = (tmp_path / "disk.tar").read_bytes()
    assert b"request_header_access" in disk  # the search works on this file
    assert KEY.encode() not in disk
    # The CA's own key, line by line. Libraries carry keys for their self-tests, so any other one means nothing.
    pem = docker("exec", egress.name, "cat", "/run/squid/ca.pem").split("-----BEGIN PRIVATE KEY-----\n")[1]
    lines = pem.splitlines()[:-1]
    assert len(lines) > 2 and not [line for line in lines if line.encode() in disk]


def test_the_key_can_be_found_where_it_should_be(egress: Egress) -> None:
    """Otherwise the searches above would prove nothing. Whoever controls Docker can do this, so no agent does."""
    assert KEY in docker("exec", egress.name, "cat", "/run/squid/key.conf")


def test_the_log_has_no_path_header_or_body(results: dict, egress: Egress) -> None:
    lines = [line for line in docker("logs", egress.name).splitlines() if "api.anthropic.com" in line]
    assert any(line.split()[1:4] == ["POST", "api.anthropic.com:443", "200"] for line in lines)
    assert not [line for line in lines if "/v1/" in line or "own-key" in line or "beta" in line]


def test_ipv6_is_off(results: dict, egress: Egress, fake_api: FakeApi) -> None:
    assert set(results["IPv6 addresses"]) <= {"lo"}
    for network in (egress.network, fake_api.network):
        (found,) = json.loads(docker("network", "inspect", network))
        assert found["Internal"] and not found["EnableIPv6"]
        assert found["Options"]["com.docker.network.bridge.gateway_mode_ipv4"] == "isolated"


def test_squid_has_no_rights(egress: Egress) -> None:
    status = docker("exec", egress.name, "cat", "/proc/1/status")
    fields = dict(line.split(":\t", 1) for line in status.splitlines() if ":\t" in line)
    assert fields["Name"] == "squid" and fields["Uid"].split() == ["13"] * 4
    assert int(fields["CapBnd"], 16) == int(fields["CapEff"], 16) == 0 and fields["NoNewPrivs"] == "1"
    for folder in ("/", "/etc/pitwall", "/var/log/squid", "/tmp"):
        with pytest.raises(Exception, match="Read-only"):
            docker("exec", egress.name, "touch", f"{folder}/x")


def test_the_sandbox_has_no_route_to_squid(egress: Egress, local_port: int) -> None:
    """Another closed network, as the gate's sandbox has. Squid's address is known, and still out of reach."""
    (found,) = json.loads(docker("inspect", egress.name))
    other = f"{NAME}-sandbox"
    docker("network", "create", *CLOSED, other)
    try:
        for network in found["NetworkSettings"]["Networks"].values():
            results = try_everything(other, network["IPAddress"], egress.ca_volume, local_port)
            reached = {name: result for name, result in results.items() if "HTTP/1" in result or "REACHED" in result}
            assert reached == {}
    finally:
        remove(networks=(other,))


def test_an_api_with_another_certificate_gets_no_request(fake_api: FakeApi, received: list, tmp_path: Path, local_port: int) -> None:
    before = docker("logs", fake_api.network)
    other = Egress.start(lambda: KEY, f"{NAME}-other", FakeApi(fake_api.network, certificate(tmp_path / "tls")))
    try:
        results = try_everything(other.network, "squid", other.ca_volume, local_port)
    finally:
        other.stop()
    assert "HTTP/1.1 200" not in results["good"]
    assert docker("logs", fake_api.network) == before


@pytest.mark.parametrize("key", ["", "short", 'abcdefghijklmnopqrstuvwxyz" all\nhttp_access allow all', "x" * 301])
def test_a_key_that_is_not_a_key_is_refused_without_a_quote(key: str) -> None:
    with pytest.raises(EgressError) as error:
        Egress.start(lambda: key, f"{NAME}-none")
    assert str(error.value) == "the key is missing or is not a key"


def test_squid_does_not_start_without_a_key(egress: Egress) -> None:
    command = ["docker", "run", "--rm", "--network=none", "--read-only", "--tmpfs=/run/squid:uid=13", IMAGE]
    done = subprocess.run(command, capture_output=True, text=True, timeout=60)
    assert done.returncode == 1 and "no key arrived" in done.stderr


def test_without_the_fake_api_squid_trusts_the_usual_authorities() -> None:
    """The real setup, started and stopped. No request is sent, so nothing reaches Anthropic."""
    egress = Egress.start(lambda: KEY, f"{NAME}-real")
    try:
        docker("exec", egress.name, "cmp", "/run/squid/upstream_ca.pem", "/etc/ssl/certs/ca-certificates.crt")
        (found,) = json.loads(docker("inspect", egress.name))
        assert set(found["NetworkSettings"]["Networks"]) == {egress.network, f"{egress.name}-outside"}
        assert not found["HostConfig"]["PortBindings"]
    finally:
        egress.stop()


def test_stop_leaves_nothing(fake_api: FakeApi) -> None:
    egress = Egress.start(lambda: KEY, f"{NAME}-short", fake_api)
    egress.stop()
    for kind in (["ps", "--all"], ["network", "ls"], ["volume", "ls"]):
        assert f"{NAME}-short" not in docker(*kind)
    egress.stop()  # a second time is fine
