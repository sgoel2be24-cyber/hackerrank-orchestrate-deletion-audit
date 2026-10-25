"""Deletion requests as read from deletion_requests.csv / sample_deletion_requests.csv."""
from __future__ import annotations

import csv
from dataclasses import dataclass
from pathlib import Path

from .normalize import iso

# Both request files share one activity stream, so every run links and assigns runs over both.
REQUEST_FILES = ("sample_deletion_requests.csv", "deletion_requests.csv")


@dataclass(frozen=True)
class Request:
    case_id: str
    email: str
    requested_at: str
    reported_status: str
    reported_at: str
    audit_at: str
    request_text: str


def request_files(dataset_dir: Path) -> list[Path]:
    return [dataset_dir / name for name in REQUEST_FILES if (dataset_dir / name).exists()]


def load_requests(path: Path) -> list[Request]:
    with path.open(encoding="utf-8") as f:
        return [Request(r["case_id"], r["email"], iso(r["requested_at"]), r["reported_status"],
                        iso(r["reported_at"]), iso(r["audit_at"]), r["request_text"]) for r in csv.DictReader(f)]
