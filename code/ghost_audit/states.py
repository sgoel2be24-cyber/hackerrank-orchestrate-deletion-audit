"""Last-resort states for records that evidence never observed. Worker results are claims: they are used
only when nothing else exists, cited by their activity_id, and flagged in the run report."""
from __future__ import annotations

from .cases import Request
from .ingest.logs import system_for
from .ingest.records import SYSTEM_CATEGORY
from .models import ABSENT, ACTIVE, BLOCKED, DISABLED, PRESENT, Observation
from .planner import ResourceState, resolve_state
from .store import FactStore

_CLAIM_SUCCESS = {"DELETE_RECORD": ABSENT, "DISABLE_DATA_FLOW": DISABLED, "BLOCK_RESTORE": BLOCKED}
_CLAIM_OTHER = {"DELETE_RECORD": PRESENT, "DISABLE_DATA_FLOW": ACTIVE, "BLOCK_RESTORE": ACTIVE}


def claimed_state(store: FactStore, resource_id: str, as_of: str) -> ResourceState | None:
    """The deletion worker's latest reported result for a linked record no evidence ever observed."""
    events = [a for a in store.activity_by_resource.get(resource_id, [])
              if a.source_system == "deletion_worker" and a.event_time <= as_of]
    if not events:
        return None
    a = events[-1]
    ok = a.reported_result == "SUCCESS"
    if a.event_type in _CLAIM_SUCCESS:
        status, exposed = (_CLAIM_SUCCESS if ok else _CLAIM_OTHER)[a.event_type], False
    elif a.event_type in ("REDACT_RECORD", "ANONYMIZE_RECORD"):
        status, exposed = PRESENT, not ok
    else:
        return None
    system_id = system_for(resource_id) or a.target_system
    basis = Observation(a.activity_id, a.event_time, a.event_time, system_id, resource_id, status, None,
                        frozenset(), frozenset({"claimed"}) if exposed else frozenset(), "worker claim", explicit=False)
    category = store.category_hints.get(resource_id, SYSTEM_CATEGORY.get(system_id, "UNKNOWN"))
    return ResourceState(system_id, resource_id, category, status, exposed, a.activity_id, basis)


def account_state(store: FactStore, req: Request, account_id: str, activity_id: str) -> ResourceState:
    """State of an account linked through its deletion run: observed (explicitly or via a covering snapshot)
    when possible; otherwise the worker's result, used as a claim and cited as such."""
    rs = resolve_state(store, account_id, req.audit_at)
    if rs is None:
        event = store.activity_by_id[activity_id]
        claimed = ABSENT if event.reported_result == "SUCCESS" else PRESENT
        basis = Observation(activity_id, event.event_time, event.event_time, "account_service", account_id,
                            claimed, "USER_PROFILE", frozenset(), frozenset(), "deletion run claim", explicit=False)
        rs = ResourceState("account_service", account_id, "USER_PROFILE", claimed, False, activity_id, basis)
    rs.linked_by = {activity_id}
    return rs
