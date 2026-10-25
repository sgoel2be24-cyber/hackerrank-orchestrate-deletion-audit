"""The output contract: allowed operations, canonical step order, serialization and validation.
Everything here is deterministic; no model ever decides ordering or numbering."""
from __future__ import annotations

import csv
import json
from dataclasses import asdict, dataclass
from pathlib import Path

# (phase, operation, state) in the order of the problem statement's table; the order is significant.
OPERATIONS: list[tuple[str, str, str]] = [
    ("FINDING", "REPORT_REMAINING_RECORD", "PRESENT"),
    ("FINDING", "REPORT_EXPOSED_PII", "PRESENT"),
    ("FINDING", "REPORT_ACTIVE_DATA_FLOW", "ACTIVE"),
    ("FINDING", "REPORT_RESTORE_RISK", "ACTIVE"),
    ("REMEDIATION", "DISABLE_DATA_FLOW", "DISABLED"),
    ("REMEDIATION", "BLOCK_RESTORE", "BLOCKED"),
    ("REMEDIATION", "DELETE_RECORD", "ABSENT"),
    ("REMEDIATION", "REDACT_RECORD", "REDACTED"),
    ("REMEDIATION", "ANONYMIZE_RECORD", "ANONYMIZED"),
    ("VERIFICATION", "VERIFY_RECORD_ABSENT", "ABSENT"),
    ("VERIFICATION", "VERIFY_RECORD_PRESENT", "PRESENT"),
    ("VERIFICATION", "VERIFY_RECORD_REDACTED", "REDACTED"),
    ("VERIFICATION", "VERIFY_RECORD_ANONYMIZED", "ANONYMIZED"),
    ("VERIFICATION", "VERIFY_DATA_FLOW_DISABLED", "DISABLED"),
    ("VERIFICATION", "VERIFY_RESTORE_BLOCKED", "BLOCKED"),
]
OP_RANK = {op: i for i, (_, op, _) in enumerate(OPERATIONS)}
OP_PHASE = {op: phase for phase, op, _ in OPERATIONS}
OP_STATE = {op: state for _, op, state in OPERATIONS}
STATUSES = ("COMPLETE", "INCOMPLETE", "NOT_APPLICABLE")
HEADER = ["case_id", "deletion_status", "steps_json"]


@dataclass(frozen=True, slots=True)
class Step:
    operation: str
    system_id: str
    resource_id: str
    evidence_id: str = ""

    @property
    def phase(self) -> str:
        return OP_PHASE[self.operation]

    @property
    def state(self) -> str:
        return OP_STATE[self.operation]


def order_steps(steps: list[Step]) -> list[Step]:
    """Phase, then operation-table order, then system_id, then resource_id; duplicates removed."""
    unique = {(s.operation, s.system_id, s.resource_id): s for s in steps}
    return sorted(unique.values(), key=lambda s: (OP_RANK[s.operation], s.system_id, s.resource_id))


def serialize(steps: list[Step]) -> str:
    rows = [{"step_no": i, "phase": s.phase, "system_id": s.system_id, "resource_id": s.resource_id,
             "operation": s.operation, "state": s.state, "evidence_id": s.evidence_id}
            for i, s in enumerate(order_steps(steps), 1)]
    return json.dumps(rows, separators=(",", ":"), ensure_ascii=False)


@dataclass
class CaseAnswer:
    case_id: str
    deletion_status: str
    steps: list[Step]

    def row(self) -> dict[str, str]:
        return {"case_id": self.case_id, "deletion_status": self.deletion_status,
                "steps_json": "[]" if self.deletion_status == "NOT_APPLICABLE" else serialize(self.steps)}


def case_sort_key(case_id: str) -> tuple[int, str]:
    tail = case_id.rsplit("_", 1)[-1]
    return (int(tail), case_id) if tail.isdigit() else (10**9, case_id)


def write_output(answers: list[CaseAnswer], path: Path) -> None:
    with path.open("w", encoding="utf-8", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=HEADER)
        writer.writeheader()
        for answer in sorted(answers, key=lambda a: case_sort_key(a.case_id)):
            writer.writerow(answer.row())


def validate_output(path: Path, expected_case_ids: list[str], valid_evidence_ids: set[str]) -> list[str]:
    """Contract violations in an output file; an empty list means the file is submittable."""
    problems: list[str] = []
    with path.open(encoding="utf-8", newline="") as f:
        reader = csv.reader(f)
        header = next(reader, [])
        rows = list(reader)
    if header != HEADER:
        problems.append(f"header is {header}, expected {HEADER}")
    ids = [r[0] for r in rows if r]
    if ids != sorted(expected_case_ids, key=case_sort_key):
        problems.append(f"rows are not exactly the {len(expected_case_ids)} expected case_ids in sorted order "
                        f"(got {len(ids)})")
    for r in rows:
        problems.extend(_row_problems(r, valid_evidence_ids))
    return problems


STEP_FIELDS = {"step_no", "phase", "system_id", "resource_id", "operation", "state", "evidence_id"}


def _row_problems(row: list[str], valid_evidence_ids: set[str]) -> list[str]:
    """Status, JSON shape and canonical order of one output row; each step is checked by _step_problems."""
    if len(row) != 3:
        return [f"{row[:1]}: expected 3 columns"]
    cid, status, raw = row
    problems = [] if status in STATUSES else [f"{cid}: bad deletion_status {status!r}"]
    try:
        steps = json.loads(raw)
    except json.JSONDecodeError:
        return problems + [f"{cid}: steps_json is not valid JSON"]
    if not isinstance(steps, list):
        return problems + [f"{cid}: steps_json is not an array"]
    if status == "NOT_APPLICABLE" and steps:
        problems.append(f"{cid}: NOT_APPLICABLE must have []")
    if status != "NOT_APPLICABLE" and not steps:
        problems.append(f"{cid}: {status} with no steps")
    keys = [(OP_RANK.get(s.get("operation"), -1), s.get("system_id", ""), s.get("resource_id", "")) for s in steps]
    if keys != sorted(keys):
        problems.append(f"{cid}: steps are not in canonical order")
    for i, s in enumerate(steps, 1):
        problems.extend(f"{cid} step {i}: {p}" for p in _step_problems(s, i, status, valid_evidence_ids))
    return problems


def _step_problems(s: dict, i: int, status: str, valid_evidence_ids: set[str]) -> list[str]:
    """Field set, numbering, phase/operation/state triple and evidence rule of one step."""
    problems = []
    op = s.get("operation")
    if set(s) != STEP_FIELDS:
        problems.append(f"wrong field set {sorted(s)}")
    if s.get("step_no") != i:
        problems.append(f"step_no {s.get('step_no')} is not consecutive")
    if op not in OP_RANK or s.get("phase") != OP_PHASE.get(op) or s.get("state") != OP_STATE.get(op):
        problems.append(f"invalid phase/operation/state {s.get('phase')}/{op}/{s.get('state')}")
    ev = s.get("evidence_id", "")
    future = status == "INCOMPLETE" and s.get("phase") in ("REMEDIATION", "VERIFICATION")
    if future and ev != "":
        problems.append("future step must have empty evidence_id")
    if not future and status != "NOT_APPLICABLE" and ev not in valid_evidence_ids:
        problems.append(f"evidence_id {ev!r} is not a known file/activity/audit id")
    if status == "COMPLETE" and s.get("phase") != "VERIFICATION":
        problems.append("COMPLETE cases contain verification steps only")
    return problems


def steps_from_json(raw: str) -> list[dict]:
    return json.loads(raw) if raw else []


def as_dicts(steps: list[Step]) -> list[dict]:
    return [asdict(s) for s in steps]
