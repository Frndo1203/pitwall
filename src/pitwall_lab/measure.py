"""Runs something several times on several incidents, and can go on where it was cut.

The computer can go to sleep in the middle, the network can fail, and so can our own code. A run that ends like that is
set aside and done again. It is counted as ours, never as a wrong answer of the model. Its cost stays counted.
"""

import json
import time
from collections.abc import Callable, Iterable
from decimal import Decimal
from pathlib import Path
from typing import Any

MAX_CUTS = 3  # per run. After that something is broken, and more tries only cost money
SLEPT = 30  # seconds that the wall clock may run ahead of the clock that stands still while the computer sleeps

Row = dict[str, Any]


class Stopped(RuntimeError):
    """The measurement is not complete. Started again with the same folder, it goes on."""


def measure(
    folder: Path,
    names: Iterable[str],
    times: int,
    run_once: Callable[[str, int, Path, str], Row],
    may_spend: Callable[[], bool],
    clocks: Callable[[], float] = lambda: time.time() - time.monotonic(),
) -> list[Row]:
    """`run_once(name, number, new folder, account)` gives a row. With a text under `broken`, the run was cut."""
    rows, names = [], list(names)
    for number in range(1, times + 1):
        for name in names:
            rows.append(_finished(folder / name, number) or _run(folder / name, name, number, run_once, may_spend, clocks))
    return rows


def cuts(folder: Path) -> list[str]:
    """Why each cut run was cut. Without a reason, the whole program died."""
    found = sorted(folder.glob("*/run-*-cut-*"))
    return [f"{path.parent.name}/{path.name}: {_reason(path)}" for path in found]


def _run(folder: Path, name: str, number: int, run_once, may_spend, clocks) -> Row:
    here = folder / f"run-{number}"
    while True:
        if here.exists():  # started and never finished
            _set_aside(here)
        tries = len(list(folder.glob(f"run-{number}-cut-*")))
        if tries >= MAX_CUTS:
            raise Stopped(f"{name}, run {number}, was cut {tries} times")
        if not may_spend():
            raise Stopped("one more run could pass the cap")
        here.mkdir(parents=True)
        before = clocks()
        row = run_once(name, number, here, f"{name}/{number}-{tries + 1}")
        slept = clocks() - before > SLEPT
        if row.get("broken") or (slept and not row.get("answered")):
            (here / "broken.txt").write_text(row.get("broken") or "the computer slept")
            continue
        # Written in one step, so a half-written result never counts as a finished run.
        (here / "row.part").write_text(json.dumps(row, indent=2))
        (here / "row.part").rename(here / "row.json")
        return row


def _finished(folder: Path, number: int) -> Row | None:
    path = folder / f"run-{number}" / "row.json"
    return json.loads(path.read_text()) if path.exists() else None


def _set_aside(path: Path) -> None:
    taken = len(list(path.parent.glob(f"{path.name}-cut-*")))
    path.rename(path.with_name(f"{path.name}-cut-{taken + 1}"))


def _reason(path: Path) -> str:
    file = path / "broken.txt"
    return file.read_text() if file.exists() else "the program stopped in the middle"
