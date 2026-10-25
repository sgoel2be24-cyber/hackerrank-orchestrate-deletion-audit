"""Agent-model bake-off for the ownership investigator.

Each shortlisted model investigates the same ambiguous cases with the same tools, prompt and verifier:
  * the ambiguous sample cases, scored against sample_output.csv;
  * a fixed slice of ambiguous test cases (no gold): only verifier outcomes are measured.
The quantity that must stay at zero is a wrong choice that the verifier accepts.

    python code/evaluation/model_selection/agent_bakeoff.py [n_test_cases]
"""
from __future__ import annotations

import csv
import json
import logging
import sys
from collections import Counter
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from ghost_audit.agent.orchestrate import resolve_ambiguous_ownership  # noqa: E402
from ghost_audit.config import DATASET_DIR, PRICING  # noqa: E402
from ghost_audit.identity import IdentityIndex  # noqa: E402
from ghost_audit.llm import LEDGER, FireworksClient  # noqa: E402
from ghost_audit.linking import assign_all_runs, index_cases  # noqa: E402
from ghost_audit.pipeline import ambiguous_views, build_store, load_requests  # noqa: E402

SHORTLIST = ["glm-5p3-flash", "glm-5p3", "deepseek-v4p1-flash", "kimi-k3"]


def main(n_test: int = 20) -> None:
    logging.disable(logging.WARNING)
    client = FireworksClient()
    store = build_store(client)
    identities = IdentityIndex(DATASET_DIR / "user_identities.csv", DATASET_DIR / "user_audit_log.csv")
    cases = index_cases(store, identities, DATASET_DIR, {})
    runs = assign_all_runs(store, cases)
    samples = load_requests(DATASET_DIR / "sample_deletion_requests.csv")
    tests = load_requests(DATASET_DIR / "deletion_requests.csv")
    views = ambiguous_views(cases, samples, runs) + ambiguous_views(cases, tests, runs)[:n_test]
    with (DATASET_DIR / "sample_output.csv").open(encoding="utf-8") as f:
        gold = {r["case_id"]: next((s["resource_id"] for s in json.loads(r["steps_json"])
                                    if s["system_id"] == "account_service"), None) for r in csv.DictReader(f)}

    print(f"{len(views)} ambiguous cases ({sum(v.case_id in gold for v in views)} samples with gold)\n")
    print(f"{'model':<22} {'gold right':>10} {'gold wrong':>10} {'verified':>9} {'rejected':>9} {'abstain':>8} "
          f"{'cap/err':>8} {'calls/case':>10} {'cost $':>8}")
    for model in SHORTLIST:
        start = len(LEDGER.records)
        outcomes = resolve_ambiguous_ownership(client, store, identities, runs, views, tiers=[model])
        c = Counter()
        for o in outcomes:
            d = o.result.decision
            if o.verdict.accepted:
                c["verified"] += 1
                if o.case_id in gold:
                    c["right" if d.account_id == gold[o.case_id] else "wrong"] += 1
            elif d is None:
                c["cap_or_error"] += 1
            elif d.decision == "abstain":
                c["abstain"] += 1
            else:
                c["rejected"] += 1
        recs = [r for r in LEDGER.records[start:] if r.purpose == "agent_ownership"]
        pin, pout = PRICING.get(model, (0, 0))
        cost = sum(r.input_tokens * pin + r.output_tokens * pout for r in recs) / 1e6
        calls = sum(o.result.tool_calls for o in outcomes) / max(len(outcomes), 1)
        print(f"{model:<22} {c['right']:>10} {c['wrong']:>10} {c['verified']:>9} {c['rejected']:>9} "
              f"{c['abstain']:>8} {c['cap_or_error']:>8} {calls:>10.1f} {cost:>8.3f}")


if __name__ == "__main__":
    main(int(sys.argv[1]) if len(sys.argv) > 1 else 20)
