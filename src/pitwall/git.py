"""Git commands that depend on the repository only, not on the computer that runs them."""

import os
import subprocess
from pathlib import Path


def git(folder: Path, *args: str, env: dict[str, str] | None = None) -> str:
    return git_bytes(folder, *args, env=env).decode("utf-8", errors="replace")


def git_bytes(folder: Path, *args: str, env: dict[str, str] | None = None) -> bytes:
    """Without the settings, hooks or variables of this computer, which could point to another repository."""
    clean_env = {"PATH": os.environ["PATH"], "GIT_CONFIG_GLOBAL": "/dev/null", "GIT_CONFIG_SYSTEM": "/dev/null"}
    clean_env["GIT_NO_REPLACE_OBJECTS"] = "1"  # a commit is what its hash says
    return subprocess.run(
        ["git", *args], cwd=folder, env=clean_env | (env or {}), stdout=subprocess.PIPE, check=True
    ).stdout
