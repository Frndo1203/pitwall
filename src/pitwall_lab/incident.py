"""Creates an incident: clean days first, then the day that a planted fault breaks."""

import os
import subprocess
from dataclasses import dataclass
from datetime import date, timedelta
from pathlib import Path
from typing import Any

from pitwall_lab.injector import TEMPLATES
from pitwall_lab.pipeline import create_lab, run_day

START = date(2026, 1, 2)
CLEAN_DAYS = 6
FAILURE_DAY = START + timedelta(days=CLEAN_DAYS)


class InvalidIncident(RuntimeError):
    """The lab did not fail in the expected way, so its label would be wrong."""


@dataclass(frozen=True)
class FaultSpec:
    template: str
    params: dict[str, Any]
    seed: int
    split: str


def create(spec: FaultSpec, work_dir: Path) -> date:
    """Builds the whole incident and returns the day that failed."""
    ds = prepare(spec, work_dir)
    run_failure_day(spec, work_dir)
    return ds


def prepare(spec: FaultSpec, work_dir: Path) -> date:
    """Everything up to the failure: clean days, and the fault in place. Returns the day to run."""
    if spec.template not in TEMPLATES:
        raise ValueError(f"no injector for `{spec.template}`")
    run_clean_days(work_dir, spec.seed)
    plant(spec, work_dir)
    return FAILURE_DAY


def run_clean_days(work_dir: Path, seed: int) -> None:
    create_lab(work_dir, seed, CLEAN_DAYS + 2, START)  # the gate also runs the day after the failure
    start_history(work_dir / "acme")
    for offset in range(CLEAN_DAYS):
        ds = START + timedelta(days=offset)
        result = run_day(work_dir, ds)
        if not result.ok:
            raise InvalidIncident(f"{ds} should be clean, but these failed: {_names(result.failed)}")


def plant(spec: FaultSpec, work_dir: Path) -> None:
    TEMPLATES[spec.template].apply(work_dir, spec.params, FAILURE_DAY)


def run_failure_day(spec: FaultSpec, work_dir: Path) -> None:
    fault = TEMPLATES[spec.template]
    expected = fault.expected_failure(spec.params)
    failed = run_day(work_dir, FAILURE_DAY).failed
    if failed != expected:
        raise InvalidIncident(f"expected {_names(expected)} to fail, but {_names(failed)} failed")
    if not fault.took_effect(work_dir, spec.params, FAILURE_DAY):
        raise InvalidIncident(f"{_names(failed)} failed, but not because of the change")


def start_history(folder: Path) -> None:
    """Puts Acme's code in a git repository of its own. The same code always gives the same commit."""
    moment = f"{START - timedelta(days=1)}T12:00:00+00:00"
    who = {"NAME": "Acme Data", "EMAIL": "data@acme.example", "DATE": moment}
    env = {f"GIT_{role}_{key}": value for role in ("AUTHOR", "COMMITTER") for key, value in who.items()}
    for args in (
        ["init", "--quiet", "--template=", "--initial-branch=main", "--object-format=sha1"],
        ["add", "--all"],
        ["commit", "--quiet", "--message", "Daily pipeline"],
    ):
        git(folder, *args, env=env)


def git(folder: Path, *args: str, env: dict[str, str] | None = None) -> str:
    """Without the settings, hooks or variables of this computer, which could point to another repository."""
    clean_env = {"PATH": os.environ["PATH"], "GIT_CONFIG_GLOBAL": "/dev/null", "GIT_CONFIG_SYSTEM": "/dev/null"}
    done = subprocess.run(
        ["git", *args], cwd=folder, env=clean_env | (env or {}), stdout=subprocess.PIPE, text=True, check=True
    )
    return done.stdout


def _names(failed: set[str]) -> str:
    return ", ".join(sorted(failed)) or "nothing"
