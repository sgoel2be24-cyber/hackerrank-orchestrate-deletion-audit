# Deletion-audit pipeline: how it was built

HackerRank Orchestrate, October 2026 ("Ghost Data Still Exists"). For 518 deletion requests, produce
`case_id, deletion_status, steps_json`: COMPLETE / INCOMPLETE / NOT_APPLICABLE, with ordered findings,
remediation and verification steps that cite evidence captured at or before each request's audit time.

Private repository. The dataset, the output file, the agent traces and any credentials are not included.

**Final result: #33 of 4,090, 82.0/100** (output 28.8/30, code 24.6/30, interview 22.5/30, transcript 6.1/10).
Output and code together scored 53.4/60, 4th of 4,090.

## 1. Design principle

**Models interpret; code controls.** Models read screenshots and PDFs, classify request intent across six
languages, and decide ambiguous account ownership with an investigator agent. Everything that has to be exact
(parsing, identity, state at the audit time, policy, ordering, the output contract) is deterministic code, and
code re-checks every model decision.

## 2. Pipeline, stage by stage

| Stage | Module | What it does |
|---|---|---|
| Ingest | `ghost_audit/ingest/` | One parser per format: SQL snapshots (replicas, inventories), JSON bundles and exports, six log syntaxes joined by trace id, text handovers, the activity stream, and screenshots/PDFs via two vision models. |
| Fact store | `store.py`, `models.py` | Every record becomes an `Observation` (evidence id, capture time, system, resource, state, identifiers). About 3,000 structured observations over about 2,000 resources. |
| Intent | `intent.py` | Batched model classification (25 unique texts per call), cross-checked against a deterministic keyword screen; disagreements are re-asked one at a time. |
| Identity | `identity.py` | Current and historical emails, their sha256 hashes, phones and user ids, from the identity snapshot and audit log. |
| Case scope | `linking.py` | Linking evidence must be captured no earlier than 30 days before the request; records from the same person's earlier request are dropped. |
| Run assignment | `runs.py` | Deletion-worker primary-profile deletes are assigned to requests globally, one account per request, with identity anchors and singleton propagation. |
| Run fingerprint | `runs.py` | A run's worker actions fire on a 30-second grid from that run's own delete (final results +20–22 s, completed actions +9–11 s). Candidates that do not fit are removed, but never to nothing. |
| Downstream attribution | `linking.py` | Completed worker actions on identifier-less records go only to requests that audit COMPLETE and whose run fits; balanced two-request slots are paired by run order and flagged as guesses. |
| Ownership agent | `agent/` | Investigator with four read-only tools and a submit tool, at most 12 calls. A deterministic verifier checks every cited evidence id. Cascade: glm-5p3-flash, then glm-5p3, only for unverified cases. |
| State at audit time | `states.py`, `planner.py` | Latest explicit observation captured at or before audit_at; ties go to the populated copy; implied absence only where a record was never observed; worker claims only as a flagged last resort. |
| Policy and plan | `policy.py`, `planner.py` | `deletion_rules.csv` applied per resource; ordered findings, remediation (disable flows and block restores first), then verification. Never COMPLETE without evidence. |
| Contract | `contract.py` | Canonical step order, serialization, and validation of every output; each run exits non-zero on any violation. |

Model client (`llm.py`): JSON-schema constrained output, Pydantic validation with one repair turn, retries with
backoff, truncation retried with a larger budget, an on-disk cache keyed by request, and a usage ledger.

## 3. Evaluation

- 32 public samples: 100% case status, 100% step precision, 98.4% step recall, **29/32 exact rows (90.6%)**.
  The three misses need records that appear in no evidence file.
- 10 hand-written custom cases, each isolating a failure mode (decoys, historical identifiers, replica drift,
  injection in requests and in evidence, a third-party request, post-audit evidence, tombstones): 10/10 exact.
  Mutation-tested: removing historical identity fails one case; allowing post-audit evidence fails one.
- 36 unit tests.
- Test set (518, no labels): health checks (nothing cited after audit time, no unknown evidence ids), pseudo-gold
  checks on identity-anchored runs (0 wrong in 158 accounts and 113 downstream links), a fresh-unzip reproduction
  (518/518), and a run with no API key (passes the contract, 501/518 rows equal).
- Known gaps: about 41 test requests still rest on a flagged guess; 2 analytics pairings are flagged guesses.

Full numbers and the rejected ideas: `code/evaluation/evaluation_report.md` and `notes/EXPERIMENTS.md`.

## 4. How it was built, and who decided what

The build was run as a conversation with a coding agent (Claude Code), with the human directing each step.

Human decisions:
- The hybrid architecture (deterministic fact layer, one investigator agent, deterministic verifier and planner),
  chosen after weighing the scoring rubric.
- Model choices, by bake-off on the samples: glm-5p3-flash for vision and intent, deepseek-v4p1-flash as the
  second vision opinion, the agent cascade.
- "Output first" ordering: full run and validation before the agent.
- Pushing back when the plan looked wrong: "is the linker really next?" led to test-set profiling (342 vs 20 missing
  accounts); "we are probably missing something in preprocessing" led to the research session that found the
  run fingerprint.
- The retained-records rule (future checks only, never cited), the balanced-slot guess, and the decision not to edit
  past log entries.
- Requests for checks: mutation tests, a code review, a spec check against the official rules, a fresh-unzip run.

Agent work: parsers, tests, refactors (verified byte-identical), the agent loop, prompts and the verifier, the
research session's probes, and the write-up and reports. Every change was measured against the samples, the
custom cases and the test-set health checks before it was kept.

## 5. Sources and inspirations

- Problem statement and output contract (`problem_statement.md`, `AGENTS.md`).
- Scoring rubric notes and official staff answers from the help desk (kept in private notes, not in this repo).
- The 32 public sample requests and answers, used only for measurement and never as predictions.
- Leaderboard context: the leading sample score (0.875) set the target for the preprocessing research.
- Fireworks AI model catalogue and pricing (serverless).

## 6. Rejected ideas (and why)

- Case-id order as a tie-break: chance level (14 of 30 on pseudo-gold).
- Timing-only analytics attribution: 9 right, 23 wrong.
- Tombstone exclusion from analytics: changed 0 test rows.
- Keyword-only intent: misses paraphrases such as "confirm the profile is gone".
- Letting an LLM do the whole audit: exactness and invented identifiers (seven invented IDs on one screenshot).

## 7. Known limitations

- About 41 test accounts remain guesses; the agent abstains there.
- The run fingerprint is a property of this worker's stamping; it should be re-measured on new data.
- The 30-day scope window was calibrated on the samples.
- Three sample answers need records that appear in no evidence.
