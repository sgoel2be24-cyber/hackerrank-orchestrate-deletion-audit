"""Identity resolution and the policy -> step planner."""
import csv
import tempfile
import unittest
from pathlib import Path

from ghost_audit.identity import IdentityIndex
from ghost_audit.models import ABSENT, ACTIVE, BLOCKED, DISABLED, PRESENT, Observation
from ghost_audit.normalize import email_sha256
from ghost_audit.planner import ResourceState, plan_case, plan_resource, unverified_case
from ghost_audit.policy import Policy


def state(system, rid, category, status, exposed=False, evidence="evidence_01"):
    basis = Observation(evidence, "t", "t", system, rid, status, category, frozenset(), frozenset(), "s")
    return ResourceState(system, rid, category, status, exposed, evidence, basis)


class IdentityTest(unittest.TestCase):
    def test_historical_email_resolves_with_hashes_of_every_address(self):
        d = Path(tempfile.mkdtemp())
        with (d / "ids.csv").open("w", newline="") as f:
            csv.writer(f).writerows([["user_id", "name", "email", "phone", "email_hash", "updated_at"],
                                     ["user_1", "Ana", "new@x.com", "+1 555 0100", email_sha256("new@x.com"), "t"]])
        with (d / "audit.csv").open("w", newline="") as f:
            csv.writer(f).writerows([["audit_id", "user_id", "event_time", "field_name", "old_value", "new_value"],
                                     ["audit_1", "user_1", "2026-01-01T00:00:00Z", "email", "old@x.com", "new@x.com"]])
        ident = IdentityIndex(d / "ids.csv", d / "audit.csv").resolve("OLD@x.com", "2026-06-01T00:00:00Z")
        self.assertEqual(ident.user_id, "user_1")
        self.assertEqual(ident.emails, {"old@x.com", "new@x.com"})
        self.assertIn("hash:" + email_sha256("old@x.com"), ident.links)  # finds hash-keyed leftovers of the old email
        self.assertIn("phone:15550100", ident.links)


class PlanResourceTest(unittest.TestCase):
    def test_treatment_matrix(self):
        policy = Policy()
        cases = [
            (("account_service", "a", "USER_PROFILE", PRESENT), (["REPORT_REMAINING_RECORD"], ["DELETE_RECORD"], ["VERIFY_RECORD_ABSENT"])),
            (("account_service", "a", "USER_PROFILE", ABSENT), ([], [], ["VERIFY_RECORD_ABSENT"])),
            (("analytics_platform", "b", "ANALYTICS_PROFILE", PRESENT, True), (["REPORT_EXPOSED_PII"], ["ANONYMIZE_RECORD"], ["VERIFY_RECORD_ANONYMIZED"])),
            (("support_platform", "c", "SUPPORT_MESSAGE", PRESENT, False), ([], [], ["VERIFY_RECORD_REDACTED"])),
            (("security_service", "d", "SECURITY_AUDIT_LOG", PRESENT), ([], [], ["VERIFY_RECORD_PRESENT"])),
            (("integration_service", "e", "DATA_FLOW", ACTIVE), (["REPORT_ACTIVE_DATA_FLOW"], ["DISABLE_DATA_FLOW"], ["VERIFY_DATA_FLOW_DISABLED"])),
            (("integration_service", "e", "DATA_FLOW", DISABLED), ([], [], ["VERIFY_DATA_FLOW_DISABLED"])),
            (("backup_service", "f", "BACKUP_ARCHIVE", ACTIVE), (["REPORT_RESTORE_RISK"], ["BLOCK_RESTORE"], ["VERIFY_RESTORE_BLOCKED"])),
            (("backup_service", "f", "BACKUP_ARCHIVE", BLOCKED), ([], [], ["VERIFY_RESTORE_BLOCKED"])),
            (("identity_service", "g", "ACCOUNT_TOMBSTONE", PRESENT, True), (["REPORT_EXPOSED_PII"], ["REDACT_RECORD"], ["VERIFY_RECORD_REDACTED"])),
        ]
        for args, expected in cases:
            with self.subTest(args=args):
                rs = state(*args[:4], exposed=args[4] if len(args) > 4 else False)
                self.assertEqual(plan_resource(rs, policy.action(rs.category)), expected)


class PlanCaseTest(unittest.TestCase):
    def test_complete_cites_evidence_and_incomplete_leaves_future_steps_blank(self):
        policy = Policy()
        done = plan_case("case_1", [state("account_service", "account_1", "USER_PROFILE", ABSENT)], policy)
        self.assertEqual(done.deletion_status, "COMPLETE")
        self.assertEqual(done.steps[0].evidence_id, "evidence_01")

        retained = state("security_service", "audit_record_1", "SECURITY_AUDIT_LOG", PRESENT)
        todo = plan_case("case_2", [state("search_service", "search_1", "SEARCH_INDEX_ENTRY", PRESENT)], policy,
                         retained_later=[retained])
        self.assertEqual(todo.deletion_status, "INCOMPLETE")
        by_op = {s.operation: s for s in todo.steps}
        self.assertEqual(by_op["REPORT_REMAINING_RECORD"].evidence_id, "evidence_01")
        self.assertEqual(by_op["DELETE_RECORD"].evidence_id, "")
        self.assertEqual(by_op["VERIFY_RECORD_PRESENT"].resource_id, "audit_record_1")   # post-audit retention check

    def test_retained_records_known_only_later_never_enter_a_complete_case(self):
        retained = state("security_service", "audit_record_1", "SECURITY_AUDIT_LOG", PRESENT)
        done = plan_case("case_3", [state("account_service", "account_1", "USER_PROFILE", ABSENT)], Policy(),
                         retained_later=[retained])
        self.assertEqual([s.resource_id for s in done.steps], ["account_1"])

    def test_unobservable_records_are_never_complete(self):
        answer = unverified_case("case_4", [("security_service", "audit_record_1", "SECURITY_AUDIT_LOG"),
                                            ("account_service", "account_1", "USER_PROFILE")], Policy())
        self.assertEqual(answer.deletion_status, "INCOMPLETE")
        self.assertEqual({(s.operation, s.resource_id, s.evidence_id) for s in answer.steps},
                         {("VERIFY_RECORD_PRESENT", "audit_record_1", ""), ("VERIFY_RECORD_ABSENT", "account_1", "")})


if __name__ == "__main__":
    unittest.main()
