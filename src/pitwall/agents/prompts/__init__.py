"""The prompts, one file per agent. What is true for the pipeline is written once, so that every agent gets the same facts."""

from pathlib import Path

FOLDER = Path(__file__).parent


def prompt_of(agent: str, tool_calls: int, seconds: int) -> str:
    shared = {name: (FOLDER / f"{name}.md").read_text(encoding="utf-8") for name in ("pipeline", "needs", "team")}
    text = (FOLDER / f"{agent}.md").read_text(encoding="utf-8")
    return text.format(tool_calls=tool_calls, minutes=max(1, seconds // 60), **shared)
