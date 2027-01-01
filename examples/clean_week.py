"""A green week at Acme, then a day when billing sends `amount` as a string.

Run with `uv run python examples/clean_week.py`. It takes about 30 seconds. No AI, no cost.
"""

import json
import tempfile
from datetime import date
from pathlib import Path

import duckdb

from pitwall_lab.pipeline import create_lab, run_day

CHANGE = {"source": "billing", "entity": "invoices", "field": "amount"}
CHANGE |= {"type": "string", "effective_from": "2026-01-08"}
COUNTS = """
    select received, (select count(*) from analytics.fct_invoices f where f.ds = r.ds)
    from raw._received r where ds = ? and entity = 'invoices'
"""

with tempfile.TemporaryDirectory() as folder:
    lab = Path(folder, "lab")
    create_lab(lab, seed=42, days=8, start=date(2026, 1, 1))
    print("day         received  in fct_invoices  result")
    for number in range(1, 9):
        if number == 8:
            behavior = lab / "source_systems" / "config" / "source_behavior.json"
            behavior.write_text(json.dumps({"field_types": [CHANGE]}))
        day = date(2026, 1, number)
        result = run_day(lab, day)
        with duckdb.connect(lab / "warehouse.duckdb", read_only=True) as con:
            received, in_table = con.execute(COUNTS, [day]).fetchone()
        outcome = "green" if result.ok else f"RED: {', '.join(sorted(result.failed))}"
        print(f"{day}  {received:8}  {in_table:15}  {outcome}", flush=True)

    print("\nWhat each task logged on the last day:")
    for task in ("extract_billing_invoices", "load", "dbt_build"):
        lines = (lab / f"logs/2026-01-08/{task}.log").read_text().splitlines()
        wanted = ("extracted=", "billing__invoices ds", "Failure in", "Got ", "Done.")
        for line in lines:
            if any(text in line for text in wanted):
                print(f"  {task}: {line.strip()}")
