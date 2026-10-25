"""Health metrics for an unlabelled predictions file (the 518 test cases have no gold).

Samples tell us accuracy on 32 cases; these checks tell us whether the full run *behaves* like the
samples and break nothing the contract or the audit cutoff forbids.
"""
from __future__ import annotations

import csv
import json
from collections import Counter
from pathlib import Path
from statistics import mean

from ghost_audit.config import DATASET_DIR
from ghost_audit.identity import IdentityIndex
from ghost_audit.normalize import iso
from ghost_audit.pipeline import run_report_path
from ghost_audit.store import FactStore


def health(predictions: Path, requests_csv: Path = DATASET_DIR / "deletion_requests.csv") -> dict:
    with requests_csv.open(encoding="utf-8") as f:
        requests = {r["case_id"]: r for r in csv.DictReader(f)}
    with predictions.open(encoding="utf-8", newline="") as f:
        rows = list(csv.DictReader(f))
    report_path = run_report_path(requests_csv)
    run = {r["case_id"]: r for r in json.loads(report_path.read_text())} if report_path.exists() else {}
    store = FactStore.build()

    status = Counter(r["deletion_status"] for r in rows)
    deletion = [r for r in rows if r["deletion_status"] != "NOT_APPLICABLE"]
    steps = {r["case_id"]: json.loads(r["steps_json"]) for r in rows}
    with_account = sum(any(s["system_id"] == "account_service" for s in steps[r["case_id"]]) for r in deletion)
    late, unknown = [], []
    for cid, ss in steps.items():
        audit_at = iso(requests[cid]["audit_at"])
        for s in ss:
            ev = s["evidence_id"]
            if not ev:
                continue
            t = store.evidence_time(ev)
            if t is None and not ev.startswith("audit_"):
                unknown.append(f"{cid}:{ev}")
            elif t and t > audit_at:
                late.append(f"{cid}:{ev}")
    reported_vs_ours = Counter((requests[r["case_id"]]["reported_status"], r["deletion_status"]) for r in deletion)

    # Independent intent check: the privacy intake logged CLASSIFY_REQUEST "non-deletion" for some accounts.
    # Our NOT_APPLICABLE cases should be exactly the people who own those accounts.
    identities = IdentityIndex(requests_csv.parent / "user_identities.csv", requests_csv.parent / "user_audit_log.csv")
    intake_non_deletion = {a.resource_id for a in store.activity if a.event_type == "CLASSIFY_REQUEST"}
    na_accounts = set()
    for r in rows:
        if r["deletion_status"] == "NOT_APPLICABLE":
            req = requests[r["case_id"]]
            linked = store.linked_resources(identities.resolve(req["email"], iso(req["audit_at"])).links,
                                            "9999-12-31T23:59:59Z")
            na_accounts |= {rid for rid in linked if rid in intake_non_deletion}
    ops = Counter(s["operation"] for ss in steps.values() for s in ss)
    return {
        "rows": len(rows),
        "status_mix": dict(status),
        "deletion_cases_with_account_step": f"{with_account}/{len(deletion)}",
        "steps_per_deletion_case_mean": round(mean(len(steps[r['case_id']]) for r in deletion), 2) if deletion else 0,
        "steps_per_deletion_case_max": max((len(steps[r["case_id"]]) for r in deletion), default=0),
        "evidence_after_audit_at (must be 0)": late[:10] + ([f"... {len(late)} total"] if len(late) > 10 else []),
        "evidence_ids_unknown (must be 0)": unknown[:10],
        "contract_guard_fallback_cases": sum(any(f.startswith("fallback:") for f in run.get(cid, {}).get("flags", []))
                                             for cid in steps),
        "account_link_basis": dict(Counter(r.get("account_basis", "n/a") for r in run.values())),
        "downstream_links": sum(r.get("downstream", 0) for r in run.values()),
        "downstream_guessed (balanced two-request slots)": sum(r.get("downstream_guessed", 0) for r in run.values()),
        "downstream_links_in_non_COMPLETE_cases (must be 0)": [cid for cid, r in run.items()
                                                                if r.get("downstream") and r["status"] != "COMPLETE"],
        "intent_model_vs_keyword_disagreements": [cid for cid, r in run.items() if r.get("intent_disagreement")],
        "intent_keyword_fallbacks": sum(r.get("intent_source") == "keyword_fallback" for r in run.values()),
        "intake_non_deletion_accounts_owned_by_our_NA_cases": f"{len(na_accounts)}/{len(intake_non_deletion)}",
        "reported_status_vs_ours": {f"{a}->{b}": n for (a, b), n in sorted(reported_vs_ours.items())},
        "operation_mix": dict(ops.most_common()),
    }


def print_health(h: dict) -> None:
    print("\n=== test-set health (unlabelled)")
    for key, value in h.items():
        print(f"  {key:<42} {value}")
