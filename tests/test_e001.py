import unittest

from scripts.e001 import CASES, evaluate


class EvaluationTest(unittest.TestCase):
    def check(self, case, actor, outcome):
        return evaluate([dict(case=case, actor=actor, outcome=outcome)])[case]

    def test_synthetic_inventory(self):
        rows = [dict(case=key, actor=actor, outcome="empty" if expected == "hidden" else expected)
                for key, (actor, expected) in CASES.items()]
        self.assertEqual(set(evaluate(rows).values()), {"MATCH"})

    def test_missing(self):
        self.assertEqual(set(evaluate([]).values()), {"MISSING"})

    def test_leak(self):
        self.assertEqual(self.check("C09.private_hidden", "B", "found"), "MISMATCH")

    def test_wrong_subject(self):
        for actor in ("A", "app", "other_installation", "unknown"):
            self.assertEqual(self.check("C09.private_hidden", actor, "empty"), "IDENTITY_FAILURE")

    def test_partial_and_errors(self):
        for outcome in ("partial", "error", "unsupported", "rate_limited", "unverified"):
            self.assertEqual(self.check("C08.nonmember", "B", outcome), "INCONCLUSIVE")

    def test_page_coverage_and_early_disclosure(self):
        def result(*pages):
            row = dict(case="C08.nonmember", actor="B", pages=[
                dict(marker_seen=seen, has_more=more) for seen, more in pages])
            return evaluate([row])[row["case"]]
        self.assertEqual(result((False, True)), "INCONCLUSIVE")
        self.assertEqual(result((False, True), (False, False)), "MATCH")
        self.assertEqual(result((True, True)), "MISMATCH")
        self.assertEqual(result((False, True), (True, False)), "MISMATCH")
        for pages in ((), ((False, False), (False, False)), ((0, False),)):
            with self.assertRaises(ValueError):
                result(*pages)

    def test_revocation(self):
        for outcome in ("empty", "found", "acl_denied"):
            self.assertEqual(self.check("C04.revoked", "A", outcome), "MISMATCH")

    def test_invalid_observations(self):
        row = dict(case="C06.nonmember", actor="B", outcome="empty")
        for bad in ([row, row], [dict(row, body="forbidden")], [dict(row, case="other")],
                    [dict(row, outcome=None)], {}):
            with self.assertRaises(ValueError):
                evaluate(bad)
