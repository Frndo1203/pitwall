"""The incident thread on disk: one JSON message per line, only ever appended to."""

import json
from datetime import UTC, datetime
from os import SEEK_END
from pathlib import Path
from typing import Self

from pitwall.messages import Message, parse
from pitwall.turns import State, advance


class BrokenThread(ValueError):
    """The file is not a valid thread."""


class Thread:
    def __init__(self, path: Path) -> None:
        self.path = path
        self.messages: list[Message] = []
        self.state: State | None = None
        self._size = 0  # of the file, as this object last saw it

    @classmethod
    def create(cls, path: Path) -> Self:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.open("x").close()  # "x" refuses a file that already exists
        return cls(path)

    @classmethod
    def open(cls, path: Path) -> Self:
        thread = cls(path)
        content = path.read_bytes()
        thread._size = len(content)
        *lines, rest = content.split(b"\n")
        for number, line in enumerate(lines, 1):
            try:
                message = parse(json.loads(line))
                if message.id != thread._next_id():
                    raise ValueError(f"expected {thread._next_id()}, found {message.id}")
                thread.state = advance(thread.state, message)
                thread.messages.append(message)
            except ValueError as error:
                raise BrokenThread(f"{path}, line {number}: {error}") from error
        if rest:
            raise BrokenThread(f"{path}, line {len(lines) + 1}: the line is incomplete")
        return thread

    def post(self, message: Message) -> Message:
        """Check the message against the turn rules, then save it."""
        message = message.model_copy(
            update={"id": self._next_id(), "at": message.at or datetime.now(UTC)}
        )
        state = advance(self.state, message)
        self._append(json.dumps(message.to_dict()).encode() + b"\n")
        self.messages.append(message)
        self.state = state
        return message

    def _append(self, line: bytes) -> None:
        # Unbuffered, so a full disk shows up here and the half line can be taken back.
        with self.path.open("r+b", buffering=0) as file:
            if file.seek(0, SEEK_END) != self._size:
                raise BrokenThread(f"{self.path} was changed by someone else; open it again")
            try:
                if file.write(line) != len(line):
                    raise OSError(f"{self.path}: the message was not written whole")
            except OSError:
                file.truncate(self._size)
                raise
        self._size += len(line)

    def _next_id(self) -> str:
        return f"msg-{len(self.messages) + 1}"
