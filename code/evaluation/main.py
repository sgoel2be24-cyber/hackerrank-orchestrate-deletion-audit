"""One-command evaluation.

    python code/evaluation/main.py                 # run the pipeline on the 32 samples and score it
    python code/evaluation/main.py --predictions F # score an existing predictions CSV against the samples
    python code/evaluation/main.py --validate output.csv   # contract check of a submission file

Prints case, step, field and sequence accuracy plus every failing case with its missing/extra steps,
and saves the run to .cache/eval/<timestamp>.json so regressions can be compared run to run.
"""
from __future__ import annotations

import argparse
import csv
import json
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from evaluation.custom_cases import build_dataset, expected_rows  # noqa: E402
from evaluation.metrics import score  # noqa: E402
from ghost_audit.config import CACHE_DIR, DATASET_DIR  # noqa: E402
from ghost_audit.contract import validate_output  # noqa: E402


def read_rows(path: Path) -> dict[str, dict]:
    with path.open(encoding="utf-8", newline="") as f:
        return {r["case_id"]: r for r in csv.DictReader(f)}


def run_samples(use_agent: bool) -> dict[str, dict]:
    from ghost_audit.pipeline import run_pipeline
    answers = run_pipeline(DATASET_DIR / "sample_deletion_requests.csv", use_agent=use_agent)
    return {a.case_id: a.row() for a in answers}


def run_custom(use_agent: bool) -> dict[str, dict]:
    from ghost_audit.pipeline import run_pipeline
    root = build_dataset()
    answers = run_pipeline(root / "deletion_requests.csv", use_agent=use_agent, with_visual=False, dataset_dir=root)
    return {a.case_id: a.row() for a in answers}


def print_report(name: str, scores, show: int) -> None:
    summary = scores.summary()
    print(f"\n=== {name}: {scores.cases} cases")
    for key, value in summary.items():
        print(f"  {key:<28} {value:7.1%}")
    print(f"  steps gold/pred/matched      {scores.gold_steps}/{scores.pred_steps}/{scores.matched_steps}")
    for d in scores.diffs[:show]:
        status = "" if d.gold_status == d.pred_status else f"  status {d.pred_status} (gold {d.gold_status})"
        print(f"\n  -- {d.case_id}{status}")
        for t in d.missing:
            print(f"     missing  {t[1]:<26} {t[2]}/{t[3]} ev={t[5] or '-'}")
        for t in d.extra:
            print(f"     extra    {t[1]:<26} {t[2]}/{t[3]} ev={t[5] or '-'}")


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--predictions", type=Path)
    ap.add_argument("--validate", type=Path)
    ap.add_argument("--health", type=Path, help="health metrics for an unlabelled predictions file (e.g. output.csv)")
    ap.add_argument("--no-agent", action="store_true", help="deterministic baseline only")
    ap.add_argument("--skip-custom", action="store_true", help="samples only")
    ap.add_argument("--write-report", action="store_true", help="refresh the metrics block in evaluation_report.md")
    ap.add_argument("--show", type=int, default=40, help="failing cases to print")
    args = ap.parse_args()

    if args.health:
        from evaluation.health import health, print_health
        print_health(health(args.health))
        return

    if args.validate:
        with (DATASET_DIR / "deletion_requests.csv").open(encoding="utf-8") as f:
            ids = [r["case_id"] for r in csv.DictReader(f)]
        valid = _valid_evidence_ids()
        problems = validate_output(args.validate, ids, valid)
        print("\n".join(problems[:50]) or f"{args.validate}: contract OK ({len(ids)} rows)")
        sys.exit(1 if problems else 0)

    gold = read_rows(DATASET_DIR / "sample_output.csv")
    pred = read_rows(args.predictions) if args.predictions else run_samples(use_agent=not args.no_agent)
    scores = score(gold, pred)
    print_report("samples", scores, args.show)
    record = {"summary": scores.summary(), "failing": [d.case_id for d in scores.diffs]}

    if not args.predictions and not args.skip_custom:
        custom = score(expected_rows(), run_custom(use_agent=not args.no_agent))
        print_report("custom cases (synthetic, hand-derived answers)", custom, args.show)
        record["custom"] = {"summary": custom.summary(), "failing": [d.case_id for d in custom.diffs]}

    out = CACHE_DIR / "eval" / f"{time.strftime('%Y%m%d-%H%M%S')}.json"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(record, indent=1), encoding="utf-8")
    if args.write_report:
        write_metrics_block(scores, custom if "custom" in record else None)
    print(f"\nsaved {out.relative_to(CACHE_DIR.parent)}")


REPORT = Path(__file__).resolve().parent / "evaluation_report.md"
BEGIN, END = "<!-- METRICS:BEGIN -->", "<!-- METRICS:END -->"


def write_metrics_block(samples, custom) -> None:
    """Refresh the generated metrics block of evaluation_report.md; the narrative stays hand-written."""
    cols = [(f"samples ({samples.cases}, gold from sample_output.csv)", samples)] \
        + ([(f"custom ({custom.cases}, hand-derived)", custom)] if custom else [])
    keys = list(samples.summary())
    rows = ["| Metric | " + " | ".join(name for name, _ in cols) + " |", "|---|" + "---|" * len(cols)]
    for k in keys:
        rows.append(f"| {k.replace('_', ' ')} | " + " | ".join(f"{s.summary()[k]:.1%}" for _, s in cols) + " |")
    rows.append("| steps gold / predicted / matched | "
                + " | ".join(f"{s.gold_steps} / {s.pred_steps} / {s.matched_steps}" for _, s in cols) + " |")
    failing = ", ".join(d.case_id for d in samples.diffs) or "none"
    block = "\n".join([BEGIN, f"_Generated {time.strftime('%Y-%m-%d %H:%M %Z')} by `python code/evaluation/main.py --write-report`._",
                       "", *rows, "", f"Sample cases not exactly matched: {failing}.", END])
    text = REPORT.read_text(encoding="utf-8")
    start, stop = text.index(BEGIN), text.index(END) + len(END)
    REPORT.write_text(text[:start] + block + text[stop:], encoding="utf-8")
    print(f"updated metrics block in {REPORT.name}")


def _valid_evidence_ids() -> set[str]:
    ids: set[str] = set()
    for name, col in (("evidence_files.csv", "file_id"), ("system_activity.csv", "activity_id"),
                      ("user_audit_log.csv", "audit_id")):
        with (DATASET_DIR / name).open(encoding="utf-8") as f:
            ids |= {r[col] for r in csv.DictReader(f)}
    return ids


if __name__ == "__main__":
    main()
