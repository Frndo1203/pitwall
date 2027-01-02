# Pitwall

A small team of AI agents that handles data pipeline incidents in a chat thread. When an Airflow task fails, a thread opens. One agent investigates, one writes the fix, one tries to prove them wrong, and they talk until they agree or call a human. The fix merges only if the pipeline runs again and goes green, and a human presses the button before production.

This is a build-to-learn project. I'm a data engineer moving into AI engineering, so the agent loop, tools, turn rules, evals and judge are built from scratch on purpose, no agent or RAG frameworks.

## How it is evaluated

Every incident is planted. A fault injector breaks a local lab pipeline in known ways (schema drift, a retry that duplicates a load, late rows, OOM, rate limits) and records the true cause. So each incident has a known answer, including cascades where the error shows up in dbt but the cause is upstream.

The headline number is how many held-out incidents get resolved end to end, next to how often the agents are confidently wrong. The team also runs against a single agent with the same cost limit. If the team doesn't win, the result goes here anyway.

## Status

Redesign approved on 2027-01-01, Phase 1 in progress. The fault catalog, the chat thread, the mock source API, Acme's pipeline (ingestion, DuckDB, dbt), the first planted fault, its frozen evidence, the gate and the agents' closed network exist. The agents don't yet.

- [DESIGN.md](DESIGN.md) for the design, an example thread, phases and metrics
- [LEARNING.md](LEARNING.md) for what I'm learning per phase, including what didn't work

All data is synthetic. The client in the lab, Acme, is fictional.

## Working on it

The git hooks refuse a commit or a push that carries a secret. They need [gitleaks](https://github.com/gitleaks/gitleaks), in the version written in `.githooks/gitleaks-version`. Install them once per clone, and again when `.githooks/` changes. They are copied, so they also run on a branch that does not have that folder. In docs, write a fake key as `sk-ant-...`, because anything shaped like a full Anthropic key is refused:

```sh
git config --unset core.hooksPath; cp .githooks/* "$(git rev-parse --git-common-dir)/hooks/"
uv run pytest -q
```

The tests in `tests/integration` run the gate in containers, so Docker must be running. Leave them out with `-m "not integration"`.

`uv run pitwall egress start` reads the API key from the macOS Keychain and starts Squid, the agents' only way out. `uv run pitwall egress stop` removes both. No test reads the real key.
