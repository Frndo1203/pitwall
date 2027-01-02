"""Gives the training incidents to the investigator several times each, and counts how often its diagnosis is right.

`uv run python examples/measure_investigator.py <new folder>` only says what it could cost. `--pay` calls the API.
Only the first diagnosis is measured: no other agent speaks, and nothing is repaired.
"""

import argparse
import json
import shutil
import time
from collections import Counter
from decimal import Decimal
from pathlib import Path

from pitwall.budget import Budget
from pitwall.coordinator import Team
from pitwall.egress import Egress
from pitwall.keychain import read_key
from pitwall.messages import Diagnosis, parse
from pitwall.thread import Thread
from pitwall_lab import incident, scoring
from pitwall_lab.bundle import save_incident
from pitwall_lab.incident import FAILURE_DAY, FaultSpec
from pitwall_lab.label import Label, load_catalog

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

args.folder.mkdir(parents=True)
incident.run_clean_days(args.folder / "clean", SEED)
saved = {}
for params in entries:
    folder = args.folder / params["field"]
    spec = FaultSpec(template.id, params, SEED, "dev")
    lab = Path(shutil.copytree(args.folder / "clean", folder / "lab"))
    incident.plant(spec, lab)
    incident.run_failure_day(spec, lab)
    save_incident(spec, template, lab, folder / "incident")
    saved[params["field"]] = folder

rows, spent = [], Decimal(0)
egress = Egress.start(read_key)
try:
    for number in range(1, args.times + 1):
        for field, folder in saved.items():
            if spent + Decimal("0.50") > args.cap:
                raise SystemExit(f"Stopped: one more turn could pass US$ {args.cap}")
            label = Label.model_validate_json((folder / "incident/label.json").read_text())
            run = folder / f"run-{number}"
            thread = Thread.create(run / "thread.jsonl")
            text = f"The task `dbt_build` of the DAG `acme_daily` failed for {FAILURE_DAY}: the check `{CHECK}` failed."
            opened = {"type": "opened", "from": "opener", "text": text, "incident_id": label.incident_id, "task": "acme_daily.dbt_build"}
            thread.post(parse(opened | {"ds": str(FAILURE_DAY), "check": CHECK}))
            account = f"{args.folder.name}/{field}/{number}"
            team = Team(folder / "incident/bundle", folder / "lab/acme", run / "turns", budget, egress, args.model, account)
            started = time.monotonic()
            said = thread.post(team.speak(thread))
            spent += Decimal("0.50") - budget.left(account)
            diagnosis = said if isinstance(said, Diagnosis) else None
            marks = scoring.grade(label, diagnosis, None, False)
            row = {"field": field, "run": number, "L1": marks["L1"], "L2": marks["L2"], "said": said.to_dict()}
            row |= {"right": marks["L1"] and marks["L2"], "confidently wrong": scoring.confidently_wrong(label, diagnosis)}
            row |= {"cost": str(team.cost), "seconds": round(time.monotonic() - started), "calls": team.calls, "tool_calls": team.tool_calls}
            rows.append(row)
            print(field, number, "L1" if row["L1"] else "--", "L2" if row["L2"] else "--", row["cost"], f"{row['seconds']} s", said.type, flush=True)
finally:
    egress.stop()
    (args.folder / "results.json").write_text(json.dumps(rows, indent=2))
    for field in saved:
        mine = [row for row in rows if row["field"] == field]
        marks = Counter(mark for row in mine for mark in ("L1", "L2") if row[mark])
        print(f"{field}: L1 {marks['L1']} of {len(mine)}, L2 {marks['L2']} of {len(mine)}")
    right, wrong = sum(row["right"] for row in rows), sum(row["confidently wrong"] for row in rows)
    enough = len(rows) == len(saved) * args.times and right >= ENOUGH * len(rows) and not wrong
    print(f"Right: {right} of {len(rows)}. Confidently wrong: {wrong}. Enough by the rule: {'yes' if enough else 'no'}")
    print(f"Cost: US$ {spent}. Spent this month: US$ {budget.month_total(month)}")
