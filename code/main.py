"""Ghost Data Still Exists: audit every deletion request and write output.csv.

    python code/main.py                                  # dataset/deletion_requests.csv -> ./output.csv
    python code/main.py --requests dataset/sample_deletion_requests.csv --out .cache/sample_output.csv
    python code/main.py --no-visual                      # skip screenshot/PDF extraction
"""
from __future__ import annotations

import argparse
import csv
import logging
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from ghost_audit.config import CACHE_DIR, DATASET_DIR, OUTPUT_CSV  # noqa: E402
from ghost_audit.contract import validate_output, write_output  # noqa: E402
from ghost_audit.llm import LEDGER  # noqa: E402
from ghost_audit.pipeline import run_pipeline  # noqa: E402


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--requests", type=Path, default=DATASET_DIR / "deletion_requests.csv")
    ap.add_argument("--out", type=Path, default=OUTPUT_CSV)
    ap.add_argument("--no-agent", action="store_true", help="deterministic pipeline only")
    ap.add_argument("--no-visual", action="store_true", help="skip screenshot/PDF extraction")
    args = ap.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s", stream=sys.stderr)
    logging.getLogger("httpx").setLevel(logging.WARNING)

    start = time.monotonic()
    answers = run_pipeline(args.requests, use_agent=not args.no_agent, with_visual=not args.no_visual)
    write_output(answers, args.out)

    with args.requests.open(encoding="utf-8") as f:
        expected = [r["case_id"] for r in csv.DictReader(f)]
    evidence_ids = set()
    for name, col in (("evidence_files.csv", "file_id"), ("system_activity.csv", "activity_id"),
                      ("user_audit_log.csv", "audit_id")):
        with (DATASET_DIR / name).open(encoding="utf-8") as f:
            evidence_ids |= {r[col] for r in csv.DictReader(f)}
    problems = validate_output(args.out, expected, evidence_ids)

    fresh = [r for r in LEDGER.records if not r.cached]
    elapsed = time.monotonic() - start
    logging.info("wrote %s: %d rows in %.0fs; model calls %d (%d fresh, %d cached)", args.out, len(answers),
                 elapsed, len(LEDGER.records), len(fresh), len(LEDGER.records) - len(fresh))
    if args.out.resolve() == OUTPUT_CSV.resolve():  # only the submission run writes the usage report
        from evaluation.usage_report import write as write_usage_report
        logging.info("usage report: %s", write_usage_report(len(answers), elapsed))
    if problems:
        logging.error("contract violations (%d):\n  %s", len(problems), "\n  ".join(problems[:20]))
        sys.exit(1)
    logging.info("contract check passed; usage ledger at %s", CACHE_DIR / "usage_ledger.json")


if __name__ == "__main__":
    main()
