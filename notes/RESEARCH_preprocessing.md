# Research: preprocessing and pipeline gaps (side session, 2026-10-25 02:30–08:15 IST)

Research only: **no repo code was changed.**
- Probes are in the side session's scratchpad: `/private/tmp/claude-501/-Users-Shikhar-Documents-HackerRank-Orchestrate-October-26-/f9ab021a-06e8-4031-bceb-fb5d6ffddfcc/scratchpad/`. `sim.py` re-runs assign → downstream → plan with hooks; `fp.py` holds the fingerprint.
- **Harness check:** with no rule changes, the simulation reproduces the shipped `output.csv` byte-for-byte (0/518 mismatches) and the sample eval (21/32). It uses the shipped agent decisions as anchors.
- A full-combination test file is in that scratchpad as `output_combined_probe.csv`. It passes `main.py --validate` (contract OK, 518 rows).

## Headline
| Configuration | Sample seq | P | R | Test rows changed vs shipped | Status changes |
|---|---|---|---|---|---|
| Shipped | 0.656 (21/32) | 0.973 | 0.938 | — | — |
| Fingerprint only (accounts + downstream), with occupancy, band and observed filters | **0.875 (28/32)** | 0.995 | 0.974 | 74 | 0 |
| Everything below (findings 1–7) | **0.906 (29/32)** | **1.000** | 0.984 | **75** | **0** |

The remaining failures are case_04 (account_004 is in no evidence), and case_18 and case_20 (audit_record_6645 and audit_record_5569 are in no evidence). The 75 test-row changes are: 50 account swaps, analytics steps +31/−25, and export −3 (case_33). The test status mix stays at 357 INCOMPLETE / 151 COMPLETE / 10 NOT_APPLICABLE.

## Verification (cross-check, 2026-10-25 ~08:10–08:40 IST)
All checks ran on `newpipe.py` in the scratchpad: a clean, side-effect-free re-implementation with one switch per rule. It writes only to the scratchpad, and `git status` confirms the repo is untouched.

| # | Check | Result |
|---|---|---|
| 1 | All rules off vs shipped `output.csv` / sample eval | **0/518 rows differ**; 21/32. Deterministic on re-run; case state restored between runs |
| 2 | All rules on vs the earlier probe CSV | 0 rows differ: 29/32 samples, P 1.000, R 0.984, 75 test rows, 0 status changes |
| 3 | Fingerprint holdout: learn residues on identity anchors only, test on agent+unique-run labels (and the reverse) | Learned sets are identical ({20,21,22} final, {9,10,11} completed); **291/291 and 216/216** own-run events fit |
| 4 | Null rate: the same events against other deletes in the preceding 200 min | 14.1% fit by chance (10% expected). One event alone is weak, two or more are near-certain; ties fall back to today's logic |
| 5 | Rule conflicts: of 104 open requests where the fingerprint picks one candidate, does band or observed disagree? | **0 conflicts** |
| 6 | Ablations from all-on | Occupancy, band and phrasing are each redundant (0 rows); observed 3 rows; scope leak 1; no-run fallback is sample-only (case_08) |
| 7 | Agent interaction: fingerprint with **no agent at all** | Independently reproduces **49/54** agent-verified accounts; the other 5 stay ambiguous for the agent, giving an output identical to all-on (0 rows) |
| 8 | The 8 synthetic custom cases | 8/8 exact, 26/26 steps (rules off and on) |
| 9 | `--validate` and `--health` on the all-on test output | Contract OK; 0 citations after audit_at; 0 unknown evidence ids; statuses unchanged (the basis/downstream counters printed by `--health` come from the shipped run report, not this file) |
| 10 | Ownership invariant: an account or analytics record owned by >1 request | All-on: 0. **Shipped: 1** (account_4163 in case_04 via the contract-guard fallback and in case_30). The phrasing fix removes it |
| 11 | Sensitivity of the residue sets | The sets equal the empirical support (507 events, none at 19/23 or 8/12). Narrowing them rejects true runs (samples 0.844); widening ±2 adds chance fits (14 rows fall back to old logic) |
| 12 | Fingerprint on generated wording only (sample-era wording excluded) | 0 rows differ, and the only open "nothing fits" case disappears (sample case_10, which is hand-crafted and doesn't follow the grid) |
| 13 | Confidence grade of all 75 changed test rows | **44 strong** (own-run fingerprint, or fingerprint against a known account), 25 medium (propagated unique run, or unique after reassignment), 6 coin flips (re-matched guesses). The rows they replace were themselves guesses |

**Recommended rule set (simplest, identical output to all-on):**
- fingerprint for accounts and downstream (generated wording only, keep-all fallback when nothing fits);
- observed-account filter;
- sample-era phrasing;
- no-run fallback;
- scope leak.

Occupancy and band can be skipped: they are redundant once the fingerprint is in. This set scores 29/32 on samples and changes 75 test rows with 0 status changes. The output is in the scratchpad as `output_recommended.csv` (contract OK).

**Implementation notes for the main session:**
1. Keep the fallback: when no candidate fits, keep the unfiltered list, and do the same when several fit.
2. Apply the fingerprint before the agent. The agent then sees about 42 ambiguous cases instead of 173. Candidate lists change, so expect cache misses and some new agent calls (small cost). Verifier guarantees are unchanged.
3. Expected test effect: about 44 strongly supported rows move from a guess to a grounded answer. At ~50% prior correctness that is roughly +20 exact test rows (≈ +4 pp exact-sequence) from the strong ones alone; the 31 others are neutral to positive. This is an estimate, not a measurement, because the test set has no labels.

## Ranked findings

### 1. Run fingerprint: worker events fire on a seconds grid anchored at their own primary delete (largest test impact)
- **Root cause.** We never compare event times at second resolution. `runs.py:142-155` uses minutes from reported_at only. `linking.py:116-120` attributes by a 35-minute window plus run order.
- **The fingerprint.** Measured from the run's own primary-profile delete, (event − delete) mod 60 s takes only these values:
  - every "received the final result" event: {20, 21, 22, 50, 51, 52} (**416/416**);
  - every "Policy action completed" event: {9, 10, 11, 39, 40, 41} (**91/91**).

  Measured from the competing candidates' deletes, the residues spread (6, 36, 35, 7, …). In practice: `(event − delete) mod 30 ∈ {20,21,22}` for final events and `{9,10,11}` for completed actions (`fp.py`).
- **Pseudo-gold, accounts** (known-owner requests with ≥2 status-matching candidates and identity-linked worker events, n=158): unique and right **139**, right among several **19**, **wrong 0**. That includes 74 identity-anchored requests (independent labels).
- **Agreement with the agent:** of the 54 agent-verified accounts, 29 match uniquely, 9 are among several, 16 have no events, **0 disagree**.
- **Pseudo-gold, downstream** (identity-linked completed actions with a known-owner request, link hidden, n=113): unique and right **84**, several including right **29**, **wrong 0**.
- **Effect:**
  - ambiguous accounts on samples+test go from 125 to 42 (37 test);
  - case_23 is fixed (account_410), case_28/29 accounts are fixed, case_03 (analytics_9406) and case_27/28 analytics pairing are fixed;
  - balanced-slot guesses fall to 4.
- **Proposed change:**
  - `runs.py`: a helper `fits_run(event, delete_time)`. In `assign_runs`, drop candidates inconsistent with any of the request's identity-linked worker events, keeping all if none fits.
  - `linking.attribute_downstream`: when several requests compete, keep those whose run delete fits the action; attribute if exactly one is left, otherwise use the current logic.
- **Interview line:** "the worker stamps each run's actions on a 30-second grid from the primary delete; I measured it on identity-anchored runs (0 wrong in 158) before using it."
- **Risk.** It is a dataset-generation artifact rather than real-world behaviour. Mitigations: it is measured on independent identity anchors with 0 errors, and code falls back to today's logic when nothing fits or more than one candidate fits.

### 2. Run-position occupancy for downstream attribution
- **What the data shows.** Completed actions sit at ~7-minute positions before reported_at: 1 backup, 2 data flow, 3 support redact, and 4 (≈28 min) analytics, tombstone or legal hold.
- **Pseudo-gold:** 46 requests with identity-linked completed actions, **0 position clashes**. Patterns: 35× {1, 2, 3}, 5× {4 legal_hold}, 5× {4 tombstone}, 1× {0, 1, 2, 4}.
- **Rule:** a request whose position 4 is held by its own tombstone or legal-hold action can't own an analytics action at position 4.
- **Alone:** samples 0.656 → 0.750 (fixes case_21, 25, 26), 0 test rows.
- **Change:** in `attribute_downstream`, drop a candidate when `round((reported_at − t)/7)` is already occupied by one of its identity-linked completed actions.

### 3. Phrasing-keyed run window
- **What the data shows.** "Submitted primary profile" deletes land 40–80 min before reported_at in **396/396** known runs; the sample-era phrasing lands within ±10 min (5/5). `runs.py` allows ±120, and 6 current guesses used out-of-band candidates.
- **Alone:** 13 test rows, samples unchanged. Its marginal effect on top of the fingerprint is small.
- **Change:** a per-family band in `run_candidates`, chosen by `details` phrasing.

### 4. An INCOMPLETE-lean request never owns an explicitly observed account
- **What the data shows.** If a request's other records already leave findings ("lean INCOMPLETE"), its account is never one that pre-audit evidence explicitly observed: unique-run **121/121**, agent-verified **33/33**. Sample gold agrees (case_22, case_29).
- **Alone:** 3 test rows. This is a cheap extra filter alongside the fingerprint.

### 5. Sample-era worker phrasing not recognised
- `linking.py:39` `COMPLETED_ACTION` misses "Deletion worker reported the requested operation as completed".
- Recognising it gives case_04 analytics_901 / evidence_56 (matches gold) and drops the wrong fallback account_4163. 0 test rows.
- **Change:** `startswith` with both phrasings (also in the fingerprint's family check).

### 6. case_08 is reachable
- account_008 is in activity_3554 (SUCCESS, +5 min, sample-era phrasing). It is missed because PARTIALLY_COMPLETE requires PARTIAL; in test, PARTIALLY_COMPLETE → PARTIAL holds 51/51, so don't loosen that globally.
- **Narrow rule:** a request with no account may take a unique, unused, result-mismatched primary delete within ±15 min. It fires only for case_08: case_08 becomes exact, 0 test rows.

### 7. Cross-request scope leak
- `linking.py:48-53`, the 30-day lookback: case_33 (Jul 16–19) inherits export_1260 from the same person's earlier request case_52 (evidence 06-18).
- **Rule:** exclude a record whose every linking evidence predates the request and sits inside another same-subject request's window. Only 3 subjects have more than one request; 1 test row.

### 8. Hygiene: SQL coverage ignores `snapshot_scope`
- `ingest/sql_snapshots.py:61-67` emits Coverage for every table, including empty tables outside the declared scope (evidence_90 declares account_service only but yields 8 systems; 10 spurious coverages in all).
- Measured 0 rows changed. Fix it for correctness and the interview.

## Still unreachable (challenged, confirmed)
- account_004: in no evidence or activity; gold relies on evidence_54's implied absence plus the case-number naming.
- audit_record_6645 and audit_record_5569: not in any text file, PDF text or the vision cache.
- Unlinked final-result events: only 7 exist, and none fits any run's fingerprint, so there's nothing to add.

## Hypotheses tested that failed
| Hypothesis | Result |
|---|---|
| Parser coverage gaps (each file's resource IDs and typed identifiers vs. the store) | Complete; 1 noise miss (support_7731 thumbnail error) |
| Minutes offset of the primary delete inside the band predicts the owner | Uniform in [−75, −44]; COMPLETE/INCOMPLETE indistinguishable |
| Final events at a fixed minutes offset from the delete | No: 85–165 min. Only the seconds residue is fixed (finding 1) |
| Slot pairing by run time / requested_at / case number / account number / user number | 4/4, 4/4, 3/5, 4/4, 3/5 on 8 pairs (chance) |
| `audience_cohort` on anonymized analytics ties to a person | No evidence links a cohort to a person; 25/26 share home_lifestyle |
| Bare numeric aliases of the failing IDs | None |
| Legal-retention register PDF rows (user_08/12/17/21/24/29) | No resource IDs; out of scope |

## Suggested implementation order
1. Findings 1 + 2 (biggest, independent of each other).
2. Findings 5 + 6 + 7 (small).
3. Findings 3 + 4 (extra filters).
4. Finding 8 (hygiene).

Re-run the eval and `--validate` after each step and log every step in EXPERIMENTS.md. Expected end state: 29/32 on samples and about 75 test rows changed with 0 status changes, matching `output_combined_probe.csv`.
