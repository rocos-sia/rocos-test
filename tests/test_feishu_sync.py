import json
import os
import subprocess
from argparse import Namespace
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from rocos_test import feishu_sync as fs, ledger
from rocos_test.batch import Batch, read, root, update_issue
from rocos_test.feishu import configure
from rocos_test.feishu_report import public_note
from rocos_test.records import save


class SyncTests(TestCase):
    version = "3.2.0-rc.25"
    target = "https://example.feishu.cn/docx/TestDocument"
    bug = "BUG-20261221-001"

    def setUp(self):
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        env = patch.dict(os.environ, ROCOS_TEST_REPORTS=folder.name)
        env.start()
        self.addCleanup(env.stop)
        configure(self.version, self.target)
        self.content = "# Existing document"
        self.writes = []
        self.mode = ""
        self.rev = 1
        for mock in (patch("rocos_test.feishu_sync.subprocess.run", side_effect=self.cli),
                     patch("rocos_test.feishu_sync.time.sleep")):
            mock.start()
            self.addCleanup(mock.stop)
        self.batch = Batch.create(["startup"], {"build_version":self.version})
        key = self.batch.state["batch_id"]
        a = dict(case="startup", execution_id=key+"-E001", issue=self.bug, status="FAIL",
                 run_id="test", end_reason="完成", observed="token=secret /home/private", ended_at="2026-12-21")
        self.batch.state["attempts"].append(a)
        self.batch.state["issues"][self.bug] = ledger.new_issue(
            self.batch.state, a, dict(signature="review:foo", category="待判定", detail=a["observed"]))
        save(self.batch.path/"batch.json", self.batch.state)
        ledger.reconcile(self.batch)

    def cli(self, args, input, **kwargs):
        if self.mode == "auth":
            return subprocess.CompletedProcess(args, 3, "", "secret")
        data = {}
        response = dict(ok=True, identity="user", data=data)
        if "status" in args:
            response["identities"] = {"user":{"available":True}}
        if "+fetch" in args:
            data["document"] = dict(content=self.content, revision_id=self.rev,
                                    document_id="TestDocument", truncated=self.mode == "partial")
        if "+update" in args:
            self.assertEqual(int(args[args.index("--revision-id")+1]), self.rev)
            self.assertIn("append", args)
            if "--dry-run" in args:
                response["dry_run"] = True
                data.update(document_id="TestDocument", api=[dict(method="PUT",body=dict(
                    block_id="-1", command="block_insert_after", content=input, format="markdown",
                    revision_id=self.rev))])
            else:
                self.writes.append(input)
                if self.mode != "missing":
                    self.content += "\n\n" + input
                    self.rev += 1
                if self.mode == "timeout":
                    raise subprocess.TimeoutExpired(args, 45)
                data.update(result="success", document=dict(revision_id=self.rev))
        return subprocess.CompletedProcess(args, 0, json.dumps(response), "")

    def sync(self, retry=False):
        return fs.run(self.version, self.target, retry)

    def test_opt_in_review_and_retest(self):
        self.assertFalse(self.writes)
        fs.setting(self.version, self.target, True)
        self.assertEqual(self.sync()["appended"], 4)
        self.assertEqual(self.sync()["appended"], 0)
        update_issue(Namespace(issue=self.bug, state="待复测", owner="测试负责人", note="password=secret",
                               priority="P1", severity="S2", public_note="已调整控制权释放时序。"))
        self.assertEqual(len(self.writes), 5)
        self.assertIn("待复测", self.writes[-1])
        self.assertIn("P1", self.writes[-1])
        self.assertIn("已调整控制权释放时序。", self.writes[-1])
        newer = Batch.create(["startup"], {"build_version":"next"})
        s = newer.state
        s["issues"] = ledger.homes()
        s["attempts"].append(dict(issue=self.bug, case="startup", execution_id=s["batch_id"]+"-E001",
                                  retest=True, run_id="test", status="PASS", observed="pass", end_reason="完成"))
        save(newer.path/"batch.json", s)
        ledger.reconcile(newer)
        self.assertEqual(len(self.writes), 9)
        self.assertIn("T06 复测", self.writes[-1])
        self.assertIn("next", self.writes[-1])
        self.assertNotIn("secret", self.content)
        self.assertEqual(self.sync()["verified"], 9)
        self.assertEqual(len(self.writes), 9)
        self.assertIn("回读一致", (newer.path/"sync.md").read_text())
        update_issue(Namespace(issue=self.bug, state="已关闭", owner="负责人", note="已核对",
                               priority=None, severity=None))
        self.assertIn("T06 关闭确认", self.writes[-1])
        self.assertEqual(self.sync()["appended"], 0)

    def test_private_data_not_accepted_as_public_summary(self):
        for value in ("token=secret", "https://example.org", "密码123", "/home/private"):
            with self.assertRaises(ValueError):
                public_note(value)

    def test_legacy_summary_gets_one_verified_supplement(self):
        eid = self.batch.state["attempts"][0]["execution_id"]
        old = f"REC-{eid}-T03"
        summary = f"## {self.bug}｜原摘要\n\n{old}"
        self.content += "\n\n" + summary
        (self.batch.path/"feishu"/(old+".md")).write_text(summary+"\n")
        save(fs.receipts_for(self.target), {old:dict(state="verified", digest=fs.digest(summary))})
        self.assertEqual(self.sync()["appended"], 4)
        self.assertEqual(self.sync()["appended"], 0)
        self.assertEqual(self.content.count("首报补充"), 1)
        self.assertEqual(self.content.count("T04 关键证据"), 1)
        self.content = self.content.replace("原摘要", "手工改动", 1)
        with self.assertRaisesRegex(fs.SyncError, "原摘要与回执不符"):
            self.sync()

    def test_tampered_evidence_never_published(self):
        eid = self.batch.state["attempts"][0]["execution_id"]
        base = self.batch.path/"evidence"/eid
        (base/"data").mkdir(parents=True)
        (base/"data/events.jsonl").write_text("private")
        save(base/"index.json", [dict(location=f"evidence/{eid}/data/events.jsonl",
                                      evidence_id=f"{eid}-A01", sha256="wrong")])
        with self.assertRaisesRegex(fs.SyncError, "哈希不符"):
            self.sync()
        self.assertFalse(self.writes)

    def test_remote_conflict(self):
        self.content += self.bug
        with self.assertRaisesRegex(fs.SyncError, "重复建单"):
            self.sync()
        self.assertFalse(self.writes)

    def test_timeout_but_written(self):
        self.mode = "timeout"
        self.assertEqual(self.sync()["verified"], 4)
        self.assertEqual(self.sync()["appended"], 0)

    def test_ambiguous_write_requires_explicit_retry(self):
        self.mode = "missing"
        with self.assertRaisesRegex(fs.SyncError, "未确认"):
            self.sync()
        self.mode = ""
        with self.assertRaisesRegex(fs.SyncError, "未确认"):
            self.sync()
        self.assertEqual(len(self.writes), 1)
        self.assertEqual(self.sync(True)["verified"], 4)

    def test_altered_or_deleted_verified_content_stops(self):
        self.sync()
        self.content = self.content.replace("FAIL", "PASS")
        with self.assertRaisesRegex(fs.SyncError, "正文不符"):
            self.sync()
        self.content = ""
        with self.assertRaisesRegex(fs.SyncError, "缺失"):
            self.sync(True)
        self.assertEqual(len(self.writes), 4)

    def test_no_write_on_incomplete_read(self):
        self.mode = "partial"
        with self.assertRaisesRegex(fs.SyncError, "不完整"):
            self.sync()
        self.assertFalse(self.writes)

    def test_auth_warning_preserves_local_issue(self):
        fs.setting(self.version, self.target, True)
        self.mode = "auth"
        with patch("sys.stderr") as out:
            ledger.reconcile(self.batch)
            self.assertIn("飞书同步未完成", str(out.write.call_args_list))
            self.assertNotIn("secret", str(out.write.call_args_list))
        self.assertFalse(read(root()/".feishu-status.json")[self.version]["ok"])
        self.assertIn(self.bug, ledger.homes())

    def test_change_destination_revokes_auto(self):
        fs.setting(self.version, self.target, True)
        configure(self.version, self.target+"Other")
        configure(self.version, self.target)
        self.assertFalse(fs.setting(self.version, self.target))
