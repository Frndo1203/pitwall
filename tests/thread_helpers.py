"""Short builders for thread messages. Only the fields a test cares about are passed in."""

from pitwall.messages import Message, parse

QUOTE = {"file": "dbt/run_results.json", "quote": "expected 41, found 0"}

DEFAULTS = {
    "opened": {
        "from": "opener",
        "incident_id": "7f3a",
        "task": "acme_daily.dbt_build",
        "ds": "2026-01-08",
        "check": "assert_invoices_complete",
        "expected": 41,
        "found": 0,
    },
    "diagnosis": {
        "from": "investigator",
        "category": "schema_drift.contract_field_changed",
        "origin_layer": "ingestion",
        "resolution_types": ["code_fix", "data_backfill"],
        "evidence": [QUOTE],
    },
    "question": {"from": "fixer", "to": "investigator"},
    "answer": {"from": "investigator", "evidence": [QUOTE]},
    "objection": {"from": "reviewer", "evidence": [QUOTE]},
    "no_objection": {"from": "reviewer"},
    "patch": {
        "from": "fixer",
        "commit": "c0ffee1",
        "actions": [
            {"name": "replay_dlq", "source": "billing", "entity": "invoices", "ds": "2026-01-08"}
        ],
    },
    "call_human": {"from": "investigator", "known": "rows are missing", "open": "why"},
    "gate_result": {"from": "gate", "green": True, "check": "assert_invoices_complete"},
    "release": {"from": "release", "status": "ready"},
    "human_decision": {"from": "human", "decision": "deploy"},
    "postmortem": {"from": "investigator"},
}


def raw(type_: str, **fields) -> dict:
    return {"type": type_, "text": "...", **DEFAULTS[type_], **fields}


def msg(type_: str, **fields) -> Message:
    return parse(raw(type_, **fields))
