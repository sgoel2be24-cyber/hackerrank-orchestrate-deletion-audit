"""Output contract: canonical order, numbering, and the submission validator."""
import csv
import json
import tempfile
import unittest
from pathlib import Path

from ghost_audit.contract import CaseAnswer, Step, order_steps, serialize, validate_output, write_output


class OrderingTest(unittest.TestCase):
    def test_phase_then_operation_table_then_system_then_resource(self):
        steps = [Step("VERIFY_RECORD_ABSENT", "search_service", "search_2"),
                 Step("DELETE_RECORD", "account_service", "account_1"),
                 Step("DISABLE_DATA_FLOW", "integration_service", "data_flow_1"),
                 Step("REPORT_EXPOSED_PII", "analytics_platform", "analytics_1", "evidence_01"),
                 Step("REPORT_REMAINING_RECORD", "search_service", "search_2", "evidence_01"),
                 Step("VERIFY_RECORD_ABSENT", "account_service", "account_1")]
        ordered = [(s.operation, s.resource_id) for s in order_steps(steps)]
        self.assertEqual(ordered, [("REPORT_REMAINING_RECORD", "search_2"), ("REPORT_EXPOSED_PII", "analytics_1"),
                                   ("DISABLE_DATA_FLOW", "data_flow_1"), ("DELETE_RECORD", "account_1"),
                                   ("VERIFY_RECORD_ABSENT", "account_1"), ("VERIFY_RECORD_ABSENT", "search_2")])

    def test_duplicates_removed_and_steps_numbered_from_one(self):
        steps = [Step("VERIFY_RECORD_ABSENT", "account_service", "account_1", "evidence_02")] * 2
        rows = json.loads(serialize(steps))
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0], {"step_no": 1, "phase": "VERIFICATION", "system_id": "account_service",
                                   "resource_id": "account_1", "operation": "VERIFY_RECORD_ABSENT",
                                   "state": "ABSENT", "evidence_id": "evidence_02"})


class ValidatorTest(unittest.TestCase):
    def _write(self, rows):
        path = Path(tempfile.mkdtemp()) / "out.csv"
        with path.open("w", newline="", encoding="utf-8") as f:
            w = csv.writer(f)
            w.writerow(["case_id", "deletion_status", "steps_json"])
            w.writerows(rows)
        return path

    def test_valid_file_passes(self):
        path = Path(tempfile.mkdtemp()) / "out.csv"
        write_output([CaseAnswer("case_2", "NOT_APPLICABLE", []),
                      CaseAnswer("case_1", "COMPLETE", [Step("VERIFY_RECORD_ABSENT", "account_service", "account_1",
                                                             "evidence_01")])], path)
        self.assertEqual(validate_output(path, ["case_1", "case_2"], {"evidence_01"}), [])

    def test_violations_are_reported(self):
        finding = {"step_no": 1, "phase": "FINDING", "system_id": "s", "resource_id": "r",
                   "operation": "REPORT_REMAINING_RECORD", "state": "PRESENT", "evidence_id": "evidence_01"}
        future_cited = {"step_no": 3, "phase": "REMEDIATION", "system_id": "s", "resource_id": "r",
                        "operation": "DELETE_RECORD", "state": "ABSENT", "evidence_id": "evidence_01"}
        problems = validate_output(self._write([
            ("case_1", "COMPLETE", json.dumps([finding])),          # COMPLETE may not contain findings
            ("case_2", "INCOMPLETE", json.dumps([finding, future_cited])),  # gap in step_no; future step cites
            ("case_3", "NOT_APPLICABLE", json.dumps([finding])),     # NOT_APPLICABLE must be []
        ]), ["case_1", "case_2", "case_3"], {"evidence_01"})
        text = "\n".join(problems)
        self.assertIn("COMPLETE cases contain verification steps only", text)
        self.assertIn("not consecutive", text)
        self.assertIn("future step must have empty evidence_id", text)
        self.assertIn("NOT_APPLICABLE must have []", text)


if __name__ == "__main__":
    unittest.main()
