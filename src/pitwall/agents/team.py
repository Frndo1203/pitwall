"""One turn of an agent of the team, inside its container. It gets the thread, says one thing, and forgets the rest.

What an agent may do is decided twice. Here, by the tools that it gets. And on the Mac, by the folders that its
container gets: the fixer's has no evidence, and only the fixer's can write code.
"""

import json
from dataclasses import dataclass
from decimal import Decimal
from pathlib import Path
from typing import Any, Protocol

from pydantic import BaseModel, ValidationError

from pitwall.agents.investigator import Investigator
from pitwall.agents.loop import FINISH, Tool, ToolError, TurnResult, run_turn
from pitwall.agents.prompts import prompt_of
from pitwall.budget import Purse
from pitwall.llm import LLM
from pitwall.messages import Message, parse
from pitwall.turns import Debt, InvalidTurn, State, advance, replay


class Seat(Protocol):
    """An agent: its tools, what it may say when it owes `debt`, and what has to be true in it."""

    def tools(self) -> list[Tool]: ...
    def may_say(self, debt: Debt) -> type[BaseModel]: ...
    def check(self, message: Message) -> None: ...


SEATS: dict[str, type[Seat]] = {"investigator": Investigator}

DUTIES = {
    "diagnose": "Give the first diagnosis.",
    "answer": "Answer the question in {about}.",
    "defend": "{about} objects to what you said. Answer it, or correct yourself.",
}


@dataclass
class Spoken:
    message: Message | None
    result: TurnResult


def speak(llm: LLM, agent: str, messages: list[Message], folders: Path, amount: Decimal, tool_calls: int, seconds: int) -> Spoken:
    state = replay(messages)
    debt = state.turn
    if debt is None or debt.owner != agent:
        raise ValueError(f"it is not the turn of {agent}")
    seat = SEATS[agent](folders)
    said: list[Message] = []

    def check(arguments: Any) -> str:
        message = to_message(arguments, agent, debt, len(messages))
        seat.check(message)
        try_to_say(state, message)
        said.append(message)
        return "accepted"

    finish = Tool(FINISH, "Says your message in the thread and ends your turn.", seat.may_say(debt), check)
    prompt = f"{show(messages)}\n\nIt is your turn. {DUTIES[debt.kind].format(about=debt.about)}"
    system = prompt_of(agent, tool_calls, seconds)
    result = run_turn(llm, system, prompt, seat.tools(), finish, Purse(amount), max_tool_calls=tool_calls, seconds=seconds)
    return Spoken(said[-1] if result.answer else None, result)


def to_message(arguments: Any, agent: str, debt: Debt, count: int) -> Message:
    """The agent writes the content. Who it is, and which message it is about, is filled in by code."""
    data = arguments.message.model_dump(mode="json", exclude_none=True)
    if data["type"] == "answer":
        data["about"] = debt.about
    try:
        return parse(data | {"from": agent, "id": f"msg-{count + 1}"})
    except ValidationError as error:
        raise ToolError("; ".join(f"{'.'.join(map(str, e['loc']))}: {e['msg']}" for e in error.errors()[:5])) from None


def try_to_say(state: State, message: Message) -> None:
    """The turn rules are the same ones that the thread checks. Here the agent can still correct itself."""
    try:
        advance(state, message)
    except InvalidTurn as error:
        raise ToolError(f"you cannot say this now: {error}") from None


def show(messages: list[Message]) -> str:
    """No message can end the block early: `<` is written in another way that means the same in JSON."""
    lines = [json.dumps(message.to_dict(), ensure_ascii=False).replace("<", "\\u003c") for message in messages]
    return "\n".join(["<thread>", *lines, "</thread>"])
