"""SQLite-compatible snapshot exports: primary databases, replicas, inventories.

Each table is one copy of the data. A resource present in any copy (e.g. only in a lagging
read replica) is still present; each table also yields a Coverage for its system.
"""
from __future__ import annotations

import json
import sqlite3
from collections import defaultdict
from pathlib import Path
from typing import Iterator

from ..models import Coverage, Observation, ResourceLink
from ..normalize import iso
from .records import COLLECTIONS, record_observation


def _rows(con: sqlite3.Connection, table: str) -> Iterator[dict]:
    cur = con.execute(f'SELECT * FROM "{table}"')
    cols = [c[0] for c in cur.description]
    for row in cur:
        yield dict(zip(cols, row))


def parse_sql(path: Path, evidence_id: str, captured_at: str) -> Iterator[Observation | Coverage | ResourceLink]:
    con = sqlite3.connect(":memory:")
    con.executescript(path.read_text(encoding="utf-8"))
    tables = [r[0] for r in con.execute("SELECT name FROM sqlite_master WHERE type='table'")]
    scope = {r["origin_system"]: iso(r["captured_at"]) for r in _rows(con, "snapshot_scope")} \
        if "snapshot_scope" in tables else {}
    present: dict[str, set[str]] = defaultdict(set)
    seen_systems: set[str] = set()

    for table in tables:
        if table == "snapshot_scope":
            continue
        for row in _rows(con, table):
            if "record_json" in row:  # generic replica table: one JSON document per row
                record = json.loads(row["record_json"])
                system_id = row["origin_system"]
                category = COLLECTIONS.get(row["collection_name"], (system_id, None))[1]
            elif table in COLLECTIONS:
                record = dict(row)
                system_id, category = COLLECTIONS[table]
                if "user_id" in record and "customer_reference" not in record:
                    record["customer_reference"] = record.pop("user_id")
            else:
                continue
            observed = scope.get(system_id, captured_at)
            obs = record_observation(evidence_id=evidence_id, captured_at=captured_at,
                                     observed_at=observed, system_id=system_id, category=category,
                                     record=record, source=f"{path.name}#{table}")
            if obs:
                present[system_id].add(obs.resource_id)
                seen_systems.add(system_id)
                yield obs
                source_id = record.get("source_resource_id")
                if source_id:  # a search document names the account it was indexed from
                    yield ResourceLink(evidence_id, captured_at, "SOURCE_OF", obs.resource_id, str(source_id))
        if table in COLLECTIONS:
            seen_systems.add(COLLECTIONS[table][0])

    # a declared snapshot_scope bounds what the snapshot can prove absent; empty tables outside it prove nothing
    for system_id in set(scope) or seen_systems:
        yield Coverage(evidence_id=evidence_id, captured_at=captured_at,
                       observed_at=scope.get(system_id, captured_at), system_id=system_id,
                       present=frozenset(present[system_id]), source=path.name)
