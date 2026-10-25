"""Core records shared by the fact layer, the planner and the agent."""
from __future__ import annotations

from dataclasses import dataclass, field

# Normalized record states. "Cleaned" (redacted/anonymized) is not a state of its own: it is a
# PRESENT record whose `exposed` set is empty.
PRESENT = "PRESENT"
ABSENT = "ABSENT"
ACTIVE = "ACTIVE"        # data flow enabled, or backup restore allowed
DISABLED = "DISABLED"    # data flow switched off
BLOCKED = "BLOCKED"      # backup restore blocked


@dataclass(frozen=True, slots=True)
class Observation:
    """One fact about one resource, taken from one piece of evidence."""

    evidence_id: str            # file_id, activity_id or audit_id
    captured_at: str            # when the evidence was captured (ISO-8601 Z); the audit cutoff applies here
    observed_at: str            # when the fact itself was true (row/line/snapshot time)
    system_id: str
    resource_id: str
    status: str                 # PRESENT | ABSENT | ACTIVE | DISABLED | BLOCKED
    category: str | None        # data category from deletion_rules.csv, when the source states or implies it
    links: frozenset[str]       # typed identifiers tying the record to a person: email:, hash:, user:, phone:
    exposed: frozenset[str]     # direct-identifier fields still populated on the record
    source: str                 # file path plus locator, for humans and the agent
    explicit: bool = True       # False when absence is inferred from a covering snapshot


@dataclass(frozen=True, slots=True)
class Coverage:
    """A full snapshot of one collection: resources missing from it were absent at observed_at."""

    evidence_id: str
    captured_at: str
    observed_at: str
    system_id: str
    present: frozenset[str]
    source: str


@dataclass(frozen=True, slots=True)
class ResourceLink:
    """A cross-system relation stated by evidence, e.g. a restore that repopulated a search entry."""

    evidence_id: str
    captured_at: str
    kind: str                   # RESTORED_INTO | REPOPULATED_BY_FLOW | SOURCE_OF | IDENTITY_LINK | ALIAS | SOLE_OWNER
    from_resource: str
    to_resource: str
    links: frozenset[str] = field(default_factory=frozenset)
