"""Guardrails around model output: run assignment, the agent verifier, and LLM retry/repair."""
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

from pydantic import BaseModel

from ghost_audit.agent.loop import OwnershipDecision
from ghost_audit.agent.tools import CaseView
from ghost_audit.agent.verifier import verify
from ghost_audit.identity import Identity
from ghost_audit.ingest.activity import ActivityRow
from ghost_audit.llm import FireworksClient
from ghost_audit.models import ABSENT, PRESENT, Observation
from ghost_audit.runs import RunCandidate, assign_runs
from ghost_audit.store import FactStore


def delete_event(aid, account, when, result="SUCCESS"):
    return ActivityRow(aid, when, "DELETE_RECORD", "deletion_worker", "account_service", account, result,
                       f"Deletion worker submitted primary profile {account} to account_service.")


class RunAssignmentTest(unittest.TestCase):
    def test_anchor_propagates_and_ambiguity_gets_one_to_one_guesses(self):
        store = FactStore()
        store.activity = [delete_event("a1", "account_1", "2026-01-01T11:00:00Z"),
                          delete_event("a2", "account_2", "2026-01-01T11:10:00Z"),
                          delete_event("a3", "account_3", "2026-02-01T11:00:00Z"),
                          delete_event("a4", "account_4", "2026-02-01T11:05:00Z")]
        req, rep, audit = "2026-01-01T00:00:00Z", "2026-01-01T12:00:00Z", "2026-01-10T00:00:00Z"
        req2, rep2, audit2 = "2026-02-01T00:00:00Z", "2026-02-01T12:00:00Z", "2026-02-10T00:00:00Z"
        cases = [("c1", req, rep, "COMPLETE", audit), ("c2", req, rep, "COMPLETE", audit),
                 ("c3", req2, rep2, "COMPLETE", audit2), ("c4", req2, rep2, "COMPLETE", audit2)]
        runs = assign_runs(store, cases, anchors={"c1": "account_1"})
        self.assertEqual((runs["c1"].basis, runs["c2"].account_id, runs["c2"].basis),
                         ("identity", "account_2", "unique_run"))          # c1's anchor leaves c2 one option
        self.assertEqual({runs["c3"].basis, runs["c4"].basis}, {"ambiguous"})
        self.assertNotEqual(runs["c3"].account_id, runs["c4"].account_id)  # guesses never share an account


class VerifierTest(unittest.TestCase):
    def setUp(self):
        self.store = FactStore()
        self.store.files = {"evidence_1": None, "evidence_2": None}
        self.store._add(Observation("evidence_1", "t", "t", "account_service", "account_1", ABSENT, None,
                                    frozenset({"email:me@x.com"}), frozenset(), "s"))
        self.store._add(Observation("evidence_2", "t", "t", "account_service", "account_2", PRESENT, None,
                                    frozenset({"email:other@x.com"}), frozenset(), "s"))
        me = Identity(user_id="user_1", request_email="me@x.com", emails={"me@x.com"})
        cands = [RunCandidate("a1", "account_1", "t", "SUCCESS", -50, True),
                 RunCandidate("a2", "account_2", "t", "SUCCESS", -40, True)]
        self.view = CaseView("c1", "t", "t", "COMPLETE", "t", me, cands, "account_2", {})
        self.owners = {"email:me@x.com": "user_1", "email:other@x.com": "user_2"}

    def check(self, **kw):
        base = {"decision": "choose", "basis": "direct_link", "excluded_account_ids": [], "rationale": "r"}
        return verify(OwnershipDecision(**{**base, **kw}), self.view, self.store, self.owners)

    def test_supported_direct_link_is_accepted(self):
        self.assertTrue(self.check(account_id="account_1", evidence_ids=["evidence_1"]).accepted)

    def test_supported_exclusion_is_accepted(self):
        self.assertTrue(self.check(account_id="account_1", basis="exclusion", excluded_account_ids=["account_2"],
                                   evidence_ids=["evidence_2"]).accepted)

    def test_strict_mode_ignores_evidence_captured_after_audit(self):
        store = FactStore()
        store.files = {"evidence_9": None}
        store._add(Observation("evidence_9", "2026-02-01T00:00:00Z", "2026-02-01T00:00:00Z", "account_service",
                               "account_1", ABSENT, None, frozenset({"email:me@x.com"}), frozenset(), "s"))
        view = CaseView("c1", "t", "t", "COMPLETE", "2026-01-15T00:00:00Z", self.view.identity,
                        self.view.candidates, "account_2", {})
        decision = OwnershipDecision(decision="choose", account_id="account_1", basis="direct_link",
                                     evidence_ids=["evidence_9"], rationale="r")
        self.assertTrue(verify(decision, view, store, self.owners, allow_post_audit=True).accepted)
        self.assertFalse(verify(decision, view, store, self.owners, allow_post_audit=False).accepted)

    def test_rejections(self):
        self.assertFalse(self.check(account_id="account_9", evidence_ids=["evidence_1"]).accepted)      # not a candidate
        self.assertFalse(self.check(account_id="account_1", evidence_ids=["evidence_77"]).accepted)     # invented id
        self.assertFalse(self.check(account_id="account_2", evidence_ids=["evidence_2"]).accepted)      # someone else's
        self.assertFalse(self.check(account_id="account_1", evidence_ids=["evidence_2"]).accepted)      # cite doesn't link
        self.assertFalse(self.check(account_id="account_1", basis="exclusion", excluded_account_ids=["account_1"],
                                    evidence_ids=["evidence_2"]).accepted)                               # role confusion
        self.assertFalse(verify(OwnershipDecision(decision="abstain"), self.view, self.store, self.owners).accepted)


class Answer(BaseModel):
    value: int


class FakeCompletions:
    """Replays scripted responses: (finish_reason, content)."""
    def __init__(self, script):
        self.script, self.calls = list(script), []

    def create(self, **kwargs):
        self.calls.append(kwargs)
        finish, content = self.script.pop(0)
        return SimpleNamespace(usage=SimpleNamespace(prompt_tokens=10, completion_tokens=5),
                               choices=[SimpleNamespace(finish_reason=finish,
                                                        message=SimpleNamespace(content=content, tool_calls=None))])


class LLMRetryTest(unittest.TestCase):
    def client(self, script):
        c = FireworksClient(cache_dir=Path(tempfile.mkdtemp()))
        fake = FakeCompletions(script)
        c._client = SimpleNamespace(chat=SimpleNamespace(completions=fake))
        return c, fake

    def test_truncation_retries_with_a_larger_budget(self):
        c, fake = self.client([("length", ""), ("stop", '{"value": 7}')])
        self.assertEqual(c.structured(model="m", messages=[], schema=Answer, purpose="t", max_tokens=100).value, 7)
        self.assertEqual([k["max_tokens"] for k in fake.calls], [100, 200])

    def test_schema_violation_is_repaired_with_the_error_fed_back(self):
        c, fake = self.client([("stop", '{"value": "seven"}'), ("stop", '{"value": 7}')])
        self.assertEqual(c.structured(model="m", messages=[], schema=Answer, purpose="t").value, 7)
        self.assertIn("did not match the schema", fake.calls[1]["messages"][-1]["content"])

    def test_result_is_cached(self):
        c, fake = self.client([("stop", '{"value": 1}')])
        c.structured(model="m", messages=[{"role": "user", "content": "x"}], schema=Answer, purpose="t")
        c.structured(model="m", messages=[{"role": "user", "content": "x"}], schema=Answer, purpose="t")
        self.assertEqual(len(fake.calls), 1)


if __name__ == "__main__":
    unittest.main()
