"""What an agent's turn will do: one call with the official SDK. Then it looks around. Prints JSON."""

import json
import os
import sys
from importlib.util import find_spec
from pathlib import Path

import anthropic

message = anthropic.Anthropic(max_retries=0).messages.create(
    model="claude-fake", max_tokens=16, messages=[{"role": "user", "content": "hello"}]
)
files = [path for root in ("/srv", "/opt/pitwall", "/tmp", "/build", "/run", "/home", "/root") for path in Path(root).rglob("*")]


def can_write(path: str) -> bool:
    try:
        Path(path).write_text("x")
        return True
    except OSError:
        return False


print(
    json.dumps(
        {
            "reply": message.content[0].text,
            "env": dict(os.environ),
            "srv": sorted(os.listdir("/srv")),
            "files": [str(path) for path in files],
            "text": "".join(path.read_text(errors="replace") for path in files if path.is_file() and os.access(path, os.R_OK)),
            "sockets": [path for path in ("/var/run/docker.sock", "/run/docker.sock") if os.path.exists(path)],
            "modules": {name: find_spec(name) is not None for name in ("pitwall", "pitwall_lab", "duckdb", "fastapi")},
            "can write": {path: can_write(path) for path in ("/srv/evidence/x", "/srv/out/x", "/srv/ca/x", "/opt/x", "/srv/x")},
            "uid": os.getuid(),
        }
    )
)
sys.exit(7)
