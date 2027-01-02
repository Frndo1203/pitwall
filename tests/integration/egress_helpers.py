"""A fake key, and a fake certificate for the fake API."""

import secrets
import subprocess
from pathlib import Path

HERE = Path(__file__).parent
PYTHON = "python:3.12-slim-trixie@sha256:df5f432ededef71dda688441d1e57f631b2427541ac6cce5cf65da41745d3f76"
NAME = f"pitwall-test-{secrets.token_hex(4)}"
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
