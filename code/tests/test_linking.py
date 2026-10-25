"""Run linking rules: the run fingerprint, keep-all narrowing, and the balanced-slot run-order guess."""
import unittest

from ghost_audit.ingest.activity import ActivityRow
from ghost_audit.linking import pair_by_run_order
from ghost_audit.runs import RunCandidate, fits_run, keep_or_all


def action(aid: str, time: str, rid: str) -> ActivityRow:
    return ActivityRow(aid, time, "ANONYMIZE_RECORD", "deletion_worker", "analytics_platform", rid, "SUCCESS",
                       f"Policy action completed for {rid}.")


class PairByRunOrderTest(unittest.TestCase):
    actions = [action("activity_2", "2026-08-30T11:31:53Z", "analytics_6077"),
               action("activity_1", "2026-08-30T11:31:09Z", "analytics_4574")]

    def test_earliest_run_gets_earliest_action(self):
        paired = pair_by_run_order(self.actions, {"case_b": "2026-08-30T10:46:13Z", "case_a": "2026-08-30T10:57:28Z"})
        self.assertEqual({c: a.resource_id for c, a in paired.items()},
                         {"case_b": "analytics_4574", "case_a": "analytics_6077"})

    def test_no_guess_without_a_run_time(self):
        self.assertEqual(pair_by_run_order(self.actions, {"case_a": "2026-08-30T10:57:28Z", "case_b": None}), {})

    def test_no_guess_when_unbalanced(self):
        self.assertEqual(pair_by_run_order(self.actions[:1], {"case_a": "2026-08-30T10:57:28Z",
                                                              "case_b": "2026-08-30T10:46:13Z"}), {})


class RunFingerprintTest(unittest.TestCase):
    delete = "2026-08-30T10:46:13Z"

    def worker(self, time: str, details: str) -> ActivityRow:
        return ActivityRow("activity_9", time, "REDACT_RECORD", "deletion_worker", "support_platform", "support_1",
                           "SUCCESS", details)

    def test_completed_action_on_own_grid(self):
        # 52 min 10 s after the delete: 3130 s, 3130 mod 30 = 10
        self.assertTrue(fits_run(self.worker("2026-08-30T11:38:23Z", "Policy action completed for support_1."),
                                 self.delete))

    def test_completed_action_off_grid_for_another_run(self):
        # 31 min 26 s after a different run's delete: 1886 mod 30 = 26
        self.assertFalse(fits_run(self.worker("2026-08-30T11:38:23Z", "Policy action completed for support_1."),
                                  "2026-08-30T11:06:57Z"))

    def test_final_result_offset(self):
        # 2 h 0 min 21 s after the delete: 7221 mod 30 = 21
        self.assertTrue(fits_run(self.worker("2026-08-30T12:46:34Z",
                                             "Deletion worker received the final result for support_1."), self.delete))

    def test_action_before_delete_never_fits(self):
        self.assertFalse(fits_run(self.worker("2026-08-30T10:40:23Z", "Policy action completed for support_1."),
                                  self.delete))

    def test_unfingerprinted_wording(self):
        self.assertIsNone(fits_run(self.worker("2026-08-30T11:38:23Z", "Support-case index update processed."),
                                   self.delete))


class KeepOrAllTest(unittest.TestCase):
    candidates = [RunCandidate("activity_1", "account_1", "2026-08-30T10:46:13Z", "FAILED", -73.8, True),
                  RunCandidate("activity_2", "account_2", "2026-08-30T11:06:57Z", "FAILED", -53.1, True)]

    def test_narrows(self):
        self.assertEqual([c.account_id for c in keep_or_all(self.candidates, lambda c: c.account_id == "account_2")],
                         ["account_2"])

    def test_never_narrows_to_nothing(self):
        self.assertEqual(keep_or_all(self.candidates, lambda c: False), self.candidates)


if __name__ == "__main__":
    unittest.main()
