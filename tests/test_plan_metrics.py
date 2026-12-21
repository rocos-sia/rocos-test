from unittest import TestCase

from rocos_test.report import campaign_items
from rocos_test.ledger import suggested_triage


class PlanMetricsTests(TestCase):
    def state(self, cases, results, target=2):
        return dict(cases=cases, mode="cold", target=target, issues={}, blocked={},
                    attempts=[dict(execution_id=f"E{n:03}", case=case, status=status)
                              for n, (case, status) in enumerate(results, 1)])

    def test_fail_on_first_of_two_is_judged(self):
        s = self.state(["pause-resume"], [("pause-resume", "FAIL")])
        s["issues"] = {"BUG-A":dict(state="新建"), "BUG-B":dict(state="已关闭")}
        m = campaign_items(s)
        self.assertEqual((m["planned"], m["judged"], m["executions"], m["unresolved"]), (1,1,1,1))
        self.assertEqual(m["coverage"], "100.0%（1/1）")
        self.assertEqual(m["pass_rate"], "0.0%（0/1）")
        self.assertEqual(m["first_pass_rate"], "0.0%（0/1）")

    def test_mixed_and_unstarted(self):
        s = self.state(list("abcd"), [("a","PASS"), ("b","PASS"), ("a","PASS"), ("b","FAIL")])
        s["blocked"]["c"] = "prerequisite"
        m = campaign_items(s)
        self.assertEqual(m["counts"], dict(PASS=1, FAIL=1, BLOCKED=1, NOT_RUN=1))
        self.assertEqual(m["coverage"], "50.0%（2/4）")
        self.assertEqual(m["first_pass_rate"], "100.0%（2/2）")
        self.assertEqual(m["pass_rate"], "50.0%（1/2）")

    def test_no_attempts(self):
        m = campaign_items(self.state(["a"], []))
        self.assertEqual(m["pass_rate"], "不适用")
        self.assertEqual(m["first_pass_rate"], "不适用")

    def test_one_flow_one_item_and_session_one_execution(self):
        s = self.state(["a","b"], [("http-flow","FAIL")])
        s["mode"] = "flow"
        self.assertEqual(campaign_items(s)["planned"], 1)
        s = self.state(["a"], [("a","PASS")])
        s.update(mode="session", statistics=dict(started=2))
        self.assertEqual(campaign_items(s)["executions"], 1)
        self.assertEqual(campaign_items(s)["counts"]["PASS"], 1)

    def test_proposals_are_not_assignments(self):
        for signature, grade in [("app:paused:rejected-EventSuccessed:v1","S3"),
                                  ("viz:rci-exit:premature-release:v1","S2")]:
            suggestion = suggested_triage(signature)
            self.assertEqual(suggestion["suggested_severity"], grade)
            self.assertNotIn("owner", suggestion)
            self.assertNotIn("severity", suggestion)
        self.assertFalse(suggested_triage("unknown"))
