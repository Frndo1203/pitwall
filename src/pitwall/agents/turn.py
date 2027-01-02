"""What runs in the agent's container: `python -m pitwall.agents.turn`. It reads `/srv/task.json`, and writes
`/srv/out/result.json` and the replies of the model, which a test can play again."""

import json
import sys
from datetime import date
from decimal import Decimal
from pathlib import Path

from pitwall.agents.single import solve
from pitwall.agents.team import speak
from pitwall.llm import Recorder, choose
from pitwall.messages import parse


def main(root: Path = Path("/srv")) -> int:
    task = json.loads((root / "task.json").read_text(encoding="utf-8"))
    out = root / "out"
    llm = Recorder(choose(task["provider"], task["model"]), out / "replies.jsonl")
    amount = Decimal(task["amount"])
    if task["agent"] == "single":
        done = solve(llm, root / "evidence", root / "code", task["symptom"], date.fromisoformat(task["ds"]), amount)
        answer = done.answer and done.answer.model_dump(mode="json")
    else:
        messages = [parse(message) for message in task["thread"]]
        spoken = speak(llm, task["agent"], messages, root, amount, task["tool_calls"], task["seconds"])
        done, answer = spoken.result, spoken.message and spoken.message.to_dict()
    result = {
        "answer": answer,
        "gave_up": done.gave_up,
        "broken": done.broken,
        "tool_calls": done.tool_calls,
        "calls": done.calls,
        "cost": str(done.cost),
        "usage": vars(done.usage),
    }
    (out / "result.json").write_text(json.dumps(result), encoding="utf-8")
    return 0


if __name__ == "__main__":
    sys.exit(main())
