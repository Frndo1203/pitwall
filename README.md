# Pitwall

An AI on-call engineer for data pipelines. When a pipeline breaks, it looks across ingestion, orchestration, dbt and the warehouse, tells you the root cause with the evidence behind it, proposes a fix as a diff and escalates when it is not sure. It never applies a fix by itself, a human approves.

This is a build-to-learn project. I'm a data engineer moving into AI engineering, so the agent loop, tools, retrieval, evals and judge are written by hand on purpose, no agent or RAG frameworks.

## How it is evaluated

Every incident is planted. A fault injector breaks a local lab pipeline in known ways (schema drift, a retry that duplicates a load, late rows, a corrupted payload that goes to the DLQ, OOM, rate limits) and records the true cause. So each incident has a known answer and the agent can be scored against it, including on cascades where the error shows up in dbt but the cause is upstream.

The headline number is how many held-out incidents get resolved end to end, meaning the proposed fix is applied in a sandbox and the pipeline goes green again, reported next to how often the agent is confidently wrong.

## Status

Design approved, Phase 0 (local lab and fault injector) in progress.

- [DESIGN.md](DESIGN.md) for the design, phases and metrics
- [LEARNING.md](LEARNING.md) for what I'm learning per phase, including what didn't work

All data is synthetic. The client in the lab, Acme, is fictional.
