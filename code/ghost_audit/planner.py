"""Deterministic state resolution and step planning.

resolve_state: the state of one resource at audit_at = its latest explicit observation captured at or
before audit_at. Within one moment, a populated copy beats an empty one (a lagging replica that still
holds the row means the data still exists).

plan_case: required treatment per resource (policy.py) -> findings, remediation and verification.
"""
from __future__ import annotations

from dataclasses import dataclass, field

from .contract import CaseAnswer, Step
from .models import ABSENT, ACTIVE, BLOCKED, DISABLED, PRESENT, Observation
from .ingest.logs import system_for
from .ingest.records import SYSTEM_CATEGORY
from .policy import ANONYMIZE, DATA_FLOW, DELETE, REDACT, RETAIN, Policy
from .store import FactStore

# Higher wins when several observations share the latest timestamp.
_PRECEDENCE = {PRESENT: 4, ACTIVE: 3, BLOCKED: 2, DISABLED: 2, ABSENT: 1}


@dataclass
class ResourceState:
    system_id: str
    resource_id: str
    category: str
    status: str
    exposed: bool
    evidence_id: str
    basis: Observation | None          # the observation that decided the state (None: never observed)
    linked_by: set[str] = field(default_factory=set)


def resolve_state(store: FactStore, resource_id: str, as_of: str) -> ResourceState | None:
    """Explicit observations decide. Only when a resource was never explicitly observed does the latest
    snapshot covering its system that lacks the row count as proof of absence."""
    full = store.history(resource_id, as_of, system_for(resource_id))
    history = [o for o in full if o.explicit]
    if not history:
        implied = [o for o in full if not o.explicit]
        if not implied:
            return None
        basis = max(implied, key=lambda o: (o.captured_at, o.observed_at))
        category = store.category_hints.get(resource_id, SYSTEM_CATEGORY.get(basis.system_id, "UNKNOWN"))
        return ResourceState(basis.system_id, resource_id, category, ABSENT, False, basis.evidence_id, basis)
    latest_time = max(o.observed_at for o in history)
    latest = [o for o in history if o.observed_at == latest_time]
    basis = max(latest, key=lambda o: (_PRECEDENCE.get(o.status, 0), bool(o.exposed), o.captured_at))
    category = next((o.category for o in reversed(history) if o.category), None) \
        or SYSTEM_CATEGORY.get(basis.system_id, "UNKNOWN")
    if any(o.category == "SUPPORT_ATTACHMENT" for o in history):
        category = "SUPPORT_ATTACHMENT"
    category = store.category_hints.get(resource_id, category)
    return ResourceState(basis.system_id, resource_id, category, basis.status, bool(basis.exposed),
                         basis.evidence_id, basis)


def plan_resource(rs: ResourceState, action: str) -> tuple[list[str], list[str], list[str]]:
    """(finding ops, remediation ops, verification ops) for one resource."""
    present = rs.status in (PRESENT, ACTIVE)
    if action == DATA_FLOW or rs.category == "DATA_FLOW":
        if rs.status == ACTIVE:
            return ["REPORT_ACTIVE_DATA_FLOW"], ["DISABLE_DATA_FLOW"], ["VERIFY_DATA_FLOW_DISABLED"]
        return [], [], ["VERIFY_DATA_FLOW_DISABLED"]
    if rs.category == "BACKUP_ARCHIVE":
        if rs.status == ACTIVE:
            return ["REPORT_RESTORE_RISK"], ["BLOCK_RESTORE"], ["VERIFY_RESTORE_BLOCKED"]
        return [], [], ["VERIFY_RESTORE_BLOCKED"]
    if action == RETAIN:
        return [], [], ["VERIFY_RECORD_PRESENT"] if present else []
    if action == DELETE:
        if present:
            return ["REPORT_REMAINING_RECORD"], ["DELETE_RECORD"], ["VERIFY_RECORD_ABSENT"]
        return [], [], ["VERIFY_RECORD_ABSENT"]
    if action in (REDACT, ANONYMIZE):
        fix, verify = (("REDACT_RECORD", "VERIFY_RECORD_REDACTED") if action == REDACT
                       else ("ANONYMIZE_RECORD", "VERIFY_RECORD_ANONYMIZED"))
        if not present:
            return [], [], ["VERIFY_RECORD_ABSENT"]
        if rs.exposed:
            return ["REPORT_EXPOSED_PII"], [fix], [verify]
        return [], [], [verify]
    return [], [], []


def unverified_case(case_id: str, records: list[tuple[str, str, str]], policy: Policy) -> CaseAnswer:
    """Contract guard: (system_id, resource_id, category) records are linked to the request but none could be
    observed, so nothing proves the deletion. Never COMPLETE without evidence: INCOMPLETE with the checks the
    policy requires, as future steps without evidence."""
    steps = []
    for system_id, resource_id, category in records:
        unknown = ResourceState(system_id, resource_id, category, PRESENT, False, "", None)
        steps += [Step(op, system_id, resource_id, "") for op in plan_resource(unknown, policy.action(category))[2]]
    return CaseAnswer(case_id, "INCOMPLETE", steps)


def plan_case(case_id: str, states: list[ResourceState], policy: Policy,
              retained_later: list[ResourceState] = ()) -> CaseAnswer:
    findings: list[Step] = []
    remediation: list[Step] = []
    verification: list[tuple[str, ResourceState]] = []
    for rs in states:
        f_ops, r_ops, v_ops = plan_resource(rs, policy.action(rs.category))
        findings += [Step(op, rs.system_id, rs.resource_id, rs.evidence_id) for op in f_ops]
        remediation += [Step(op, rs.system_id, rs.resource_id, "") for op in r_ops]
        verification += [(op, rs) for op in v_ops]
    complete = not findings
    if not complete:  # future checks only; a COMPLETE case may cite nothing captured after audit_at
        verification += [("VERIFY_RECORD_PRESENT", rs) for rs in retained_later]
    steps = findings + remediation + [
        Step(op, rs.system_id, rs.resource_id, rs.evidence_id if complete else "") for op, rs in verification]
    return CaseAnswer(case_id, "COMPLETE" if complete else "INCOMPLETE", steps)
