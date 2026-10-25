"""Operational logs in five syntaxes (key=value, JSON lines, bracketed, pipe-delimited, syslog,
escaped JSON-in-message). Lines are normalized to dicts, joined by trace_id so a lookup key on a
"started" line reaches the resource on its "completed" line, then mapped to Observations."""
from __future__ import annotations

import json
import re
from collections import defaultdict
from pathlib import Path
from typing import Any, Iterator

from ..models import ABSENT, ACTIVE, BLOCKED, DISABLED, PRESENT, Observation
from ..normalize import is_null, links_in
from .records import exposed_fields, result_observation, truthy

_TS = re.compile(r"^(\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z)\s+(.*)$")
_KV = re.compile(r'(\w+)=("(?:[^"\\]|\\.)*"|\S+)')
_BRACKETED = re.compile(r"\[(\w+)\] \[([\w-]+)\] \[([\w-]+)\] (\w+): (.*)")
_PIPED = re.compile(r"(\w+) \| ([\w-]+) \| ([\w-]+) \| (\w+) \| (.*)")
_SYSLOG = re.compile(r"<\d+>\d+ \S+ ([\w-]+) ([\w-]+) - - (.*)")

CONTEXT_KEYS = ("lookup_key", "match_key", "subject_key", "owner_key", "scan_key", "subject_ref",
                "correlation_key", "matched_value")
PREFIX_SYSTEM = {
    "account_": "account_service", "search_": "search_service", "analytics_": "analytics_platform",
    "support_": "support_platform", "export_": "export_service", "data_flow_": "integration_service",
    "backup_": "backup_service", "audit_record_": "security_service", "tombstone_": "identity_service",
    "cache_": "cache_service", "marketing_": "marketing_platform", "email_delivery_": "email_delivery_service",
    "object_": "object_storage", "legal_hold_": "legal_service",
}


def system_for(resource_id: str) -> str | None:
    for prefix, system in PREFIX_SYSTEM.items():
        if resource_id.startswith(prefix):
            return system
    return None


def _unquote(value: str) -> str:
    if len(value) >= 2 and value[0] == value[-1] == '"':
        value = value[1:-1].replace('\\"', '"')
    return value


def parse_line(line: str) -> dict[str, Any] | None:
    match = _TS.match(line)
    if not match:
        return None
    ts, rest = match.groups()
    rest = rest.removeprefix("| ")  # pipe-delimited streams start with "| LEVEL | ..."
    fields: dict[str, Any] = {"ts": ts}
    if rest.startswith("{"):
        fields.update(json.loads(rest))
        return fields
    for pattern, names in ((_BRACKETED, ("level", "service", "trace_id", "event")),
                           (_PIPED, ("level", "service", "trace_id", "event"))):
        m = pattern.match(rest)
        if m:
            fields.update(zip(names, m.groups()[:4]))
            rest = m.group(5)
            break
    else:
        m = _SYSLOG.match(rest)
        if m:
            fields.update(service=m.group(1), trace_id=m.group(2))
            rest = m.group(3)
    for key, value in _KV.findall(rest):
        fields[key] = _unquote(value)
    message = fields.pop("message", None)
    if isinstance(message, str) and "=" in message:
        for key, value in _KV.findall(message):
            fields[key] = _unquote(value)
    if "requestId" in fields:
        fields["trace_id"] = fields.pop("requestId")
    if "function" in fields:
        fields["service"] = fields.pop("function")
    return fields


def _int(value: Any, default: int = 0) -> int:
    try:
        return int(str(value))
    except ValueError:
        return default


def interpret(event: str, f: dict[str, Any]) -> tuple[str, str | None, frozenset[str]] | None:
    """Map one log event to (status, category override, exposed fields); None if not a state fact."""
    if event == "profile_lookup_completed":
        found = _int(f.get("rows")) > 0 or str(f.get("http_status")) == "200"
        return (PRESENT if found else ABSENT), None, exposed_fields("USER_PROFILE", f)
    if event == "index_query_completed":
        return (PRESENT if str(f.get("result")).lower() == "hit" else ABSENT), None, exposed_fields("SEARCH_INDEX_ENTRY", f)
    if event in ("analytics_profile_read_completed", "analytics_profile_read"):
        exposed = set(exposed_fields("ANALYTICS_PROFILE", f))
        if _int(f.get("direct_identifiers")) > 0:
            exposed.add("direct_identifiers")
        return PRESENT, None, frozenset(exposed)
    if event == "analytics_identity_scan":
        return PRESENT, None, frozenset({"direct_identifiers"}) if _int(f.get("direct_identifiers")) > 0 else frozenset()
    if event == "audit_record_read_completed":
        return (PRESENT if _int(f.get("rows"), 1) > 0 else ABSENT), None, frozenset()
    if event == "connector_config_read_completed":
        return (ACTIVE if truthy(f.get("enabled")) else DISABLED), None, frozenset()
    if event in ("connector_heartbeat", "connector_config_loaded"):
        return (ACTIVE if truthy(f.get("enabled")) else DISABLED), None, frozenset()
    if event == "restore_policy_read_completed":
        if not truthy(f.get("archive_present", "true")):
            return ABSENT, None, frozenset()
        return (ACTIVE if truthy(f.get("restore_allowed")) else BLOCKED), None, frozenset()
    if event == "restore_candidate_evaluated":
        allowed = truthy(f.get("eligible")) and not truthy(f.get("deletion_block"))
        return (ACTIVE if allowed else BLOCKED), None, frozenset()
    if event == "restore_authorization_completed":
        return (BLOCKED if str(f.get("decision")).lower() in ("deny", "denied", "blocked") else ACTIVE), None, frozenset()
    if event == "support_ticket_read_completed":
        return PRESENT, None, exposed_fields("SUPPORT_MESSAGE", f)
    if event == "message_pii_scan":
        return PRESENT, None, frozenset({"message_pii"})
    if event == "attachment_pii_scan":
        return PRESENT, "SUPPORT_ATTACHMENT", frozenset({"attachment_pii"})
    if event == "message_read":
        text = f.get("message_text")
        return PRESENT, None, frozenset() if is_null(text) else exposed_fields("SUPPORT_MESSAGE", {"message_text": text})
    if event in ("export_download_check_completed", "export_metadata_read_completed"):
        return (PRESENT if truthy(f.get("available")) else ABSENT), None, exposed_fields("USER_EXPORT", f)
    if event == "contact_lookup_completed":
        return (PRESENT if _int(f.get("rows")) > 0 else ABSENT), "SECONDARY_IDENTIFIER", frozenset({"correlation_key"})
    if event == "contact_query_completed":
        return (PRESENT if _int(f.get("rows")) > 0 else ABSENT), "SECONDARY_IDENTIFIER", frozenset({"contact_record"})
    if event == "retained_order_loaded":  # legal hold record still held (rule_13 retains it)
        return PRESENT, "LEGAL_HOLD_RECORD", frozenset()
    if event == "deletion_marker_check":
        return (ABSENT if truthy(f.get("marker_found")) else PRESENT), None, frozenset({"no_deletion_marker"})
    return None


def parse_log(path: Path, evidence_id: str, captured_at: str) -> Iterator[Observation]:
    lines = [d for d in (parse_line(l) for l in path.read_text(encoding="utf-8").splitlines()) if d]
    context: dict[str, set[str]] = defaultdict(set)
    for d in lines:
        trace = d.get("trace_id")
        if trace:
            for key in CONTEXT_KEYS:
                if not is_null(d.get(key)):
                    context[trace] |= links_in(d[key])

    for n, d in enumerate(lines, 1):
        event = str(d.get("event", ""))
        resource_id = str(d.get("resource_id") or "")
        source = f"{path.name}#L{n}"
        if event == "record_lookup":
            obs = result_observation(evidence_id=evidence_id, captured_at=captured_at, observed_at=d["ts"],
                                     system_id=d.get("system") or system_for(resource_id) or "",
                                     resource_id=resource_id, record_type=d.get("record_type"),
                                     result=str(d.get("result", "")), subject=d.get("subject_reference"),
                                     source=source)
            if obs:
                yield obs
            continue
        if not resource_id:
            continue
        meaning = interpret(event, d)
        system_id = system_for(resource_id)
        if meaning is None or system_id is None:
            continue
        status, category, exposed = meaning
        own_links = set()
        for key, value in d.items():
            if key not in ("ts", "trace_id", "resource_id") and not is_null(value):
                own_links |= links_in(value)
        links = own_links | context.get(str(d.get("trace_id")), set())
        yield Observation(evidence_id=evidence_id, captured_at=captured_at, observed_at=d["ts"],
                          system_id=system_id, resource_id=resource_id, status=status,
                          category=category, links=frozenset(links), exposed=exposed, source=source)
