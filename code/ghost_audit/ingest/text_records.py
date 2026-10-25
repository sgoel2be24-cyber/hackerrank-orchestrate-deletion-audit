"""Plain-text shift handovers: '- <ts> | <system> | <resource> | <CATEGORY> | <RESULT> | <subject>'."""
from __future__ import annotations

import re
from pathlib import Path
from typing import Iterator

from ..models import Observation
from ..normalize import iso
from .records import result_observation

_ROW = re.compile(r"^\s*-\s*(\S+)\s*\|\s*(\w+)\s*\|\s*([\w-]+)\s*\|\s*(\w+)\s*\|\s*(\w+)\s*\|\s*(.*?)\s*$")


def parse_text(path: Path, evidence_id: str, captured_at: str) -> Iterator[Observation]:
    for n, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
        m = _ROW.match(line)
        if not m:
            continue
        ts, system_id, resource_id, category, result, subject = m.groups()
        obs = result_observation(evidence_id=evidence_id, captured_at=captured_at, observed_at=iso(ts),
                                 system_id=system_id, resource_id=resource_id, record_type=category,
                                 result=result, subject=subject, source=f"{path.name}#L{n}")
        if obs:
            yield obs
