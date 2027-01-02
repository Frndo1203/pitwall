"""A cap is never passed: what could be spent is counted before it is, and what is unknown counts as spent."""

from datetime import UTC, datetime
from decimal import Decimal
from multiprocessing import get_context
from pathlib import Path

import pytest

from pitwall.budget import Budget, BudgetExceeded, Purse, Usage, cost, worst_case

D = Decimal
JANUARY = datetime(2027, 1, 31, 23, 59, tzinfo=UTC)


def budget(path: Path, now: datetime = JANUARY, **caps) -> Budget:
    return Budget(path / "ledger.jsonl", now=lambda: now, **caps)


def test_the_cost_of_a_call() -> None:
    usage = Usage(input=1_000_000, cache_write=1_000_000, cache_read=1_000_000, output=1_000_000)
    assert cost("claude-sonnet-5-6", usage) == D("14.60")
    assert cost("claude-opus-5-6", usage) == D("29.20")
    assert worst_case("claude-sonnet-5-6", 10_000, 8_000) == D("0.105")


def test_a_model_without_a_known_price_is_refused() -> None:
    with pytest.raises(ValueError, match="no known price"):
        worst_case("some-new-model", 1, 1)


def test_the_cap_of_the_incident(tmp_path: Path) -> None:
    ledger = budget(tmp_path)
    ledger.reserve("a", D("0.30"))
    with pytest.raises(BudgetExceeded, match="incident"):
        ledger.reserve("a", D("0.21"))
    ledger.reserve("a", D("0.20"))  # exactly the cap
    ledger.reserve("b", D("0.50"))


def test_the_cap_of_the_month_and_a_new_month(tmp_path: Path) -> None:
    ledger = budget(tmp_path, per_month=D("1"))
    for incident in "ab":
        ledger.reserve(incident, D("0.50"))
    with pytest.raises(BudgetExceeded, match="month"):
        ledger.reserve("c", D("0.01"))
    assert ledger.left("c") == 0
    february = budget(tmp_path, datetime(2027, 2, 1, tzinfo=UTC), per_month=D("1"))
    february.reserve("c", D("0.50"))
    with pytest.raises(BudgetExceeded, match="incident"):  # an incident does not start again with the month
        february.reserve("a", D("0.01"))


def test_settling_gives_back_what_was_not_used(tmp_path: Path) -> None:
    ledger = budget(tmp_path)
    reservation = ledger.reserve("a", D("0.50"))
    assert ledger.left("a") == 0  # unknown counts as spent
    ledger.settle(reservation, D("0.12"))
    assert ledger.left("a") == D("0.38") and ledger.month_total("2027-01") == D("0.12")
    with pytest.raises(ValueError, match="already settled"):
        ledger.settle(reservation, D("0"))


def test_the_ledger_survives_a_restart(tmp_path: Path) -> None:
    budget(tmp_path).reserve("a", D("0.40"))
    assert budget(tmp_path).left("a") == D("0.10")


def test_a_broken_ledger_stops_everything(tmp_path: Path) -> None:
    budget(tmp_path).reserve("a", D("0.40"))
    with (tmp_path / "ledger.jsonl").open("a") as file:
        file.write('{"reserve": "cut in the mid')
    with pytest.raises(ValueError, match="line 2"):
        budget(tmp_path).reserve("b", D("0.01"))


@pytest.mark.parametrize("amount", [D("0"), D("-1")])
def test_a_reservation_needs_an_amount(tmp_path: Path, amount: D) -> None:
    with pytest.raises(ValueError):
        budget(tmp_path).reserve("a", amount)


def _reserve(path: Path) -> int:
    try:
        Budget(path, per_month=D("1")).reserve("a", D("0.10"))
        return 1
    except BudgetExceeded:
        return 0


def test_runs_at_the_same_time_do_not_share_the_last_of_it(tmp_path: Path) -> None:
    with get_context("spawn").Pool(8) as pool:
        assert sum(pool.map(_reserve, [tmp_path / "ledger.jsonl"] * 24)) == 5


def test_a_purse() -> None:
    purse = Purse(D("0.10"))
    reservation = purse.reserve(D("0.08"))
    with pytest.raises(BudgetExceeded):
        purse.reserve(D("0.03"))
    purse.settle(reservation, D("0.01"))
    purse.reserve(D("0.09"))
    assert purse.spent == purse.amount
