"""JSON evidence: snapshot bundles, service resource exports, lookup-result manifests, collections."""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Iterator

from ..models import ABSENT, Coverage, Observation
from ..normalize import iso, links_in
from .records import COLLECTIONS, SYSTEM_CATEGORY, record_observation, result_observation, truthy

# service_resource_export: system -> list name -> category
SERVICE_EXPORT_LISTS = {
    ("account_service", "profile_lookups"): "USER_PROFILE",
    ("analytics_platform", "profiles"): "ANALYTICS_PROFILE",
    ("backup_service", "restore_entries"): "BACKUP_ARCHIVE",
    ("export_service", "exports"): "USER_EXPORT",
    ("integration_service", "connectors"): "DATA_FLOW",
    ("search_service", "index_queries"): "SEARCH_INDEX_ENTRY",
    ("security_service", "audit_records"): "SECURITY_AUDIT_LOG",
    ("support_platform", "tickets"): "SUPPORT_MESSAGE",
}


def parse_json(path: Path, evidence_id: str, captured_at: str) -> Iterator[Observation | Coverage]:
    data = json.loads(path.read_text(encoding="utf-8"))
    if "snapshots" in data:
        yield from _snapshot_bundle(data, path, evidence_id, captured_at)
    elif "service_exports" in data:
        yield from _service_export(data, path, evidence_id, captured_at)
    elif data.get("records") and "record_type" in data["records"][0]:
        yield from _result_rows(data["records"], path, evidence_id, captured_at, "lookup")
    elif "collection" in data:
        system_id, category = COLLECTIONS.get(data["collection"], (None, None))
        if system_id:
            observed = iso(data.get("captured_at") or captured_at)
            for i, rec in enumerate(data.get("records", [])):
                obs = record_observation(evidence_id=evidence_id, captured_at=captured_at, observed_at=observed,
                                         system_id=system_id, category=category, record=rec,
                                         source=f"{path.name}#records[{i}]")
                if obs:
                    yield obs


def _result_rows(rows: list[dict[str, Any]], path: Path, evidence_id: str, captured_at: str,
                 label: str) -> Iterator[Observation]:
    for i, r in enumerate(rows):
        obs = result_observation(
            evidence_id=evidence_id, captured_at=captured_at,
            observed_at=iso(r.get("recorded_at") or captured_at), system_id=r["system"],
            resource_id=r["resource_id"], record_type=r.get("record_type"), result=r["result"],
            subject=r.get("subject_reference") or r.get("lookup_value"), source=f"{path.name}#{label}[{i}]")
        if obs:
            yield obs


def _snapshot_bundle(data: dict, path: Path, evidence_id: str, captured_at: str) -> Iterator[Observation | Coverage]:
    for s_idx, snap in enumerate(data["snapshots"]):
        collection = snap.get("collection", "")
        observed = iso(snap.get("captured_at") or captured_at)
        if collection == "operational_record_history":
            yield from _result_rows(snap["records"], path, evidence_id, captured_at, f"snapshots[{s_idx}]")
            continue
        system_id, category = COLLECTIONS.get(collection, (snap.get("data_store"), None))
        present = set()
        for i, rec in enumerate(snap.get("records", [])):
            obs = record_observation(evidence_id=evidence_id, captured_at=captured_at, observed_at=observed,
                                     system_id=system_id, category=category, record=rec,
                                     source=f"{path.name}#snapshots[{s_idx}].records[{i}]")
            if obs:
                present.add(obs.resource_id)
                yield obs
        yield Coverage(evidence_id=evidence_id, captured_at=captured_at, observed_at=observed,
                       system_id=system_id, present=frozenset(present), source=f"{path.name}#snapshots[{s_idx}]")


def _service_export(data: dict, path: Path, evidence_id: str, captured_at: str) -> Iterator[Observation]:
    for system_id, lists in data["service_exports"].items():
        for list_name, items in lists.items():
            category = SERVICE_EXPORT_LISTS.get((system_id, list_name), SYSTEM_CATEGORY.get(system_id))
            for i, item in enumerate(items):
                source = f"{path.name}#{system_id}.{list_name}[{i}]"
                observed = iso(item.get("observed_at") or captured_at)
                yield from _service_export_item(system_id, category, item, evidence_id, captured_at, observed, source)


def _service_export_item(system_id: str, category: str | None, item: dict, evidence_id: str,
                         captured_at: str, observed: str, source: str) -> Iterator[Observation]:
    if "profile" in item:  # account lookup: 404 means absent
        profile = item.get("profile")
        if item.get("status_code") == 404 or profile is None:
            yield Observation(evidence_id=evidence_id, captured_at=captured_at, observed_at=observed,
                              system_id=system_id, resource_id=item["resource_id"], status=ABSENT,
                              category=category, links=frozenset(), exposed=frozenset(), source=source)
        else:
            obs = record_observation(evidence_id=evidence_id, captured_at=captured_at, observed_at=observed,
                                     system_id=system_id, category=category,
                                     record={"resource_id": item["resource_id"], **profile}, source=source)
            if obs:
                yield obs
        return
    if "hits" in item:  # search query: documents returned are present; a query with no hits is absent
        query_links = links_in(item.get("query"))
        docs = item["hits"].get("documents") or []
        for doc in docs:
            obs = record_observation(evidence_id=evidence_id, captured_at=captured_at, observed_at=observed,
                                     system_id=system_id, category=category, record=doc, source=source,
                                     extra_links=query_links)
            if obs:
                yield obs
        if not docs and item.get("resource_id"):
            yield Observation(evidence_id=evidence_id, captured_at=captured_at, observed_at=observed,
                              system_id=system_id, resource_id=item["resource_id"], status=ABSENT,
                              category=category, links=frozenset(query_links), exposed=frozenset(), source=source)
        return
    record = dict(item)
    if category == "USER_EXPORT" and "available" in record and not truthy(record["available"]):
        yield Observation(evidence_id=evidence_id, captured_at=captured_at, observed_at=observed,
                          system_id=system_id, resource_id=record["resource_id"], status=ABSENT,
                          category=category, links=frozenset(links_in(record)), exposed=frozenset(), source=source)
        return
    obs = record_observation(evidence_id=evidence_id, captured_at=captured_at, observed_at=observed,
                             system_id=system_id, category=category, record=record, source=source)
    if obs:
        yield obs
