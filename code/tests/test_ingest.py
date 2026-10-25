"""Evidence parsing: every log syntax, trace joining, and record normalization."""
import tempfile
import unittest
from pathlib import Path

from ghost_audit.ingest.logs import parse_line, parse_log
from ghost_audit.ingest.records import exposed_fields, record_observation, result_observation
from ghost_audit.models import ABSENT, ACTIVE, PRESENT


class LogSyntaxTest(unittest.TestCase):
    def test_all_six_syntaxes_yield_the_same_fields(self):
        lines = [
            '2026-01-01T00:00:00Z level=INFO service=account_service trace_id=t1 event=profile_lookup_completed resource_id=account_1 rows=0',
            '2026-01-01T00:00:00Z {"service":"account_service","trace_id":"t1","event":"profile_lookup_completed","resource_id":"account_1","rows":"0"}',
            '2026-01-01T00:00:00Z [INFO] [account_service] [t1] profile_lookup_completed: resource_id="account_1" rows="0"',
            '2026-01-01T00:00:00Z | INFO | account_service | t1 | profile_lookup_completed | resource_id="account_1" rows="0"',
            '2026-01-01T00:00:00Z <15>1 node-1 account_service t1 - - event="profile_lookup_completed" resource_id="account_1" rows="0"',
            '2026-01-01T00:00:00Z requestId=t1 level=INFO function=account_service message="resource_id=\\"account_1\\" event=\\"profile_lookup_completed\\" rows=\\"0\\""',
        ]
        for line in lines:
            with self.subTest(line=line[:40]):
                d = parse_line(line)
                self.assertEqual((d["service"], d["trace_id"], d["event"], d["resource_id"], d["rows"]),
                                 ("account_service", "t1", "profile_lookup_completed", "account_1", "0"))

    def test_lookup_key_on_started_line_links_the_completed_result(self):
        path = Path(tempfile.mkdtemp()) / "trace.log"
        path.write_text(
            "2026-01-01T00:00:00Z level=DEBUG service=account_service trace_id=t9 event=profile_lookup_started lookup_key=Ana@Example.com\n"
            "2026-01-01T00:00:01Z level=INFO service=account_service trace_id=t9 event=profile_lookup_completed resource_id=account_7 rows=0 http_status=404\n"
            "2026-01-01T00:00:02Z level=INFO service=integration_service trace_id=t10 event=connector_config_read_completed resource_id=data_flow_3 enabled=true customer_email=null\n",
            encoding="utf-8")
        obs = {o.resource_id: o for o in parse_log(path, "evidence_x", "2026-01-02T00:00:00Z")}
        self.assertEqual(obs["account_7"].status, ABSENT)
        self.assertIn("email:ana@example.com", obs["account_7"].links)      # case-normalized, joined by trace_id
        self.assertEqual(obs["data_flow_3"].status, ACTIVE)


class RecordNormalizationTest(unittest.TestCase):
    def test_redacted_support_message_is_not_exposed_but_one_with_an_email_is(self):
        self.assertEqual(exposed_fields("SUPPORT_MESSAGE", {"customer_reference": "user_1", "message_text": "[REDACTED]"}), set())
        self.assertIn("message_text", exposed_fields("SUPPORT_MESSAGE", {"message_text": "write to a@b.com"}))

    def test_user_reference_makes_analytics_attributable_but_not_a_tombstone(self):
        self.assertIn("customer_reference", exposed_fields("ANALYTICS_PROFILE", {"customer_reference": "user_1"}))
        self.assertEqual(exposed_fields("ACCOUNT_TOMBSTONE", {"subject_reference": "user_1", "name": None}), set())

    def test_flow_and_backup_states(self):
        flow = record_observation(evidence_id="e", captured_at="t", observed_at="t", system_id="integration_service",
                                  category="DATA_FLOW", record={"resource_id": "data_flow_1", "enabled": 0}, source="s")
        backup = record_observation(evidence_id="e", captured_at="t", observed_at="t", system_id="backup_service",
                                    category="BACKUP_ARCHIVE", record={"resource_id": "backup_1", "restore_allowed": "1"}, source="s")
        self.assertEqual((flow.status, backup.status), ("DISABLED", ACTIVE))

    def test_lookup_results_map_to_states(self):
        found = result_observation(evidence_id="e", captured_at="t", observed_at="t", system_id="search_service",
                                   resource_id="search_1", record_type="SEARCH_INDEX_ENTRY", result="FOUND",
                                   subject="x@y.com", source="s")
        self.assertEqual((found.status, found.category), (PRESENT, "SEARCH_INDEX_ENTRY"))


if __name__ == "__main__":
    unittest.main()
