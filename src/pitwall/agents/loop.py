"""The loop of an agent, written by hand: ask the model, run the tools it asks for, show it the results, repeat.

It ends in one of two ways. The model calls the tool `finish` with a valid answer, or the loop gives up and says why.
"""

import json
from collections.abc import Callable
from dataclasses import dataclass, field
from decimal import Decimal
from typing import Any

from pydantic import BaseModel, ValidationError

from pitwall.budget import BudgetExceeded, Purse, Usage, cost, worst_case
from pitwall.llm import LLM, MAX_BODY, Json, LLMError, Reply

MAX_TOKENS = 8_000  # of one reply, with the model's thinking
FRAMING = 1_000  # tokens the API adds around a request with tools. The price page says 285
FINISH = "finish"
NO_ANSWER = "the model gave no valid answer, also after a second chance"


class ToolError(Exception):
    """Something the model did wrong and can correct. It reads the text."""


@dataclass(frozen=True)
class Tool:
    name: str
    description: str
    arguments: type[BaseModel]
    run: Callable[[Any], str]

    def to_dict(self) -> Json:
        return {"name": self.name, "description": self.description, "input_schema": self.arguments.model_json_schema()}


@dataclass
class TurnResult:
    answer: BaseModel | None = None
    gave_up: str | None = None  # why there is no answer. Our own words, never the model's
    tool_calls: int = 0
    calls: int = 0
    usage: Usage = field(default_factory=Usage)
    cost: Decimal = Decimal(0)


def run_turn(
    llm: LLM, system: str, prompt: str, tools: list[Tool], finish: Tool, purse: Purse, max_tool_calls: int = 40
) -> TurnResult:
    """`finish.run` checks the answer further, and raises `ToolError` if something in it is not true."""
    known = {tool.name: tool for tool in tools}
    definitions = [tool.to_dict() for tool in (*tools, finish)]
    messages: list[Json] = [{"role": "user", "content": prompt}]
    result = TurnResult()
    seen = 0  # tokens of the request and the reply that the API has counted
    counted = 0  # and how many messages those were
    second_chance = True

    while True:
        # A token has at least one byte, so the bytes are an upper limit for what the API has not counted yet.
        new = len(json.dumps([messages[counted:], [] if counted else [system, definitions]], ensure_ascii=False).encode())
        if len(json.dumps([system, definitions, messages]).encode()) > MAX_BODY:
            return _give_up(result, purse, "the conversation is too long for one request")
        try:
            reservation = purse.reserve(worst_case(llm.model, seen + new + FRAMING, MAX_TOKENS))
        except BudgetExceeded:
            return _give_up(result, purse, "the next call could pass the limit of cost")
        try:
            reply = llm.complete(system, messages, definitions, MAX_TOKENS)
        except LLMError as error:
            if not error.billed:
                purse.settle(reservation, Decimal(0))
            return _give_up(result, purse, str(error))
        purse.settle(reservation, cost(llm.model, reply.usage))
        result.calls += 1
        result.usage += reply.usage

        if reply.stop_reason == "refusal":
            return _give_up(result, purse, "the model refused to go on")
        if not reply.content or reply.stop_reason == "schema_enforcement_failed":  # the API would not take it back
            if not second_chance:
                return _give_up(result, purse, NO_ANSWER)
            second_chance = False
            continue
        messages.append({"role": "assistant", "content": reply.content})
        seen, counted = reply.usage.all_input + reply.usage.output, len(messages)

        asked = [block for block in reply.content if block["type"] == "tool_use"]
        if reply.stop_reason == "tool_use":
            outputs, answer, malformed = _run_tools(asked, known, finish, result, max_tool_calls)
        else:  # cut in the middle: a call in it may not be whole, but the API wants a result for each
            outputs, answer, malformed = [_output(block, "not run, because the reply was cut", True) for block in asked], None, True
            outputs.append({"type": "text", "text": _reminder(reply)})
        if answer is not None:
            result.answer, result.cost = answer, purse.spent
            return result
        if malformed:
            if not second_chance:
                return _give_up(result, purse, NO_ANSWER)
            second_chance = False
        messages.append({"role": "user", "content": outputs})


def _run_tools(
    asked: list[Json], known: dict[str, Tool], finish: Tool, result: TurnResult, max_tool_calls: int
) -> tuple[list[Json], BaseModel | None, bool]:
    """The results for the model, the answer if it gave a valid one, and whether it used its second chance."""
    outputs, answer, malformed = [], None, False
    for block in asked:
        tool = finish if block["name"] == FINISH else known.get(block["name"])
        text, failed = "", True
        if tool is None:
            text = "there is no such tool"
        elif tool is not finish and result.tool_calls >= max_tool_calls:
            text, malformed = f"you have used your {max_tool_calls} tool calls. Call `{FINISH}` now", True
        else:
            result.tool_calls += tool is not finish
            try:
                arguments = tool.arguments.model_validate(block["input"])
                text, failed = tool.run(arguments), False
                if tool is finish:
                    answer = arguments
            except ValidationError as error:
                text = "; ".join(f"{'.'.join(map(str, e['loc']))}: {e['msg']}" for e in error.errors()[:10])
            except ToolError as error:
                text = str(error)
            malformed |= failed and tool is finish
        outputs.append(_output(block, text, failed))
    return outputs, answer, malformed


def _output(block: Json, text: str, failed: bool) -> Json:
    return {"type": "tool_result", "tool_use_id": block["id"], "content": text or "(nothing)", "is_error": failed}


def _reminder(reply: Reply) -> str:
    if reply.stop_reason == "max_tokens":
        return f"Your reply was cut because it was too long. Be shorter, and end with the tool `{FINISH}`."
    return f"Nobody reads text outside of a tool. Give your answer with the tool `{FINISH}`."


def _give_up(result: TurnResult, purse: Purse, reason: str) -> TurnResult:
    result.gave_up, result.cost = reason, purse.spent
    return result
