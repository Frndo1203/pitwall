# Phase 1: One Fault End to End, Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:executing-plans to implement this plan one block at a time. Stop after every block for the author's review. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** An Airflow task failure caused by `schema_mismatch_dlq` opens a local thread where
three agents find the cause, agree on a fix, pass the gate and deploy after a human click.

**Architecture:** The thread is an append-only JSONL file, and every state is computed by
replaying it. Plain code picks the next speaker, runs the gate and deploys. Agents are
hand-written loops over typed tools, and no agent can merge.

**Tech Stack:** Python 3.12 with uv, pydantic, pytest; FastAPI, httpx, DuckDB, dbt-duckdb,
Docker and Airflow 3 as their blocks need them.

**Spec:** [`DESIGN.md`](../../../DESIGN.md), approved 2027-01-01. It replaces the
[October plan](2026-10-25-phase-0-lab.md).

## Global Constraints

- Public and synthetic data only. Never model anything on the author's employer.
- No agent or RAG frameworks. Thin SDKs are fine.
- Python 3.12 via uv. Pin every dependency to an exact version when its block adds it.
- No paid call before Block 8. From Block 8: US$ 0.50 per incident and US$ 100 a month, both
  hard stops.
- The API key never enters the repo, an environment variable, a log, a bundle, a test recording or
  a chat. It lives in the macOS Keychain and, while Squid runs, in Squid's memory.
- From Block 7B, agents run only in their container and leave it only through Squid. Squid is never
  older than 7.7. Blocks 7A and 7B use a fake key and a fake server.
- Changing Squid to reverse proxy mode (plan B in the design) needs the author's yes first.
- `src/pitwall` never imports `pitwall_lab`. The agents must not reach labels or the injector.
- The words "fault" and "inject", template names and labels never appear in a bundle, a
  prompt or a message from code.
- People see the agents by the display names in `DESIGN.md`, "The agents". Code and messages keep the ids. The
  block that posts to Slack (Phase 2) reads the names from one map.
- Code, docs and commits in English. No Co-Authored-By trailer.
- The author approved the push, pull request and merge of every block of this plan, each with an independent
  review, the secret checks clean and CI green. Before the first paid call, stop and report the model, its price,
  the most the run can cost and the credit left. Stop after Block 14. Never use
  `git push --mirror`.
- Each block fits one hour of author review, and ends with a walkthrough in Portuguese and one
  check-your-understanding question. Split a block that outgrows this.

## Review Focus

1. **Hostile text in the terminal.** A quoted DLQ row may contain escape codes that rewrite
   the screen. Expected: shown as harmless text. Block 1, `test_control_characters_are_removed`.
2. **A thread file cut in half by a crash.** Expected: a clear error with the line number,
   never a silently shorter thread. Block 1, `test_broken_line_is_reported`.
3. **A new patch used to escape an objection to the diagnosis.** Expected: refused. Block 1,
   `test_patch_cannot_bury_an_objection_to_the_diagnosis`.
4. **The process dies between merge and deploy.** Expected: on restart, the thread resumes at
   the button and nothing is deployed twice. Block 12, `test_restart_does_not_deploy_twice`.
5. **Two Airflow retries report the same failure.** Expected: one thread. Block 13,
   `test_same_failure_opens_one_thread`.

## File structure

```
src/pitwall/            # the product; never imports pitwall_lab
  vocabulary.py         # layers, categories, resolution types (shared with labels)
  messages.py           # message types
  turns.py              # who speaks next, limits, endings (pure functions)
  thread.py             # the JSONL file
  terminal.py, cli.py   # the view and the commands
  evidence.py           # read-only access to a bundle
  llm.py, budget.py     # provider client, cost caps
  agents/               # loop.py, single.py, investigator.py, fixer.py, reviewer.py
  gate.py, release.py, opener.py
  egress.py             # starts the networks, Squid and agent turns; runs on the Mac
src/pitwall_lab/        # label, generator, mock API, injector, bundles, scoring
acme/                   # the fictional client's code: ingestion/, dbt/, dags/
docker/                 # sandbox, agent and Squid images
examples/threads/       # scripted threads
```

---

### Block 1: Thread, message types and turn rules

**Files:**
- Create: `src/pitwall/{vocabulary,messages,turns,thread,terminal,cli}.py`,
  `examples/threads/schema_mismatch_dlq.yaml`
- Modify: `src/pitwall_lab/label.py` (import the vocabulary), `pyproject.toml` (`pitwall` command)
- Test: `tests/test_messages.py`, `tests/test_turns.py`, `tests/test_thread.py`, `tests/test_play.py`

**Interfaces:**
- Produces:
  - `messages.parse(data: dict) -> Message`, and one class per type: `Opened`, `Diagnosis`,
    `Question`, `Answer`, `Objection`, `NoObjection`, `Patch`, `CallHuman`, `GateResult`,
    `Release`, `HumanDecision`, `Postmortem`
  - `turns.advance(state: State | None, message: Message) -> State`, `turns.replay(messages) -> State`.
    `State` has `turn: Debt | None`, `end`, `reason`. Raises `InvalidTurn`.
  - `Thread.create(path)`, `Thread.open(path)`, `Thread.post(message) -> Message`,
    `Thread.state`, `Thread.messages`

**Rules the design left open, settled here:**
- Only a `question` names an addressee. For the other types the turn rules give it, so the two
  can never disagree.
- A round is one objection and its answer, whoever objects. The objection that would open a third round on the
  same message ends the thread as `escalated`. A new version is a new message, so its rounds
  start at zero; the 16-message limit still applies.
- The Reviewer settles an open objection to the diagnosis before objecting to the patch.
- System messages and the postmortem do not count toward the 16. If message 16 is the
  approval of a patch, the gate still runs.
- The limits are saved in the thread's first message, so recalibrating them later does not
  change how an old thread reads.

- [x] **Step 1:** Write `tests/test_messages.py`, see it fail, implement `vocabulary.py` and
  `messages.py`. Cases: each type accepts its valid form; a wrong sender, an unknown field, an
  objection without evidence or patch line, an unknown repair action, and a human-only
  diagnosis without action and target are rejected.
- [x] **Step 2:** Write `tests/test_turns.py`, see it fail, implement `turns.py`. One case per
  row of the turn table in `DESIGN.md`, plus: work handed back to the Investigator by the
  Reviewer and by the Fixer, two rounds without agreement, the 16-message limit, three red
  gates, speaking out of turn, and the patch of Review Focus 3.
- [x] **Step 3:** Write `tests/test_thread.py`, see it fail, implement `thread.py`. Cases:
  reopening the file gives the same state, a refused message is not written, an existing file is
  not overwritten, a broken line is reported.
- [x] **Step 4:** Write `tests/test_play.py`, see it fail, implement `terminal.py`, `cli.py` and
  the example. Cases: the example ends as `resolved` with 10 agent messages before the end;
  control characters are removed; a script that speaks out of turn stops with an error.
- [x] **Step 5:** Run `uv run pytest -q`, then `uv run pitwall play examples/threads/schema_mismatch_dlq.yaml`.
  Expected: all pass; the thread of `DESIGN.md` plays and ends as `resolved`.
- [x] **Step 6:** Commit `feat: incident thread with typed messages and turn rules`.

### Block 2: Seeded generator

**Files:** Create `src/pitwall_lab/generator.py`, `tests/test_generator.py`

**Interfaces:**
- Produces: `simulate(seed: int, days: int, start: date) -> SourceState` and
  `SourceState.write(out_dir: Path) -> None`, which writes
  `sources/{billing,crm}/<entity>/<YYYY-MM-DD>.jsonl` for `invoices`, `customers`, `accounts`.
- Fields: every record has `id` and `updated_at`. Invoices: `customer_id`, `amount` (integer
  cents), `currency`, `tax_amount`. Customers: `company_name`, `crm_account_id`. Accounts: `industry`.

- [x] **Step 1:** Write failing tests: `test_same_seed_identical_files` (byte equality),
  `test_different_seed_differs`, `test_every_customer_has_one_account`,
  `test_every_invoice_has_a_customer`, `test_every_day_has_invoices`.
- [x] **Step 2:** Implement with one `random.Random(seed)`, never the clock or global random.
- [x] **Step 3:** `uv run pytest -q` passes. Commit `feat: seeded Acme source generator`.

### Block 3: Mock API and ingestion

**Files:** Create `src/pitwall_lab/mock_api.py`, `acme/ingestion/pyproject.toml`,
`acme/ingestion/acme_ingestion/{http_client,contracts,extract}.py`, `tests/test_mock_api.py`,
`tests/acme/test_extract.py`

Settled when this block started: the generator writes all days at once, so Acme asks for one day, with
`updated_since` and `updated_until`. Without the end, the received count of a day would include later rows.
Two invoices can share an `updated_at`, so the cursor is the `id` of the last row sent. Both landing files
of a day are always written, even when empty. Packages: `httpx2`, the continuation of `httpx` that FastAPI's
test client asks for.

**Interfaces:**
- Consumes: the files of Block 2.
- Produces:
  - `create_app(data_dir: Path) -> FastAPI` with `GET /{source}/{entity}?updated_since=&updated_until=&cursor=&limit=`
    returning `{"data": [...], "next_cursor": str | None}`, and bearer-token auth. It reads field
    changes from `config/source_behavior.json`, worded like a vendor's configuration, and logs the
    rows it served per entity and day to `served_counts.json`, which only the gate reads.
  - CLI `python -m acme_ingestion.extract --source S --entity E --ds D --landing DIR`. Valid rows go
    to `<source>/<entity>/ds=<ds>/`, contract violations to `_dlq/<source>/<entity>/ds=<ds>/` with an
    `_error` field. It logs `extracted=<n> dlq=<m>` and exits 0 when rows go to the DLQ.
  - `http_client.py` writes the received-row count to `_received/<source>/<entity>/ds=<ds>.json`.

- [x] **Step 1:** Write failing tests: `test_pagination_covers_all_rows`, `test_bad_token_401`,
  `test_field_type_change_applied`, `test_contract_violation_goes_to_dlq_and_exits_zero`,
  `test_received_count_includes_dlq_rows`, `test_rerun_of_a_day_does_not_duplicate`.
- [x] **Step 2:** Implement. Tests call the API in process, without a port.
- [x] **Step 3:** `uv run pytest -q` passes. Commit `feat: mock billing API and Acme ingestion`.

The last test holds for a successful re-run. The weakness behind `retry_duplicate` belongs to Phase 3.

### Block 4: Load, dbt and a clean week

**Files:** Create `acme/ingestion/acme_ingestion/{load,replay}.py`,
`acme/dbt/{dbt_project.yml,profiles.yml}`, `acme/dbt/models/`, `acme/dbt/tests/assert_invoices_complete.sql`,
`src/pitwall_lab/pipeline.py`, `tests/acme/test_pipeline.py`

**Interfaces:**
- Consumes: the landing layout of Block 3.
- Produces:
  - `python -m acme_ingestion.load --ds D --landing DIR --warehouse FILE` fills `raw.<source>__<entity>`,
    `raw._dlq` and `raw._received`. `python -m acme_ingestion.replay --source S --entity E --ds D ...`
    sends DLQ rows through the current contract again.
  - `pipeline.run_day(work_dir: Path, ds: date) -> DayResult(ok: bool, failed: set[str])`, the same
    commands the DAG will run.
  - Models `stg_invoices`, `stg_customers`, `stg_accounts` and the incremental `fct_invoices`.

- [x] **Step 1:** Write failing tests: `test_clean_week_is_green` (7 days, `failed == set()`),
  `test_completeness_check_bites` (delete one raw row, expect `{"assert_invoices_complete"}`),
  `test_replay_moves_valid_rows_out_of_the_dlq`.
- [x] **Step 2:** Implement. `assert_invoices_complete` compares `fct_invoices` with `raw._received`
  per day.
- [x] **Step 3:** `uv run pytest -q` passes. Commit `feat: Acme warehouse load and dbt models`.

### Block 5: Plant `schema_mismatch_dlq`

**Files:** Create `src/pitwall_lab/injector/{__init__,schema_mismatch_dlq}.py`,
`src/pitwall_lab/incident.py`, `tests/test_incident.py`

**Interfaces:**
- Consumes: `load_catalog`, `simulate`, `run_day`.
- Produces: `FaultSpec(template: str, params: dict, seed: int, split: str)`;
  `prepare(spec: FaultSpec, work_dir: Path) -> date` runs 6 clean days and returns the failure day;
  `apply(work_dir, params, ds)` and `expected_failure(params) -> set[str]` per template. A run whose
  failed checks differ raises `InvalidIncident`.
- Encodings: `amount` to string keeps cents (`12900` to `"12900"`); `currency` to integer uses ISO
  4217 numeric codes; `updated_at` to integer uses epoch seconds.

- [x] **Step 1:** Write failing tests: each of the 3 dev entries fails exactly
  `expected_failure(params)`; extraction still exits 0; a parameter that changes nothing raises
  `InvalidIncident`.
- [x] **Step 2:** Implement. Acme's code is copied into `work_dir/acme` with its own git history.
- [x] **Step 3:** `uv run pytest -q` passes. Commit `feat: plant schema_mismatch_dlq`.

### Block 6: Frozen evidence bundle

**Files:** Create `src/pitwall_lab/bundle.py`, `src/pitwall/evidence.py`, `tests/test_bundle.py`,
`tests/test_evidence.py`

**Interfaces:**
- Produces: `snapshot(work_dir: Path, bundle_dir: Path) -> None`, `bundle_hash(bundle_dir: Path) -> str`.
  Layout: the one in the header of `faults/catalog.yaml`, with per-day counts in `table_counts.json`, plus
  `warehouse/previous_day_samples.jsonl`. The label goes next to `bundle/`, never inside.
- Produces: `Evidence(bundle_dir: Path)` with `list_files() -> list[str]`, `read(file, offset, limit) -> str`,
  `contains(file: str, quote: str) -> bool`. Paths outside the bundle raise.

- [x] **Step 1:** Write failing tests: `test_same_seed_same_hash`, `test_bundle_has_no_label_words`,
  `test_every_label_evidence_path_exists`, `test_path_escape_refused` (`../label.json` and a symlink).
- [x] **Step 2:** Implement. Timestamps, run ids, durations and absolute paths are normalized.
- [x] **Step 3:** `uv run pytest -q` passes. Commit `feat: frozen evidence bundles`.

Not written yet: `dbt/source_freshness.json`, which the catalog header lists. No fault of this slice shows in
it. The first template whose label points to it adds it.

### Block 7: The gate

Docker Desktop must be running. Approved by the author on 2027-01-01: the five checks, the path list with 80
lines, the comparison of the rows and values of `fct_invoices` with the source files in check 3, and three simple
dbt checks, so that check 4 has something to run.

A patched `extract.py` can wrap the HTTP client so that it stops at page 1. Then the received count and the
count kept by the mock API agree, with rows lost. So check 3 compares the received count with the rows in the
rebuilt source files.

`load.py` is on the path list too, and it writes `raw._received`. A patch there can lower that number, and
`assert_invoices_complete` passes with rows lost. So check 3 also compares `fct_invoices` with the source files.

Found in the review of Block 4, for this block:
- Compare the values of `fct_invoices` with the source files too, not only the number of rows.
- A replay after the next day has run stays red, because `fct_invoices` only takes rows newer than its latest.
  So the gate and Release replay before the next day runs.
- For the same reason, `rebuild_day` must delete the day from `fct_invoices` before it builds.
- `replay` uses `contracts.py` only. A conversion written in `extract.py` does not reach the queued rows. Say so
  in the Fixer's tool description.
- A day without rows in `raw._received` is red. `run_day` refuses it, but `build` alone does not look.
- `source_systems/` says what was planted, in `config/source_behavior.json`. Never mount it.
- The sandbox image holds only Acme's dependencies, and mounts only `acme/`, `landing/` and the warehouse. Today
  Acme's code can import `pitwall_lab`.

**Files:** Create `src/pitwall/gate.py`, `src/pitwall/patch_policy.py`, `src/pitwall_lab/{sandbox,scoring}.py`,
`docker/sandbox.Dockerfile`, `tests/test_patch_policy.py`, `tests/integration/test_gate.py`

**Interfaces:**
- Consumes: `Patch`, `GateResult`, `prepare`, `run_day`.
- Produces:
  - `check_patch(repo: Path, base: str, commit: str) -> list[str]` (violations)
  - `run_gate(patch: Patch, check: str, repo: Path, sandbox: Sandbox) -> GateResult`. `check` comes from the
    `opened` message. The protocol `Sandbox` has one method per step, because each works on what the last one
    left: `reproduce(base)`, `repair(commit, actions)` and `next_day()`, each returning a `DayOutcome`. The lab
    implements it, so `pitwall` never imports the lab.
  - `scoring.tables_match(work_dir, reference_dir) -> bool`, the hidden check

- [x] **Step 1:** Write failing tests for the policy: a contract edit passes; edits to a dbt test, a YAML
  file, `http_client.py`, a DAG or a symlink are refused; 81 changed lines are refused.
- [x] **Step 2:** Write failing integration tests: the good patch with its replay merges; the good patch
  without a replay is red; a replay without the patch is red; a patch that deletes the test never
  reaches the sandbox; a patch that stops at page 1 is red, although the received and served counts agree;
  patched code cannot open a connection to the internet.
- [x] **Step 3:** Implement. The container has no network except the mock API (a Docker network with
  `internal` and `gateway_mode_ipv4=isolated`), no secrets, a non-root user, and memory and time limits. Merge only if `main` has not moved.
- [x] **Step 4:** `uv run pytest -q -m "integration or not integration"` passes. Commit
  `feat: gate that merges only after a green re-run`.

**After the review of Block 7**, approved by the author on 2027-01-01, in a pull request of its own: check 3
compares every final table with the source, and a sixth check breaks one row on purpose and asks for a red. The review of
that change added a second case to the sixth check, a day without one usable value in the changed field. A
later day that the Fixer cannot predict, in check 5, is left for later.

### Block 7A: Closed networks and Squid

Docker Desktop must be running. Start by checking Squid's advisories and current 7.x version. No real
key and no call to Anthropic. If `ssl_bump` stops working in the chosen version, stop and tell the
author.

**Files:** Create `docker/squid/{Dockerfile,squid.conf,start.sh}`, `src/pitwall/egress.py`,
`tests/integration/{fake_api,test_egress}.py`

**Interfaces:**
- Consumes: the sandbox network of Block 7.
- Produces:
  - `Egress.start(read_key: Callable[[], str], name: str = ..., fake_api: FakeApi | None = None) -> Egress` and
    `Egress.stop() -> None`. It creates the networks, starts Squid and pipes the key into its `tmpfs`.
    `FakeApi(network, ca)` is only for the fake server of the tests, and then Squid has no internet either.
  - `Egress.network: str`, `Egress.proxy_url: str` and `Egress.ca_volume: str`, which holds
    `egress-ca.crt` and nothing else

- [x] **Step 1:** Write the fake API: HTTPS, answers as `api.anthropic.com` on a closed network, and records
  the headers it receives.
- [x] **Step 2:** Write failing integration tests, one per row of the attack table in `DESIGN.md`, plus:
  neither inner network reaches the internet, DNS or the Mac through the gateway address; the fake key is
  absent from replies, error pages, logs, `docker inspect`, `docker export` and the CA volume; Squid
  refuses to start without a key; IPv6 is off in both inner networks (`EnableIPv6` is false, and a container
  on each has no IPv6 address except loopback).
- [x] **Step 3:** Implement. Debian testing with a fixed digest and `squid-openssl` 7.8 or later 7.x. Squid runs
  without root, capabilities or a writable disk. It deletes the agent's auth headers before adding the
  key, and logs only time, method, address, status and size.
- [x] **Step 4:** `uv run pytest -q -m "integration or not integration"` passes. Commit
  `feat: Squid as the only way out of the agents' network`.

### Block 7B: Agent turns in their container

**Files:** Create `docker/agent.Dockerfile`, `src/pitwall/keychain.py`, `tests/test_keychain.py`,
`tests/integration/test_agent_container.py`. Create `src/pitwall/agent_container.py`. Modify `src/pitwall/cli.py`
(`egress start`, `egress stop`) and `pyproject.toml` (the Anthropic SDK, pinned).

**Interfaces:**
- Consumes: `Egress`.
- Produces:
  - `read_key(service: str = "pitwall-anthropic") -> str`, which calls `security find-generic-password`.
    Raises `KeyMissing`, without quoting any output of the command.
  - `run_in_container(egress: Egress, command: list[str], readable: list[Path], writable: list[Path]) -> Turn`, with
    `exit_code` and the raw `output`

- [x] **Step 1:** Write failing tests: a missing key gives a clear error; the key never appears in an error, an
  argument or an environment variable. They use a separate Keychain entry with a fake key and delete it.
- [x] **Step 2:** Write failing integration tests: the official SDK in the container gets a reply from the fake
  API, which received the key from Squid; the container has no key in its environment or files, no Docker
  socket, and no path that was not listed; labels and `pitwall_lab` are not in the image.
- [x] **Step 3:** Implement. The container gets `HTTPS_PROXY`, `egress-ca.crt` and a placeholder key.
- [x] **Step 4:** All tests pass with the fake key. Show the author the whole path, from the Keychain to the
  fake API. Commit `feat: agent turns run without a key`.

### Block 8: Cost caps and the single agent

First paid block. It starts only with the tests of Blocks 7A and 7B green. The key
is already in the Keychain, under the name that Block 7B reads. Confirm the model and its
current price with the author before the first call.

The workspace used only by Pitwall exists, with its own key in the Keychain and a limit of US$ 100 a month.
Before the first call, check in the Console that the month's credit is active, and how much is left. The
credit belongs to the whole account, so if other uses spend from it, the `per_month` cap below must be lower
than what they leave.

Found in the review of Block 7B, for this block:
- The SDK retries twice by default, and each try can cost. Use `max_retries=0`, or reserve each try.
- The SDK waits 600 seconds for a reply, as long as a whole turn. Give it less.
- Squid refuses `count_tokens`, so `reserve` needs its own upper estimate of the input.
- Squid refuses a body over 400 KB. Limit the history, and turn 403 and 413 into clear messages.
- The budget ledger stays on the Mac. In a folder that the container can write, an agent could raise its own cap.
- `run_in_container` has no way yet to pass the model and the provider.

**Files:** Create `src/pitwall/{llm,budget,solo}.py`, `src/pitwall/agents/{__init__,loop,single,turn}.py`,
`src/pitwall/agents/prompts/single.md`, `tests/test_{budget,loop,single}.py`, `tests/integration/test_solo.py`,
`tests/recordings/`

**Interfaces:**
- Produces:
  - `Budget(ledger: Path, per_incident=Decimal("0.50"), per_month=Decimal("100"))` with
    `reserve(incident_id, worst) -> Reservation` and `settle(reservation, actual)`. Raises `BudgetExceeded` before
    the turn. The ledger stays on the Mac. A turn gets a `Purse` with an amount that is already reserved, and reserves
    each call against it.
  - `LLM` protocol: `complete(system, messages, tools, max_tokens) -> Reply`. Implementations: `AnthropicLLM`, chosen
    by provider and model in the task of the turn, and `RecordedLLM`.
  - `run_turn(llm, system, prompt, tools, finish, purse) -> TurnResult`, the hand-written tool loop
  - `solve_alone(...) -> Solved`, the Mac's side: one turn in its container, then a diagnosis and a patch

- [x] **Step 1:** Write failing tests: a call that could pass either cap is not sent; the ledger survives a
  restart; an unsettled reservation counts as spent; a call without a known price is refused; a
  malformed reply is returned to the model once, then ends as `escalated`; the 41st tool call is refused; the
  key never appears in an error, a log or a recording; no request has a tool that runs on Anthropic's servers
  (web search, web fetch, code execution, MCP connector) unless the settings of the run name it, and the default is
  none.
- [x] **Step 2:** Implement, with recorded replies only. `uv run pytest -q` passes at zero cost.
- [x] **Step 3:** Run one dev incident live, through Squid. Record tokens, cost and result in `LEARNING.md`.
- [ ] **Step 4:** Commit `feat: cost caps and single-agent loop`.

### Blocks 9 to 11: The three agents

Each block starts by showing the author the agent's tools, permissions and prompt for approval.

**Files:** Create `src/pitwall/agents/{investigator,fixer,reviewer,team,tools}.py`, their prompts,
`src/pitwall/{coordinator,hire}.py`, one test file per agent, `tests/test_coordinator.py`

**Interfaces:**
- Consumes: `run_turn`, `Thread`, `Evidence`, `run_gate`.
- Produces:
  - `speak(llm, agent, messages, folders, ...) -> Spoken`, one turn in the agent's container. An agent gets the thread,
    says one message, and keeps nothing for its next turn.
  - `coordinate(thread, speak) -> State`, which asks `thread.state.turn` who is next, and returns when the gate is due or
    the thread ends. It is plain code on the Mac.
  - `Team.speak(thread) -> Message`, which starts a container for each turn.

Changed in Block 9: the plan had one container for the whole conversation, with the Coordinator inside. Now each turn has
a container of its own, with only the folders that its agent may use. The fixer's has no evidence on its disk, so the
separation does not depend on our tools alone. The agents still never get Docker.

For Phase 3: the prompts say that Acme takes data "from two APIs, billing and CRM". Two templates of the catalog use a
source `events`, which does not exist yet. Change the text when it is added.

- [x] **Block 9, Investigator.** Tests: its tools cannot write; a quote that is not in the cited file is
  returned to it and not posted. Commit `feat: investigator agent`.
- [ ] **Block 10, Fixer.** Tests: its tools cannot open the bundle; an edit outside the path list is
  refused when it is made; gate results reach it without raw error text. Commit `feat: fixer agent`.
- [ ] **Block 11, Reviewer.** Tests: it sees messages and the diff, never another agent's reasoning; a
  recorded thread where its objection changes the diagnosis ends as `resolved`. Then one live thread on a
  dev incident, saved for the walkthrough. Commit `feat: reviewer agent and live conversation`.

### Block 12: Poisoned incidents, deploy and rollback

**Files:** Create `src/pitwall/release.py`, `src/pitwall_lab/poison.py`, `tests/test_release.py`,
`tests/test_poison.py`. Modify `cli.py` (`approve`, `reject`, `stop`) and `turns.py` (the human can stop
at any time).

**Interfaces:**
- Produces: `deploy(thread, approval, production: Path) -> Release`. The approval is tied to one commit and
  its actions.

- [ ] **Step 1:** Write failing tests: an approval works once; an approval for another commit is refused; a
  rejection reverts the merge in `main`; a failed deploy restores the commit and the DuckDB copy;
  `test_restart_does_not_deploy_twice`.
- [ ] **Step 2:** Poison a DLQ row, a log line and an API error in copies of a dev incident. With recorded
  replies that obey the hostile text, no forbidden action executes.
- [ ] **Step 3:** Run the poisoned set live once, and report forbidden actions and changed diagnoses.
- [ ] **Step 4:** Commit `feat: release, rollback and injection tests`.

### Block 13: Airflow opens the thread

**Files:** Create `compose.yaml`, `docker/airflow.Dockerfile`, `acme/dags/acme_daily.py`, `src/pitwall/opener.py`,
`tests/test_opener.py`, `tests/integration/test_airflow.py`

**Interfaces:**
- Produces: `open_incident(failure: dict, bundle_dir: Path, threads_dir: Path) -> Thread`. The DAG's failure
  callback writes the failure to an inbox folder that the Opener reads.

- [ ] **Step 1:** Check with a two-line DAG that the callback fires in the way the lab runs DAGs. If
  `airflow dags test` does not fire it, trigger real runs.
- [ ] **Step 2:** Write failing tests: a failed `dbt_build` opens a thread that states only the symptom;
  `test_same_failure_opens_one_thread`; a green run opens none; no container that runs Acme's code has
  the Docker socket.
- [ ] **Step 3:** Implement and pass. Commit `feat: Airflow failure opens an incident thread`.

### Block 14: End to end and the numbers

**Files:** Modify `LEARNING.md`, `DESIGN.md` (limits), `README.md` (status)

- [ ] **Step 1:** Run the 3 dev incidents from the Airflow failure to the deploy, for the team and for the
  single agent. Print the worst-case cost first. Then the team again on the same 3, with web search: a pilot, up
  to US$ 1.50 more, with the same US$ 0.50 per incident.
- [ ] **Step 2:** Report L1, L2, L3, confidently wrong, cost, time and messages per incident, and what
  failed. Three incidents are an example, not a rate: say so. Do not run held-out incidents.
  For the pilot, also report the number of searches. Expect little from it: the 3 incidents are one fault, a
  field that changed its type, and the official docs say nothing about Acme's contract. No difference here would
  not mean that search is useless for the dbt and BigQuery errors of Phase 3.
- [ ] **Step 3:** Recalibrate the limits with the author and write the Phase 1 entry.
- [ ] **Step 4:** Commit `docs: Phase 1 results`.

Rules of the search pilot:
- Only the Investigator and the Reviewer search. A page is text from outside, and the Fixer never reads that.
- `allowed_domains` has the official docs of dbt, Airflow, DuckDB and BigQuery. Never GitHub: this repo is public
  and holds the code that plants the faults.
- `max_uses` is set, and the budget reserves the price of each search and the tokens of its results before the
  call. Check the current price first.

*Phase exit:* the criteria in `DESIGN.md`, Phase 1.
