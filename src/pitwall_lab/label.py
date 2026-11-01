"""Ground truth for planted incidents: the fault catalog and the per-incident label."""

from pathlib import Path
from typing import Any, Literal, Self

import yaml
from pydantic import BaseModel, ConfigDict, Field, computed_field, model_validator

Layer = Literal["ingestion", "orchestration", "transformation", "warehouse"]
Split = Literal["dev", "test_variation", "test_composition"]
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


class Label(BaseModel):
    """What the agent is graded against. Stored next to a bundle, never inside it."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    incident_id: str
    fault_template: str
    params: dict[str, Any]
    seed: int
    split: Split
    category: Category
    # The layer where the fix lands. For non-code resolutions, the layer of the failing call.
    origin_layer: Layer
    # The layer of the first failing signal.
    symptom_layer: Layer
    # Bundle-relative paths or glob patterns.
    evidence: list[str] = Field(min_length=1)
    # Every action the incident needs. An answer that misses one is wrong.
    resolution_types: list[ResolutionType] = Field(min_length=1)
    expected_fix: str

    @computed_field
    @property
    def cross_layer(self) -> bool:
        return self.origin_layer != self.symptom_layer

    def to_json(self) -> str:
        # cross_layer stays out of the file: extra="forbid" would reject it on read.
        return self.model_dump_json(exclude_computed_fields=True, indent=2)


class FaultTemplate(BaseModel):
    """One catalog entry. Params vary the surface of a fault, never its right answer."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    id: str
    description: str
    category: Category
    origin_layer: Layer
    symptom_layer: Layer
    evidence: list[str] = Field(min_length=1)
    resolution_types: list[ResolutionType] = Field(min_length=1)
    expected_fix: str
    params: list[str]
    pools: dict[Split, list[dict[str, Any]]]

    @model_validator(mode="after")
    def check_pools(self) -> Self:
        if not self.pools.get("dev"):
            raise ValueError(f"{self.id}: the dev pool is empty")
        held_out = []
        for split, entries in self.pools.items():
            for entry in entries:
                undeclared = set(entry) - set(self.params)
                if undeclared:
                    raise ValueError(f"{self.id}: undeclared params {sorted(undeclared)}")
                if split != "dev":
                    held_out.append(entry)
        if any(entry in held_out for entry in self.pools["dev"]):
            raise ValueError(f"{self.id}: a dev entry is reused in a held-out pool")
        return self


def load_catalog(path: Path) -> list[FaultTemplate]:
    templates = [FaultTemplate.model_validate(entry) for entry in yaml.safe_load(path.read_text())]
    ids = [template.id for template in templates]
    if len(ids) != len(set(ids)):
        raise ValueError(f"duplicate template ids in {path}")
    return templates
