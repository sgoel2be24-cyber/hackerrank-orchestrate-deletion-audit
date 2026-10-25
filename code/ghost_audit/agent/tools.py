"""Read-only investigation tools. Each tool returns compact JSON-able facts with evidence ids, so every
claim the agent makes can be traced to (and verified against) the fact store."""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from ..identity import Identity, IdentityIndex
from ..runs import RunAssignment, RunCandidate
from ..store import FactStore

MAX_ITEMS = 25


@dataclass
class CaseView:
    """Everything the tools may reveal about one case."""
    case_id: str
    requested_at: str
    reported_at: str
    reported_status: str
    audit_at: str
    identity: Identity
    candidates: list[RunCandidate]
    deterministic_guess: str | None
    linked: dict[str, set[str]]


@dataclass
class ToolBox:
    store: FactStore
    identities: IdentityIndex
    owners: dict[str, str]                                    # typed link -> user_id
    runs: dict[str, RunAssignment]                            # every request's current assignment
    competitors: dict[str, list[str]] = field(default_factory=dict)  # account_id -> case_ids listing it
    allow_post_audit: bool = True    # may evidence captured after audit_at identify ownership?

    # ------------------------------------------------------------------ helpers
    def _visible(self, captured_at: str, view: CaseView) -> bool:
        return self.allow_post_audit or captured_at <= view.audit_at

    def _whose(self, link: str, view: CaseView) -> str:
        if link in view.identity.links:
            return "requester"
        uid = self.owners.get(link)
        return f"another person ({uid})" if uid else "unknown"

    def _timing(self, captured_at: str, view: CaseView) -> str:
        return "before_audit" if captured_at <= view.audit_at else "after_audit (identification only)"

    # ------------------------------------------------------------------ tools
    def get_case_overview(self, view: CaseView) -> dict[str, Any]:
        return {
            "case_id": view.case_id, "requested_at": view.requested_at, "reported_at": view.reported_at,
            "reported_status": view.reported_status, "audit_at": view.audit_at,
            "requester": {"user_id": view.identity.user_id, "emails": sorted(view.identity.emails),
                          "phones_known": len(view.identity.phones), "email_hashes_known": len(view.identity.hashes)},
            "records_already_linked_by_identity": sorted(view.linked)[:MAX_ITEMS],
            "candidate_accounts": [
                {"account_id": c.account_id, "activity_id": c.activity_id, "event_time": c.event_time,
                 "minutes_from_reported_at": c.minutes_from_report, "worker_result": c.result,
                 "result_matches_reported_status": c.result_matches_status,
                 "other_requests_listing_it": [x for x in self.competitors.get(c.account_id, []) if x != view.case_id]}
                for c in view.candidates],
            "deterministic_guess": view.deterministic_guess,
        }

    def get_account_evidence(self, view: CaseView, account_id: str) -> dict[str, Any]:
        if account_id not in {c.account_id for c in view.candidates}:
            return {"error": f"{account_id} is not a candidate for this case"}
        items = []
        for o in sorted(self.store.observations.get(account_id, []), key=lambda o: o.captured_at):
            if not self._visible(o.captured_at, view):
                continue
            items.append({"evidence_id": o.evidence_id, "captured_at": o.captured_at,
                          "timing": self._timing(o.captured_at, view), "state": o.status,
                          "identifiers": [{"value": link.split(":", 1)[1], "belongs_to": self._whose(link, view)}
                                          for link in sorted(o.links)],
                          "source": o.source})
        events = [{"activity_id": a.activity_id, "event_time": a.event_time, "event": a.event_type,
                   "worker_result": a.reported_result, "details": a.details}
                  for a in self.store.activity_by_resource.get(account_id, [])]
        return {"account_id": account_id, "observations": items[:MAX_ITEMS], "activity": events[:MAX_ITEMS],
                "note": "worker results are claims; identifiers are what ties a record to a person"}

    def find_records_for_identifier(self, view: CaseView, identifier: str) -> dict[str, Any]:
        value = identifier.strip().lower()
        prefix = "user:" if value.startswith("user_") else "hash:" if len(value) == 64 else "email:"
        link = prefix + value
        if link not in view.identity.links:
            return {"error": "only the requester's own identifiers can be searched"}
        hits = []
        for rid in sorted(self.store.by_link.get(link, ())):
            for o in self.store.observations.get(rid, []):
                if link in o.links and self._visible(o.captured_at, view):
                    hits.append({"resource_id": rid, "evidence_id": o.evidence_id, "captured_at": o.captured_at,
                                 "timing": self._timing(o.captured_at, view), "state": o.status})
        return {"identifier": identifier, "records": hits[:MAX_ITEMS], "total": len(hits)}

    def get_competing_requests(self, view: CaseView, account_id: str) -> dict[str, Any]:
        out = []
        for cid in self.competitors.get(account_id, []):
            if cid == view.case_id:
                continue
            ra = self.runs.get(cid)
            out.append({"case_id": cid, "assignment_basis": ra.basis if ra else None,
                        "currently_assigned_account": ra.account_id if ra else None})
        return {"account_id": account_id, "other_requests": out}


TOOL_SPECS: list[dict] = [
    {"type": "function", "function": {
        "name": "get_case_overview",
        "description": "Start here. Returns the request (dates, reported status, audit_at), the requester's known "
                       "identifiers, records already linked by identity, the candidate accounts from deletion-worker "
                       "runs that fit this request's time window, and the deterministic guess.",
        "parameters": {"type": "object", "properties": {}, "additionalProperties": False}}},
    {"type": "function", "function": {
        "name": "get_account_evidence",
        "description": "All evidence about one candidate account: every observation (evidence_id, capture time, "
                       "before/after audit_at, state, identifiers with whom they belong to) and the worker activity "
                       "for it. Use this to find evidence that ties the account to the requester or to someone else.",
        "parameters": {"type": "object", "properties": {"account_id": {"type": "string"}},
                       "required": ["account_id"], "additionalProperties": False}}},
    {"type": "function", "function": {
        "name": "find_records_for_identifier",
        "description": "Records tied to one of the requester's identifiers (email, user_N, or email hash), with "
                       "evidence ids and timing. Use it to see whether any candidate account appears under the "
                       "requester's identifiers.",
        "parameters": {"type": "object", "properties": {"identifier": {"type": "string"}},
                       "required": ["identifier"], "additionalProperties": False}}},
    {"type": "function", "function": {
        "name": "get_competing_requests",
        "description": "Other deletion requests whose time window also fits this account, and the account each "
                       "is currently assigned. Use it to understand a conflict before choosing.",
        "parameters": {"type": "object", "properties": {"account_id": {"type": "string"}},
                       "required": ["account_id"], "additionalProperties": False}}},
    {"type": "function", "function": {
        "name": "submit_ownership_decision",
        "description": "Finish. Choose the candidate account that belongs to the requester, citing the evidence "
                       "that proves it, or abstain when no evidence decides it.",
        "parameters": {"type": "object", "properties": {
            "decision": {"type": "string", "enum": ["choose", "abstain"]},
            "account_id": {"type": ["string", "null"],
                           "description": "the candidate account you CHOOSE as the requester's (never an excluded "
                                          "one); null when abstaining"},
            "basis": {"type": ["string", "null"], "enum": ["direct_link", "exclusion", None],
                      "description": "direct_link: cited evidence ties this account to the requester's identifiers. "
                                     "exclusion: cited evidence ties every OTHER candidate to another person."},
            "excluded_account_ids": {"type": "array", "items": {"type": "string"},
                                     "description": "candidates you ruled out because evidence ties them to "
                                                    "another person (required for basis exclusion)"},
            "evidence_ids": {"type": "array", "items": {"type": "string"}},
            "rationale": {"type": "string", "description": "one or two sentences"}},
            "required": ["decision", "account_id", "basis", "excluded_account_ids", "evidence_ids", "rationale"],
            "additionalProperties": False}}},
]
