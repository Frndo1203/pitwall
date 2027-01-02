"""One agent that does everything. It is the rival of the team in the experiment, and has the same limits.

It reads text that nobody checked and also writes code, which no agent of the team may do. That is allowed only in the
lab, on synthetic data. See "Security" in DESIGN.md.
"""

from datetime import date
from decimal import Decimal
from pathlib import Path
from typing import Self

from pydantic import BaseModel, ConfigDict, Field, model_validator

from pitwall.agents.loop import FINISH, Tool, ToolError, TurnResult, run_turn
from pitwall.budget import Purse
from pitwall.evidence import Evidence, OutsideBundle
from pitwall.llm import LLM
from pitwall.messages import Evidence as Quote
from pitwall.messages import HumanStep, RepairAction
from pitwall.patch_policy import is_editable
from pitwall.vocabulary import REPAIRS, Category, Layer, ResolutionType

PROMPT = Path(__file__).parent / "prompts" / "single.md"
MAX_LINES = 400
MAX_CHARS = 20_000
TOOL_CALLS = 40
SECONDS = 1_140  # a minute less than the container has, so that the turn ends by itself and reports its cost


class _Arguments(BaseModel):
    model_config = ConfigDict(extra="forbid")


class Nothing(_Arguments):
    pass


class ReadFile(_Arguments):
    file: str
    offset: int = Field(0, ge=0, description="lines to skip")
    limit: int = Field(200, ge=1, le=MAX_LINES, description="lines to read")


class EditFile(_Arguments):
    file: str
    old: str = Field(description="the exact text to replace, which must be in the file once. Empty to create a new dbt model")
    new: str


class Answer(_Arguments):
    summary: str = Field(min_length=1, description="what happened and what you changed, in a few sentences")
    category: Category
    origin_layer: Layer = Field(description="the layer where the repair belongs, not where the problem was noticed")
    resolution_types: list[ResolutionType] = Field(min_length=1, description="everything the incident needs, and nothing else")
    evidence: list[Quote] = Field(min_length=1)
    actions: list[RepairAction] = Field([], description="run in this order, after your code is in place")
    human_step: HumanStep | None = Field(
        None, description="what has to be done and where. Needed unless the incident needs a code_fix, config_fix or data_backfill"
    )

    @model_validator(mode="after")
    def check_human_step(self) -> Self:
        if self.human_step is None and ("human_action" in self.resolution_types or REPAIRS.isdisjoint(self.resolution_types)):
            raise ValueError("human_step is needed here: say what has to be done, and where")
        return self


class Workspace:
    """The tools of the single agent, on a bundle that it reads and a copy of Acme's code that it edits."""

    def __init__(self, evidence: Path, code: Path) -> None:
        self._evidence, self._code = Evidence(evidence), code.resolve(strict=True)
        self.edited = False

    def tools(self) -> list[Tool]:
        return [
            Tool("list_evidence", "Lists the files saved when the task failed.", Nothing, self._list_evidence),
            Tool("read_evidence", "Reads lines of one evidence file.", ReadFile, self._read_evidence),
            Tool("list_code", "Lists the files of Acme's pipeline, and marks the ones you may edit.", Nothing, self._list_code),
            Tool("read_code", "Reads lines of one code file, as it is now.", ReadFile, self._read_code),
            Tool(
                "edit_code",
                "Replaces one piece of text in a file that you may edit. At most 80 lines may change in total.",
                EditFile,
                self._edit_code,
            ),
        ]

    def finish(self) -> Tool:
        return Tool(
            FINISH,
            "Gives your answer and ends the work. Actions: `replay_dlq` checks the rows that wait in the queue for a day "
            "again and loads the ones that pass. `rebuild_day` asks the source for a day of one entity again and replaces "
            "it. `full_refresh` builds one dbt model from zero.",
            Answer,
            self._check,
        )

    def _list_evidence(self, _: Nothing) -> str:
        return "\n".join(self._evidence.list_files())

    def _read_evidence(self, arguments: ReadFile) -> str:
        try:
            return _part(self._evidence.lines(arguments.file), arguments)
        except (OutsideBundle, FileNotFoundError) as error:
            raise ToolError(str(error)) from None

    def _list_code(self, _: Nothing) -> str:
        files = sorted(path.relative_to(self._code).as_posix() for path in self._code.rglob("*") if path.is_file())
        return "\n".join(f"{file} (you may edit this)" if is_editable(file) else file for file in files)

    def _read_code(self, arguments: ReadFile) -> str:
        return _part(self._file(arguments.file).read_text(encoding="utf-8").split("\n"), arguments)

    def _edit_code(self, arguments: EditFile) -> str:
        if not is_editable(arguments.file):
            raise ToolError(f"you may not edit `{arguments.file}`")
        if not arguments.old:
            path = self._code / arguments.file
            if path.exists():
                raise ToolError("the file exists, so say which text to replace")
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(arguments.new, encoding="utf-8")
        else:
            path = self._file(arguments.file)
            text = path.read_text(encoding="utf-8")
            if text.count(arguments.old) != 1:
                raise ToolError(f"the text to replace is in the file {text.count(arguments.old)} times, and must be there once")
            path.write_text(text.replace(arguments.old, arguments.new), encoding="utf-8")
        self.edited = True
        return "done"

    def _file(self, name: str) -> Path:
        path = (self._code / name).resolve()
        if not path.is_relative_to(self._code) or not path.is_file():
            raise ToolError(f"`{name}` is not a file of the code")
        return path

    def _check(self, answer: Answer) -> str:
        for quote in answer.evidence:
            try:
                found = self._evidence.contains(quote.file, quote.quote)
            except (OutsideBundle, FileNotFoundError) as error:
                raise ToolError(str(error)) from None
            if not found:
                raise ToolError(f"`{quote.file}` does not contain this text: {quote.quote[:200]}")
        if self.edited and "code_fix" not in answer.resolution_types:
            raise ToolError("you changed code, but `code_fix` is not in resolution_types")
        if not self.edited and "code_fix" in answer.resolution_types:
            raise ToolError("`code_fix` is in resolution_types, but you changed no code")
        return "accepted"


def _part(lines: list[str], arguments: ReadFile) -> str:
    """Says what it leaves out. Otherwise a file looks complete that is not."""
    last = min(arguments.offset + arguments.limit, len(lines))
    text = "\n".join(lines[arguments.offset : last])
    notes = []
    if len(text) > MAX_CHARS:
        notes.append(f"cut here: {len(text) - MAX_CHARS} more characters in these lines")
        text = text[:MAX_CHARS]
    if arguments.offset or last < len(lines):
        notes.append(f"lines {arguments.offset + 1} to {last} of {len(lines)}")
    return "\n".join([text, *(f"[{note}]" for note in notes)])


def solve(llm: LLM, evidence: Path, code: Path, symptom: str, ds: date, amount: Decimal) -> TurnResult:
    workspace = Workspace(evidence, code)
    prompt = f"{symptom}\nThe day that failed is {ds}. What was saved at that moment is in the evidence files."
    system = PROMPT.read_text(encoding="utf-8").format(tool_calls=TOOL_CALLS, minutes=SECONDS // 60)
    tools, finish = workspace.tools(), workspace.finish()
    return run_turn(llm, system, prompt, tools, finish, Purse(amount), max_tool_calls=TOOL_CALLS, seconds=SECONDS)
