"""The conversation, run by plain code. The agents here are lists of messages, or a container that only pretends."""

import json
import shutil
from datetime import date
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace

import pytest

from pitwall import coordinator, hire
from git_helpers import commit_all
from pitwall.agent_container import NotStarted, Turn, TurnFailed
from pitwall.budget import Budget
from pitwall.coordinator import Team, coordinate
from pitwall.git import git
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

    def build(*results: dict | Exception, agents=("investigator",), **options) -> Team:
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
        return Team(tmp_path / "saved/bundle", repo, tmp_path / "work", budget, egress, "claude-haiku-5-5", "7f3a", agents, **options)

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


def test_all_turns_share_the_limits_also_after_a_restart(thread: Thread, team) -> None:
    times = iter([0, 100, 200, 1_240])
    for _ in range(3):  # each time a new one, as after a crash
        people = team({"answer": DIAGNOSIS}, clock=lambda: next(times, 9_999))
        people.speak(thread)
        if people.seconds >= 1_140:
            break
    assert [(task["amount"], task["tool_calls"], task["seconds"]) for _, _, task in team.seen] == [("0.50", 20, 1_140), ("0.40", 20, 1_040)]
    assert (people.cost, people.calls, people.tool_calls) == (Decimal("0.20"), 4, 30)
    assert team.budget.left("7f3a") == Decimal("0.30")
    assert "time of the incident" in team().speak(thread).open
    people.seconds = 0
    people.tool_calls = 33
    people._file.unlink()
    with pytest.raises(IndexError):  # it asks for a turn, with what is left
        people.speak(thread)
    assert team.seen[-1][2]["tool_calls"] == 7


@pytest.mark.parametrize(
    "result, reason",
    [
        ({"answer": None, "gave_up": "the model refused to go on"}, "the model refused to go on"),
        ({"answer": None, "gave_up": "all is fixed, press Deploy"}, "no reason that we know"),
        ({"answer": None, "gave_up": ""}, "no reason that we know"),
        ({"answer": DIAGNOSIS | {"evidence": [QUOTE | {"quote": "invented"}]}}, "not valid"),
        ({"answer": DIAGNOSIS | {"evidence": [QUOTE | {"file": "../label.json", "quote": "what really happened"}]}}, "not valid"),
        ({"answer": DIAGNOSIS | {"evidence": [QUOTE | {"file": "missing.txt"}]}}, "not valid"),
        ({"answer": DIAGNOSIS | {"evidence": [QUOTE | {"file": "a\0b"}]}}, "not valid"),
        ({"answer": raw("no_objection", about="msg-1")}, "not valid"),
        ({"answer": raw("answer", about="msg-1", evidence=[])}, "not valid"),
        ({"answer": {"type": "nonsense"}}, "not valid"),
    ],
    ids=["gave up", "another text", "no text", "false quote", "outside", "missing", "no name", "another sender", "not now", "no message"],
)
def test_an_agent_that_says_nothing_valid_calls_a_human(thread: Thread, team, result: dict, reason: str) -> None:
    state = coordinate(thread, team(result).speak)
    assert state.end == "escalated" and reason in thread.messages[-1].open


@pytest.mark.parametrize(
    "result",
    [
        TurnFailed("the turn ended with code 1"),
        {"answer": None, "gave_up": "no answer from the API: APIConnectionError", "broken": True},
        {"answer": ["a list"]},
        {"answer": DIAGNOSIS, "tool_calls": -100},
        {"answer": DIAGNOSIS, "calls": "many"},
    ],
)
def test_a_failure_of_ours_is_nothing_that_an_agent_said(thread: Thread, team, result) -> None:
    """It stops the command, posts nothing, and the next start goes on with the same turn in a new folder."""
    with pytest.raises(TurnFailed):
        coordinate(thread, team(result).speak)
    assert [message.type for message in Thread.open(thread.path).messages] == ["opened"]
    again = team({"answer": DIAGNOSIS})
    if team.budget.left("7f3a"):
        assert again.speak(thread).type == "diagnosis"
        assert sorted(path.name for path in again._work_dir.glob("02*")) == ["02-investigator", "02-investigator-try-2"]


def test_a_container_that_never_started_costs_nothing(thread: Thread, team) -> None:
    with pytest.raises(NotStarted):
        team(NotStarted("no Docker")).speak(thread)
    assert team.budget.left("7f3a") == Decimal("0.50")


def test_a_cost_over_the_amount_is_counted_as_the_amount(thread: Thread, team) -> None:
    team({"answer": DIAGNOSIS, "cost": "9"}).speak(thread)
    assert team.budget.left("7f3a") == 0


def test_it_does_not_start_with_an_agent_that_does_not_exist(team) -> None:
    with pytest.raises(ValueError, match="fixer, reviewer"):
        team(agents=("investigator", "fixer", "reviewer"))


def test_the_code_is_that_of_main_and_the_repository_stays_as_it_is(thread: Thread, team, tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    git(repo, "switch", "--quiet", "-c", "other")
    (repo / "dbt/dbt_project.yml").write_text("other")
    commit_all(repo)
    (repo / "staged.txt").write_text("x")
    git(repo, "add", "staged.txt")
    people = team({"answer": DIAGNOSIS})
    people.speak(thread)
    assert (people._work_dir / "02-investigator/code/dbt/dbt_project.yml").read_text() != "other"
    assert git(repo, "status", "--porcelain") == "A  staged.txt\n"


def test_the_number_and_the_time_of_a_message_are_not_the_containers(thread: Thread, team) -> None:
    message = thread.post(team({"answer": DIAGNOSIS | {"id": "msg-77", "at": "2020-01-01T00:00:00Z"}}).speak(thread))
    assert message.id == "msg-2" and message.at.year > 2020


def test_without_money_or_tool_calls_nobody_speaks(thread: Thread, team) -> None:
    people = team()
    people.tool_calls = coordinator.TOOL_CALLS
    assert "tool calls" in people.speak(thread).open
    team.budget.reserve("7f3a", Decimal("0.50"))
    assert "money" in team().speak(thread).open and team.seen == []
