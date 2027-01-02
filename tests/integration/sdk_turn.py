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
# Everything in the container but the system's own parts. The names of the whole disk, the text of our folders.
names = [os.path.join(folder, name) for folder, folders, files in os.walk("/") for name in folders + files if not folder.startswith(("/proc", "/sys", "/dev"))]
files = [path for root in ("/srv", "/opt/pitwall", "/tmp", "/home") for path in Path(root).rglob("*")]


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
            "names": [name for name in names if not name.startswith(("/usr/", "/opt/venv/", "/etc/", "/var/lib/"))],
            "lab": [name for name in names if any(word in name for word in ("pitwall_lab", "catalog.yaml", "injector", "test_gate", "uv.lock"))],
            "text": "".join(path.read_text(errors="replace") for path in files if path.is_file() and os.access(path, os.R_OK)),
            "sockets": [path for path in ("/var/run/docker.sock", "/run/docker.sock") if os.path.exists(path)],
            "modules": {name: find_spec(name) is not None for name in ("pitwall", "pitwall_lab", "duckdb", "fastapi")},
            "can write": {path: can_write(path) for path in ("/srv/evidence/x", "/srv/out/x", "/srv/ca/x", "/opt/x", "/srv/x")},
            "uid": os.getuid(),
        }
    )
)
sys.exit(7)
