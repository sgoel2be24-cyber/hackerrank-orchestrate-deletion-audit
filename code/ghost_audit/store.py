"""FactStore: every observation from every evidence source, indexed by resource and by identifier."""
from __future__ import annotations

import csv
from collections import defaultdict
from dataclasses import dataclass
from pathlib import Path
from typing import Iterable

from .config import DATASET_DIR
from .ingest.activity import ActivityRow, activity_facts, load_activity
from .ingest.json_records import parse_json
from .ingest.logs import parse_log
from .ingest.sql_snapshots import parse_sql
from .ingest.text_records import parse_text
from .models import ABSENT, Coverage, Observation, ResourceLink
from .normalize import iso

PARSERS = {".sql": parse_sql, ".json": parse_json, ".log": parse_log, ".txt": parse_text}


@dataclass(frozen=True, slots=True)
class EvidenceFile:
    file_id: str
    path: Path
    origin: str
    captured_at: str


class FactStore:
    def __init__(self) -> None:
        self.files: dict[str, EvidenceFile] = {}
        self.observations: dict[str, list[Observation]] = defaultdict(list)   # resource_id -> obs
        self.coverage: dict[str, list[Coverage]] = defaultdict(list)          # system_id -> snapshots
        self.resource_links: list[ResourceLink] = []
        self.by_link: dict[str, set[str]] = defaultdict(set)                   # link -> resource_ids
        self.aliases: dict[str, str] = {}                                      # file name/reference -> resource_id
        self.category_hints: dict[str, str] = {}                               # resource_id -> data category
        self.activity: list[ActivityRow] = []
        self.activity_by_id: dict[str, ActivityRow] = {}
        self.activity_by_resource: dict[str, list[ActivityRow]] = defaultdict(list)
        self.activity_time: dict[str, str] = {}
        self.unparsed: list[str] = []

    def evidence_time(self, evidence_id: str) -> str | None:
        """Capture time of a file_id or event time of an activity_id."""
        if evidence_id in self.files:
            return self.files[evidence_id].captured_at
        return self.activity_time.get(evidence_id)

    # ------------------------------------------------------------------ build
    @classmethod
    def build(cls, dataset_dir: Path = DATASET_DIR, extra: Iterable[Observation] = ()) -> "FactStore":
        store = cls()
        with (dataset_dir / "evidence_files.csv").open(encoding="utf-8") as f:
            for row in csv.DictReader(f):
                ef = EvidenceFile(row["file_id"], dataset_dir / row["file_path"], row["origin"], iso(row["captured_at"]))
                store.files[ef.file_id] = ef
                parser = PARSERS.get(ef.path.suffix)
                if parser is None:
                    store.unparsed.append(ef.file_id)
                    continue
                for fact in parser(ef.path, ef.file_id, ef.captured_at):
                    store._add(fact)
        store.activity = load_activity(dataset_dir / "system_activity.csv")
        store.activity_by_id = {a.activity_id: a for a in store.activity}
        for a in store.activity:
            store.activity_by_resource[a.resource_id].append(a)
        store.activity_time = {a.activity_id: a.event_time for a in store.activity}
        for fact in activity_facts(store.activity):
            store._add(fact)
        for obs in extra:
            store._add(obs)
        return store

    def add_facts(self, facts: Iterable[Observation | Coverage | ResourceLink]) -> None:
        for fact in facts:
            self._add(fact)

    def _add(self, fact: Observation | Coverage | ResourceLink) -> None:
        if isinstance(fact, Observation):
            self.observations[fact.resource_id].append(fact)
            for link in fact.links:
                self.by_link[link].add(fact.resource_id)
        elif isinstance(fact, Coverage):
            self.coverage[fact.system_id].append(fact)
        elif fact.kind == "ALIAS":
            self.aliases[fact.from_resource.strip().lower()] = fact.to_resource
        elif fact.kind == "SOLE_OWNER":
            self.category_hints[fact.to_resource] = "SUPPORT_ATTACHMENT"
        else:
            self.resource_links.append(fact)
            for link in fact.links:
                self.by_link[link].add(fact.to_resource)

    # ------------------------------------------------------------------ queries
    def linked_resources(self, links: frozenset[str], as_of: str) -> dict[str, set[str]]:
        """resource_id -> evidence ids that tie it to the subject, using evidence captured by as_of.
        Resources recreated from a linked resource (restore, connector sync) are linked transitively."""
        found: dict[str, set[str]] = defaultdict(set)
        for link in links:
            for rid in self.by_link.get(link, ()):
                for obs in self.observations.get(rid, ()):
                    if obs.captured_at <= as_of and link in obs.links:
                        found[rid].add(obs.evidence_id)
        for rl in self.resource_links:
            if rl.captured_at <= as_of and rl.kind == "IDENTITY_LINK" and rl.links & links:
                found[rl.to_resource].add(rl.evidence_id)
        changed = True
        while changed:
            changed = False
            for rl in self.resource_links:
                if rl.captured_at <= as_of and rl.kind in ("RESTORED_INTO", "REPOPULATED_BY_FLOW", "SOURCE_OF") \
                        and rl.from_resource in found \
                        and rl.to_resource not in found:
                    found[rl.to_resource].add(rl.evidence_id)
                    changed = True
        return found

    def history(self, resource_id: str, as_of: str, system_id: str | None = None) -> list[Observation]:
        """Explicit observations plus absences implied by covering snapshots, oldest first."""
        explicit = [o for o in self.observations.get(resource_id, ()) if o.captured_at <= as_of]
        system_id = system_id or (explicit[0].system_id if explicit else None)
        implied = []
        if system_id:
            for cov in self.coverage.get(system_id, ()):
                if cov.captured_at <= as_of and resource_id not in cov.present:
                    implied.append(Observation(
                        evidence_id=cov.evidence_id, captured_at=cov.captured_at, observed_at=cov.observed_at,
                        system_id=system_id, resource_id=resource_id, status=ABSENT, category=None,
                        links=frozenset(), exposed=frozenset(), source=cov.source + " (not in snapshot)",
                        explicit=False))
        return sorted(explicit + implied, key=lambda o: (o.observed_at, o.captured_at, o.explicit))
