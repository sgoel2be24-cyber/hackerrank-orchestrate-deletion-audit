"""Route ambiguous cases to the investigator, verify its decisions, resolve conflicts between cases."""
from __future__ import annotations

import json
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass

from ..config import AGENT_TIERS, ALLOW_POST_AUDIT_IDENTIFICATION, CACHE_DIR
from ..identity import IdentityIndex
from ..linking import competitors_by_account
from ..llm import FireworksClient
from ..runs import RunAssignment
from ..store import FactStore
from .loop import AgentResult, investigate_ownership
from .tools import CaseView, ToolBox
from .verifier import Verdict, verify


@dataclass
class OwnershipOutcome:
    case_id: str
    result: AgentResult
    verdict: Verdict
    final: str | None          # account accepted after conflict resolution, else None
    model: str = ""            # the tier whose decision is reported


def resolve_ambiguous_ownership(client: FireworksClient, store: FactStore, identities: IdentityIndex,
                                runs: dict[str, RunAssignment], views: list[CaseView],
                                tiers: list[str] | None = None, workers: int = 8) -> list[OwnershipOutcome]:
    """Investigate ambiguous cases with a model cascade; accept only verified, non-conflicting choices.
    Tier 1 sees every case; a case escalates to the next tier only if its decision was not verified."""
    tiers = tiers or AGENT_TIERS
    owners = identities.owner_index()
    toolbox = ToolBox(store, identities, owners, runs, competitors_by_account(runs), ALLOW_POST_AUDIT_IDENTIFICATION)

    results: list[AgentResult | None] = [None] * len(views)
    verdicts: list[Verdict | None] = [None] * len(views)
    models = [""] * len(views)
    pending = list(range(len(views)))
    for model in tiers:
        with ThreadPoolExecutor(max_workers=workers) as pool:
            tier_results = list(pool.map(lambda i: investigate_ownership(client, toolbox, views[i], model), pending))
        for i, r in zip(pending, tier_results):
            results[i], models[i] = r, model
            verdicts[i] = verify(r.decision, views[i], store, owners, ALLOW_POST_AUDIT_IDENTIFICATION)
        pending = [i for i in pending if not verdicts[i].accepted]
        if not pending:
            break

    final = _resolve_conflicts(runs, results, verdicts)
    outcomes = [OwnershipOutcome(v.case_id, r, vd, f, m) for v, r, vd, f, m in zip(views, results, verdicts, final, models)]
    _save_transcripts(outcomes)
    return outcomes


def _resolve_conflicts(runs: dict[str, RunAssignment], results: list[AgentResult],
                       verdicts: list[Verdict]) -> list[str | None]:
    """Two cases may not own one account. Anchored (identity/unique) accounts are already taken; among agent
    choices for the same account, keep a single direct link over exclusions; otherwise drop them all."""
    taken = {ra.account_id for ra in runs.values() if ra.basis in ("identity", "unique_run") and ra.account_id}
    claims: dict[str, list[int]] = defaultdict(list)
    for i, (r, vd) in enumerate(zip(results, verdicts)):
        if vd.accepted:
            claims[r.decision.account_id].append(i)
    final: list[str | None] = [None] * len(results)
    for account, idxs in claims.items():
        if account in taken:
            continue
        direct = [i for i in idxs if results[i].decision.basis == "direct_link"]
        winners = direct if len(direct) == 1 else (idxs if len(idxs) == 1 else [])
        for i in winners:
            final[i] = account
    return final


def _save_transcripts(outcomes: list[OwnershipOutcome]) -> None:
    out_dir = CACHE_DIR / "agent"
    out_dir.mkdir(parents=True, exist_ok=True)
    for o in outcomes:
        (out_dir / f"{o.case_id}.json").write_text(json.dumps({
            "case_id": o.case_id, "model": o.model, "stop_reason": o.result.stop_reason, "tool_calls": o.result.tool_calls,
            "decision": o.result.decision.model_dump() if o.result.decision else None,
            "verifier": {"accepted": o.verdict.accepted, "reason": o.verdict.reason}, "final_account": o.final,
            "transcript": o.result.transcript}, indent=1, ensure_ascii=False), encoding="utf-8")
