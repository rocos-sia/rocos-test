"""Batch and verdict regressions. All example issues stay in temporary archives."""
import os
from pathlib import Path
from types import SimpleNamespace
import tempfile
import unittest
from unittest.mock import patch

from rocos_test.batch import Batch, find_issue, read, update_issue
from rocos_test.cli import evaluate, offline
from rocos_test.provenance import digest
from rocos_test.records import save
from rocos_test.report import statistics
from test_records import bus


class BatchTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.folder = Path(tmp.name)
        env = patch.dict(os.environ, ROCOS_TEST_REPORTS=str(self.folder / "reports"))
        env.start()
        self.addCleanup(env.stop)
        self.inv = dict(build_version="test", trace=False, environment={"master_id": 53})
        self.batch = Batch.create(["startup", "lua", "trace"], self.inv)
        self.run = self.folder / "run"
        self.run.mkdir()
        save(self.run / "final.json", {"robot_state": "IDLE", "is_enabled": False})

    def attempt(self, status, issue=None, reason=None):
        eid = self.batch.begin("startup", self.run, self.inv, reason, issue)
        fails = ["unexpected motion"] if status == "FAIL" else []
        result = dict(case="startup", status=status, end_reason="正常结束", failures=fails,
                      errors=fails or (["Missing evidence"] if status == "BLOCKED" else []))
        save(self.run / "result.json", result)
        attempt = self.batch.finish(self.run, result, {}, {})
        self.assertEqual(attempt["execution_id"], eid)
        return attempt["issue"]

    def update(self, issue, state):
        update_issue(SimpleNamespace(issue=issue, state=state, note="reviewed at original threshold",
                                     owner="reviewer", severity="S3", priority="P1"))
        self.batch = Batch.open(self.batch.path.name)

    def test_unstarted_blocked_has_no_execution(self):
        self.batch.block("trace", "dependency unavailable")
        stats = self.batch.state["statistics"]
        self.assertEqual(stats["counts"], dict(PASS=0, FAIL=0, BLOCKED=1, NOT_RUN=2))
        self.assertEqual(stats["attempts"], 0)
        self.assertEqual(stats["first_pass_rate"], "不适用")
        self.assertIsNone(self.batch.state["pending"])

    def test_reject_environment_change_before_attempt(self):
        for change in (dict(trace=True), dict(environment={"master_id": 55}), dict(build_version="other")):
            with self.assertRaises(ValueError):
                self.batch.begin("lua", self.run, {**self.inv, **change})
        self.assertIsNone(self.batch.state["pending"])
        self.batch.check_runtime(dict(**self.inv, libraries={}, controller={"app_version": "test"}))
        with self.assertRaises(ValueError):
            self.batch.check_runtime(dict(**self.inv, libraries={"new": 1}, controller={"app_version": "test"}))

    def test_issue_history_and_human_review(self):
        issue = self.attempt("FAIL")
        self.assertRaises(ValueError, self.update, issue, "已关闭")
        self.update(issue, "待复测")
        self.attempt("BLOCKED", issue, "missing evidence")
        self.assertEqual(self.batch.state["statistics"]["results"]["startup"], "FAIL")
        self.attempt("PASS", issue, "restored")
        self.assertEqual(self.batch.state["statistics"]["results"]["startup"], "FAIL")
        self.update(issue, "已关闭")
        stats = self.batch.state["statistics"]
        self.assertEqual(stats["results"]["startup"], "PASS")
        self.assertEqual(stats["first_pass_rate"], "0/1 (0.0%)")
        self.assertEqual((stats["recovered"], stats["retries"]), (1, 2))
        report = self.batch.report.read_text()
        for n in range(1, 8):
            self.assertIn(f"T0{n} ", report)
        self.assertEqual(report.count("### T03 "), 1)
        self.assertIn("E001｜ENV-BOOT-001@P01｜FAIL", report)
        self.assertEqual(self.batch.state["attempts"][2]["previous"], self.batch.path.name+"-E001")
        self.assertEqual(find_issue(issue).state["issues"][issue]["priority"], "P1")

    def test_cross_build_retest_does_not_rewrite_original(self):
        issue = self.attempt("FAIL")
        old = self.batch
        prefix = old.report.read_text()
        self.inv.update(build_version="next")
        self.batch = Batch.create(["startup"], self.inv)
        self.attempt("PASS", issue, "fixed build")
        self.update(issue, "已关闭")
        self.assertTrue(old.report.read_text().startswith(prefix))
        self.assertIn(self.batch.path.name+"-E001", old.report.read_text())
        self.assertEqual(Batch.open(old.path.name).state["statistics"]["results"]["startup"], "FAIL")

    def test_blocked_first_pass_and_verified_archive(self):
        self.attempt("BLOCKED")
        with self.assertRaises(ValueError):
            self.attempt("PASS")
        self.attempt("PASS", reason="evidence restored")
        stats = self.batch.state["statistics"]
        self.assertEqual(stats["coverage"], "1/3 (33.3%)")
        self.assertEqual(stats["first_pass_rate"], "0/1 (0.0%)")
        self.assertEqual(stats["pass_rate"], "1/1 (100.0%)")
        ids = set()
        for index in self.batch.path.glob("evidence/*/index.json"):
            for f in read(index):
                self.assertEqual(digest(self.batch.path / f["location"]), f["sha256"])
                self.assertNotIn(f["evidence_id"], ids)
                ids.add(f["evidence_id"])
        self.assertEqual(len(ids), 4)
        text = self.batch.report.read_text()
        self.batch.flush()
        self.assertEqual(text, self.batch.report.read_text())

    def test_statistics_spec_example(self):
        attempts = [dict(case=i, status=v) for i,v in enumerate(
            ["PASS"]*5 + ["FAIL", "FAIL", "BLOCKED", "BLOCKED"])]
        attempts.append(dict(case=5, status="PASS", reviewed=True))
        stats = statistics(dict(cases=list(range(10)), attempts=attempts, blocked={}))
        self.assertEqual(stats["coverage"], "7/10 (70.0%)")
        self.assertEqual(stats["pass_rate"], "6/7 (85.7%)")
        self.assertEqual(stats["first_pass_rate"], "5/9 (55.6%)")

    def test_offline_import_preserves_original(self):
        self.fixture()
        save(self.run / "analysis.json", {"old": True})
        inv = read(self.run / "manifest.json")
        batch = Batch.create(["startup"], inv, historical=True)
        batch.begin("startup", self.run, inv)
        offline(batch, self.run, inv)
        self.assertEqual(read(self.run / "analysis.json"), {"old": True})
        self.assertFalse((self.run / "result.json").exists())
        self.assertEqual(batch.state["statistics"]["results"]["startup"], "PASS")

    def fixture(self):
        save(self.run / "manifest.json", dict(case="startup", format=2, trace=False, run_id="run",
            blackbox=dict(before_s=1, after_s=1, overrun_us=20000)))
        save(self.run / "execution.json", {"errors": []})
        save(self.run / "diagnostics.json", [])
        data = self.run / "data"
        data.mkdir()
        save(data / "shm.json", dict(abi=2, input_bytes=2, output_bytes=2))
        (data / "shm.bin").write_bytes(b"ROSHM001"+bus(1000000)+bus(2000000))
        (data / "bus.jsonl").touch()

    def test_missing_evidence_and_confirmed_failure_precedence(self):
        self.fixture()
        self.assertEqual(evaluate(self.run)["status"], "PASS")
        (self.run / "diagnostics.json").unlink()
        self.assertEqual(evaluate(self.run)["status"], "BLOCKED")
        save(self.run / "final.json", {"robot_state": "ERROR_STATE", "is_enabled": False})
        self.assertEqual(evaluate(self.run)["status"], "FAIL")
        save(self.run / "execution.json", {"errors": ["interrupted"], "failures": ["deviation"]})
        (self.run / "data/shm.bin").unlink()
        self.assertEqual(evaluate(self.run)["status"], "FAIL")

    def test_gap_preserves_visible_diagnostic(self):
        self.fixture()
        snapshot = dict(gap={"reason": "producer_overflow"}, events=[])
        save(self.run / "diagnostics.json", snapshot)
        self.assertEqual(evaluate(self.run)["status"], "BLOCKED")
        snapshot["events"].append(dict(level="error", module="Planner", code=-1, message="failed"))
        save(self.run / "diagnostics.json", snapshot)
        self.assertEqual(evaluate(self.run)["status"], "FAIL")

    def test_interrupted_attempt_can_be_archived_without_motion(self):
        self.fixture()
        self.batch.begin("startup", self.run, self.inv)
        reopened = Batch.open(self.batch.path.name)
        offline(reopened, self.run, read(self.run / "manifest.json"))
        self.assertEqual(reopened.state["statistics"]["results"]["startup"], "BLOCKED")
        self.assertIsNone(reopened.state["pending"])

    def test_dead_simulator_and_independent_diagnostic(self):
        self.fixture()
        path = self.run / "manifest.json"
        save(path, dict(**read(path), exits={"mujoco": -9}))
        events = [dict(level="warn", module="Hardware", code=-1008, message="stale master")]
        save(self.run / "diagnostics.json", events)
        self.assertEqual(evaluate(self.run)["status"], "BLOCKED")
        events.append(dict(level="error", module="Motion", code=-101, message="motion fault"))
        save(self.run / "diagnostics.json", events)
        self.assertEqual(evaluate(self.run)["status"], "FAIL")
