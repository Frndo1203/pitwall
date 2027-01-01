"""Who speaks next, computed from the messages already in the thread.

The thread keeps a stack of debts: who owes a message, of which kind, about which message.
The newest debt is paid first, and then the one below it resumes. No model decides any of
this, and nothing is stored apart from the messages: replaying them gives the same state.
"""

from collections.abc import Iterable
from dataclasses import dataclass, replace
from typing import Literal, get_args

from pitwall.messages import (
    Agent,
    Answer,
    CallHuman,
    Diagnosis,
    GateResult,
    HumanDecision,
    Limits,
    Message,
    NoObjection,
    Objection,
    Opened,
    Patch,
    Postmortem,
    Question,
    Release,
)

Kind = Literal[
    "diagnose", "review", "defend", "answer", "patch",
    "run", "announce", "decide", "deploy",
]  # fmt: skip
End = Literal["resolved", "rejected", "escalated", "action_needed"]

AGENTS = get_args(Agent)


class InvalidTurn(ValueError):
    """The message breaks the turn rules. It must not enter the thread."""


@dataclass(frozen=True)
class Debt:
    owner: str
    kind: Kind
    about: str


@dataclass(frozen=True)
class State:
    limits: Limits
    debts: tuple[Debt, ...]
    diagnosis: Diagnosis | None = None
    patch: Patch | None = None
    agent_messages: int = 0
    objections: tuple[str, ...] = ()  # the message attacked, once per objection
    gate_runs: int = 0
    end: End | None = None
    reason: str | None = None
    closed: bool = False  # the postmortem is in

    @property
    def turn(self) -> Debt | None:
        return self.debts[-1] if self.debts else None


def replay(messages: Iterable[Message]) -> State:
    state = None
    for message in messages:
        state = advance(state, message)
    if state is None:
        raise InvalidTurn("the thread is empty")
    return state


def advance(state: State | None, message: Message) -> State:
    """The state after `message`, or InvalidTurn if it may not be said now."""
    if state is None:
        if not isinstance(message, Opened):
            raise InvalidTurn("the first message must be `opened`")
        return State(message.limits, (Debt("investigator", "diagnose", message.id),))

    if state.end:
        if isinstance(message, Postmortem) and not state.closed:
            return replace(state, closed=True)
        raise InvalidTurn(f"the incident ended as {state.end}")

    turn = state.turn
    if message.sender != turn.owner:
        raise InvalidTurn(f"it is the turn of {turn.owner} ({turn.kind}), not {message.sender}")

    state = _apply(state, message)
    if message.sender not in AGENTS:
        return state
    state = replace(state, agent_messages=state.agent_messages + 1)
    return _check_message_limit(state)


def _apply(state: State, message: Message) -> State:
    match message:
        case CallHuman():
            return _end(state, "escalated", f"{message.sender} called a human")
        case Diagnosis():
            # A new diagnosis restarts the work below it: old debts and the patch are void.
            review = Debt("reviewer", "review", message.id)
            return replace(state, diagnosis=message, patch=None, debts=(review,))
        case Question():
            return _push(state, Debt(message.to, "answer", message.id))
        case Answer():
            return _answer(state, message)
        case Objection():
            return _object(state, message)
        case NoObjection():
            return _accept(state, message)
        case Patch():
            return _patch(state, message)
        case GateResult():
            return _gate(state, message)
        case Release():
            return _release(state, message)
        case HumanDecision():
            if message.decision == "reject":
                return _end(state, "rejected", "the human rejected the deploy")
            return _next(state, Debt("release", "deploy", message.id))
    raise InvalidTurn(f"`{message.type}` is not allowed now")


def _answer(state: State, message: Answer) -> State:
    turn = state.turn
    if turn.kind not in ("answer", "defend") or message.about != turn.about:
        raise InvalidTurn(f"{turn.owner} owes `{turn.kind}` about {turn.about}")
    return replace(state, debts=state.debts[:-1])


def _object(state: State, message: Objection) -> State:
    turn = state.turn
    if message.sender == "reviewer":
        allowed = turn.kind == "review"
        # An open objection to the diagnosis is settled before the patch is attacked.
        settling = state.diagnosis and turn.about == state.diagnosis.id
        targets = (state.diagnosis,) if settling else (state.diagnosis, state.patch)
    else:
        allowed = turn.kind in ("patch", "defend", "review")
        targets = (state.diagnosis,)
    target = next((t for t in targets if t and t.id == message.about), None)
    if not allowed or target is None:
        raise InvalidTurn(f"{message.sender} cannot object to {message.about} now")

    if state.objections.count(message.about) >= state.limits.rounds:
        reason = f"no agreement on {message.about} after {state.limits.rounds} rounds"
        return _end(state, "escalated", reason)

    # The objector judges the defence afterwards, so its review stays below the defence.
    verdict = Debt(message.sender, "review", message.about)
    debts = state.debts if turn == verdict else (*state.debts, verdict)
    defence = Debt(target.sender, "defend", message.id)
    return replace(state, debts=(*debts, defence), objections=(*state.objections, message.about))


def _accept(state: State, message: NoObjection) -> State:
    turn = state.turn
    if turn.kind != "review" or message.about != turn.about:
        raise InvalidTurn(f"{turn.owner} owes `{turn.kind}` about {turn.about}")
    state = replace(state, debts=state.debts[:-1])
    if state.debts:
        return state
    if state.patch:
        return _next(state, Debt("gate", "run", state.patch.id))
    if state.diagnosis.needs_repair:
        return _next(state, Debt("fixer", "patch", state.diagnosis.id))
    step = state.diagnosis.human_step
    return _end(state, "action_needed", f"a human must {step.action}: {step.target}")


def _patch(state: State, message: Patch) -> State:
    if state.diagnosis is None:
        raise InvalidTurn("there is no diagnosis to patch")
    if any(d.kind == "review" and d.about == state.diagnosis.id for d in state.debts):
        raise InvalidTurn("the diagnosis is still under review")
    return replace(state, patch=message, debts=(Debt("reviewer", "review", message.id),))


def _gate(state: State, message: GateResult) -> State:
    state = replace(state, gate_runs=state.gate_runs + 1)
    if message.green:
        return _next(state, Debt("release", "announce", message.id))
    if state.gate_runs >= state.limits.gate_runs:
        return _end(state, "escalated", f"the gate was red {state.gate_runs} times")
    return _check_message_limit(_next(state, Debt("fixer", "patch", message.id)))


def _release(state: State, message: Release) -> State:
    kind = state.turn.kind
    if kind == "announce" and message.status == "ready":
        return _next(state, Debt("human", "decide", message.id))
    if kind == "deploy" and message.status == "deployed":
        return _end(state, "resolved", "the fix is in production")
    if kind == "deploy" and message.status == "failed":
        return _end(state, "escalated", "the deploy failed")
    raise InvalidTurn(f"release owes `{kind}`, not `{message.status}`")


def _check_message_limit(state: State) -> State:
    """Only the agents are cut off: an approved patch still reaches the gate and the human."""
    limit = state.limits.agent_messages
    if state.end or state.turn.owner not in AGENTS or state.agent_messages < limit:
        return state
    return _end(state, "escalated", f"the agents used their {limit} messages")


def _push(state: State, debt: Debt) -> State:
    return replace(state, debts=(*state.debts, debt))


def _next(state: State, debt: Debt) -> State:
    return replace(state, debts=(debt,))


def _end(state: State, end: End, reason: str) -> State:
    return replace(state, debts=(), end=end, reason=reason)
