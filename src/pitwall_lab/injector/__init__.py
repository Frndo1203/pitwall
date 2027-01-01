"""One module per template of the fault catalog.

Each has:
- `apply(work_dir, params, ds)`, which plants the fault from that day on
- `expected_failure(params)`, the models and checks that must fail because of it, and no others
- `took_effect(work_dir, params, ds)`, whether the day shows this fault, and not another with the same symptom
"""

from pitwall_lab.injector import schema_mismatch_dlq

TEMPLATES = {"schema_mismatch_dlq": schema_mismatch_dlq}
