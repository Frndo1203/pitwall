"""A measurement that is cut goes on where it was, and a failure of ours is never an error of the model."""

import json
from decimal import Decimal
from pathlib import Path

import pytest

from pitwall.budget import Budget
from pitwall_lab.measure import Stopped, cuts, measure

GOOD = {"right": True, "answered": True}


class Runs:
    """Answers in order. An exception stands for the whole program dying."""

    def __init__(self, *results) -> None:
        self.results, self.accounts = list(results), []

    def __call__(self, name: str, number: int, folder: Path, account: str) -> dict:
        self.accounts.append(account)
        result = self.results.pop(0) if self.results else GOOD
        if isinstance(result, BaseException):
            raise result
        return result | {"name": name, "number": number}


def run(folder: Path, runs: Runs, times: int = 2, may_spend=lambda: True, **options) -> list[dict]:
    return measure(folder, ["a", "b"], times, runs, may_spend, **options)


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
    nothing = Runs()
    assert len(run(tmp_path, nothing)) == 4 and nothing.accounts == []


def test_a_half_written_result_is_no_result(tmp_path: Path) -> None:
    (tmp_path / "a/run-1").mkdir(parents=True)
    (tmp_path / "a/run-1/row.part").write_text('{"right": tr')
    assert all(row["right"] for row in run(tmp_path, Runs(), times=1)) and len(cuts(tmp_path)) == 1


def test_a_failure_of_ours_is_done_again_and_told(tmp_path: Path) -> None:
    rows = run(tmp_path, Runs({"broken": "no answer from the API", "right": False}), times=1)
    assert [row["right"] for row in rows] == [True, True]
    assert cuts(tmp_path) == ["a/run-1-cut-1: no answer from the API"]


def test_a_wrong_answer_is_not_done_again(tmp_path: Path) -> None:
    runs = Runs({"right": False, "answered": True}, {"right": False, "answered": False})
    assert [row["right"] for row in run(tmp_path, runs, times=1)] == [False, False] and len(runs.accounts) == 2


@pytest.mark.parametrize("answered, tries", [(False, 3), (True, 2)])
def test_sleep_excuses_a_missing_answer_and_not_a_given_one(tmp_path: Path, answered: bool, tries: int) -> None:
    ahead = iter([0, 600, 600, 600, 600, 600, 600, 600])
    runs = Runs({"right": False, "answered": answered})
    run(tmp_path, runs, times=1, clocks=lambda: next(ahead))
    assert len(runs.accounts) == tries


def test_it_gives_up_when_the_same_run_is_cut_again_and_again(tmp_path: Path) -> None:
    with pytest.raises(Stopped, match="was cut 3 times"):
        run(tmp_path, Runs(*[{"broken": "x"}] * 9))


def test_it_stops_before_the_cap(tmp_path: Path) -> None:
    allowed = iter([True, False])
    with pytest.raises(Stopped, match="cap"):
        run(tmp_path, Runs(), may_spend=lambda: next(allowed))
    assert len(run(tmp_path, Runs())) == 4  # and can go on later


def test_a_run_that_never_came_back_counts_as_all_it_could_spend(tmp_path: Path) -> None:
    budget = Budget(tmp_path / "ledger.jsonl")
    budget.reserve("block/a/1-1", Decimal("0.50"))
    budget.settle(budget.reserve("block/a/1-2", Decimal("0.50")), Decimal("0.01"))
    budget.reserve("other/a/1-1", Decimal("0.50"))
    assert Budget(tmp_path / "ledger.jsonl").total("block/") == Decimal("0.51")
