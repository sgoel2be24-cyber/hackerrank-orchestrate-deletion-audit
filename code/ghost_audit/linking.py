"""Which records belong to a request.

Four grounded links, in order of strength:
  1. identity    - a record carries one of the subject's current/historical identifiers (email, sha256 email
                   hash, phone, user_N), or is reached from such a record (restore/sync repopulation,
                   search document -> source account);
  2. deletion run - the worker's primary-profile delete for this request (runs.py: global one-to-one assignment);
  3. downstream  - a "Policy action completed" worker action that can only belong to this request's run
                   (a second pass, after a first audit pass: see attribute_downstream);
  4. retained-later - retained records identified by evidence captured after audit_at (never cited).
Every link is scoped to the request's own time window, because the same person can appear in older scenarios.
"""
from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from pathlib import Path

from .cases import Request, load_requests, request_files
from .config import ALLOW_POST_AUDIT_IDENTIFICATION
from .identity import Identity, IdentityIndex
from .intent import keyword_screen
from .models import PRESENT
from .planner import ResourceState, resolve_state
from .normalize import to_minutes
from .ingest.activity import ActivityRow
from .runs import RunAssignment, RunCandidate, assign_runs, fits_run, grid_offsets, keep_or_all
from .store import FactStore

RELEVANCE_WINDOW_DAYS = 30
FAR_FUTURE = "9999-12-31T23:59:59Z"

# Completed worker actions fire shortly BEFORE their request's reported_at ("Policy action completed"), and they
# belong only to requests whose audit is COMPLETE: on identity-linked records, 114/114 (10 sample gold + 104 ours);
# "received the final result" actions belong only to INCOMPLETE ones, 546/546. Pseudo-gold right/wrong for the
# timing rule: BLOCK_RESTORE 20/0, DISABLE_DATA_FLOW 19/0, REDACT_RECORD 20/0. RETAIN_RECORD (legal holds) breaks
# both patterns, so it is never attributed. The older worker wording is the same action (sample case_04, analytics_901).
COMPLETED_ACTIONS = ("Policy action completed", "Deletion worker reported the requested operation as completed")
DOWNSTREAM_WINDOW_MINUTES = 35
NOT_ATTRIBUTED_ACTIONS = {"RETAIN_RECORD"}
# Two COMPLETE requests sharing two same-kind actions: no evidence pairs them (in-slot time order vs request order on
# pseudo-gold 5/9 = chance), but each request owns one, so they are paired by run order as a flagged guess
# (expected right half the time). Larger or unbalanced slots stay unattributed.
GUESS_SLOT_SIZE = 2


def in_case_scope(store: FactStore, evidence_ids: set[str], requested_at: str) -> bool:
    """Some linking evidence is recent: captured no earlier than RELEVANCE_WINDOW_DAYS before the request.
    Samples: gold resources are linked 7-29 days after the request; excluded ones 162-199 days before it."""
    cutoff = (datetime.fromisoformat(requested_at[:-1]) - timedelta(days=RELEVANCE_WINDOW_DAYS)).strftime(
        "%Y-%m-%dT%H:%M:%SZ")
    return any((store.evidence_time(e) or "") >= cutoff for e in evidence_ids)


def linked_in_scope(store: FactStore, identity: Identity, req: Request) -> dict[str, set[str]]:
    return {rid: evs for rid, evs in store.linked_resources(identity.links, req.audit_at).items()
            if in_case_scope(store, evs, req.requested_at)}


@dataclass
class LinkedCase:
    """A deletion request with its identity and identity-linked records, resolved once per run."""
    request: Request
    identity: Identity
    linked: dict[str, set[str]]
    downstream: dict[str, str] = field(default_factory=dict)   # resource_id -> activity_id
    guessed: set[str] = field(default_factory=set)              # downstream resource_ids paired by run order


def index_cases(store: FactStore, identities: IdentityIndex, dataset_dir: Path,
                deletion_decisions: dict[str, bool]) -> dict[str, LinkedCase]:
    """Every deletion request in both request files (they share one activity stream). `deletion_decisions` holds
    the intent for each case_id; a request without one falls back to the keyword screen."""
    cases: dict[str, LinkedCase] = {}
    for path in request_files(dataset_dir):
        for req in load_requests(path):
            if not deletion_decisions.get(req.case_id, keyword_screen(req.request_text)):
                continue
            identity = identities.resolve(req.email, req.audit_at)
            cases[req.case_id] = LinkedCase(req, identity, linked_in_scope(store, identity, req))
    _drop_other_requests_records(store, cases)
    return cases


def _drop_other_requests_records(store: FactStore, cases: dict[str, LinkedCase]) -> None:
    """The 30-day lookback can reach a record from the same person's earlier request (test case_33 inherited
    export_1260 from case_52). Drop a record whose every linking evidence predates this request and falls inside
    another request's window for the same subject."""
    by_subject: dict[str, list[LinkedCase]] = defaultdict(list)
    for case in cases.values():
        if case.identity.user_id:
            by_subject[case.identity.user_id].append(case)
    for case in cases.values():
        others = [o.request for o in by_subject.get(case.identity.user_id or "", []) if o is not case]
        for rid, evidence in list(case.linked.items()):
            times = [t for t in (store.evidence_time(e) for e in evidence) if t]
            if times and all(t < case.request.requested_at for t in times) \
                    and any(o.requested_at <= t <= o.audit_at for o in others for t in times):
                del case.linked[rid]


def assign_all_runs(store: FactStore, cases: dict[str, LinkedCase], agent_anchors: dict[str, str] | None = None,
                    lean_incomplete: set[str] | frozenset[str] = frozenset()) -> dict[str, RunAssignment]:
    """Global run assignment; identity-linked accounts and verified agent decisions are fixed anchors. Candidates
    are first narrowed per request (never to nothing):
      * run fingerprint: the run must fit every worker action on the request's identity-linked records
        (pseudo-gold on known-owner requests: 139 unique and right, 19 right among several, 0 wrong);
      * a request whose other records already leave findings (`lean_incomplete`) never owns an account that
        pre-audit evidence explicitly observed (unique-run 121/121, agent-verified 33/33)."""
    anchors = dict(agent_anchors or {})
    for cid, case in cases.items():
        accounts = sorted(r for r in case.linked if r.startswith("account_"))
        if accounts:
            anchors[cid] = accounts[0]

    def narrow(cid: str, candidates: list[RunCandidate]) -> list[RunCandidate]:
        req = cases[cid].request
        if cid in lean_incomplete:
            candidates = keep_or_all(candidates, lambda c: not _explicitly_observed(store, c.account_id, req.audit_at))
        events = run_events(store, cases[cid])
        if events:
            candidates = keep_or_all(candidates, lambda c: all(fits_run(a, c.event_time) for a in events))
        return candidates

    runs_input = [(c.request.case_id, c.request.requested_at, c.request.reported_at, c.request.reported_status,
                   c.request.audit_at) for c in cases.values()]
    return assign_runs(store, runs_input, anchors, anchor_basis={c: "agent" for c in (agent_anchors or {})},
                       narrow=narrow)


def run_events(store: FactStore, case: LinkedCase) -> list[ActivityRow]:
    """Fingerprinted worker actions on the request's identity-linked records, inside its window."""
    req = case.request
    return [a for rid in case.linked for a in store.activity_by_resource.get(rid, [])
            if a.source_system == "deletion_worker" and a.target_system != "account_service"
            and req.requested_at <= a.event_time <= req.audit_at and grid_offsets(a) is not None]


def _explicitly_observed(store: FactStore, account_id: str, audit_at: str) -> bool:
    return any(o.explicit and o.captured_at <= audit_at for o in store.observations.get(account_id, ()))


def attribute_downstream(store: FactStore, cases: dict[str, LinkedCase], complete: set[str],
                         runs: dict[str, RunAssignment]) -> None:
    """Assign each unlinked "Policy action completed" action to the request whose run it can belong to:
    reported_at within DOWNSTREAM_WINDOW_MINUTES after the action, the request's first audit pass is COMPLETE
    (`complete`), and it has no record of the same kind yet; among several, the one whose run fingerprint the
    action fits (pseudo-gold: 84 unique and right, 0 wrong). One candidate: attributed. Balanced slots of
    GUESS_SLOT_SIZE requests and actions: paired by run order and flagged as guesses. Others stay unattributed."""
    owned = set().union(*(c.linked for c in cases.values())) if cases else set()
    for case in cases.values():
        case.downstream.clear()
        case.guessed.clear()
    slots: dict[tuple[str, tuple[str, ...]], list[ActivityRow]] = defaultdict(list)
    for a in store.activity:
        if a.source_system != "deletion_worker" or a.target_system == "account_service" \
                or not a.details.startswith(COMPLETED_ACTIONS) or a.event_type in NOT_ATTRIBUTED_ACTIONS \
                or a.resource_id in owned:
            continue
        kind = a.resource_id.rsplit("_", 1)[0] + "_"
        t = to_minutes(a.event_time)
        candidates = [c for c in cases.values()
                      if c.request.case_id in complete
                      and c.request.requested_at <= a.event_time <= c.request.audit_at
                      and 0 < to_minutes(c.request.reported_at) - t <= DOWNSTREAM_WINDOW_MINUTES
                      and not _has_kind(c, kind)]
        if len(candidates) > 1:   # the run fingerprint picks the request whose run the action belongs to
            fitting = [c for c in candidates
                       if (delete_time := _run_time(store, c, runs.get(c.request.case_id)))
                       and fits_run(a, delete_time)]
            candidates = fitting if len(fitting) == 1 else candidates
        if len(candidates) == 1:
            candidates[0].downstream[a.resource_id] = a.activity_id
        elif candidates:
            slots[(kind, tuple(sorted(c.request.case_id for c in candidates)))].append(a)
    for (kind, slot), actions in slots.items():
        if len(slot) != GUESS_SLOT_SIZE or len(actions) != GUESS_SLOT_SIZE \
                or any(_has_kind(cases[cid], kind) for cid in slot):
            continue
        run_times = {cid: _run_time(store, cases[cid], runs.get(cid)) for cid in slot}
        for cid, a in pair_by_run_order(actions, run_times).items():
            cases[cid].downstream[a.resource_id] = a.activity_id
            cases[cid].guessed.add(a.resource_id)


def pair_by_run_order(actions: list[ActivityRow], run_times: dict[str, str | None]) -> dict[str, ActivityRow]:
    """Balanced slot: the request whose primary-profile delete ran first gets the earliest action.
    No guess when any request has no run time."""
    if len(actions) != len(run_times) or any(t is None for t in run_times.values()):
        return {}
    order = sorted(run_times, key=lambda cid: (run_times[cid], cid))
    return dict(zip(order, sorted(actions, key=lambda a: (a.event_time, a.activity_id))))


def _has_kind(case: LinkedCase, kind: str) -> bool:
    return any(r.startswith(kind) for r in case.linked) or any(r.startswith(kind) for r in case.downstream)


def _run_time(store: FactStore, case: LinkedCase, run: RunAssignment | None) -> str | None:
    """When the worker's primary-profile delete for this request's account ran (None without an account)."""
    if run is None or not run.account_id:
        return None
    times = [a.event_time for a in store.activity_by_resource.get(run.account_id, [])
             if a.event_type == "DELETE_RECORD" and a.source_system == "deletion_worker"
             and case.request.requested_at <= a.event_time <= case.request.audit_at]
    return min(times) if times else None


def retained_known_later(store: FactStore, case: LinkedCase, known: set[str]) -> list[ResourceState]:
    """Records the policy requires us to retain (security audit, legal hold) that are linked to the subject
    only by evidence captured after audit_at. They never change the status and are never cited; for an
    INCOMPLETE case they become post-remediation checks that the retained record is still present
    (the sample answers include exactly these). Disabled by ALLOW_POST_AUDIT_IDENTIFICATION=False."""
    if not ALLOW_POST_AUDIT_IDENTIFICATION:
        return []
    out = []
    for rid, evidence in sorted(store.linked_resources(case.identity.links, FAR_FUTURE).items()):
        if rid in known or not in_case_scope(store, evidence, case.request.requested_at):
            continue
        rs = resolve_state(store, rid, FAR_FUTURE)
        if rs and rs.category in ("SECURITY_AUDIT_LOG", "LEGAL_HOLD_RECORD") and rs.status == PRESENT:
            out.append(rs)
    return out


def competitors_by_account(runs: dict[str, RunAssignment]) -> dict[str, list[str]]:
    out: dict[str, list[str]] = defaultdict(list)
    for cid, ra in runs.items():
        for c in ra.pool:
            out[c.account_id].append(cid)
    return dict(out)
