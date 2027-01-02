"""Runs the conversation: asks the thread whose turn it is, lets that agent speak, and posts what it says.

This is plain code on the Mac. Each turn has a container of its own, which gets only the folders that its agent may
use. So the fixer cannot open the evidence even if its tools had a hole.
"""

import json
import time
from collections.abc import Callable
from decimal import Decimal
from pathlib import Path

from pitwall.budget import Budget, BudgetExceeded
from pitwall.egress import Egress
from pitwall.evidence import Evidence
from pitwall.git import git
from pitwall.hire import check_out, copy_bundle, take_turn
from pitwall.messages import CallHuman, Message, parse
from pitwall.thread import Thread
from pitwall.turns import AGENTS, State, advance

TOOL_CALLS = 40  # of the whole incident, as for the single agent
TOOL_CALLS_OF_A_TURN = 20  # so that the first one to speak does not use up what the others need
SECONDS = 1_140  # of all turns together
# What the container of each agent gets: folders to read, and folders to write.
FOLDERS = {"investigator": (["evidence", "code"], [])}

Speak = Callable[[Thread], Message]


def coordinate(thread: Thread, speak: Speak) -> State:
    """Until something other than an agent is due, such as the gate, or the thread ends.

    A failure of ours (Docker, network, our code) raises and posts nothing: it is not something that an agent said. The
    same call goes on from there, because whose turn it is follows from the thread.
    """
    while thread.state.turn and thread.state.turn.owner in AGENTS:
        thread.post(speak(thread))
    return thread.state


class Team:
    """Lets the agents speak for real. All turns of an incident share its limits, also after a restart."""

    def __init__(
        self, bundle: Path, repo: Path, work_dir: Path, budget: Budget, egress: Egress, model: str, account: str,
        agents: tuple[str, ...] = AGENTS, clock: Callable[[], float] = time.monotonic,
    ) -> None:  # fmt: skip
        if missing := set(agents) - set(FOLDERS):  # before anybody is paid
            raise ValueError(f"these agents do not exist yet: {', '.join(sorted(missing))}")
        self._bundle, self._repo, self._work_dir, self._model, self._account = bundle, repo, work_dir, model, account
        self._budget, self._egress, self._clock = budget, egress, clock
        self._file = work_dir / "used.json"
        used = json.loads(self._file.read_text()) if self._file.exists() else {}
        self.cost = Decimal(used.get("cost", 0))
        self.seconds, self.calls, self.tool_calls = (used.get(name, 0) for name in ("seconds", "calls", "tool_calls"))

    def speak(self, thread: Thread) -> Message:
        """An agent that cannot say anything valid calls a human, in words that our code chose."""
        agent = thread.state.turn.owner
        seconds, tool_calls = int(SECONDS - self.seconds), min(TOOL_CALLS - self.tool_calls, TOOL_CALLS_OF_A_TURN)
        if seconds <= 0 or tool_calls <= 0:
            return _call_human(agent, "the time of the incident is over" if seconds <= 0 else "the tool calls of the incident are used up")
        turn_dir = self._new_folder(f"{len(thread.messages) + 1:02}-{agent}")
        readable, writable = FOLDERS[agent]
        if "evidence" in readable:
            copy_bundle(self._bundle, turn_dir / "evidence")
        check_out(self._repo, git(self._repo, "rev-parse", "--verify", "refs/heads/main^{commit}").strip(), turn_dir / "code")
        messages = [message.to_dict() for message in thread.messages]
        task = {"agent": agent, "model": self._model, "thread": messages, "tool_calls": tool_calls, "seconds": seconds}
        started = self._clock()
        try:
            came = take_turn(task, turn_dir, readable, writable, self._budget, self._account, self._egress)
        except BudgetExceeded:
            return _call_human(agent, "the money of the incident is used up")
        self.cost, self.calls, self.tool_calls = self.cost + came.cost, self.calls + came.calls, self.tool_calls + came.tool_calls
        self.seconds += self._clock() - started
        used = {"cost": str(self.cost), "seconds": self.seconds, "calls": self.calls, "tool_calls": self.tool_calls}
        self._file.write_text(json.dumps(used))
        if came.answer is None:
            return _call_human(agent, came.gave_up)
        return self._checked(agent, came.answer, thread)

    def _new_folder(self, name: str) -> Path:
        """One per try. What an earlier try left is kept."""
        tries = len(list(self._work_dir.glob(f"{name}*")))
        folder = self._work_dir / (f"{name}-try-{tries + 1}" if tries else name)
        folder.mkdir(parents=True)
        return folder

    def _checked(self, agent: str, answer: dict, thread: Thread) -> Message:
        """The container checked all of this already, but nothing that comes out of it is taken on its word."""
        try:
            message = parse({name: value for name, value in answer.items() if name not in ("id", "at")})
            known = Evidence(self._bundle)
            if message.sender != agent or not all(known.contains(quote.file, quote.quote) for quote in getattr(message, "evidence", ())):
                raise ValueError
            advance(thread.state, message.model_copy(update={"id": f"msg-{len(thread.messages) + 1}"}))
        except (ValueError, OSError):
            return _call_human(agent, "the turn came back with a message that is not valid")
        return message


def _call_human(agent: str, reason: str) -> CallHuman:
    data = {"type": "call_human", "from": agent, "known": "what is said above in this thread", "open": reason}
    return parse(data | {"text": f"I cannot go on: {reason}."})
