"""Money. The worst case of a call is reserved before it is made, so a cap is never passed by surprise.

Two places keep count. `Budget` is the ledger on the Mac, for the incident and the month. A turn runs in a container
that cannot reach the ledger, so it gets a `Purse` with an amount that is already reserved there.
"""

import fcntl
import json
import os
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path
from uuid import uuid4

MILLION = Decimal(1_000_000)


class BudgetExceeded(RuntimeError):
    pass


@dataclass(frozen=True)
class Price:
    """US$ per million tokens."""

    input: Decimal
    cache_write: Decimal
    cache_read: Decimal
    output: Decimal


# https://platform.claude.com/docs/en/about-claude/pricing, read on 2027-01-02. A model that is not here is refused.
LONG_PROMPT = 100_000  # tokens, with what comes from the cache. A longer one costs more on the models of the second table
PRICES = {
    "claude-haiku-5-5": Price(Decimal("0.10"), Decimal("0.125"), Decimal("0.01"), Decimal("0.50")),
    "claude-opus-5-6": Price(Decimal("4"), Decimal("5"), Decimal("0.20"), Decimal("20")),
    "claude-sonnet-5-6": Price(Decimal("2"), Decimal("2.50"), Decimal("0.10"), Decimal("10")),
}

LONG_PRICES = {"claude-haiku-5-5": Price(Decimal("0.50"), Decimal("0.625"), Decimal("0.05"), Decimal("2.50"))}


@dataclass(frozen=True)
class Usage:
    input: int = 0
    cache_write: int = 0
    cache_read: int = 0
    output: int = 0

    @property
    def all_input(self) -> int:
        return self.input + self.cache_write + self.cache_read

    def __add__(self, other: "Usage") -> "Usage":
        return Usage(*(getattr(self, name) + getattr(other, name) for name in ("input", "cache_write", "cache_read", "output")))


def price_of(model: str, prompt: int = 0) -> Price:
    """`prompt` is the whole input of one request, in tokens. The price of every part depends on it."""
    if model not in PRICES:
        raise ValueError(f"no known price for `{model}`, so it is not called")
    return LONG_PRICES.get(model, PRICES[model]) if prompt > LONG_PROMPT else PRICES[model]


def cost(model: str, usage: Usage) -> Decimal:
    """Of one request. The sum of several would look like one long prompt."""
    price = price_of(model, usage.all_input)
    total = usage.input * price.input + usage.cache_write * price.cache_write
    return (total + usage.cache_read * price.cache_read + usage.output * price.output) / MILLION


def worst_case(model: str, max_input: int, max_output: int) -> Decimal:
    """As if nothing came from the cache, everything was written to it, and the reply was as long as it may be."""
    return cost(model, Usage(cache_write=max_input, output=max_output))


@dataclass(frozen=True)
class Reservation:
    id: str
    amount: Decimal


class Purse:
    """What one turn may spend."""

    def __init__(self, amount: Decimal) -> None:
        self.amount = amount
        self.spent = Decimal(0)  # with open reservations at their worst case

    def reserve(self, worst: Decimal) -> Reservation:
        if worst < 0 or self.spent + worst > self.amount:
            raise BudgetExceeded(f"the next call could cost US$ {worst:.4f}, and US$ {self.amount - self.spent:.4f} is left")
        self.spent += worst
        return Reservation(uuid4().hex, worst)

    def settle(self, reservation: Reservation, actual: Decimal) -> None:
        self.spent += actual - reservation.amount


class Budget:
    """The ledger: a file with a line per reservation and a line per settlement, never changed afterwards."""

    def __init__(
        self,
        ledger: Path,
        per_incident: Decimal = Decimal("0.50"),
        per_month: Decimal = Decimal("100"),
        now: Callable[[], datetime] = lambda: datetime.now(UTC),
    ) -> None:
        self._ledger, self._per_incident, self._per_month, self._now = ledger, per_incident, per_month, now

    def reserve(self, incident_id: str, worst: Decimal) -> Reservation:
        """Raises `BudgetExceeded` if either cap could be passed."""
        if worst <= 0:
            raise ValueError("a reservation needs an amount")
        month = f"{self._now():%Y-%m}"
        with self._locked() as lines:
            spent = _spent(lines)
            for name, cap, used in (
                ("the incident", self._per_incident, sum(amount for incident, _, amount in spent if incident == incident_id)),
                ("the month", self._per_month, sum(amount for _, when, amount in spent if when == month)),
            ):
                if used + worst > cap:
                    raise BudgetExceeded(f"US$ {worst:.4f} more could pass the cap of {name}: US$ {used:.4f} of {cap} is used")
            reservation = Reservation(uuid4().hex, worst)
            self._write({"reserve": reservation.id, "incident": incident_id, "month": month, "amount": str(worst)})
        return reservation

    def settle(self, reservation: Reservation, actual: Decimal) -> None:
        """Without this, the reservation counts as spent: a turn that died may have cost anything up to it."""
        if actual < 0:
            raise ValueError("a cost is not negative")
        with self._locked() as lines:
            if not any(line.get("reserve") == reservation.id for line in lines):
                raise ValueError("no such reservation")
            if any(line.get("settle") == reservation.id for line in lines):
                raise ValueError("this reservation is already settled")
            self._write({"settle": reservation.id, "amount": str(actual)})

    def left(self, incident_id: str) -> Decimal:
        month = f"{self._now():%Y-%m}"
        with self._locked() as lines:
            spent = _spent(lines)
        incident = self._per_incident - sum(amount for name, _, amount in spent if name == incident_id)
        return max(Decimal(0), min(incident, self._per_month - self.month_total(month)))

    def total(self, prefix: str) -> Decimal:
        """Of every account whose name starts like this. A turn that never came back counts as all it could spend."""
        with self._locked() as lines:
            return sum((amount for account, _, amount in _spent(lines) if account.startswith(prefix)), Decimal(0))

    def month_total(self, month: str) -> Decimal:
        with self._locked() as lines:
            return sum((amount for _, when, amount in _spent(lines) if when == month), Decimal(0))

    @contextmanager
    def _locked(self) -> Iterator[list[dict]]:
        """Two runs at once wait for each other. Otherwise both could reserve the last of the money."""
        self._ledger.parent.mkdir(parents=True, exist_ok=True)
        with self._ledger.open("a+", encoding="utf-8") as file:
            fcntl.flock(file, fcntl.LOCK_EX)
            file.seek(0)
            lines = []
            for number, line in enumerate(file.read().splitlines(), 1):
                try:
                    lines.append(json.loads(line))
                except ValueError:  # a guess here could hide money that was spent
                    raise ValueError(f"{self._ledger}, line {number}: not readable") from None
            self._file = file
            yield lines

    def _write(self, line: dict) -> None:
        self._file.write(json.dumps(line) + "\n")
        self._file.flush()
        os.fsync(self._file.fileno())  # before the money is spent


def _spent(lines: list[dict]) -> list[tuple[str, str, Decimal]]:
    """(incident, month, amount) for each reservation: what it cost, or all of it while that is unknown."""
    settled = {line["settle"]: Decimal(line["amount"]) for line in lines if "settle" in line}
    return [
        (line["incident"], line["month"], settled.get(line["reserve"], Decimal(line["amount"]))) for line in lines if "reserve" in line
    ]
