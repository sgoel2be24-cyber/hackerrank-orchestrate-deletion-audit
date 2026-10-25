"""system_activity.csv: the global operational stream.

Workflow results (SUCCESS/FAILED/PARTIAL) are claims and never establish state on their own. Only
verification-style events and recreation events are turned into facts:
  CHECK_DATA_FLOW       "remains enabled"            -> data flow ACTIVE
  CHECK_RESTORE_ACCESS  "can still be restored"      -> backup ACTIVE (restore risk)
  RESTORE_BACKUP        "repopulated downstream X"   -> X PRESENT, linked to the backup
  SYNC_RECORD           "Active connector repopulated downstream X" -> X PRESENT, flow ACTIVE
  LINK_RESOURCE_IDENTITY                             -> identity links for the resource
  CLASSIFY_REQUEST      non-deletion classification  -> recorded for intent cross-checks
"""
from __future__ import annotations

import csv
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Iterator

from ..models import ACTIVE, PRESENT, Observation, ResourceLink
from ..normalize import RESOURCE_RE, iso, links_in
from .logs import system_for

_ALIAS = re.compile(r"\b[\w-]+_\d+ \(([^)]+)\)")

@dataclass(frozen=True, slots=True)
class ActivityRow:
    activity_id: str
    event_time: str
    event_type: str
    source_system: str
    target_system: str
    resource_id: str
    reported_result: str
    details: str


def load_activity(path: Path) -> list[ActivityRow]:
    with path.open(encoding="utf-8") as f:
        return [ActivityRow(**{**row, "event_time": iso(row["event_time"])}) for row in csv.DictReader(f)]


def activity_facts(rows: list[ActivityRow]) -> Iterator[Observation | ResourceLink]:
    for a in rows:
        mentioned = [r for r in RESOURCE_RE.findall(a.details) if r != a.resource_id]
        if a.event_type == "CHECK_DATA_FLOW" and "remains enabled" in a.details:
            yield _obs(a, a.resource_id, ACTIVE)
        elif a.event_type == "CHECK_RESTORE_ACCESS" and "can still be restored" in a.details:
            yield _obs(a, a.resource_id, ACTIVE)
        elif a.event_type == "RESTORE_BACKUP" and "repopulated" in a.details:
            for target in mentioned:
                yield _obs(a, target, PRESENT)
                yield ResourceLink(a.activity_id, a.event_time, "RESTORED_INTO", a.resource_id, target)
        elif a.event_type == "SYNC_RECORD" and "Active connector repopulated" in a.details:
            yield _obs(a, a.resource_id, ACTIVE)
            for target in mentioned:
                yield _obs(a, target, PRESENT)
                yield ResourceLink(a.activity_id, a.event_time, "REPOPULATED_BY_FLOW", a.resource_id, target)
        elif a.event_type == "LINK_RESOURCE_IDENTITY":
            links = frozenset(links_in(a.details))
            yield ResourceLink(a.activity_id, a.event_time, "IDENTITY_LINK", a.resource_id, a.resource_id, links)
            alias = _ALIAS.search(a.details)  # "object_19 (delivery_confirmation_19.pdf)" -> file name alias
            if alias and alias.group(1) != a.resource_id:
                yield ResourceLink(a.activity_id, a.event_time, "ALIAS", alias.group(1), a.resource_id)
            if "belongs only to" in a.details:  # rule_06: attachment owned solely by the subject
                yield ResourceLink(a.activity_id, a.event_time, "SOLE_OWNER", a.resource_id, a.resource_id, links)


def _obs(a: ActivityRow, resource_id: str, status: str) -> Observation:
    system_id = system_for(resource_id) or a.target_system
    return Observation(evidence_id=a.activity_id, captured_at=a.event_time, observed_at=a.event_time,
                       system_id=system_id, resource_id=resource_id, status=status, category=None,
                       links=frozenset(), exposed=frozenset(), source=f"system_activity.csv#{a.activity_id}")
