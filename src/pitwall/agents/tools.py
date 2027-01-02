"""The tools that agents share. Who gets which one is decided in the module of each agent."""

from pathlib import Path

from pydantic import BaseModel, ConfigDict, Field

from pitwall.agents.loop import Tool, ToolError
from pitwall.evidence import Evidence, OutsideBundle
from pitwall.messages import Evidence as Quote
from pitwall.patch_policy import is_editable

MAX_LINES = 400
MAX_CHARS = 20_000


class Arguments(BaseModel):
    model_config = ConfigDict(extra="forbid")


class Nothing(Arguments):
    pass


class ReadFile(Arguments):
    file: str
    offset: int = Field(0, ge=0, description="lines to skip")
    limit: int = Field(200, ge=1, le=MAX_LINES, description="lines to read")


class EditFile(Arguments):
    file: str
    old: str = Field(description="the exact text to replace, which must be in the file once. Empty to create a new dbt model")
    new: str


class EvidenceTools:
    def __init__(self, folder: Path) -> None:
        self._evidence = Evidence(folder)

    def tools(self) -> list[Tool]:
        return [
            Tool("list_evidence", "Lists the files saved when the task failed.", Nothing, self._list),
            Tool("read_evidence", "Reads lines of one evidence file.", ReadFile, self._read),
        ]

    def check(self, quotes: list[Quote] | tuple[Quote, ...]) -> None:
        """Every quote has to be in the file that it names, letter by letter."""
        for quote in quotes:
            try:
                found = self._evidence.contains(quote.file, quote.quote)
            except (ValueError, OSError) as error:
                raise _unreadable(quote.file, error) from None
            if not found:
                raise ToolError(f"`{quote.file}` does not contain this text: {quote.quote[:200]}")

    def _list(self, _: Nothing) -> str:
        return "\n".join(self._evidence.list_files())

    def _read(self, arguments: ReadFile) -> str:
        try:
            return part(self._evidence.lines(arguments.file), arguments)
        except (ValueError, OSError) as error:
            raise _unreadable(arguments.file, error) from None


def _unreadable(file: str, error: Exception) -> ToolError:
    """A model can write a name that no file can have. That is its mistake, and not a crash."""
    known = isinstance(error, (OutsideBundle, FileNotFoundError)) and error.args and len(error.args) == 1
    return ToolError(str(error) if known else f"`{file[:200]}` is not a file of the bundle")


class CodeTools:
    """Acme's code. `may_edit` adds the tool that changes it, and says which files that is for."""

    def __init__(self, folder: Path, may_edit: bool) -> None:
        self._code, self._may_edit = folder.resolve(strict=True), may_edit
        self.edited = False

    def tools(self) -> list[Tool]:
        listing = "Lists the files of Acme's pipeline" + (", and marks the ones you may edit." if self._may_edit else ".")
        tools = [
            Tool("list_code", listing, Nothing, self._list),
            Tool("read_code", "Reads lines of one code file, as it is now.", ReadFile, self._read),
        ]
        if self._may_edit:
            text = "Replaces one piece of text in a file that you may edit. At most 80 lines may change in total."
            tools.append(Tool("edit_code", text, EditFile, self._edit))
        return tools

    def _list(self, _: Nothing) -> str:
        files = sorted(path.relative_to(self._code).as_posix() for path in self._code.rglob("*") if path.is_file())
        return "\n".join(f"{file} (you may edit this)" if self._may_edit and is_editable(file) else file for file in files)

    def _read(self, arguments: ReadFile) -> str:
        return part(self._file(arguments.file).read_text(encoding="utf-8").split("\n"), arguments)

    def _edit(self, arguments: EditFile) -> str:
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
        try:
            path = (self._code / name).resolve()
            if path.is_relative_to(self._code) and path.is_file():
                return path
        except (ValueError, OSError):  # a name that no file can have
            pass
        raise ToolError(f"`{name[:200]}` is not a file of the code")


def part(lines: list[str], arguments: ReadFile) -> str:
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
