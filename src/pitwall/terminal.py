"""The thread as plain text for the terminal.

Messages quote untrusted data. Every line that carries any of it starts with a bar and fits
the terminal, so it cannot pass for the header of a message or for a line about the turn.
"""

import textwrap
import unicodedata
from typing import Any

from pitwall.messages import Message
from pitwall.turns import State

_BAR = "  | "
_IN_HEADER = {"id", "at", "type", "from", "text"}


def render(message: Message, width: int = 80) -> str:
    """One header, which holds no free text, then the body behind the bar."""
    header = [message.sender.capitalize()]
    if message.at:
        header.append(f"{message.at:%H:%M}")
    header.append(f" {message.type}")
    if message.id:
        header.append(f"({message.id})")
    body = message.text.strip().split("\n")
    fields = message.to_dict().items()
    body += [f"{key}: {_show(value)}" for key, value in fields if key not in _IN_HEADER]
    return "\n".join([" ".join(header), *(_wrap(line, width, _BAR, _BAR) for line in body)])


def render_state(state: State, width: int = 80) -> str:
    if state.end:
        line = f"ended: {state.end} ({state.reason})"
    else:
        line = f"next: {state.turn.owner} owes `{state.turn.kind}` about {state.turn.about}"
    return _wrap(line, width, "  ", "    ")


def clean(text: str) -> str:
    """One line, without control characters (Cc) or invisible ones (Cf)."""
    line = " ".join(text.split())
    return "".join(c for c in line if unicodedata.category(c) not in ("Cc", "Cf"))


def _wrap(text: str, width: int, first: str, rest: str) -> str:
    return textwrap.fill(
        clean(text),
        max(width, 40),
        initial_indent=first,
        subsequent_indent=rest,
        break_on_hyphens=False,
    )


def _show(value: Any) -> str:
    if isinstance(value, list):
        return "; ".join(_show(item) for item in value) or "none"
    if isinstance(value, dict):
        return ", ".join(f"{key}={_show(item)}" for key, item in value.items())
    return str(value)
