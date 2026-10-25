"""Scoring of predicted rows against gold rows: case, step, field and sequence accuracy."""
from __future__ import annotations

import json
from collections import Counter
from dataclasses import dataclass, field

STEP_FIELDS = ("phase", "operation", "system_id", "resource_id", "state", "evidence_id")


def _tuple(step: dict) -> tuple:
    return tuple(step.get(k, "") for k in STEP_FIELDS)


@dataclass
class CaseDiff:
    case_id: str
    gold_status: str
    pred_status: str
    missing: list[tuple] = field(default_factory=list)   # gold steps not predicted
    extra: list[tuple] = field(default_factory=list)     # predicted steps not in gold
    sequence_exact: bool = False


@dataclass
class Scores:
    cases: int = 0
    status_correct: int = 0
    sequence_exact: int = 0
    gold_steps: int = 0
    pred_steps: int = 0
    matched_steps: int = 0
    field_hits: Counter = field(default_factory=Counter)
    resource_hits: int = 0
    gold_resources: int = 0
    diffs: list[CaseDiff] = field(default_factory=list)

    def summary(self) -> dict[str, float]:
        p = self.matched_steps / self.pred_steps if self.pred_steps else 0.0
        r = self.matched_steps / self.gold_steps if self.gold_steps else 0.0
        out = {
            "case_status_accuracy": self.status_correct / self.cases if self.cases else 0.0,
            "step_precision": p,
            "step_recall": r,
            "step_f1": 2 * p * r / (p + r) if p + r else 0.0,
            "sequence_accuracy": self.sequence_exact / self.cases if self.cases else 0.0,
            "resource_recall": self.resource_hits / self.gold_resources if self.gold_resources else 0.0,
        }
        for f in ("operation", "state", "evidence_id", "step_no"):
            out[f"field_accuracy_{f}"] = self.field_hits[f] / self.gold_steps if self.gold_steps else 0.0
        return out


def score(gold_rows: dict[str, dict], pred_rows: dict[str, dict]) -> Scores:
    s = Scores()
    for cid, gold in gold_rows.items():
        pred = pred_rows.get(cid, {"deletion_status": "<missing>", "steps_json": "[]"})
        g_steps = json.loads(gold["steps_json"])
        p_steps = json.loads(pred["steps_json"] or "[]")
        s.cases += 1
        s.status_correct += gold["deletion_status"] == pred["deletion_status"]
        g_t, p_t = Counter(map(_tuple, g_steps)), Counter(map(_tuple, p_steps))
        matched = sum((g_t & p_t).values())
        s.gold_steps += len(g_steps)
        s.pred_steps += len(p_steps)
        s.matched_steps += matched
        exact = gold["deletion_status"] == pred["deletion_status"] and \
            [(_tuple(x), x.get("step_no")) for x in g_steps] == [(_tuple(x), x.get("step_no")) for x in p_steps]
        s.sequence_exact += exact

        # Field-level: align each gold step to the prediction for the same (phase, system, resource).
        by_slot = {(x["phase"], x["system_id"], x["resource_id"]): x for x in p_steps}
        for x in g_steps:
            y = by_slot.get((x["phase"], x["system_id"], x["resource_id"]))
            if y is None:
                continue
            for f in ("operation", "state", "evidence_id", "step_no"):
                s.field_hits[f] += x.get(f) == y.get(f)
        g_res = {(x["system_id"], x["resource_id"]) for x in g_steps}
        p_res = {(x["system_id"], x["resource_id"]) for x in p_steps}
        s.gold_resources += len(g_res)
        s.resource_hits += len(g_res & p_res)

        if not exact:
            s.diffs.append(CaseDiff(cid, gold["deletion_status"], pred["deletion_status"],
                                    sorted((g_t - p_t).elements()), sorted((p_t - g_t).elements()), exact))
    return s
