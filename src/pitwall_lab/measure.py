"""Runs something several times on several incidents, and can go on where it was cut.

The computer can go to sleep in the middle, the network can fail, and so can our own code. A run that ends like that is
set aside and done again, and its cost stays counted. Everything that the model did say counts, right or wrong, so a
result is read from what the run left on disk, also when the program died before it could write the result down.
"""

import fcntl
import json
import time
from collections.abc import Callable, Iterable, Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any
from uuid import uuid4

MAX_CUTS = 3  # of one run, since this start. After that something is broken, and a person should look
PAUSE = 30  # seconds after a cut, because a network needs a moment after the computer wakes up
SLEPT = 30  # seconds that the wall clock may run ahead of the clock that stands still while the computer sleeps

Row = dict[str, Any]


class Stopped(RuntimeError):
    """The measurement is not complete. What is done stays done."""


@contextmanager
def session(folder: Path, **what: str) -> Iterator[str]:
    """Gives the name of this measurement in the ledger. Refuses to mix models, prompts or versions of the code, and
    to run twice at the same time."""
    folder.mkdir(parents=True, exist_ok=True)
    with (folder / "lock").open("w") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise Stopped("this measurement is already running") from None
        file = folder / "measurement.json"
        if not file.exists():
            file.write_text(json.dumps({"name": f"{folder.name}-{uuid4().hex[:8]}"} | what, indent=2))
        known = json.loads(file.read_text())
        for name, value in what.items():
            if known.get(name) != value:
                raise Stopped(f"this folder was started with {name} `{known.get(name)}`, and now it is `{value}`. Use a new folder")
        yield known["name"]


def measure(
    folder: Path,
    names: Iterable[str],
    times: int,
    run_once: Callable[[str, Path, str], str | None],
    result_of: Callable[[str, Path], Row | None],
    may_spend: Callable[[], bool],
    clocks: Callable[[], float] = lambda: time.time() - time.monotonic(),
    wait: Callable[[float], None] = time.sleep,
) -> list[Row]:
    """`run_once(name, new folder, account)` runs, and returns why it was cut, or None. `result_of(name, folder)` reads
    what the run left. A row with `out_of_time` is excused if the computer slept, and nothing else is."""
    rows, names = [], list(names)
    for number in range(1, times + 1):
        for name in names:
            here, cut_now = folder / name / f"run-{number}", 0
            while (row := _finished(here, name, result_of)) is None:
                if cut_now:
                    wait(PAUSE)
                if cut_now >= MAX_CUTS:
                    raise Stopped(f"{name}, run {number}, was cut {cut_now} times in a row. Look at why, and start again")
                if not may_spend():
                    raise Stopped("one more run could pass the cap. A run that never said its cost counts in full")
                tries = len(list(here.parent.glob(f"{here.name}-cut-*")))
                here.mkdir(parents=True)
                before = clocks()
                reason = run_once(name, here, f"{name}/{number}-{tries + 1}")
                slept = clocks() - before > SLEPT
                row = result_of(name, here)
                if reason is None and row and row.get("out_of_time") and slept:
                    reason = "the computer slept, and the time ran out"
                if reason is not None:
                    (here / "cut.txt").write_text(reason)
                    cut_now += 1
            rows.append(row | {"name": name, "number": number})
    return rows


def cuts(folder: Path) -> list[str]:
    """Why each cut run was cut. Without a reason, the whole program died."""
    found = sorted([*folder.glob("*/run-*-cut-*"), *(path.parent for path in folder.glob("*/run-*/cut.txt") if "-cut-" not in path.parent.name)])
    return [f"{path.parent.name}/{path.name}: {_reason(path)}" for path in found]


def _finished(here: Path, name: str, result_of: Callable[[str, Path], Row | None]) -> Row | None:
    """The result of a run that is over. One that was cut, or that left nothing, is set aside."""
    if not here.exists():
        return None
    if not (here / "cut.txt").exists() and (row := result_of(name, here)) is not None:
        return row
    taken = len(list(here.parent.glob(f"{here.name}-cut-*")))
    here.rename(here.with_name(f"{here.name}-cut-{taken + 1}"))
    return None


def _reason(path: Path) -> str:
    file = path / "cut.txt"
    return file.read_text() if file.exists() else "the program stopped in the middle"
