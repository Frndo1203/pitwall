"""One module per template of the fault catalog.

Each has `apply(work_dir, params, ds)`, which plants the fault from that day on, and
`expected_failure(params)`, the models and checks that must fail because of it, and no others.
"""

from pitwall_lab.injector import schema_mismatch_dlq

TEMPLATES = {"schema_mismatch_dlq": schema_mismatch_dlq}
