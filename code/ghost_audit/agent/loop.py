"""The investigator's tool-calling loop: bounded, schema-validated, fully transcribed."""
from __future__ import annotations

import json
from dataclasses import dataclass, field
from typing import Literal

from pydantic import BaseModel, ValidationError

from ..llm import FireworksClient, LLMError
from .prompts import SYSTEM_PROMPT
from .tools import TOOL_SPECS, CaseView, ToolBox

MAX_TOOL_CALLS = 12         # hard cap on tool calls per case (including the final submit)
BUDGET_WARNING_AT = 3       # remaining calls at which the agent is told to submit
MAX_RESULT_CHARS = 6000     # tool results are truncated before going back to the model
SUBMIT_HELP = ('submit_ownership_decision needs all six fields, e.g. {"decision": "choose", "account_id": '
               '"<the candidate you choose>", "basis": "exclusion", "excluded_account_ids": ["<ruled-out candidates>"], '
               '"evidence_ids": ["evidence_NN"], "rationale": "..."} or {"decision": "abstain", "account_id": null, '
               '"basis": null, "excluded_account_ids": [], "evidence_ids": [], "rationale": "..."}')


class OwnershipDecision(BaseModel):
    decision: Literal["choose", "abstain"]
    account_id: str | None = None
    basis: Literal["direct_link", "exclusion"] | None = None
    excluded_account_ids: list[str] = []
    evidence_ids: list[str] = []
    rationale: str = ""


@dataclass
class AgentResult:
    case_id: str
    decision: OwnershipDecision | None
    stop_reason: str            # submitted | max_tool_calls | llm_error
    tool_calls: int
    transcript: list[dict] = field(default_factory=list)


def _dispatch(toolbox: ToolBox, view: CaseView, name: str, args: dict) -> dict:
    if name == "get_case_overview":
        return toolbox.get_case_overview(view)
    if name == "get_account_evidence":
        return toolbox.get_account_evidence(view, str(args.get("account_id", "")))
    if name == "find_records_for_identifier":
        return toolbox.find_records_for_identifier(view, str(args.get("identifier", "")))
    if name == "get_competing_requests":
        return toolbox.get_competing_requests(view, str(args.get("account_id", "")))
    return {"error": f"unknown tool {name!r}"}


def investigate_ownership(client: FireworksClient, toolbox: ToolBox, view: CaseView, model: str) -> AgentResult:
    messages: list[dict] = [
        {"role": "system", "content": SYSTEM_PROMPT},
        {"role": "user", "content": f"Case {view.case_id}: decide which candidate account belongs to the "
                                    f"requester, or abstain."}]
    calls = 0
    while calls < MAX_TOOL_CALLS:
        try:
            message = client.tool_step(model=model, messages=messages, tools=TOOL_SPECS, purpose="agent_ownership")
        except LLMError:
            return AgentResult(view.case_id, None, "llm_error", calls, messages)
        if not message["tool_calls"]:
            message.pop("tool_calls")
            messages.append(message)
            messages.append({"role": "user", "content": "Call a tool, or finish with submit_ownership_decision."})
            calls += 1
            continue
        messages.append(message)
        for call in message["tool_calls"]:
            calls += 1
            name = call["function"]["name"]
            try:
                args = json.loads(call["function"]["arguments"] or "{}")
            except json.JSONDecodeError:
                args, result = {}, {"error": "arguments were not valid JSON"}
            else:
                result = None
            if name == "submit_ownership_decision" and result is None:
                try:
                    decision = OwnershipDecision.model_validate(args)
                    messages.append({"role": "tool", "tool_call_id": call["id"], "content": '{"status": "received"}'})
                    return AgentResult(view.case_id, decision, "submitted", calls, messages)
                except ValidationError as e:
                    missing = [".".join(map(str, err["loc"])) for err in e.errors()]
                    result = {"error": f"invalid decision, problem fields: {missing}. {SUBMIT_HELP}"}
            if result is None:
                result = _dispatch(toolbox, view, name, args)
            messages.append({"role": "tool", "tool_call_id": call["id"],
                             "content": json.dumps(result, ensure_ascii=False)[:MAX_RESULT_CHARS]})
        remaining = MAX_TOOL_CALLS - calls
        if 0 < remaining <= BUDGET_WARNING_AT:
            messages.append({"role": "user", "content": f"You have {remaining} tool call(s) left. Decide now with "
                                                        f"submit_ownership_decision. {SUBMIT_HELP}"})
    return AgentResult(view.case_id, None, "max_tool_calls", calls, messages)
