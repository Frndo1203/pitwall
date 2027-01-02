"""One agent that does everything. It is the rival of the team in the experiment, and has the same limits.

It reads text that nobody checked and also writes code, which no agent of the team may do. That is allowed only in the
lab, on synthetic data. See "Security" in DESIGN.md.
"""

from datetime import date
from decimal import Decimal
from pathlib import Path
from typing import Self

from pydantic import Field, model_validator

from pitwall.agents.loop import FINISH, Tool, ToolError, TurnResult, run_turn
from pitwall.agents.prompts import prompt_of
from pitwall.agents.tools import Arguments, CodeTools, EvidenceTools
from pitwall.budget import Purse
from pitwall.llm import LLM
from pitwall.messages import Evidence as Quote
from pitwall.messages import HumanStep, RepairAction
from pitwall.vocabulary import REPAIRS, Category, Layer, ResolutionType

TOOL_CALLS = 40
SECONDS = 1_140  # a minute less than the container has, so that the turn ends by itself and reports its cost


class Answer(Arguments):
    summary: str = Field(min_length=1, description="what happened and what you changed, in a few sentences")
    category: Category
    origin_layer: Layer = Field(description="the layer where the repair belongs, not where the problem was noticed")
    resolution_types: list[ResolutionType] = Field(min_length=1, description="everything the incident needs, and nothing else")
    evidence: list[Quote] = Field(min_length=1)
    actions: list[RepairAction] = Field([], description="run in this order, after your code is in place")
    human_step: HumanStep | None = Field(
        None, description="what a person or a later run has to do, and where. Needed with human_action, and when nothing is repaired"
    )

    @model_validator(mode="after")
    def check_human_step(self) -> Self:
        if self.human_step is None and ("human_action" in self.resolution_types or REPAIRS.isdisjoint(self.resolution_types)):
            raise ValueError("human_step is needed here: say what has to be done, and where")
        return self


class Workspace:
    """A bundle that the agent reads, and a copy of Acme's code that it edits."""

    def __init__(self, evidence: Path, code: Path) -> None:
        self._evidence, self._code = EvidenceTools(evidence), CodeTools(code, may_edit=True)

    def tools(self) -> list[Tool]:
        return [*self._evidence.tools(), *self._code.tools()]

    def finish(self) -> Tool:
        return Tool(
            FINISH,
            "Gives your answer and ends the work. Actions: `replay_dlq` checks the rows that wait in the queue for a day "
            "again and loads the ones that pass. `rebuild_day` asks the source for a day of one entity again and replaces "
            "it. `full_refresh` builds one dbt model from zero.",
            Answer,
            self._check,
        )

    def _check(self, answer: Answer) -> str:
        self._evidence.check(answer.evidence)
        if self._code.edited and "code_fix" not in answer.resolution_types:
            raise ToolError("you changed code, but `code_fix` is not in resolution_types")
        if not self._code.edited and "code_fix" in answer.resolution_types:
            raise ToolError("`code_fix` is in resolution_types, but you changed no code")
        return "accepted"


def solve(llm: LLM, evidence: Path, code: Path, symptom: str, ds: date, amount: Decimal) -> TurnResult:
    workspace = Workspace(evidence, code)
    prompt = f"{symptom}\nThe day that failed is {ds}. What was saved at that moment is in the evidence files."
    system = prompt_of("single", TOOL_CALLS, SECONDS)
    tools, finish = workspace.tools(), workspace.finish()
    return run_turn(llm, system, prompt, tools, finish, Purse(amount), max_tool_calls=TOOL_CALLS, seconds=SECONDS)
