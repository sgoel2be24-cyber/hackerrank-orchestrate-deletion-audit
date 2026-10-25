"""Deletion runs: the deletion worker's activity for a request.

Deleted or anonymized records often carry no identifiers any more; the grounded link to the request
is the deletion worker's run. Its primary-profile delete lands shortly before the request's
reported_at, and its result mirrors reported_status (COMPLETE->SUCCESS, NOT_STARTED->FAILED,
PARTIALLY_COMPLETE->PARTIAL). Candidates are ranked here, narrowed by grounded signals (the run
fingerprint below), and what stays ambiguous is a judgment call the agent makes with the case's evidence.
"""
from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
from .ingest.activity import ActivityRow
from .normalize import to_minutes, to_seconds
from .store import FactStore

STATUS_TO_RESULT = {"COMPLETE": "SUCCESS", "NOT_STARTED": "FAILED", "PARTIALLY_COMPLETE": "PARTIAL"}

# Run fingerprint: the worker's actions in one run fire on a 30-second grid from that run's primary-profile delete,
# with a fixed offset per action family. Identity-anchored runs: "received the final result" 171/171 at +20-22 s,
# "Policy action completed" 45/45 at +9-11 s; another run's delete fits by chance about 10% of the time.
RUN_GRID_SECONDS = 30
GRID_OFFSETS = {"received the final result": {20, 21, 22}, "Policy action completed": {9, 10, 11}}
# A request with no status-matching run may take the one unused primary-profile delete this close to reported_at.
UNMATCHED_RESULT_MINUTES = 15


@dataclass(frozen=True)
class RunCandidate:
    activity_id: str
    account_id: str
    event_time: str
    result: str
    minutes_from_report: float      # negative = before reported_at
    result_matches_status: bool

    @property
    def rank_key(self) -> tuple:
        return (not self.result_matches_status, abs(self.minutes_from_report))


def grid_offsets(action: ActivityRow) -> set[int] | None:
    """The fingerprint offsets for a worker action's wording; None when the wording carries none."""
    return next((v for phrase, v in GRID_OFFSETS.items() if phrase in action.details), None)


def fits_run(action: ActivityRow, delete_time: str) -> bool | None:
    """Does a worker action sit on the grid of the run whose primary-profile delete ran at delete_time?
    None when the action's wording carries no fingerprint."""
    offsets = grid_offsets(action)
    if offsets is None:
        return None
    gap = to_seconds(action.event_time) - to_seconds(delete_time)
    return gap > 0 and gap % RUN_GRID_SECONDS in offsets


def keep_or_all(candidates: list[RunCandidate], keep: Callable[[RunCandidate], bool]) -> list[RunCandidate]:
    """Narrow candidates by a signal, but never to nothing: if no candidate passes, keep them all."""
    return [c for c in candidates if keep(c)] or candidates


def primary_profile_deletes(store: FactStore) -> list[ActivityRow]:
    return [a for a in store.activity if a.event_type == "DELETE_RECORD" and a.source_system == "deletion_worker"
            and a.target_system == "account_service"]


@dataclass
class RunAssignment:
    account_id: str | None
    basis: str                       # identity | agent | unique_run | ambiguous | unmatched_result | none
    candidates: list[RunCandidate]   # remaining candidates (for the agent when ambiguous)
    pool: list[RunCandidate] = field(default_factory=list)  # status-matching runs in the window, after narrowing


def assign_runs(store: FactStore, cases: list[tuple[str, str, str, str, str]], anchors: dict[str, str],
                max_minutes: float = 120, anchor_basis: dict[str, str] | None = None,
                narrow: Callable[[str, list[RunCandidate]], list[RunCandidate]] | None = None
                ) -> dict[str, RunAssignment]:
    """Global one-to-one assignment of primary-profile deletes to requests.

    cases: (case_id, requested_at, reported_at, reported_status, audit_at) for every deletion request
    (samples and test share one activity stream, so both are included). anchors: case_id -> account
    already linked by identity. Anchored accounts are removed from everyone else's candidates, then
    any case left with exactly one candidate takes it, repeated until nothing changes. `narrow` (case_id,
    candidates) -> candidates applies grounded per-case signals first (run fingerprint, observed accounts).
    Measured on samples: 21/21 propagated assignments correct. Rejected tie-breaks (case_id order,
    downstream order) are documented in evaluation_report.md; what remains is ambiguous by design.
    """
    cands = {cid: [c for c in run_candidates(store, req, rep, status, audit, max_minutes) if c.result_matches_status]
             for cid, req, rep, status, audit in cases}
    if narrow is not None:
        cands = {cid: narrow(cid, cs) for cid, cs in cands.items()}
    anchor_basis = anchor_basis or {}
    result: dict[str, RunAssignment] = {cid: RunAssignment(acct, anchor_basis.get(cid, "identity"), [],
                                                           cands.get(cid, []))
                                        for cid, acct in anchors.items()}
    used = set(anchors.values())
    changed = True
    while changed:
        changed = False
        for cid, cs in cands.items():
            if cid in result:
                continue
            left = [c for c in cs if c.account_id not in used]
            if len(left) == 1:
                result[cid] = RunAssignment(left[0].account_id, "unique_run", left, cs)
                used.add(left[0].account_id)
                changed = True
    open_cases = {cid: [c for c in cs if c.account_id not in used] for cid, cs in cands.items() if cid not in result}
    for cid in open_cases:
        if not open_cases[cid]:
            result[cid] = RunAssignment(None, "none", [], cands[cid])
    for component in _components({c: v for c, v in open_cases.items() if v}):
        for cid, account in _min_cost_matching(component).items():
            result[cid] = RunAssignment(account, "ambiguous", open_cases[cid], cands[cid])
        for cid in component:
            result.setdefault(cid, RunAssignment(None, "ambiguous", open_cases[cid], cands[cid]))
    _assign_unmatched_results(store, cases, result)
    return result


def _assign_unmatched_results(store: FactStore, cases: list[tuple[str, str, str, str, str]],
                              result: dict[str, RunAssignment]) -> None:
    """A request left without any account takes the one unused primary-profile delete within
    UNMATCHED_RESULT_MINUTES of reported_at whatever its result (the worker's result is a claim)."""
    used = {ra.account_id for ra in result.values() if ra.account_id}
    for cid, req, rep, status, audit in cases:
        if cid in result and result[cid].account_id:
            continue
        near = [c for c in run_candidates(store, req, rep, status, audit, UNMATCHED_RESULT_MINUTES)
                if c.account_id not in used]
        if len(near) == 1:
            result[cid] = RunAssignment(near[0].account_id, "unmatched_result", near, near)
            used.add(near[0].account_id)


def _components(open_cases: dict[str, list[RunCandidate]]) -> list[dict[str, list[RunCandidate]]]:
    """Groups of ambiguous cases that compete for overlapping accounts."""
    owners: dict[str, set[str]] = {}
    for cid, cs in open_cases.items():
        for c in cs:
            owners.setdefault(c.account_id, set()).add(cid)
    seen: set[str] = set()
    groups = []
    for start in open_cases:
        if start in seen:
            continue
        stack, group = [start], {}
        while stack:
            cid = stack.pop()
            if cid in seen:
                continue
            seen.add(cid)
            group[cid] = open_cases[cid]
            for c in open_cases[cid]:
                stack.extend(owners[c.account_id] - seen)
        groups.append(group)
    return groups


def _min_cost_matching(group: dict[str, list[RunCandidate]]) -> dict[str, str]:
    """One account per case, minimizing total distance from reported_at. Exhaustive for small groups,
    greedy (closest first) for larger ones. These are baseline guesses; the agent may override them."""
    cases = sorted(group)
    best: tuple[float, dict[str, str]] = (float("inf"), {})
    if len(cases) <= 6:
        def search(i: int, taken: set[str], cost: float, chosen: dict[str, str]) -> None:
            nonlocal best
            if cost >= best[0]:
                return
            if i == len(cases):
                best = (cost, dict(chosen))
                return
            options = sorted(group[cases[i]], key=lambda c: abs(c.minutes_from_report))
            for c in options:
                if c.account_id not in taken:
                    chosen[cases[i]] = c.account_id
                    search(i + 1, taken | {c.account_id}, cost + abs(c.minutes_from_report), chosen)
                    del chosen[cases[i]]
            search(i + 1, taken, cost + 10_000, chosen)  # leaving a case unassigned is allowed but costly
        search(0, set(), 0.0, {})
        return best[1]
    chosen, taken = {}, set()
    pairs = sorted(((abs(c.minutes_from_report), cid, c.account_id) for cid in cases for c in group[cid]))
    for _, cid, account in pairs:
        if cid not in chosen and account not in taken:
            chosen[cid] = account
            taken.add(account)
    return chosen


def run_candidates(store: FactStore, requested_at: str, reported_at: str, reported_status: str,
                   audit_at: str, max_minutes: float = 240) -> list[RunCandidate]:
    """Primary-profile deletes between the request and audit_at, within max_minutes of reported_at."""
    want = STATUS_TO_RESULT.get(reported_status)
    report = to_minutes(reported_at)
    out = []
    for a in primary_profile_deletes(store):
        if not (requested_at <= a.event_time <= audit_at):
            continue
        delta = to_minutes(a.event_time) - report
        if abs(delta) <= max_minutes:
            out.append(RunCandidate(a.activity_id, a.resource_id, a.event_time, a.reported_result,
                                    round(delta, 1), a.reported_result == want))
    return sorted(out, key=lambda c: c.rank_key)
