"""Gives the training incidents to the investigator several times each, and counts how often its diagnosis is right.

`uv run python examples/measure_investigator.py <folder>` only says what it could cost. `--pay` calls the API.
If it is cut, the same command goes on where it was.
Only the first diagnosis is measured: no other agent speaks, and nothing is repaired.
"""

import argparse
import json
import shutil
import time
from decimal import Decimal
from pathlib import Path

from pitwall.agent_container import TurnFailed
from pitwall.agents.loop import NO_TIME
from pitwall.budget import Budget
from pitwall.coordinator import Team
from pitwall.docker import DockerError
from pitwall.egress import Egress, EgressError
from pitwall.git import git
from pitwall.keychain import read_key
from pitwall.messages import CallHuman, Diagnosis, parse
from pitwall.thread import BrokenThread, Thread
from pitwall_lab import incident, scoring
from pitwall_lab.bundle import save_incident
from pitwall_lab.incident import FAILURE_DAY, FaultSpec
from pitwall_lab.label import Label, load_catalog
from pitwall_lab.measure import Stopped, cuts, measure, session

ENOUGH = Decimal(13) / 15  # decided before the first run. See DESIGN.md, "Is the small model enough?"
CHECK = "assert_invoices_complete"
LEDGER = Path.home() / ".config/pitwall/ledger.jsonl"
SEED = 7

parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
parser.add_argument("folder", type=Path)
parser.add_argument("--model", default="claude-haiku-5-5")
parser.add_argument("--times", type=int, default=5)
parser.add_argument("--cap", type=Decimal, default=Decimal("2.00"), help="US$ for all of it")
parser.add_argument("--pay", action="store_true")
args = parser.parse_args()

template = load_catalog(Path(__file__).parents[1] / "faults/catalog.yaml")[0]
entries = template.pools["dev"]
budget = Budget(LEDGER)
month = time.strftime("%Y-%m", time.gmtime())
print(f"{len(entries)} incidents, {args.times} times each, with {args.model}: at most US$ {args.cap}, and US$ 0.50 for one turn.")
print(f"Spent this month: US$ {budget.month_total(month)}")
if not args.pay:
    print("Nothing was called. Add --pay to do it.")
    raise SystemExit

def prepare() -> dict[str, Path]:
    """Each incident once. One that was cut in the middle is built again."""
    saved = {}
    for params in entries:
        folder = args.folder / "incidents" / params["field"]
        if not (folder / "ready").exists():
            shutil.rmtree(folder, ignore_errors=True)
            spec = FaultSpec(template.id, params, SEED, "dev")
            lab = folder / "lab"
            incident.create(spec, lab)
            save_incident(spec, template, lab, folder / "incident")
            (folder / "ready").touch()
        saved[params["field"]] = folder
    return saved


def run_once(field: str, run: Path, account: str) -> str | None:
    """One turn. What it said is in the thread, and the marks are read from there."""
    folder = saved[field]
    label = Label.model_validate_json((folder / "incident/label.json").read_text())
    thread = Thread.create(run / "thread.jsonl")
    text = f"The task `dbt_build` of the DAG `acme_daily` failed for {FAILURE_DAY}: the check `{CHECK}` failed."
    opened = {"type": "opened", "from": "opener", "text": text, "incident_id": label.incident_id, "task": "acme_daily.dbt_build"}
    thread.post(parse(opened | {"ds": str(FAILURE_DAY), "check": CHECK}))
    try:
        team = Team(folder / "incident/bundle", folder / "lab/acme", run / "turns", budget, egress, args.model, f"{block}/{account}", ("investigator",))
        message = team.speak(thread)
        if not team.calls:
            return f"nobody was asked: {message.text}"
        thread.post(message)
    except (TurnFailed, DockerError, EgressError) as error:
        print(field, run.name, "cut:", error, flush=True)
        return str(error)
    return None


def result_of(field: str, run: Path) -> dict | None:
    try:
        thread = Thread.open(run / "thread.jsonl")
    except (FileNotFoundError, BrokenThread):
        return None
    if len(thread.messages) < 2:
        return None
    said, used = thread.messages[1], json.loads((run / "turns/used.json").read_text())
    label = Label.model_validate_json((saved[field] / "incident/label.json").read_text())
    diagnosis = said if isinstance(said, Diagnosis) else None
    marks = scoring.grade(label, diagnosis, None, False)
    row = {"L1": marks["L1"], "L2": marks["L2"], "right": marks["L1"] and marks["L2"]}
    row |= {"confidently wrong": scoring.confidently_wrong(label, diagnosis)}
    row |= {"out_of_time": isinstance(said, CallHuman) and said.open == NO_TIME}
    return row | used | {"said": said.to_dict()}


def version() -> str:
    """The commit that runs. Changed files would make it a lie."""
    root = Path(__file__).parents[1]
    if git(root, "status", "--porcelain").strip():
        raise SystemExit("There are changes that are not committed, so nobody could tell later what was measured.")
    return git(root, "rev-parse", "HEAD").strip()


try:
    with session(args.folder, model=args.model, code=version(), times=str(args.times)) as block:
        saved = prepare()
        Egress().stop()  # what a cut run left behind, with any turn that still runs
        egress = Egress.start(read_key)
        try:
            may_spend = lambda: budget.total(f"{block}/") + Decimal("0.50") <= args.cap  # noqa: E731
            rows = measure(args.folder / "runs", saved, args.times, run_once, result_of, may_spend)
        finally:
            egress.stop()
            print(f"Cost: US$ {budget.total(f'{block}/')}. Spent this month: US$ {budget.month_total(month)}")
            for cut in cuts(args.folder / "runs"):
                print("Cut, not counted:", cut)
except Stopped as stopped:
    raise SystemExit(f"Not complete: {stopped}.") from None

(args.folder / "results.json").write_text(json.dumps(rows, indent=2))
for row in rows:
    wrong = " CONFIDENTLY WRONG" if row["confidently wrong"] else ""
    print(f"{row['name']} {row['number']}: {'right' if row['right'] else 'not right'}{wrong}, {row['said']['type']}, US$ {row['cost']}, {row['seconds']:.0f} s, {row['calls']} calls, {row['tool_calls']} tool calls")
for field in saved:
    mine = [row for row in rows if row["name"] == field]
    print(f"{field}: L1 {sum(row['L1'] for row in mine)} of {len(mine)}, L2 {sum(row['L2'] for row in mine)} of {len(mine)}")
right, wrong = sum(row["right"] for row in rows), sum(row["confidently wrong"] for row in rows)
enough = right >= ENOUGH * len(rows) and not wrong
print(f"Right: {right} of {len(rows)}. Confidently wrong: {wrong}. Enough by the rule: {'yes' if enough else 'no'}")
