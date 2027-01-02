"""The investigator reads what nobody has checked: logs, rows and error messages. So it changes nothing."""

import json
from pathlib import Path
from typing import Annotated, Any, Literal, Self

from pydantic import BaseModel, Field, create_model, model_validator

from pitwall.agents.loop import Tool
from pitwall.agents.tools import Arguments, CodeTools, EvidenceTools
from pitwall.messages import Evidence as Quote
from pitwall.messages import HumanStep, Message
from pitwall.turns import Debt
from pitwall.vocabulary import REPAIRS, Category, Layer, ResolutionType


class SayDiagnosis(Arguments):
    """What happened and what it needs. Also the way to correct an earlier diagnosis."""

    type: Literal["diagnosis"]
    text: str = Field(min_length=1, description="what happened, for the others to read, in a few sentences")
    category: Category
    origin_layer: Layer = Field(description="the layer where the repair belongs, not where the problem was noticed")
    resolution_types: list[ResolutionType] = Field(min_length=1, description="everything the incident needs, and nothing else")
    evidence: list[Quote] = Field(min_length=1)
    human_step: HumanStep | None = Field(
        None, description="what a person or a later run has to do, and where. Needed with human_action, and when nothing is repaired"
    )

    @model_validator(mode="after")
    def check_human_step(self) -> Self:
        if self.human_step is None and ("human_action" in self.resolution_types or REPAIRS.isdisjoint(self.resolution_types)):
            raise ValueError("human_step is needed here: say what has to be done, and where")
        return self


class SayAnswer(Arguments):
    """Answers the message that waits for you, and keeps your diagnosis as it is."""

    type: Literal["answer"]
    text: str = Field(min_length=1)
    evidence: list[Quote] = []


class SayQuestion(Arguments):
    """Asks one of the others something that you cannot find out yourself."""

    type: Literal["question"]
    to: Literal["fixer", "reviewer"]
    text: str = Field(min_length=1)


class SayCallHuman(Arguments):
    """Ends the work of the team. Only when none of you can go on."""

    type: Literal["call_human"]
    text: str = Field(min_length=1)
    known: str = Field(min_length=1, description="what is certain")
    open: str = Field(min_length=1, description="what is not")


FIRST = SayDiagnosis | SayQuestion | SayCallHuman
LATER = SayAnswer | SayDiagnosis | SayQuestion | SayCallHuman


class _Say(Arguments):
    @model_validator(mode="before")
    @classmethod
    def unwrap(cls, data: Any) -> Any:
        """Small models often leave the outer `message` away, or send it as text. What they mean is clear."""
        if isinstance(data, dict) and isinstance(data.get("message"), str):
            try:
                data = {"message": json.loads(data["message"])}
            except (ValueError, RecursionError):
                pass
        return {"message": data} if isinstance(data, dict) and "message" not in data and "type" in data else data


def one_of(kinds: object) -> type[BaseModel]:
    """The arguments of `finish`: one message, of one of these types."""
    return create_model("Say", __base__=_Say, message=(Annotated[kinds, Field(discriminator="type")], ...))


class Investigator:
    def __init__(self, folders: Path) -> None:
        self._evidence = EvidenceTools(folders / "evidence")
        self._code = CodeTools(folders / "code", may_edit=False)

    def tools(self) -> list[Tool]:
        return [*self._evidence.tools(), *self._code.tools()]

    def may_say(self, debt: Debt) -> type[BaseModel]:
        return one_of(FIRST if debt.kind == "diagnose" else LATER)

    def check(self, message: Message) -> None:
        self._evidence.check(getattr(message, "evidence", ()))
