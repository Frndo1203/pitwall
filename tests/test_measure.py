"""A measurement that is cut goes on where it was. A failure of ours is never an error of the model, and nothing that the
model said is thrown away."""

import json
from decimal import Decimal
from pathlib import Path

import pytest

from pitwall.budget import Budget
from pitwall_lab.measure import PAUSE, Stopped, cuts, measure, session

GOOD, WRONG = {"right": True}, {"right": False}


class Runs:
    """What happens in each run, in order. A dict is an answer, a text a cut, and an exception kills the program. In a
    list, both happen, one after the other."""

    def __init__(self, *events) -> None:
        self.events, self.accounts = list(events), []

    def __call__(self, name: str, folder: Path, account: str) -> str | None:
        self.accounts.append(account)
        event = self.events.pop(0) if self.events else GOOD
        for part in event if isinstance(event, list) else [event]:
            if isinstance(part, dict):
                (folder / "said.json").write_text(json.dumps(part))
            elif isinstance(part, str):
                return part
            else:
                raise part
        return None


def said(name: str, folder: Path) -> dict | None:
    file = folder / "said.json"
    return json.loads(file.read_text()) if file.exists() else None


def run(folder: Path, runs: Runs, times: int = 2, may_spend=lambda: True, waits: list | None = None, **options) -> list[dict]:
    wait = (waits if waits is not None else []).append
    return measure(folder, ["a", "b"], times, runs, said, may_spend, wait=wait, **options)


def test_every_incident_runs_as_often_as_asked(tmp_path: Path) -> None:
    rows = run(tmp_path, Runs())
    assert [(row["name"], row["number"]) for row in rows] == [("a", 1), ("b", 1), ("a", 2), ("b", 2)] and cuts(tmp_path) == []


def test_it_goes_on_after_the_program_died(tmp_path: Path) -> None:
    with pytest.raises(KeyboardInterrupt):
        run(tmp_path, Runs(GOOD, GOOD, KeyboardInterrupt()))
    again = Runs()
    assert len(run(tmp_path, again)) == 4
    assert again.accounts == ["a/2-2", "b/2-1"]  # what was finished is not done again, and a new try has a new account
    assert cuts(tmp_path) == ["a/run-2-cut-1: the program stopped in the middle"]


def test_a_wrong_answer_survives_the_death_of_the_program(tmp_path: Path) -> None:
    """Otherwise every crash would be another chance for the model."""
    with pytest.raises(KeyboardInterrupt):
        run(tmp_path, Runs([WRONG, KeyboardInterrupt()]), times=1)
    runs = Runs()
    assert [row["right"] for row in run(tmp_path, runs, times=1)] == [False, True]
    assert runs.accounts == ["b/1-1"] and cuts(tmp_path) == []


def test_a_wrong_answer_is_not_done_again(tmp_path: Path) -> None:
    runs = Runs(WRONG, WRONG)
    assert [row["right"] for row in run(tmp_path, runs, times=1)] == [False, False] and len(runs.accounts) == 2


def test_a_failure_of_ours_is_done_again_after_a_pause_and_told(tmp_path: Path) -> None:
    waits = []
    assert [row["right"] for row in run(tmp_path, Runs("no network"), times=1, waits=waits)] == [True, True]
    assert cuts(tmp_path) == ["a/run-1-cut-1: no network"] and waits == [PAUSE]


def test_a_long_failure_stops_it_and_a_new_start_goes_on(tmp_path: Path) -> None:
    with pytest.raises(Stopped, match="3 times in a row"):
        run(tmp_path, Runs("x", "x", "x", "x"), times=1)
    assert len(run(tmp_path, Runs("x"), times=1)) == 2
    assert len(cuts(tmp_path)) == 4


@pytest.mark.parametrize(
    "row, asleep, tries",
    [
        ({"right": False, "out_of_time": True}, True, 3),
        ({"right": False, "out_of_time": True}, False, 2),  # slow, but nobody slept
        ({"right": False, "out_of_time": False}, True, 2),  # it called a human, gave no valid answer, or was wrong
        ({"right": True}, True, 2),
    ],
)
def test_sleep_excuses_only_a_run_without_time(tmp_path: Path, row: dict, asleep: bool, tries: int) -> None:
    ahead = iter([0, 600 if asleep else 0] + [600] * 9) if asleep else iter([0] * 9)
    runs = Runs(row)
    run(tmp_path, runs, times=1, clocks=lambda: next(ahead))
    assert len(runs.accounts) == tries


def test_it_stops_before_the_cap(tmp_path: Path) -> None:
    allowed = iter([True, False])
    with pytest.raises(Stopped, match="cap"):
        run(tmp_path, Runs(), may_spend=lambda: next(allowed))
    assert len(run(tmp_path, Runs())) == 4  # and can go on later


def test_a_folder_belongs_to_one_model_and_one_version(tmp_path: Path) -> None:
    with session(tmp_path / "m", model="haiku", code="1") as name:
        assert name.startswith("m-")
        with pytest.raises(Stopped, match="already running"), session(tmp_path / "m", model="haiku", code="1"):
            pass
    with session(tmp_path / "m", model="haiku", code="1") as again:
        assert again == name
    for other in ({"model": "sonnet", "code": "1"}, {"model": "haiku", "code": "2"}):
        with pytest.raises(Stopped, match="Use a new folder"), session(tmp_path / "m", **other):
            pass


def test_two_folders_with_one_name_have_two_accounts(tmp_path: Path) -> None:
    with session(tmp_path / "x/m") as first, session(tmp_path / "y/m") as second:
        assert first != second


def test_a_run_that_never_came_back_counts_as_all_it_could_spend(tmp_path: Path) -> None:
    budget = Budget(tmp_path / "ledger.jsonl")
    budget.reserve("block/a/1-1", Decimal("0.50"))
    budget.settle(budget.reserve("block/a/1-2", Decimal("0.50")), Decimal("0.01"))
    budget.reserve("other/a/1-1", Decimal("0.50"))
    assert Budget(tmp_path / "ledger.jsonl").total("block/") == Decimal("0.51")
