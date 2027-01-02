"""Gives one training incident to the single agent, tries its patch in the gate, and prints the marks.

`uv run python examples/solve_alone.py <new folder> <model>...` only says what it could cost. With `--pay` it reads the
key from the Keychain, starts Squid and calls the API. Each model gets the same incident and its own limit.
"""

import argparse
import json
import shutil
import time
from decimal import Decimal
from pathlib import Path

from pitwall.agents.loop import MAX_TOKENS
from pitwall.budget import Budget, price_of, worst_case
from pitwall.egress import Egress
from pitwall.gate import run_gate
from pitwall.keychain import read_key
from pitwall.solo import solve_alone
from pitwall_lab import incident, scoring
from pitwall_lab.bundle import save_incident
from pitwall_lab.incident import FAILURE_DAY, FaultSpec
from pitwall_lab.label import Label, load_catalog
from pitwall_lab.sandbox import LabSandbox

CHECK = "assert_invoices_complete"
LEDGER = Path.home() / ".config/pitwall/ledger.jsonl"
SEED = 7

parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
parser.add_argument("folder", type=Path)
parser.add_argument("models", nargs="+")
parser.add_argument("--pay", action="store_true")
args = parser.parse_args()

template = load_catalog(Path(__file__).parents[1] / "faults/catalog.yaml")[0]
spec = FaultSpec(template.id, template.pools["dev"][0], SEED, "dev")
budget = Budget(LEDGER)
month = time.strftime("%Y-%m", time.gmtime())
run = args.folder.name
limits = {}
for model in args.models:
    price_of(model)
    limits[model] = budget.left(f"{run}/{model}")
    print(f"{model}: at most US$ {limits[model]}. One call with 50,000 new tokens: US$ {worst_case(model, 50_000, MAX_TOKENS):.4f}")
print(f"All together: at most US$ {sum(limits.values(), Decimal(0))}. Spent this month: US$ {budget.month_total(month)}")
if not args.pay:
    print("Nothing was called. Add --pay to do it.")
    raise SystemExit

args.folder.mkdir(parents=True)
prepared, lab, reference = (args.folder / name for name in ("prepared", "lab", "reference"))
incident.prepare(spec, prepared)
shutil.copytree(prepared, lab)
incident.run_failure_day(spec, lab)
save_incident(spec, template, lab, args.folder / "incident")
scoring.run_reference(SEED, reference)
label = Label.model_validate_json((args.folder / "incident/label.json").read_text())
symptom = f"The task `dbt_build` of the DAG `acme_daily` failed for {FAILURE_DAY}: the check `{CHECK}` failed."

egress = Egress.start(read_key)
try:
    for model in args.models:
        folder = args.folder / model
        repo = Path(shutil.copytree(lab / "acme", folder / "repo"))  # each starts from the same `main`
        started = time.monotonic()
        solved = solve_alone(
            f"{run}/{model}", symptom, FAILURE_DAY, args.folder / "incident/bundle", repo, folder / "turn", budget, egress, model
        )
        seconds = time.monotonic() - started
        gate, tables_ok = None, False
        if solved.patch:
            sandbox = LabSandbox(prepared, repo, folder / "gate", FAILURE_DAY)
            gate = run_gate(solved.patch, CHECK, repo, sandbox)
            tables_ok = gate.green and scoring.tables_match(sandbox.final_tables, reference)
        result = {
            "model": model,
            "marks": scoring.grade(label, solved.diagnosis, gate, tables_ok),
            "cost": str(solved.cost),
            "seconds": round(seconds),
            "calls": solved.calls,
            "tool_calls": solved.tool_calls,
            "gave_up": solved.gave_up,
            "diagnosis": solved.diagnosis and solved.diagnosis.to_dict(),
            "gate": gate and gate.to_dict(),
        }
        (folder / "result.json").write_text(json.dumps(result, indent=2))
        print(json.dumps(result, indent=2))
finally:
    egress.stop()
print(f"Spent this month: US$ {budget.month_total(month)}")
