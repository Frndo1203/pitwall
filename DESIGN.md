# Pitwall: design

Status: draft, pending approval (2026-10-25)

## What it is

Pitwall is a service-as-software AI on-call engineer for data pipelines. A data team
"hires" it: when a pipeline fails, Pitwall investigates and delivers

1. a root-cause diagnosis: category, origin layer, explanation, evidence;
2. a resolution: a proposed fix as a diff (never applied) or a recommended action
   (wait/backoff, rotate a credential, backfill, escalate);
3. an escalation decision when it is not confident.

It is a build-to-learn portfolio project. The author must understand every core part.
A working repo the author cannot explain counts as a failure.

## Why

Data incidents take hours to resolve. Public surveys put it at about 15 hours per
incident, and most incidents are found by stakeholders first. The slowest incidents are
silent and cross-layer: the symptom shows up in one layer (a dbt test) while the cause
sits upstream (rows routed to a DLQ by a schema mismatch). No public RCA benchmark exists
for data pipelines. The existing ones (OpenRCA, RCAEval, ITBench) cover microservices,
and the best agents solve about 11% of their cases.

## Roles

- **Pitwall**: the product (the agent plus adapters, exposed as MCP servers).
- **Client (tenant)**: "Acme", a fictional B2B SaaS company whose data stack is simulated.
  Acme runs Stack A first and Stack B later. The domain stays fixed so that only one
  variable changes in the generalization test.
- **Acme's sources**: local mock APIs.
  - Billing, Stripe-like: customers, subscriptions, invoices, payments, refunds.
  - CRM, HubSpot-like: accounts, deals.
  - Product events.
  - Acme's business rules give dbt tests real meaning: MRR, churn, partial refunds,
    currency conversion, billing-vs-CRM reconciliation.

## Reference stack A (Phase 0 lab, local-first)

- Custom Python ingestion services pull from the mock APIs and write raw tables. Bad
  records go to a DLQ table.
- Orchestration: Airflow 3, LocalExecutor, run with docker compose.
- Transformation: dbt Core with tests: schema, business-rule and reconciliation tests,
  plus source freshness.
- Warehouse: DuckDB stands in for BigQuery locally. BigQuery-specific errors (quota, rate
  limit, access denied) are simulated by the injector until the Phase 6 realism set
  records real ones.
- A synthetic data generator simulates incremental days of operation, so volume, lateness
  and drift are controllable.

## Fault injection = ground truth

Every incident is planted, so every incident has a known answer. Each fault has a label:

| field | meaning |
|---|---|
| `fault_id`, `category` | e.g. `schema_drift.column_renamed` |
| `origin_layer` | ingestion / orchestration / transformation / warehouse; the layer where the fix lands |
| `symptom_layer` | where the failure surfaces; cross-layer when it differs from origin |
| `evidence` | observable artifacts that prove the cause (log lines, DLQ rows, run results, schema diff, commit) |
| `resolution_types` | every action the incident needs: code_fix / config_fix / data_backfill / retry_wait / human_action |
| `expected_fix` | reference patch or action, used to verify resolution |

Rule: a fault whose cause is not recoverable from observable evidence is invalid.

Initial taxonomy, from the author's on-call experience and public postmortems:

- **Ingestion**:
  - source schema drift (column added, removed, renamed)
  - type change
  - corrupted payloads routed to the DLQ (silent partial load)
  - API 429/5xx
  - expired credentials
  - pagination bug (silent loss)
  - retry that duplicates a load
- **Orchestration**:
  - OOM/SIGKILL from service or DAG design
  - zombie task
  - timeout
  - misconfiguration
  - late schedule
- **Transformation**:
  - business-rule test failure
  - obsolete test (the correct answer is "the test is wrong")
  - late rows missed by an incremental filter
  - model logic bug
- **Warehouse**: `quotaExceeded`, `rateLimitExceeded`, `accessDenied`,
  `resourcesExceeded`, type error on load.
- **Cascades (the hard set)**:
  - schema mismatch, then DLQ, then a dbt business-rule test fails
  - OOM, then zombie, then a retry duplicates a partial write, then `unique` fails
  - a renamed column, then a null spike, then `not_null` fails
  - an expired token, then stale data, then freshness fails
  - a false negative: a fault no test catches, found only downstream

Phase 0 builds silent faults first (DLQ, duplicates, lateness, schema). Loud faults whose
error message names the cause come second.

Orchestration faults are real, not simulated: ingestion tasks run in containers with
memory limits, so an OOM produces a genuine exit 137 / SIGKILL. *(Claude's call.)*

## Incident lifecycle *(Claude's call, follows the record/replay principle)*

1. **Generate**: given `(seed, fault_spec)`, reset the lab, run N simulated days, inject
   the fault, and run the pipeline until it fails (or until the fault surfaces downstream).
2. **Snapshot**: freeze an evidence bundle at failure time. It contains:
   - Airflow task logs and dbt artifacts (`manifest.json`, `run_results.json`)
   - DLQ rows and table stats
   - schema history
   - the git log and diff of Acme's code
3. **Investigate**: the agent reads only the frozen bundle, through adapters. This is
   cheap, reproducible and offline.
4. **Verify (L3)**: regenerate from the same `(seed, fault_spec)`, apply the proposed
   patch, re-run, and check the result.

One mechanism (generate from seed) serves both incident creation and fix verification.

## Repository boundaries *(Claude's call)*

- One public monorepo.
- Acme's pipeline code (ingestion services, DAGs, dbt project) lives in its own directory.
  At generate time it is copied into a working directory with its own git history, so
  that `code_fix` faults can appear as real commits and L3 patches apply to a real tree.
- Labels are stored next to each bundle but outside the agent's view. Adapters expose an
  allowlist of bundle paths, and the label file is never on it. A test enforces this.

## Success metrics

A ladder. Each phase climbs one rung.

- **L1 diagnosed**: correct category and origin layer, with evidence that points at the
  planted fault.
- **L2 right action**: correct `resolution_types`, and a plausible fix (LLM judge,
  calibrated against about 50 hand labels).
- **L3 resolved**: the eval harness plays the approving human. It applies the patch in a
  sandbox and re-runs the pipeline: the failing check passes and nothing else regresses.
  For non-code resolution types, the recommended action matches.

**Held-out set**: incidents the author never inspects while iterating on prompts, rules
or tools. It is split two ways:

- **Variation held-out**: known fault templates with new parameters, such as a different
  column, day, volume or seed.
- **Composition held-out**: cascade combinations that never appear in the dev set.

Wholly unseen fault categories are a separate, later test. Every incident records its
split, and the test split is frozen and versioned. It is evaluated only at the end of a
phase.

**Headline number**: the L3 rate on a held-out incident set, reported next to the
**confidently-wrong rate**. Both are split into single-layer and cross-layer.
Escalating is neither a success nor an error. A confident wrong answer is the worst
outcome. Secondary metrics: cost and latency per incident.

Real-world comparison, without employer data:

1. Phase 6 realism set: real BigQuery/Snowflake errors in short cloud windows, recorded
   and replayed offline.
2. Public incidents rebuilt in the lab, for example the Airbyte pagination loss, the
   Fivetran OAuth expiry, and OOM followed by a duplicating retry.

## Phases

Each phase has explicit exit criteria. LEARNING.md records the metrics for every phase.

0. Stack A lab, fault injector and labeled incident store. Deterministic reset and
   re-run. The re-run machinery also serves L3 later. The first step is the author
   writing fault catalog v0 and the label format; Claude drafts and the author decides.
   Injector work starts after that.
   Exit criteria:
   - 7 parameterized faults: 4 silent (schema mismatch into the DLQ, duplicating retry,
     late rows missed by the incremental filter, renamed column causing a null spike),
     2 loud (429, expired credential), 1 OOM. At least 2 of them are cross-layer cascades.
   - About 30 labeled incidents (about 4 variations per fault), each with a dev/test
     split.
   - Proven determinism: the same seed produces the same bundle.
1. Baselines: rule-based heuristics, then a single LLM call with structured output.
2. Canonical Incident Context schema, Stack A adapters as MCP servers, and a
   hand-written agent loop.
3. RAG over runbooks and past incidents, with an ablation.
4. LLM-as-judge calibrated against hand labels.
5. LLMOps: tracing, versioned prompts, evals in CI, cost/latency, model comparison.
6. Realism set (cloud windows, record/replay) and rebuilt public incidents.
7. Generalization: Stack B (Prefect + Snowflake) adapters only, no agent changes. This is
   the headline drop.
8. Stretch: incident memory, comparison against a general-purpose agent.

Pace: 1 hour a day of author time. Claude scaffolds boilerplate in the background, capped
at what fits a 1-hour review. Target: Phase 0 complete on 2026-10-30. Agent (end of
Phase 2) around weeks 4 to 6, an estimate recalibrated at the end of each phase.

## Who builds what

- **Author writes**:
  - the agent loop, tool definitions and canonical schema
  - retrieval, the eval harness and the LLM judge
  - the fault catalog and its label format (the ground truth)
- **Claude scaffolds**:
  - compose, Airflow and the dbt skeleton
  - the mock APIs, data generator and injector mechanics
  - reset/re-run, fixtures and CI
- **Claude reviews** everything the author writes.

## Constraints

- Public and synthetic data only. No employer or client data, code, logs or pipeline logic.
- No agent or RAG frameworks until the equivalent has been built by hand. Thin LLM SDKs
  and the MCP SDK are allowed.
- Model-agnostic LLM layer selected by environment variables. Local-first AI stack:
  Postgres + pgvector, self-hosted tracing (Langfuse or Phoenix).
- Track cost per run. Warn before anything above a few dollars.
- Read-only by default.
- Code, docs and commits in English.

## Non-goals

- Stack B before Phase 7.
- Auto-applying fixes anywhere.
- A UI. When one becomes necessary (for example, a labeling screen), it goes through
  Hallmark and is screenshot-verified.
- Real PagerDuty or Slack integration.
- Real multi-tenancy before a second client exists.

## Anti-goals (a failure even if it works)

- Code the author cannot explain.
- Eval numbers without a held-out set, or faults without observable evidence.
- Any trace of employer data or logic.
- A surprise cloud bill.

## Left to the builder

Repo layout, mock API shapes, generator details, injector CLI, compose topology and test
fixtures, within the constraints above.
