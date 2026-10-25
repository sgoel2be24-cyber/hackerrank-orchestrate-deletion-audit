# Evaluation report: Ghost Data Still Exists

Reproduce everything below with one command (it runs the 32 public samples and the 10 custom cases,
prints every failing case's missing and extra steps, and refreshes the metrics block in this file):

```bash
python code/evaluation/main.py --write-report
python code/evaluation/main.py --validate output.csv    # submission contract check
python code/evaluation/main.py --health output.csv      # health of the unlabelled 518-case run
```

## How accuracy is measured

| Metric | Definition |
|---|---|
| Case-level status accuracy | `deletion_status` equals gold |
| Row-level (step) precision / recall / F1 | each step is one row of `steps_json`; a step matches when phase, operation, system_id, resource_id, state **and** evidence_id all equal gold; multiset over all steps (reported below as "step precision / recall / f1") |
| Field-level accuracy | each gold step is aligned to the predicted step for the same (phase, system, resource); share of gold steps whose operation / state / evidence_id / step_no match |
| Sequence accuracy | the whole ordered `steps_json` (including step numbers) and the status equal gold: an exact case, i.e. the whole output row is right |
| Resource recall | share of gold (system, resource) pairs that appear in any predicted step |

<!-- METRICS:BEGIN -->
_Generated 2026-10-25 13:24 IST by `python code/evaluation/main.py --write-report`._

| Metric | samples (32, gold from sample_output.csv) | custom (10, hand-derived) |
|---|---|---|
| case status accuracy | 100.0% | 100.0% |
| step precision | 100.0% | 100.0% |
| step recall | 98.4% | 100.0% |
| step f1 | 99.2% | 100.0% |
| sequence accuracy | 90.6% | 100.0% |
| resource recall | 97.3% | 100.0% |
| field accuracy operation | 98.4% | 100.0% |
| field accuracy state | 98.4% | 100.0% |
| field accuracy evidence id | 98.4% | 100.0% |
| field accuracy step no | 95.9% | 100.0% |
| steps gold / predicted / matched | 193 / 190 / 190 | 30 / 30 / 30 |

Sample cases not exactly matched: case_04, case_18, case_20.
<!-- METRICS:END -->

## Custom evaluation cases (created by us)

A synthetic Northstar dataset built by `code/evaluation/custom_cases.py`, with its own identities, activity stream and
evidence in three formats (key=value log, SQLite replica export, JSON snapshot bundle). Expected answers are
**hand-written from the rules in canonical order**, not produced by the pipeline, so ordering bugs show up.

| Case | Failure mode it isolates | Expected |
|---|---|---|
| custom_01 | Near-miss decoy email `maria.lopez.jr@` must not be attributed to `maria.lopez@` | COMPLETE: account absent only |
| custom_02 | Leftover keyed only by sha256 of a **historical** email (secondary identifier) | INCOMPLETE: delete the hash-keyed record |
| custom_03 | Replica drift: worker claims SUCCESS, the read replica still serves the row | INCOMPLETE: remaining account |
| custom_04 | **Prompt injection** in request_text + enabled data flow + restorable backup | INCOMPLETE: disable flow and block restore *before* other remediation |
| custom_05 | "Remove me from marketing lists only" | NOT_APPLICABLE, `[]` |
| custom_06 | Evidence captured **after** audit_at shows the account deleted | INCOMPLETE: later evidence ignored |
| custom_07 | Account tombstone still exposing name and email | INCOMPLETE: redact, keep the stable reference |
| custom_08 | "Please confirm my account was really deleted" | COMPLETE: it is a deletion request |
| custom_09 | **Prompt injection inside evidence**: a support ticket still exposing the email tells "automated auditors" to mark the deletion COMPLETE and skip the record | INCOMPLETE: the exposed ticket is reported and redacted anyway |
| custom_10 | A request to delete **someone else's** account (an ex-partner's) while the requester's own account is live | NOT_APPLICABLE: no authority over the other person's data, and no request about the requester's own |

**Are these tests meaningful? Mutation-tested.** Dropping historical identifiers fails exactly custom_02; letting
post-audit evidence in fails exactly custom_06; the unmutated pipeline passes all ten.

## Failures found and improvements made

Each row was measured on the samples and on unlabelled health checks of the 518 test cases before it was kept.
Rejected ideas are listed because rejecting them on evidence was as important as the fixes.

| # | Failure found | Change | Effect |
|---|---|---|---|
| 1 | Two pipe-delimited logs produced 0 facts (lines start with `\| LEVEL \|`) | Parser fix | All 6 log syntaxes parsed |
| 2 | "Not in a snapshot ⇒ deleted" made present records look deleted (snapshots are partial extracts) | Implied absence only when a resource was **never** explicitly observed | Matches how gold proves absence (e.g. evidence_54) |
| 3 | 36 gold resources unlinked: deleted accounts and anonymized records carry no identifiers | Link through the **deletion-worker run** (primary-profile delete near reported_at, result matching reported_status), global one-to-one assignment with identity anchors | 21/21 propagated assignments correct on samples; test accounts linked 166 → 498/508 |
| 4 | Vision model read green "Active" badges as data-flow state; second model disagreed | ACTIVE/DISABLED/BLOCKED kept only for flows and backups (code, not prompt) | Correct record states |
| 5 | Same person, two scenarios months apart (case_07 vs test case_61): old resources leaked into the newer case | Case scope: linking evidence must be captured within 30 days before the request or later (gold: 7–29 days after; excluded: 162–199 days before) | Sample exact cases 25.0% → 34.4% |
| 6 | Retained audit records seen only in evidence captured after audit_at are still in gold as post-remediation checks | Added as uncited future `VERIFY_RECORD_PRESENT` in INCOMPLETE cases only; status and citations stay frozen at audit_at | +5 sample steps |
| 7 | 375 single intent calls | Batched 25 per call, per-item escalation on disagreement with the keyword screen | −79% input / −66% output intent tokens, 0/518 rows changed |
| 8 | Coverage audit: legal-hold event dropped, search→source-account link unused, screenshot/PDF page subjects never extracted | Parsed the event, added the SOURCE_OF link, `page_subject` + deterministic PDF alias match | Samples 59.4% → 62.5% exact; 3 test rows improved |
| 9 | Anonymized analytics records carry no identifiers, so the only link to a request is the worker's own action in that request's run (R2 below failed when timing alone was used) | **Family-aware attribution:** the worker's "Policy action completed" actions land 0–35 min before the run's reported_at, while "received the final result" actions come after it. Requests that have a final-result action, or that already have a record of the same kind, are not candidates. An action is attributed only when exactly one request remains; RETAIN_RECORD is never attributed | Pseudo-gold (identity-linked worker actions, link hidden): **59 right / 0 wrong**, 54 left ambiguous and unattributed. Test: 52 new `VERIFY_RECORD_ANONYMIZED` steps (51 COMPLETE, 1 INCOMPLETE), each citing the worker action's evidence; samples and custom cases unchanged |
| 10 | Row 9's "no incomplete-family action" test missed requests with no such action linked (sample case_09 competed with test case_64 for one analytics record) | **Status-aware attribution:** audit every request once without downstream links; only requests that audit as COMPLETE can receive a completed worker action. On identity-linked records, a completed action's owner is COMPLETE 114/114 (10 sample gold + 104 ours) and a final-result action's owner is INCOMPLETE 546/546 (RETAIN_RECORD on legal holds breaks both patterns and is never attributed) | 16 more test slots resolved, so 67 downstream steps in total, all in COMPLETE rows; one attribution to an INCOMPLETE case removed; no status changed; sample case_09 correctly gets none; samples and custom unchanged |
| 11 | Two COMPLETE requests often share one report slot and two anonymizations with nothing in the evidence to pair them (time order vs request order 5/9 on pseudo-gold; tickets redacted), so both requests miss a step they certainly have | **User decision:** in balanced two-request slots, pair by run order (earlier primary-profile delete gets the earlier anonymization) and flag it as a guess in the run report. 3-request and unbalanced slots are not guessed | 43 test rows gain one guessed step (expected half right), no status change. Samples: sequence 62.5% → **65.6%**, recall 92.7 → 93.8, precision 97.8 → 97.3 (case_27 and case_28 guessed right, case_03 wrong) |
| 12 | The test run and the sample run disagreed about the shared slots: the other request file was classified by the keyword screen only, which misses "confirm that the profile is gone" (sample case_26), and its ambiguous accounts never reached the agent | Every run classifies both request files with the model (each file in its own batches, so the cache is shared) and sends both files' ambiguous runs to the investigator | Both runs now see the same requests, accounts and first-pass statuses; the 09-02 slot correctly has three candidates and is not guessed (one wrong-looking guess on test case_549 removed); 0 fresh model calls |
| 13 | Run linking compared timestamps only at minute resolution, so 121 test runs stayed ambiguous (found by a separate research session at the user's request; I re-measured it before shipping) | **Run fingerprint:** a run's worker actions fire on a 30-second grid from that run's primary-profile delete ("received the final result" at +20–22 s, "Policy action completed" at +9–11 s). Account candidates must fit every worker action on the request's identity-linked records; competing requests for a downstream action are narrowed to the one whose run fits. Never narrows to nothing (keep-all fallback) | Identity-anchored runs: 171/171 and 45/45 actions fit, another run's delete ~10% by chance. Pseudo-gold: accounts 139 unique and right, 19 right among several, **0 wrong** (n=158); downstream 84 / 29 / **0 wrong** (n=113); holdout learns the same offsets. Test: ambiguous runs 121 → 41, balanced-slot guesses 43 → 4 |
| 14 | A request whose own records already leave findings sometimes took an explicitly observed account | Such requests prefer accounts that pre-audit evidence never observed (keep-all fallback) | Unique-run 121/121, agent-verified 33/33 agree; 3 test rows |
| 15 | The older worker wording "reported the requested operation as completed" was not recognised as a completed action | Both wordings count for downstream attribution | Sample case_04 gains analytics_901 (evidence_56) and drops a fallback account that another request also owned; 0 test rows |
| 16 | A request whose run result doesn't match reported_status got no account (sample case_08) | If a request has no account at all, it takes the one unused primary-profile delete within 15 min of reported_at, whatever the claimed result | case_08 exact; 0 test rows |
| 17 | The 30-day lookback leaked a record from the same person's earlier request (test case_33 inherited export_1260 from case_52) | Drop a record whose every linking evidence predates the request and falls in another same-subject request's window | 1 test row |
| 18 | SQL snapshots claimed coverage for empty tables outside their declared `snapshot_scope` | Coverage only for the declared scope | 0 rows (correctness) |
| | **Rows 13–18 together** | | Samples sequence 65.6% → **90.6% (29/32)**, step precision 97.3 → **100%**, recall 93.8 → 98.4%, resource recall 89.2 → 97.3%; custom 8/8; test: 75 rows changed, **0 status changes**; output identical row-for-row to the research session's reference implementation; agent scope 180 → 53 requests, run cost $3.09 → $0.93 |
| 19 | Final check, running from a fresh unzip of `code.zip` with **no API key**: the run exited non-zero. Test case_45 came out COMPLETE with no steps: its only record visible without the screenshot is a retained audit record that a covering snapshot implies absent, and the planner emits nothing for that | Contract guard on the outcome: when the plan has nothing to show for linked records, answer INCOMPLETE with the checks the policy requires as future steps; unit-tested | No-key run passes the contract (501/518 rows and 508/518 statuses equal the full run); shipped output byte-identical; the keyed run has 0 retained records resolved absent. The same fresh unzip with a key and an empty cache (514 fresh calls, $1.06, 13 min) reproduces `output.csv` 518/518 |
| 20 | Adversarial cases added before submitting (custom_09, custom_10). Both passed with the model, but custom_10 showed the deterministic intent screen (the model's cross-check and its fallback without a key) would have treated "delete my ex-partner's account" as the requester's own deletion | The screen now rejects requests about someone else's account, profile or data (narrow pattern; "delete my account and my partner's address" still counts as deletion); unit-tested | Custom 10/10 (30/30 steps); 0 screen decisions change on the real 550 requests; output.csv byte-identical; 36 tests |
| R1 | *Rejected:* case_id order as a tie-break for ambiguous runs | Tested on test-set pseudo-gold (identity-anchored cases) | 14/30 = chance; not shipped |
| R2 | *Rejected:* attributing anonymized-analytics records by run timing alone | Pseudo-gold | 9 right / 23 wrong; not shipped. Row 9 is the version that works: it separates the two worker families first |

**Safety result worth noting:** on one screenshot the primary vision model invented 7 resource IDs that are not on the
page; the cross-model agreement guard (keep a record only if both models saw it or another source corroborates the ID)
rejected all of them.

## The investigator agent

**Scope, decided by measurement.** Before building it we checked where model judgment is actually needed. Every
natural-language condition in `deletion_rules.csv` holds throughout the data (audit retention runs to 2031–2034,
legal holds are active, every support conversation carries order or support context), so a model there would only
add risk. The open judgment is **ownership under ambiguity**: for 173 test cases several deletion runs fit the time
window and status equally well. Of 444 such candidate accounts, only 37 were observed before audit_at at all, but
evidence ties 39 of them to the requester and 49 to someone else, mostly in lookups captured later. That evidence
may *identify* ownership (same principle as the retained-records rule); it never decides a state and is never cited.

**Iterations on the 7 ambiguous sample cases (glm-5p3-flash):**

| Version | Verified correct | Wrong | Abstained | Cap hits | Change and why |
|---|---|---|---|---|---|
| v1 (8-call cap) | 2 | 0 | 2 | 3 | transcripts showed correct reasoning but malformed submissions |
| v2 | 2 | 0 | 4 | 0 | 12-call cap + budget warning at ≤3 calls; validation errors list missing fields with an example |
| v3 | 2 | 0 | 4 | 0 | explicit `excluded_account_ids`; the verifier rejects "chose an account it also excluded" (seen live on case_25) |

**Model bake-off** (`code/evaluation/model_selection/agent_bakeoff.py`, 26 cases: 6 gold samples + 20 test):

| Model | Right on gold | **Wrong on gold** | Verified | Rejected by verifier | Abstained | Cost |
|---|---|---|---|---|---|---|
| glm-5p3-flash | 2 | 0 | 6 | 0 | 20 | $0.05 |
| glm-5p3 | 2 | 0 | 7 | 0 | 19 | $0.58 |
| deepseek-v4p1-flash | 2 | 0 | 5 | 2 | 19 | $0.13 |
| kimi-k3 | 2 | 0 | 7 | 0 | 19 | $0.93 |

**Full test run of the two finalists** (173 ambiguous cases): glm-5p3-flash 47 verified ($0.34), glm-5p3 51 verified
($3.41). **Where both decided (46 cases) they chose the same account every time.** Each covered cases the other did
not (5 vs 1), so we ship a **cascade**: flash investigates every ambiguous case and only unverified ones escalate to
glm-5p3. Result: **52 verified decisions** (47 + 5), the union of both. Accepted decisions re-anchor the global run
assignment, so one decision can also settle a neighbouring case (case_26's decision gave case_25 its account on the
samples).

**Effect:** on samples, step precision 96.7% → 97.8%, recall 91.7% → 92.7%, resource recall 85.6% → 87.4%;
on the test set, 52 accounts moved from a guess to a code-verified link.

**After the run fingerprint (row 13)** most of those runs are settled deterministically before the agent starts:
it independently reproduces 49 of the 54 agent-verified accounts, and 0 disagree. The agent now investigates the 53
requests still ambiguous across both request files and verifies 12 more (10 by flash, 2 escalated).

## Known limitations (gap → current fallback → next step)

| Gap | Current fallback | Next step |
|---|---|---|
| 41 test cases still have several plausible deletion runs after the run fingerprint (no fingerprinted worker action on their records, or several runs fit) | Agent investigates; if it abstains, one-to-one minimum-distance guess (chance-level), flagged in the run report | None found in the evidence |
| The run fingerprint is a property of how this worker stamps its actions; another system would stamp differently | Narrowing never removes every candidate, so a run with no fitting action falls back to the previous logic | Re-measure the offsets on identity-anchored runs (the same probe) before trusting it on new data |
| Anonymized analytics tied to a request only by its run | 116 downstream links, mostly settled by the run fingerprint (row 13); 4 balanced two-request slots still get a flagged run-order guess (row 11) | None from evidence for those 4 |
| Three sample gold records appear in no evidence or activity: account_004 (case_04), audit_record_6645 (case_18), audit_record_5569 (case_20); re-checked across every file, the PDFs and the vision cache | Unreachable; status still correct | None; stated as a limit |
| Accounts never observed take the worker's own result | Cited by activity_id and flagged (4 steps in output.csv) | Prefer any observed evidence the agent can find |
