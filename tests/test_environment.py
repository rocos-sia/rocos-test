"""Setup and Freeze tests. No controller, network or real product checkout required."""
import contextlib
from datetime import date
import io
import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from rocos_test import apifox, contract, doctor, environment, setup
from rocos_test.batch import identity
from rocos_test.launcher import Stack
from rocos_test.report import header


class EnvironmentTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name)
        self.root = self.base / "test"
        (self.root / "config").mkdir(parents=True)
        self.local = self.root / "config/environment.local.yaml"
        shutil.copy(environment.ROOT / "config/environment.yaml", self.local.with_name("environment.yaml"))
        env = patch.dict(os.environ, {"PATH": os.environ["PATH"], "HOME": tmp.name}, clear=True)
        env.start()
        self.addCleanup(env.stop)

    def repo(self, name, branch):
        path = self.base / name
        subprocess.run(["git", "init", "-q", "-b", branch, path], check=True)
        return path

    def test_layers_and_relative_paths(self):
        self.local.write_text("app: ../local\nblackbox:\n  after_s: 4\n")
        cfg = environment.config(self.root)
        self.assertEqual(cfg["app"], str(self.base / "local"))
        self.assertEqual((cfg["blackbox"]["after_s"], cfg["blackbox"]["before_s"]), (4, 30))
        os.environ.update(ROCOS_APP_DIR="../app env", ROCOS_APP_TRACE_BUILD="trace-alt",
                          ROCOS_APP_NORMAL_BUILD="~/normal", ROCOS_MUJOCO_DIR="~/sim", ROCOS_VIZ_DIR="../viz")
        cfg = environment.config(self.root)
        for key, name in dict(app="app env", trace_build="app env/trace-alt", normal_build="normal",
                              simulator="sim", viz="viz").items():
            self.assertEqual(cfg[key], str(self.base / name))
        self.local.write_text("blackbox:\n  typo: 10\n")
        with self.assertRaisesRegex(ValueError, "blackbox.typo"):
            environment.config(self.root)

    def test_only_verified_fallback_and_no_branch_switch(self):
        other = self.repo("rocos-app-v3", "dualarm")
        good = self.repo("rocos-app", "v3")
        self.assertEqual(environment.config(self.root)["app"], str(good))
        os.environ["ROCOS_APP_DIR"] = str(other)
        self.assertEqual(environment.config(self.root)["app"], str(other))
        with self.assertRaisesRegex(ValueError, "dualarm"):
            setup.checkout("app", other, True)
        self.assertEqual(environment.branch(other), "dualarm")
        with patch.object(setup, "run") as run:
            setup.checkout("app", good, True)
            run.assert_not_called()

    def test_clone_v3_only_for_missing_directory(self):
        dest = self.base / "sim"
        with patch.object(setup, "run") as run, patch.object(setup, "branch", return_value="v3"):
            setup.checkout("simulator", dest, True)
            run.assert_called_once_with("git", "clone", "--branch", "v3", "--single-branch",
                                        "https://github.com/rocos-sia/rocos-mujoco.git", dest)

    def test_report_paths_are_read_only(self):
        self.assertEqual(environment.reports(), self.base / ".local/state/rocos-test/reports")
        os.environ["XDG_STATE_HOME"] = str(self.base / "state")
        self.assertEqual(environment.reports(), self.base / "state/rocos-test/reports")
        (self.base / "Documents").mkdir()
        self.assertEqual(environment.reports(), self.base / "Documents/ROCOS测试记录")
        os.environ["ROCOS_TEST_REPORTS"] = "~/explicit"
        self.assertEqual(environment.reports(), self.base / "explicit")
        self.assertFalse(environment.reports().exists())

    def test_platform_failure_json(self):
        output = io.StringIO()
        with patch.object(doctor.sys, "platform", "win32"), contextlib.redirect_stdout(output):
            rc = doctor.output(SimpleNamespace(json=True, normal=False, no_viz=True))
        self.assertEqual(rc, 1)
        self.assertEqual(json.loads(output.getvalue())["checks"][0]["id"], "platform")

    @unittest.skipUnless(os.name == "posix", "Linux preflight")
    def test_all_failures_no_launch_no_viz(self):
        bad = self.repo("bad", "dualarm")
        os.environ.update(ROCOS_APP_DIR=str(bad), ROCOS_MUJOCO_DIR=str(self.base / "missing"),
                          ROCOS_TEST_REPORTS=str(self.base / "reports"))
        stack = Stack(viz=False)
        stack.ipc_paths = [self.root]
        stack.recorder = self.root / "build/shm_recorder"
        stack.cfg.update(master_id=1, control_port=0, diagnostics_port=0)
        stack.master_id = 1
        with patch.object(doctor, "check_browser") as browser, patch.object(stack, "launch") as launch:
            report = doctor.doctor_report(stack)
            with self.assertRaisesRegex(RuntimeError, "repo.app"):
                stack.doctor()
            browser.assert_not_called()
            launch.assert_not_called()
        self.assertFalse(report["ready"])
        failed = {c["id"] for c in report["checks"] if c["status"] == "FAIL"}
        self.assertTrue({"repo.app", "repo.simulator", "cache.app", "model", "ipc",
                         "executable.recorder", "ports.unique", "master_id"} <= failed, failed)
        self.assertNotIn("repo.viz", failed)
        self.assertFalse(environment.reports().exists())
        self.assertTrue(all(row["fix"] for row in report["checks"] if row["status"] != "PASS"))

    def test_contract_snapshot_and_drift(self):
        info = contract.source()
        self.assertEqual(info["status"], "OFFLINE_SNAPSHOT")
        self.assertEqual(info["sha256"], doctor.read_lock()["snapshot_sha256"])
        doc = contract.load(contract.SNAPSHOT)
        self.assertEqual(len(doc["paths"]), 82)
        self.assertEqual(len(doc["components"]["schemas"]), 56)
        self.assertEqual(len(contract.project(doc)["operations"]), 88)
        self.assertEqual(contract.project(doc), contract.load(contract.INDEX))
        online = self.base / "checked.json"
        doc["x-apifox"]["reviewed"] = date.today().isoformat()
        online.write_text(json.dumps(doc))
        os.environ["ROCOS_APIFOX_SNAPSHOT"] = str(online)
        self.assertEqual(contract.source()["status"], "ONLINE_VERIFIED")
        doc["components"]["schemas"]["new"] = {"type": "integer"}
        online.write_text(json.dumps(doc))
        changed = contract.source()
        self.assertEqual(changed["status"], "CONTRACT_DRIFT")
        self.assertEqual(changed["differences"], ["schema new"])
        self.assertNotEqual(identity({"contract": info}), identity({"contract": changed}))
        doc["x-apifox"]["branch"] = 0
        online.write_text(json.dumps(doc))
        with self.assertRaises(ValueError):
            contract.source()

    def test_projection_does_not_copy_credentials_or_examples(self):
        self.assertEqual(apifox.schema({"example":"secret","default":"secret","x-mock":"secret",
            "properties":{"description":{"type":"string","example":"secret"}},
            "$ref":"#/definitions/100"}), {"properties":{"description":{"type":"string"}},
                                         "$ref":"#/components/schemas/100"})
        with self.assertRaises(ValueError):
            apifox.schema({"$ref":"https://example.invalid"})

    def test_offline_label_in_batch(self):
        state = dict(batch_id="B", version="v", created="", actor="", node="", source="", build_id="", cases=[])
        lines = header(state, {"contract":contract.source()})
        self.assertIn("契约来源：本地快照（未在线核对 Apifox）", lines)


if __name__ == "__main__":
    unittest.main()
