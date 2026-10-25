"""Deterministic gate on the investigator's decisions. The model proposes; code checks every cited
evidence id against the fact store. A rejected or conflicting decision falls back to the deterministic guess."""
from __future__ import annotations

from dataclasses import dataclass

from ..store import FactStore
from .loop import OwnershipDecision
from .tools import CaseView


@dataclass
class Verdict:
    accepted: bool
    reason: str


def _observations(store: FactStore, account_id: str, view: CaseView, allow_post_audit: bool) -> list:
    return [o for o in store.observations.get(account_id, []) if allow_post_audit or o.captured_at <= view.audit_at]


def _tied_to_other(store: FactStore, owners: dict[str, str], account_id: str, view: CaseView,
                   cited: set[str] | None = None, allow_post_audit: bool = True) -> bool:
    for o in _observations(store, account_id, view, allow_post_audit):
        if cited is not None and o.evidence_id not in cited:
            continue
        if any(owners.get(link) not in (None, view.identity.user_id) for link in o.links):
            return True
    return False


def verify(decision: OwnershipDecision | None, view: CaseView, store: FactStore, owners: dict[str, str],
           allow_post_audit: bool = True) -> Verdict:
    """allow_post_audit=False is the strict reading: only evidence captured by audit_at may identify ownership."""
    if decision is None:
        return Verdict(False, "no decision (cap or model error)")
    if decision.decision == "abstain":
        return Verdict(False, "abstained")
    candidates = {c.account_id for c in view.candidates}
    account = decision.account_id
    if account not in candidates:
        return Verdict(False, f"{account} is not a candidate")
    cited = set(decision.evidence_ids)
    invented = [e for e in cited if e not in store.files and e not in store.activity_time]
    if invented:
        return Verdict(False, f"cites unknown evidence ids {invented[:3]}")
    if _tied_to_other(store, owners, account, view, allow_post_audit=allow_post_audit):
        return Verdict(False, f"{account} is tied to another person in the evidence")
    if decision.basis == "direct_link":
        if any(o.evidence_id in cited and o.links & view.identity.links
               for o in _observations(store, account, view, allow_post_audit)):
            return Verdict(True, "cited evidence ties the account to the requester")
        return Verdict(False, "cited evidence does not tie the account to the requester")
    if decision.basis == "exclusion":
        others = candidates - {account}
        if account in decision.excluded_account_ids:
            return Verdict(False, "chose an account it also listed as excluded")
        if set(decision.excluded_account_ids) != others:
            return Verdict(False, "excluded_account_ids must be exactly the other candidates")
        if others and all(_tied_to_other(store, owners, other, view, cited, allow_post_audit) for other in others):
            return Verdict(True, "cited evidence ties every other candidate to another person")
        return Verdict(False, "exclusion not proven for every other candidate")
    return Verdict(False, "choose without a basis")
