"""The closed vocabulary of a diagnosis. Labels use the same one, so the two can be compared."""

from typing import Literal

Layer = Literal["ingestion", "orchestration", "transformation", "warehouse"]
ResolutionType = Literal["code_fix", "config_fix", "data_backfill", "retry_wait", "human_action"]
Category = Literal[
    "schema_drift.contract_field_changed",
    "schema_drift.column_renamed",
    "duplicates.retry_reappend",
    "late_data.incremental_filter_miss",
    "source_error.rate_limited",
    "auth.credential_expired",
    "resource_exhaustion.oom",
]

# The resolutions that change code, config or data. They go through the Fixer and the gate.
REPAIRS = frozenset({"code_fix", "config_fix", "data_backfill"})
