import json
import os
from argparse import Namespace
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from rocos_test import campaign, ledger
from rocos_test.batch import identity, read, root, update_issue
from rocos_test.campaign_archive import archive_campaign, execute
from rocos_test.feishu import configure, destination
from rocos_test.records import save
from rocos_test.triage import classify


class ArchiveTests(TestCase):
    def setUp(self):
        sandbox = TemporaryDirectory()
        self.addCleanup(sandbox.cleanup)
        self.runs = Path(sandbox.name)
        env = patch.dict(os.environ, ROCOS_TEST_REPORTS=str(self.runs/"reports"))
        env.start()
        self.addCleanup(env.stop)
        self.inv = dict(build_version="3.2.0-rc.25")
        self.n = 0

    def fixture(self, name="pause-resume", result="FAIL", count=1, retest=None):
        self.n += 1
        seq = f"campaign-{self.n:012x}"
        group = self.runs/seq
        group.mkdir()
        save(group/"inventory.json", self.inv)
        s = dict(sequence=seq, build_id=identity(self.inv), mode="cold", level="T0", cases=[name],
                 rounds=count, created="2026-12-21", attempts=[], rows=[], retest=retest, reason="review")
        for i in range(1, count+1):
            run_id = f"20261221-0000{self.n:02}-{i:06}"
            run = self.runs/run_id
            (run/"data").mkdir(parents=True)
            save(run/"manifest.json", dict(self.inv, run_id=run_id, cleanup_errors=[]))
            status = result if i == count else "PASS"
            failure = ["unlisted transition"] if status=="FAIL" else []
            save(run/"result.json", dict(status=status, sequence=seq, mode="cold", scenario=name,
                 run_id=run_id, round_start=i, planned_rounds=count, failures=failure, errors=failure))
            save(run/"analysis.json", dict(status=status))
            save(run/"rounds.json", [dict(start_ns=10, end_ns=20, round=i, scenario=name, state="CHECKED", directory=f"round-{i:04}")])
            if status=="FAIL":
                events = [dict(accepted=True, to="PAUSED", mono_ns=11),
                          dict(accepted=False, to="PAUSED", event="EventSuccessed",
                               mono_ns=12, code=0, **{"from":"PAUSED"})]
                (run/"data/events.jsonl").write_text("".join(json.dumps(e)+"\n" for e in events))
            step = dict(case=name, status=status, run_id=run_id)
            s["attempts"].append(step)
            s["rows"].append(dict(round=i,status=status,steps=[step]))
        s.update(campaign.statistics(s["rows"], count, True))
        save(group/"summary.json", s)
        return seq

    def archive(self, seq):
        return archive_campaign(seq, results=self.runs)

    def test_original_preserved_and_repeat_is_idempotent(self):
        seq = self.fixture()
        run = self.runs/"20261221-000001-000001"
        original = (run/"result.json").read_bytes()
        b = self.archive(seq)
        self.assertEqual(b.path.parent.name, self.inv["build_version"])
        before = b.report.read_bytes()
        self.assertEqual(self.archive(seq).report.read_bytes(), before)
        self.assertEqual((run/"result.json").read_bytes(), original)
        self.assertTrue((b.path/b.state["attempts"][0]["evidence_index"]).exists())
        self.assertEqual(len(ledger.homes()), 1)

    def test_dedup_across_cases_with_common_evidence_only(self):
        self.archive(self.fixture())
        self.archive(self.fixture("lua-pause-resume"))
        issues = ledger.homes()
        self.assertEqual(len(issues), 1)
        self.assertEqual(len(next(iter(issues.values()))["references"]), 2)
        self.archive(self.fixture("other"))
        self.assertEqual(len(ledger.homes()), 2)

    def test_feishu_templates_follow_batch_records(self):
        from rocos_test.feishu_report import entries
        first = self.archive(self.fixture())
        second = self.archive(self.fixture("lua-pause-resume"))
        records = list(entries(self.inv["build_version"]))
        self.assertEqual([r.kind for r in records],
                         ["T01","T02","T03","T04","T07","T01","T02","T04","T05","T07"])
        self.assertEqual({r.marker for r in records},
                         {e["id"] for b in (first, second) for e in b.state["entries"]})
        self.assertIn("第 2 至 2 行", records[3].text)
        self.assertIn("根因未确认", records[3].text)
        self.assertIn(first.state["batch_id"], records[8].text)

    def test_retest_never_auto_closes(self):
        b = self.archive(self.fixture())
        key = next(iter(ledger.homes()))
        review = Namespace(issue=key, state="已关闭", owner="测试负责人", note="确认", priority=None, severity=None)
        with self.assertRaises(ValueError):
            update_issue(review)
        with self.assertRaises(ValueError):
            self.archive(self.fixture(result="PASS", retest=key))
        with self.assertRaises(ValueError):
            self.archive(self.fixture("other","PASS",10,key))
        old = b.report.read_bytes()
        self.inv["build_version"] = "next"
        newer = self.archive(self.fixture(result="PASS",count=10,retest=key))
        self.assertEqual(newer.state["statistics"]["retries"], 0)
        self.assertEqual(ledger.homes()[key]["state"], "待复测")
        update_issue(review)
        self.assertEqual(read(root()/"issues.json")[key]["state"], "已关闭")
        self.assertTrue(b.report.read_bytes().startswith(old))
        self.assertEqual(read(b.path/"batch.json")["statistics"]["status"], "FAIL")
        self.archive(self.fixture())
        self.assertEqual(ledger.homes()[key]["state"], "重新打开")
        with self.assertRaises(ValueError):
            update_issue(review)

    def test_two_entry_points_must_both_be_retested(self):
        self.archive(self.fixture())
        self.archive(self.fixture("lua-pause-resume"))
        key = next(iter(ledger.homes()))
        review = Namespace(issue=key, state="已关闭", owner="reviewer", note="both", priority=None, severity=None)
        self.archive(self.fixture("pause-resume", "PASS", 10, key))
        with self.assertRaisesRegex(ValueError, "Every affected"):
            update_issue(review)
        self.archive(self.fixture("lua-pause-resume", "PASS", 10, key))
        update_issue(review)
        self.assertEqual(ledger.homes()[key]["state"], "已关闭")

    def test_manual_association_needs_basis_and_is_not_a_retest(self):
        self.archive(self.fixture())
        key = next(iter(ledger.homes()))
        seq = self.fixture("another-case")
        with self.assertRaises(ValueError):
            archive_campaign(seq, results=self.runs, related=key)
        archive_campaign(seq, results=self.runs, related=key, basis="reviewed trace")
        self.assertEqual(len(ledger.homes()), 1)
        refs = ledger.homes()[key]["references"]
        self.assertEqual(len(refs), 2)
        self.assertFalse(any(r["retest"] for r in refs.values()))

    def test_bad_evidence_does_not_publish_partial_batch(self):
        seq = self.fixture()
        run = self.runs/"20261221-000001-000001"
        save(run/"manifest.json", dict(self.inv, run_id="other"))
        with self.assertRaises(ValueError):
            self.archive(seq)
        self.assertFalse(list(root().glob("*/B-*")))
        with self.assertRaises(ValueError):
            self.archive("../invalid")

    def test_formal_campaign_is_automatically_archived_on_first_failure(self):
        seq = self.fixture()
        s = read(self.runs/seq/"summary.json")
        def fake(args):
            save(args.ticket, dict(run_id=s["attempts"][0]["run_id"]))
            run = self.runs/s["attempts"][0]["run_id"]
            save(run/"result.json", dict(read(run/"result.json"), sequence=args.sequence, planned_rounds=10))
            return 1
        args = Namespace(scenarios=["pause-resume"], mode="cold", rounds=10, no_viz=True,
                         retest=None, reason=None)
        with patch.object(campaign, "RESULTS", self.runs), patch("builtins.print"), \
                patch.object(campaign.Stack, "inventory", return_value=self.inv):
            self.assertEqual(execute(args, fake), 1)
        state = read(next(root().glob("*/B-*/batch.json")))
        self.assertEqual(state["statistics"]["NOT_RUN"],9)
        self.assertIsNone(state["pending"])

    def test_verdict_is_not_the_cause(self):
        for status, error, category in [
            ("PASS","","正常拒绝"), ("FAIL","ReferenceError: editor","测试问题"),
            ("BLOCKED","Address already in use","环境问题"), ("BLOCKED","timeout","待判定"),
            ("FAIL","received code 3007","待判定")]:
            finding = classify(self.runs, "example", dict(status=status, errors=[error]),
                               dict(expected_rejections=1))
            self.assertEqual(finding["category"],category)

    def test_feishu_local_only_and_version_specific(self):
        uri="https://test.feishu.cn/docx/doc1"
        with patch("shutil.which",return_value=None), patch("builtins.print"):
            self.assertEqual(configure("v1",uri+"?share=xxx")["target"],uri)
            self.assertIsNone(configure("v2")["target"])
            self.assertFalse(configure("v1")["uploaded"])
            self.assertIsNone(configure("v1",clear=True)["target"])
            with patch("sys.stdin.isatty",return_value=True),patch("builtins.input",return_value=uri):
                self.assertEqual(configure("v2",prompt=True)["target"],uri)
        self.assertEqual(destination(f"[doc]({uri})"),uri)
        for bad in ("https://x.feishu.cn.example.com/docx/foo","http://a.feishu.cn/docx/foo",
                    "https://example.com/","https://x.feishu.cn/drive/folder/../credentials"):
            with self.assertRaises(ValueError):
                destination(bad)
