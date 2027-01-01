"""Plants one incident and saves what the agents will read, plus the label that they never see.

Run with `uv run python examples/save_incident.py <new folder>`. About 25 seconds. No AI, no cost.
"""

import sys
import tempfile
from pathlib import Path

from pitwall.evidence import Evidence
from pitwall_lab.bundle import bundle_hash, save_incident
from pitwall_lab.incident import FaultSpec, create
from pitwall_lab.label import load_catalog

out = Path(sys.argv[1])
template = load_catalog(Path(__file__).parents[1] / "faults" / "catalog.yaml")[0]
spec = FaultSpec(template.id, template.pools["dev"][0], seed=7, split="dev")
with tempfile.TemporaryDirectory() as folder:
    day = create(spec, Path(folder, "lab"))
    save_incident(spec, template, Path(folder, "lab"), out)

print(f"{day} failed as expected. Hash {bundle_hash(out / 'bundle')[:16]}\n")
evidence = Evidence(out / "bundle")
for file in evidence.list_files():
    print(f"{len(evidence.read(file, limit=10**9)):8} characters  {file}")
