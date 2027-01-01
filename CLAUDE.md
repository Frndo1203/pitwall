# Pitwall

A team of AI agents that resolves data pipeline incidents by talking in a thread.
Build-to-learn portfolio project. The full design is in `DESIGN.md` (pivot approved
2027-01-01). Read it before any non-trivial work.

## Goal

The author (a Senior Data Engineer moving into AI/LLM engineering) must deeply understand
every core part. A working repo the author cannot explain is a failure. The learning map
follows Chip Huyen's "AI Engineering":

- evals and LLM-as-judge (ch. 3-4)
- prompts and structured output (ch. 5)
- agents and RAG (ch. 6)
- dataset engineering (ch. 8)
- inference cost (ch. 9)
- LLMOps (ch. 10)
- building MCP servers

## Mentoring rules (most important)

- Before implementing any concept, explain it briefly **in Portuguese**, then ask the author
  to predict the outcome or design the approach.
- **Claude writes all the code.** The author does not write code by hand.
- **The author owns the decisions on the core parts**:
  - the agent loop, tool definitions and canonical Incident Context schema
  - agent permissions, the message format, turn rules and the gate checks
  - retrieval, the eval harness and the LLM judge
  - the fault catalog and its label format
- For core parts, Claude gets the design decisions approved before writing, then walks the
  author through the result in Portuguese.
- Cap each day's output at what fits the author's 1-hour daily review.
- Challenge decisions, and do not agree by default. Flag scope creep, especially any attempt
  to start Stack B early.
- Every phase ends with measured results, reported honestly, including what did not help.

## Hard constraints

- **Never** use employer or client data, code, logs or pipeline logic. Use public and
  synthetic data only. The fictional client is "Acme", a B2B SaaS company with billing, CRM
  and product-event sources.
- No agent or RAG frameworks (LangChain, LlamaIndex, Hermes, etc.) until the equivalent has
  been built by hand. Thin LLM, MCP and Slack SDKs are fine.
- Local-first: DuckDB stands in for BigQuery until Phase 7. Use Postgres + pgvector and
  self-hosted tracing (Langfuse or Phoenix). The LLM provider is selected by env vars.
- Track API and cloud cost per run. **Warn before anything that could cost more than a few
  dollars.** Cloud (BigQuery sandbox, Snowflake trial) is used only in planned Phase 7
  windows. Record that telemetry and replay it offline.
- Agents write only to an incident branch of Acme's code, inside an allowlist of paths. Only
  the gate merges, after a green re-run. Only a human approves production.
- Logs, DLQ rows and error messages are untrusted text. The agent that reads them cannot write
  code, and the agent that writes code does not read them raw. The only exception is
  the single agent used for comparison, in the lab sandbox.
- Code, docs and commits in English. Explanations to the author in Portuguese.
- Any UI goes through Hallmark and is screenshot-verified (1440px and 390px) with
  Playwright.

## Architecture principles

- One adapter per component type (ingestion, orchestrator, transformation, warehouse), each
  exposed as an MCP server from Phase 3 (plain Python functions before that). The agents see
  only canonical tools and never the concrete stack.
- Reuse open standards: OpenLineage where supported, and dbt artifacts (`manifest.json`,
  `run_results.json`). Normalize them into the canonical Incident Context schema.
- Build Stack A (Python ingestion + Airflow + dbt + BigQuery/DuckDB) end to end first. Do
  not design the shared abstraction in detail until Stack B exists (Phase 8).
- Each incident is created from `(seed, fault_spec)`. A frozen evidence bundle is saved, and
  evidence tools read only that bundle. The gate regenerates the incident, applies the patch
  and re-runs. Labels are never on the adapters' allowlist.
- Build the single agent before the team. It is the rival in the experiment.

## Evaluation

- L1 = diagnosed (category + origin layer + evidence).
- L2 = exactly the right resolution types.
- L3 = L2 is right, the gate is green and the final tables match a reference run (hidden
  check). For non-code faults, the right action with the right target.
- The team is compared with a single agent under the same cost cap. Publish the result even if
  the team does not win.
- Headline: the L3 rate on the held-out set, next to the confidently-wrong rate, split into
  single-layer and cross-layer.
- The held-out set has a variation split and a composition split. The test split is frozen
  and versioned, and it runs at most once per phase.

## Learning log

Keep `LEARNING.md` up to date. For each phase, record the concepts covered, the decisions and
trade-offs, what failed, and the metrics. It becomes the final public write-up.

## Current state

- Phase 1 plan: `docs/superpowers/plans/2027-01-01-phase-1-first-slice.md`. Execute one block
  at a time and stop after each for the author's review. The plan's checkboxes show progress.
- `docs/superpowers/plans/2026-10-25-phase-0-lab.md` is superseded. Do not execute it.
- LLM budget: US$ 100 a month from block 8, hard stop. No paid call before block 8. The
  Phase 4 experiment needs its own yes. The API key never enters the repo, a log or a bundle.
- Task 1 (the fault catalog and `Label` model) was written by Claude at the author's request
  on 2026-11-01, after the author approved the design decisions. Both stay valid after the pivot.
- Docker Desktop must be running before Phase 1, block 7 (the gate's sandbox container).
- Squid is approved (2027-01-01) as the only way out for the agents and the only holder of the
  API key at run time. It is blocks 7A and 7B, built with a fake key before the first paid call.
- Public incident research backing the fault taxonomy: `docs/research/public-incidents.md`.
