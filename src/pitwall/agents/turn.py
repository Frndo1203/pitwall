"""What runs in the agent's container: `python -m pitwall.agents.turn`. It reads `/srv/task.json`, and writes
`/srv/out/result.json` and the replies of the model, which a test can play again."""

import json
import sys
from datetime import date
from decimal import Decimal
from pathlib import Path

from pitwall.agents.single import solve
from pitwall.llm import Recorder, choose


def main(root: Path = Path("/srv")) -> int:
    task = json.loads((root / "task.json").read_text(encoding="utf-8"))
    out = root / "out"
    llm = Recorder(choose(task["provider"], task["model"]), out / "replies.jsonl")
    done = solve(llm, root / "evidence", root / "code", task["symptom"], date.fromisoformat(task["ds"]), Decimal(task["amount"]))
    result = {
        "answer": done.answer and done.answer.model_dump(mode="json"),
        "gave_up": done.gave_up,
        "tool_calls": done.tool_calls,
        "calls": done.calls,
        "cost": str(done.cost),
        "usage": vars(done.usage),
    }
    (out / "result.json").write_text(json.dumps(result), encoding="utf-8")
    return 0


if __name__ == "__main__":
    sys.exit(main())
