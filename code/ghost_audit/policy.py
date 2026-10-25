"""deletion_rules.csv as code: the required treatment for each data category."""
from __future__ import annotations

import csv
from dataclasses import dataclass
from pathlib import Path

from .config import DATASET_DIR

DELETE, REDACT, ANONYMIZE, RETAIN = "DELETE", "REDACT", "ANONYMIZE", "RETAIN"
# Process categories that are not rows in deletion_rules.csv but are governed by the definition of
# completeness: no active sync/import/restore path may be able to recreate the data.
DATA_FLOW = "DATA_FLOW"


@dataclass(frozen=True)
class Rule:
    rule_id: str
    category: str
    condition: str
    action: str


def load_rules(path: Path = DATASET_DIR / "deletion_rules.csv") -> dict[str, Rule]:
    with path.open(encoding="utf-8") as f:
        return {r["data_category"]: Rule(r["rule_id"], r["data_category"], r["condition"], r["required_action"])
                for r in csv.DictReader(f)}


class Policy:
    def __init__(self, rules: dict[str, Rule] | None = None) -> None:
        self.rules = rules or load_rules()

    def action(self, category: str) -> str:
        """Required action for a category. Backups are retained but must have restore blocked;
        data flows must be disabled; unknown categories are treated as personal data to delete."""
        if category == DATA_FLOW:
            return DATA_FLOW
        rule = self.rules.get(category)
        return rule.action if rule else DELETE

    def rule_id(self, category: str) -> str | None:
        rule = self.rules.get(category)
        return rule.rule_id if rule else None
