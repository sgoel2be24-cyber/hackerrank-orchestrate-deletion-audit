# Ghost Data Still Exists: deletion-audit pipeline

HackerRank Orchestrate, October 2026. For every request in `dataset/deletion_requests.csv`, the system decides
whether the person asked for deletion, finds their current and historical identifiers, reconstructs the state of
every copy of their data at `audit_at` from the supplied evidence, applies `deletion_rules.csv`, and writes
`COMPLETE` / `INCOMPLETE` / `NOT_APPLICABLE` with ordered findings, remediation and verification steps to `output.csv`.

**Design principle: models interpret, code controls.** Models do what code cannot: read screenshots and PDFs,
judge the intent of free-text requests in six languages, and, as an **investigator agent with tools**, decide
which account belongs to a request when the evidence trail is ambiguous. Everything that must be exact is
deterministic code: evidence parsing, identity resolution, state at `audit_at`, policy, step ordering, the output
contract, and the verifier that checks every decision the agent makes.

**Measured results** (details in `code/evaluation/evaluation_report.md`):

| Check | Result |
|---|---|
| 32 public samples | status 100%, step precision 100% / recall 98.4%, exact rows 29/32 (the 3 misses need records that appear in no evidence) |
| 10 custom cases (decoys, replica drift, injection in a request and in evidence, a third-party request, post-audit evidence, ...) | 10/10 exact |
| 518 test requests (no labels) | 0 citations after `audit_at`, 0 unknown evidence ids; a fresh unzip reproduces `output.csv` 518/518 |
| Without any model (no API key) | the run still passes the contract; 501/518 rows equal the full run |

## Final result

**#33 of 4,090, 82.0/100.** Output and code together scored 53.4/60, 4th of 4,090.

| Score | Result |
|---|---|
| Output CSV | 28.8 / 30 |
| Code | 24.6 / 30 |
| Interview | 22.5 / 30 |
| Chat transcript | 6.1 / 10 |
| **Total** | **82.0 / 100** |

The top three scored 88.6, 88.5 and 87.6.

## Setup

Python 3.12.

```bash
python3.12 -m venv .venv && source .venv/bin/activate     # or: uv venv --python 3.12 .venv
pip install -r code/requirements.txt
echo "FIREWORKS_API_KEY=<your key>" > .env                 # read from the environment / .env only; never committed
```

## Run

```bash
python code/main.py                 # dataset/deletion_requests.csv -> ./output.csv (+ code/evaluation/usage_report.md)
python code/main.py --no-visual     # skip screenshot/PDF extraction (no model calls for evidence)
python code/main.py --requests dataset/sample_deletion_requests.csv --out .cache/sample_output.csv
```

Every run validates its own output against the submission contract (header, 518 sorted rows, valid JSON,
consecutive step numbers, allowed phase/operation/state, evidence ids that exist, empty evidence for future steps,
verification-only COMPLETE cases) and exits non-zero on any violation. Model responses are cached in `.cache/`,
so reruns are deterministic and free. Checked from a fresh unzip of `code.zip` with an empty cache: 514 fresh model
calls, about 13 minutes and $1.06, and the result equals the submitted `output.csv` row for row (518/518).

## Evaluate

```bash
python code/evaluation/main.py                  # 32 samples + 10 custom cases: case, step, field, sequence accuracy + failing-row diffs
python code/evaluation/main.py --write-report   # also refresh the metrics block in code/evaluation/evaluation_report.md
python code/evaluation/main.py --validate output.csv
python code/evaluation/main.py --health output.csv   # unlabelled checks on the 518-case run (e.g. no evidence cited after audit_at)
```

```bash
python -m unittest discover -s code/tests -t code   # 36 unit tests: contract, parsers, planner (incl. the
                                                    # never-COMPLETE-without-evidence guard), run fingerprint and
                                                    # pairing, intent screen, agent verifier, LLM retry/repair
                                                    # (no network, < 1 s)
```

Results, the custom cases, failures found and improvements made: `code/evaluation/evaluation_report.md`.
Token usage and cost of the run that produced `output.csv`: `code/evaluation/usage_report.md`.

## How it works

```
dataset/ ──► ingest/ (one parser per format) ──► FactStore: Observations indexed by resource and by identifier
              sql_snapshots  primary / read / regional / reporting / failover replicas, inventories
              json_records   snapshot bundles, service exports, lookup manifests
              logs           6 log syntaxes, "started"/"completed" lines joined by trace_id
              text_records   shift handovers
              activity       system_activity.csv: recreation events, catalog links, aliases (claims are not state)
              visual         11 PNG + 4 PDF read by two vision models, cross-checked (see guardrails)
                    │
request ──► intent (model, batched) ──► identity (current + historical emails, phones, sha256 email hashes)
              both request files are classified and linked in every run: they compete for the same runs
                    │
                    ▼
     linking: identity links ∪ deletion-run assignment (activity timestamps, narrowed by the run fingerprint: a
              run's worker actions fire on a 30-second grid from its primary delete) ∪ cross-system links
              (restore/sync repopulation, search document → source account), scoped to the request's time window
                    │
                    ├── ambiguous run (several accounts fit) ──► INVESTIGATOR AGENT (tool-calling loop)
                    │        tools: get_case_overview · get_account_evidence · find_records_for_identifier ·
                    │               get_competing_requests · submit_ownership_decision (terminal, schema-validated)
                    │        ──► VERIFIER (code): cited evidence must tie the choice to the requester, or tie every
                    │            other candidate to someone else; conflicts and abstentions fall back to the guess
                    │        ──► verified choices re-anchor the assignment (and can resolve neighbouring cases)
                    ▼
     second pass: audit every request once; a "Policy action completed" worker action on a record with no
                  identifiers left goes to the one COMPLETE request whose run it fits. Two COMPLETE requests
                  sharing two such actions: paired by run order, flagged as a guess. Otherwise left unattributed
                    │
                    ▼
     state at audit_at: latest explicit observation captured ≤ audit_at; implied absence from a covering
                        snapshot only if never observed; worker claim only as a flagged last resort
                    │
                    ▼
     policy (deletion_rules.csv) ──► planner ──► contract (canonical order, serialization, validation) ──► output.csv
```

| Model (Fireworks) | Role | Why |
|---|---|---|
| `glm-5p3-flash` | intent; primary vision/PDF extraction | perfect on our bake-off (vision 10/10 facts, intent 47/47), cheapest |
| `deepseek-v4p1-flash` | second-opinion vision extraction | independent read for the cross-model guard |
| `glm-5p3-flash` → `glm-5p3` | investigator agent, as a cascade | 0 wrong verified choices in the 4-model bake-off; on the 53 runs the fingerprint leaves ambiguous, flash verifies 10 and escalation adds 2 |

Model choice is reproducible with `code/evaluation/model_selection/bakeoff.py`.

## The investigator agent

`code/ghost_audit/agent/` holds `prompts.py` (role, task, rules, refusal condition: abstain without identifier
evidence), `tools.py` (read-only tools over the fact store plus their JSON schemas), `loop.py` (bounded tool-calling
loop: 12-call cap, a budget warning at 3 calls left, schema-validated submit with instructive errors, full
transcript), `verifier.py` (deterministic gate) and `orchestrate.py` (concurrent routing and cross-case conflict
resolution). Transcripts of every investigation are written to `.cache/agent/<case_id>.json`. The agent may use
evidence captured after `audit_at` only to *identify* who an account belongs to; that evidence never decides a
state and is never cited.

## Guardrails

- **Schema-constrained model output.** Every call uses `response_format: json_schema` and Pydantic validation. A
  schema violation is retried once with the error fed back. Truncation (`finish_reason=length`, seen with reasoning
  models) is retried with a larger budget, and transport errors back off. After that the call raises, and the
  pipeline falls back to deterministic code (keyword intent screen; structured evidence only). Measured with no
  API key at all: the run still passes the contract, and 501/518 rows (508 statuses) match the full run.
- **Never COMPLETE without evidence.** If nothing proves the state of a request's linked records, the answer is
  INCOMPLETE with the checks the policy requires, as future steps (`planner.unverified_case`).
- **Vision hallucination guard.** A screenshot/PDF record is kept only if both models saw it, or another source
  corroborates its ID (a catalog alias or an existing resource). On one screen the primary model invented 7 IDs,
  and all were rejected.
- **Untrusted text.** `request_text` and evidence contents are passed to models as delimited data. Batched intent
  answers are re-asked one by one whenever they disagree with the deterministic keyword screen.
- **Audit cutoff.** No evidence captured after `audit_at` decides a state or is cited (checked by `--health`).
- **Claims are not proof.** Workflow statuses and `reported_result` never decide state when evidence exists.

## Layout

```
code/main.py                     entry point
code/ghost_audit/                pipeline: config, models, normalize, identity, store, runs, planner, policy,
                                 contract, intent, llm (Fireworks client), pipeline, ingest/ (one module per format)
code/ghost_audit/agent/          investigator agent: prompts, tools, loop, verifier, orchestrate
code/evaluation/                 eval harness (main, metrics, health), custom cases, reports,
                                 model_selection/ (vision/intent bake-off, agent bake-off)
code/tests/                      unit tests
```
