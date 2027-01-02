"""The conversation, run by plain code. The agents here are lists of messages, or a container that only pretends."""

import json
import shutil
from datetime import date
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace

import pytest

from pitwall import coordinator, hire
from pitwall.agent_container import Turn, TurnFailed
from pitwall.budget import Budget
from pitwall.coordinator import Team, coordinate
from pitwall.thread import Thread
from pitwall_lab.incident import start_history
from pitwall_lab.pipeline import ACME, LEFTOVERS
from thread_helpers import msg, raw

QUOTE = {"file": "log.txt", "quote": "36 rows refused"}


@pytest.fixture
def thread(tmp_path: Path) -> Thread:
    thread = Thread.create(tmp_path / "thread.jsonl")
    thread.post(msg("opened", ds=str(date(2026, 1, 8))))
    return thread


def script(*messages):
    left = list(messages)
    return lambda thread: left.pop(0)


def test_it_stops_when_the_gate_is_due(thread: Thread) -> None:
    messages = [msg("diagnosis"), msg("no_objection", about="msg-2"), msg("patch"), msg("no_objection", about="msg-4")]
    state = coordinate(thread, script(*messages))
    assert (state.turn.owner, state.turn.kind) == ("gate", "run")
    assert [message.type for message in Thread.open(thread.path).messages] == ["opened", "diagnosis", "no_objection", "patch", "no_objection"]


def test_it_stops_when_the_thread_ends(thread: Thread) -> None:
    assert coordinate(thread, script(msg("call_human"))).end == "escalated"


# A real team, with a container that only pretends


@pytest.fixture
def team(tmp_path: Path, monkeypatch):
    repo = Path(shutil.copytree(ACME, tmp_path / "repo", ignore=shutil.ignore_patterns(*LEFTOVERS)))
    start_history(repo)
    (tmp_path / "saved/bundle").mkdir(parents=True)
    (tmp_path / "saved/bundle/log.txt").write_text("36 rows refused")
    (tmp_path / "saved/label.json").write_text("what really happened")
    monkeypatch.setattr(hire, "build_image", lambda: None)
    budget, seen = Budget(tmp_path / "ledger.jsonl"), []

    def build(*results: dict | Exception, **options) -> Team:
        left = list(results)

        def container(egress, command, readable, writable) -> Turn:
            names = {path.name: sorted(p.name for p in path.iterdir()) if path.is_dir() else None for path in readable}
            seen.append((names, [path.name for path in writable], json.loads(readable[-1].read_text())))
            result = left.pop(0)
            if isinstance(result, Exception):
                raise result
            base = {"cost": "0.10", "calls": 2, "tool_calls": 15, "gave_up": None}
            (writable[-1] / "result.json").write_text(json.dumps(base | result))
            return Turn(0, "")

        monkeypatch.setattr(hire, "run_in_container", container)
        egress = SimpleNamespace(check_running=lambda: None)
        return Team(tmp_path / "saved/bundle", repo, tmp_path / "work", budget, egress, "claude-haiku-5-5", "7f3a", **options)

    build.seen, build.budget = seen, budget
    return build


DIAGNOSIS = raw("diagnosis", evidence=[QUOTE])


def test_the_investigator_gets_its_folders_and_the_thread(thread: Thread, team) -> None:
    message = team({"answer": DIAGNOSIS}).speak(thread)
    assert message.type == "diagnosis" and message.evidence[0].quote == QUOTE["quote"]
    readable, writable, task = team.seen[0]
    assert set(readable) == {"evidence", "code", "task.json"} and readable["evidence"] == ["log.txt"]
    assert writable == ["out"]  # nothing of the code
    assert [m["type"] for m in task["thread"]] == ["opened"] and task["agent"] == "investigator"
    assert "what really happened" not in json.dumps(task)


def test_all_turns_share_the_limits_of_the_incident(thread: Thread, team) -> None:
    times = iter([0, 0, 100, 1_139])
    people = team({"answer": DIAGNOSIS}, {"answer": DIAGNOSIS}, {"answer": DIAGNOSIS}, clock=lambda: next(times))
    for _ in range(3):
        people._work_dir = people._work_dir / "x"  # the thread does not move on here, so the folder has to
        people.speak(thread)
    assert [(task["amount"], task["tool_calls"], task["seconds"]) for _, _, task in team.seen] == [
        ("0.50", 40, 1_140), ("0.40", 25, 1_040), ("0.30", 10, 1),
    ]  # fmt: skip
    assert (people.cost, people.calls, people.tool_calls) == (Decimal("0.30"), 6, 45)
    assert team.budget.left("7f3a") == Decimal("0.20")


@pytest.mark.parametrize(
    "result, options, reason",
    [
        ({"answer": None, "gave_up": "the model refused to go on"}, {}, "the model refused to go on"),
        (TurnFailed("the turn used more memory than it may"), {}, "more memory"),
        ({"answer": DIAGNOSIS | {"evidence": [QUOTE | {"quote": "invented"}]}}, {}, "not valid"),
        ({"answer": DIAGNOSIS | {"evidence": [QUOTE | {"file": "../label.json", "quote": "what really happened"}]}}, {}, "not valid"),
        ({"answer": raw("no_objection", about="msg-1")}, {}, "not valid"),
        ({"answer": {"type": "nonsense"}}, {}, "not valid"),
        ({"answer": DIAGNOSIS}, {"clock": iter([0, 2_000]).__next__}, "time of the incident is over"),
    ],
    ids=["gave up", "crashed", "false quote", "outside", "another sender", "no message", "no time"],
)
def test_an_agent_that_says_nothing_valid_calls_a_human(thread: Thread, team, result, options: dict, reason: str) -> None:
    state = coordinate(thread, team(result, **options).speak)
    assert state.end == "escalated" and reason in thread.messages[-1].open


@pytest.mark.parametrize(
    "result, broken",
    [
        ({"answer": None, "gave_up": "no answer from the API: APIConnectionError", "broken": True}, True),
        (TurnFailed("the turn ended with code 1"), True),
        ({"answer": None, "gave_up": "the model refused to go on"}, False),
        ({"answer": DIAGNOSIS}, False),
    ],
)
def test_a_failure_of_ours_is_told_apart_from_one_of_the_agent(thread: Thread, team, result, broken: bool) -> None:
    people = team(result)
    people.speak(thread)
    assert bool(people.broken) == broken


def test_without_money_or_tool_calls_nobody_speaks(thread: Thread, team) -> None:
    people = team()
    people.tool_calls = coordinator.TOOL_CALLS
    assert "tool calls" in people.speak(thread).open
    team.budget.reserve("7f3a", Decimal("0.50"))
    assert "nothing is left" in team().speak(thread).open and team.seen == []
