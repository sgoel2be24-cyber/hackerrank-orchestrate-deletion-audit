"""End-to-end run: evidence -> fact store -> intent -> linking -> investigator agent -> states -> plan.

Models interpret (screenshots/PDFs, request intent, ambiguous ownership); code controls everything that
must be exact (parsing, linking, state at audit_at, policy, ordering, the output contract).
"""
from __future__ import annotations

import json
import logging
from collections import Counter
from dataclasses import dataclass, field
from pathlib import Path

from .cases import Request, load_requests, request_files
from .config import CACHE_DIR, DATASET_DIR
from .contract import CaseAnswer
from .identity import IdentityIndex
from .ingest.visual import load_visual_evidence, pdf_alias_observations
from .intent import classify_all
from .linking import (LinkedCase, assign_all_runs, attribute_downstream, index_cases, linked_in_scope,
                      retained_known_later)
from .llm import LEDGER, FireworksClient, LLMError
from .ingest.logs import system_for
from .ingest.records import SYSTEM_CATEGORY
from .planner import ResourceState, plan_case, resolve_state, unverified_case
from .policy import Policy, load_rules
from .runs import RunAssignment, run_candidates
from .states import account_state, claimed_state
from .store import FactStore

__all__ = ["Request", "load_requests", "linked_in_scope", "build_store", "run_pipeline", "run_report_path"]

log = logging.getLogger("ghost_audit")


def build_store(client: FireworksClient | None, with_visual: bool = True,
                dataset_dir: Path = DATASET_DIR) -> FactStore:
    store = FactStore.build(dataset_dir)
    if with_visual and client is not None:
        try:
            observations, _ = load_visual_evidence(store.files, client, aliases=store.aliases,
                                                   known_ids=set(store.observations))
            store.add_facts(observations)
            have = {(o.evidence_id, o.resource_id) for o in observations}
            store.add_facts(o for o in pdf_alias_observations(store.files, store.aliases)
                            if (o.evidence_id, o.resource_id) not in have)
        except (LLMError, RuntimeError) as e:  # no key / provider down: continue on structured evidence
            log.warning("visual evidence skipped: %s", e)
    return store


@dataclass
class CaseContext:
    case: LinkedCase
    linked: dict[str, set[str]]
    states: list[ResourceState]
    flags: list[str] = field(default_factory=list)
    run: RunAssignment | None = None
    retained_later: list[ResourceState] = field(default_factory=list)


def investigate(store: FactStore, case: LinkedCase, run: RunAssignment | None) -> CaseContext:
    """Resolve the state at audit_at of every record linked to the request."""
    req = case.request
    linked = {rid: set(evs) for rid, evs in case.linked.items()}
    for rid, activity in case.downstream.items():
        linked.setdefault(rid, set()).add(activity)
    states, flags = [], []
    for rid, evidence in sorted(linked.items()):
        rs = resolve_state(store, rid, req.audit_at)
        if rs is None:
            rs = claimed_state(store, rid, req.audit_at)
            if rs is not None:
                flags.append(f"{rid}: state from worker claim {rs.evidence_id} (never observed)")
        if rs is not None:
            rs.linked_by = evidence
            states.append(rs)
        if rid in case.downstream:
            flags.append(f"{rid}: linked by run action {case.downstream[rid]}"
                         + (" (guess: two COMPLETE requests share two such actions; paired by run order)"
                            if rid in case.guessed else ""))
    ctx = CaseContext(case, linked, states, flags, run)
    if run and run.account_id and run.account_id not in linked:
        activity = next(c.activity_id for c in run.candidates + run.pool if c.account_id == run.account_id)
        ctx.states.append(account_state(store, req, run.account_id, activity))
        ctx.flags.append(f"account {run.account_id} linked by {run.basis}"
                         + (f" (guess among {[c.account_id for c in run.candidates]})" if run.basis == "ambiguous" else ""))
    ctx.retained_later = retained_known_later(store, case, set(linked))
    return ctx


def deterministic_answer(ctx: CaseContext, policy: Policy, store: FactStore) -> CaseAnswer:
    states = list(ctx.states) or fallback_states(ctx, store)
    answer = plan_case(ctx.case.request.case_id, states, policy, retained_later=ctx.retained_later)
    if answer.steps or not ctx.linked:
        return answer
    # Nothing to show for the linked records (never observed, or a retained record seen only as implied-absent,
    # e.g. without a key the screenshot that shows it is never read): never COMPLETE without evidence.
    records = [(system, rid, store.category_hints.get(rid, SYSTEM_CATEGORY.get(system, "UNKNOWN")))
               for rid in sorted(ctx.linked) if (system := system_for(rid))]
    ctx.flags.append("unverifiable: nothing proves the linked records' state; INCOMPLETE with the required checks")
    return unverified_case(ctx.case.request.case_id, records, policy)


def fallback_states(ctx: CaseContext, store: FactStore) -> list[ResourceState]:
    """Contract guard: nothing at all was linked. Use the nearest deletion run in the whole request window."""
    req = ctx.case.request
    candidates = run_candidates(store, req.requested_at, req.reported_at, req.reported_status, req.audit_at,
                                max_minutes=float("inf"))
    if not candidates:
        return []
    best = candidates[0]
    ctx.flags.append(f"fallback: account {best.account_id} from deletion run {best.activity_id} "
                     f"({len(candidates)} candidates in the whole window)")
    return [account_state(store, req, best.account_id, best.activity_id)]


def lean_incomplete(store: FactStore, cases: dict[str, LinkedCase], policy: Policy) -> set[str]:
    """Requests whose identity-linked records alone already leave findings (audited without any account)."""
    return {cid for cid, case in cases.items()
            if (ctx := investigate(store, case, None)).states
            and plan_case(cid, ctx.states, policy, retained_later=ctx.retained_later).deletion_status == "INCOMPLETE"}


def link_downstream(store: FactStore, cases: dict[str, LinkedCase], runs: dict[str, RunAssignment],
                    policy: Policy) -> None:
    """Second linking pass. A completed worker action can only belong to a request whose audit is COMPLETE,
    so every request (both request files share the activity stream) is audited once without downstream links,
    and only the COMPLETE ones compete for unlinked completed actions."""
    complete = {cid for cid, case in cases.items()
                if deterministic_answer(investigate(store, case, runs.get(cid)), policy, store).deletion_status
                == "COMPLETE"}
    attribute_downstream(store, cases, complete, runs)


def ambiguous_views(cases: dict[str, LinkedCase], requests: list[Request], runs: dict[str, RunAssignment]) -> list:
    """CaseViews for the given requests whose deletion run is ambiguous."""
    from .agent.tools import CaseView
    views = []
    for req in requests:
        ra, case = runs.get(req.case_id), cases.get(req.case_id)
        if ra is None or case is None or ra.basis != "ambiguous" or not ra.candidates:
            continue
        views.append(CaseView(req.case_id, req.requested_at, req.reported_at, req.reported_status, req.audit_at,
                              case.identity, ra.candidates, ra.account_id, case.linked))
    return views


def investigate_ambiguous(client: FireworksClient, store: FactStore, identities: IdentityIndex,
                          cases: dict[str, LinkedCase], requests: list[Request],
                          runs: dict[str, RunAssignment]) -> dict[str, str]:
    """Send the requests' ambiguous cases to the ownership investigator; returns verified case -> account."""
    from .agent.orchestrate import resolve_ambiguous_ownership
    views = ambiguous_views(cases, requests, runs)
    if not views:
        return {}
    outcomes = resolve_ambiguous_ownership(client, store, identities, runs, views)
    accepted = {o.case_id: o.final for o in outcomes if o.final}
    by_tier = Counter(o.model for o in outcomes if o.final)
    log.info("investigator: %d ambiguous cases, %d verified, %d accepted after conflict checks (by tier: %s)",
             len(outcomes), sum(o.verdict.accepted for o in outcomes), len(accepted), dict(by_tier))
    return accepted


def run_pipeline(requests_csv: Path, use_agent: bool = True, with_visual: bool = True,
                 dataset_dir: Path = DATASET_DIR) -> list[CaseAnswer]:
    try:
        client: FireworksClient | None = FireworksClient()
        client.client  # noqa: B018 - fail fast if the key is missing
    except RuntimeError as e:
        log.warning("model calls disabled: %s", e)
        client = None
    store = build_store(client, with_visual, dataset_dir)
    identities = IdentityIndex(dataset_dir / "user_identities.csv", dataset_dir / "user_audit_log.csv")
    policy = Policy(load_rules(dataset_dir / "deletion_rules.csv"))
    requests = load_requests(requests_csv)
    intents = classify_all(client, [r.request_text for r in requests])
    decisions = {r.case_id: i.authorizes_deletion for r, i in zip(requests, intents)}
    for path in request_files(dataset_dir):  # the other file competes for the same runs: classify it the same way
        if path.resolve() != requests_csv.resolve():
            others = load_requests(path)
            decisions.update((r.case_id, i.authorizes_deletion)
                             for r, i in zip(others, classify_all(client, [r.request_text for r in others])))
    cases = index_cases(store, identities, dataset_dir, decisions)
    lean = lean_incomplete(store, cases, policy)
    runs = assign_all_runs(store, cases, lean_incomplete=lean)
    if use_agent and client is not None:
        # both request files compete for the same runs and downstream actions, so the agent resolves all of
        # them: a run on either file then sees the same accounts, and the same first-pass statuses
        verified = investigate_ambiguous(client, store, identities, cases, [c.request for c in cases.values()], runs)
        if verified:  # re-run the assignment with verified decisions fixed; they can resolve other cases too
            runs = assign_all_runs(store, cases, agent_anchors=verified, lean_incomplete=lean)
    link_downstream(store, cases, runs, policy)

    answers, report = [], []
    for req, intent in zip(requests, intents):
        row = {"case_id": req.case_id, "intent_source": intent.source, "intent_disagreement": intent.disagreement}
        if not intent.authorizes_deletion:
            answers.append(CaseAnswer(req.case_id, "NOT_APPLICABLE", []))
            report.append({**row, "status": "NOT_APPLICABLE", "steps": 0, "account_basis": "n/a", "flags": []})
            continue
        run = runs.get(req.case_id)
        ctx = investigate(store, cases[req.case_id], run)
        answer = deterministic_answer(ctx, policy, store)
        answers.append(answer)
        report.append({**row, "status": answer.deletion_status, "steps": len(answer.steps), "linked": len(ctx.linked),
                       "account_basis": run.basis if run else "none", "downstream": len(cases[req.case_id].downstream),
                       "downstream_guessed": len(cases[req.case_id].guessed),
                       "flags": ctx.flags})
    LEDGER.save(CACHE_DIR / "usage_ledger.json")
    # one report per request file, so an eval run on samples/custom cases never overwrites the test run's
    run_report_path(requests_csv).write_text(json.dumps(report, indent=1), encoding="utf-8")
    return answers


def run_report_path(requests_csv: Path) -> Path:
    """Per-dataset, per-file run report (dataset/ and the synthetic custom dataset share file names)."""
    return CACHE_DIR / f"run_report_{requests_csv.resolve().parent.name}_{requests_csv.stem}.json"
