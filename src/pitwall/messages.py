"""Every message that can enter an incident thread.

Code decides from the typed fields only. `text` is for people to read, and it may quote
untrusted data, so nothing here or in turns.py ever interprets it.
"""

from datetime import date, datetime
from typing import Annotated, Any, Literal, Self

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    StringConstraints,
    TypeAdapter,
    model_validator,
)

from pitwall.vocabulary import REPAIRS, Category, Layer, ResolutionType

Agent = Literal["investigator", "fixer", "reviewer"]
Filled = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1)]
AtLeastOne = Annotated[int, Field(ge=1)]


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class Evidence(_Strict):
    file: Filled
    # Short, because it is how text that nobody checked reaches the agent that writes code.
    quote: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=300)]


class HumanStep(_Strict):
    action: Filled
    target: Filled


class ReplayDlq(_Strict):
    name: Literal["replay_dlq"]
    source: str
    entity: str
    ds: date


class RebuildDay(_Strict):
    name: Literal["rebuild_day"]
    entity: str
    ds: date


class FullRefresh(_Strict):
    name: Literal["full_refresh"]
    model: str


RepairAction = Annotated[ReplayDlq | RebuildDay | FullRefresh, Field(discriminator="name")]


class Limits(_Strict):
    agent_messages: AtLeastOne = 16
    rounds: AtLeastOne = 2
    gate_runs: AtLeastOne = 3


class _Message(_Strict):
    # The thread fills in `id` and `at` when it saves the message.
    id: str | None = None
    at: datetime | None = None
    text: str

    def to_dict(self) -> dict[str, Any]:
        return self.model_dump(mode="json", by_alias=True, exclude_none=True)


# Agents


class Diagnosis(_Message):
    type: Literal["diagnosis"]
    sender: Literal["investigator"] = Field(alias="from")
    category: Category
    origin_layer: Layer
    resolution_types: tuple[ResolutionType, ...] = Field(min_length=1)
    evidence: tuple[Evidence, ...] = Field(min_length=1)
    human_step: HumanStep | None = None

    @property
    def needs_repair(self) -> bool:
        return not REPAIRS.isdisjoint(self.resolution_types)

    @model_validator(mode="after")
    def check_human_step(self) -> Self:
        needs_human = "human_action" in self.resolution_types or not self.needs_repair
        if needs_human and self.human_step is None:
            raise ValueError("human_step is required when a human must act")
        return self


class Question(_Message):
    type: Literal["question"]
    sender: Agent = Field(alias="from")
    to: Agent

    @model_validator(mode="after")
    def check_addressee(self) -> Self:
        if self.to == self.sender:
            raise ValueError("an agent cannot ask itself")
        return self


class Answer(_Message):
    type: Literal["answer"]
    sender: Agent = Field(alias="from")
    about: str
    evidence: tuple[Evidence, ...] = ()


class Objection(_Message):
    type: Literal["objection"]
    sender: Literal["reviewer", "fixer"] = Field(alias="from")
    about: str
    evidence: tuple[Evidence, ...] = ()
    patch_line: Filled | None = None

    @model_validator(mode="after")
    def check_support(self) -> Self:
        if not self.evidence and not self.patch_line:
            raise ValueError("an objection needs evidence or a patch line")
        return self


class NoObjection(_Message):
    type: Literal["no_objection"]
    sender: Literal["reviewer", "fixer"] = Field(alias="from")
    about: str


class Patch(_Message):
    type: Literal["patch"]
    sender: Literal["fixer"] = Field(alias="from")
    commit: str = Field(pattern=r"^[0-9a-f]{7,40}$")
    actions: tuple[RepairAction, ...] = ()


class CallHuman(_Message):
    type: Literal["call_human"]
    sender: Agent = Field(alias="from")
    known: Filled
    open: Filled


class Postmortem(_Message):
    type: Literal["postmortem"]
    sender: Literal["investigator"] = Field(alias="from")


# Plain code and the human


class Opened(_Message):
    type: Literal["opened"]
    sender: Literal["opener"] = Field(alias="from")
    incident_id: str = Field(pattern=r"^[a-z0-9][a-z0-9-]*$")
    task: str
    ds: date
    check: str
    expected: int | None = None
    found: int | None = None
    # Saved with the thread, so recalibrating the limits never changes how an old one reads.
    limits: Limits = Limits()


class GateResult(_Message):
    type: Literal["gate_result"]
    sender: Literal["gate"] = Field(alias="from")
    green: bool
    check: str
    expected: int | None = None
    found: int | None = None
    error_class: str | None = None


class Release(_Message):
    type: Literal["release"]
    sender: Literal["release"] = Field(alias="from")
    status: Literal["ready", "deployed", "failed"]


class HumanDecision(_Message):
    type: Literal["human_decision"]
    sender: Literal["human"] = Field(alias="from")
    decision: Literal["deploy", "reject"]


Message = (
    Opened
    | Diagnosis
    | Question
    | Answer
    | Objection
    | NoObjection
    | Patch
    | CallHuman
    | GateResult
    | Release
    | HumanDecision
    | Postmortem
)

_adapter: TypeAdapter[Message] = TypeAdapter(Annotated[Message, Field(discriminator="type")])


def parse(data: dict[str, Any]) -> Message:
    return _adapter.validate_python(data)
