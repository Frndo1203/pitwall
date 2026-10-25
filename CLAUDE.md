# Pitwall

AI on-call engineer for data pipelines. Build-to-learn portfolio project. The full design is
in `DESIGN.md` (approved 2026-10-25). Read it before any non-trivial work.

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
- **The author writes the core parts**:
  - the agent loop, tool definitions and canonical Incident Context schema
  - retrieval, the eval harness and the LLM judge
  - the fault catalog and its label format
- Claude reviews that code critically and does not rewrite it unless asked.
- **Claude may scaffold boilerplate**: project setup, docker compose, the Airflow setup, the
  dbt skeleton, mock APIs, the data generator, injector mechanics, reset/re-run, config, CI
  and test fixtures.
- Cap each day's output at what fits the author's 1-hour daily review.
- Challenge decisions, and do not agree by default. Flag scope creep, especially any attempt
  to start Stack B early.
- Every phase ends with measured results, reported honestly, including what did not help.

## Hard constraints

- **Never** use employer or client data, code, logs or pipeline logic. Use public and
  synthetic data only. The fictional client is "Acme", a B2B SaaS company with billing, CRM
  and product-event sources.
- No agent or RAG frameworks (LangChain, LlamaIndex, Hermes, etc.) until the equivalent has
  been built by hand. Thin LLM SDKs and the MCP SDK are fine.
- Local-first: DuckDB stands in for BigQuery until Phase 6. Use Postgres + pgvector and
  self-hosted tracing (Langfuse or Phoenix). The LLM provider is selected by env vars.
- Track API and cloud cost per run. **Warn before anything that could cost more than a few
  dollars.** Cloud (BigQuery sandbox, Snowflake trial) is used only in planned Phase 6
  windows. Record that telemetry and replay it offline.
- Read-only by default. The agent never applies changes; fixes are proposals.
- Code, docs and commits in English. Explanations to the author in Portuguese.
- Any UI goes through Hallmark and is screenshot-verified (1440px and 390px) with
  Playwright.

## Architecture principles

- One adapter per component type (ingestion, orchestrator, transformation, warehouse), each
  exposed as an MCP server. The agent sees only canonical tools and never the concrete stack.
- Reuse open standards: OpenLineage where supported, and dbt artifacts (`manifest.json`,
  `run_results.json`). Normalize them into the canonical Incident Context schema.
- Build Stack A (Python ingestion + Airflow + dbt + BigQuery/DuckDB) end to end first. Do
  not design the shared abstraction in detail until Stack B exists (Phase 7).
- Each incident is created from `(seed, fault_spec)`. A frozen evidence bundle is saved, and
  the agent reads only that bundle. L3 verification regenerates the incident, applies the
  patch and re-runs. Labels are never on the adapters' allowlist.

## Evaluation

- L1 = diagnosed (category + origin layer + evidence).
- L2 = right resolution type, plus a plausible fix.
- L3 = the fix is applied in a sandbox and the re-run passes.
- Headline: the L3 rate on the held-out set, next to the confidently-wrong rate, split into
  single-layer and cross-layer.
- The held-out set has a variation split and a composition split. The test split is frozen
  and versioned, and it runs at most once per phase.

## Learning log

Keep `LEARNING.md` up to date. For each phase, record the concepts covered, the decisions and
trade-offs, what failed, and the metrics. It becomes the final public write-up.

## Current state

- Phase 0 plan: `docs/superpowers/plans/2026-10-25-phase-0-lab.md` (approved 2026-10-25).
  Execute it with superpowers:executing-plans (Native), one task at a time, within the
  author's 1-hour daily review budget.
- Task 1 (the fault catalog and `Label` model) is written by the author. Start the next
  session there: show the draft, explain the concepts in Portuguese, and let the author
  write it.
- Docker Desktop must be running before Task 6.
- Public incident research backing the fault taxonomy: `docs/research/public-incidents.md`.
