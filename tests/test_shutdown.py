"""Opt-in shutdown tests. Only signal children of the stack started here."""
import json
import os
from pathlib import Path
import signal
import subprocess
import sys
import time
import unittest

from rocos_test.launcher import ROOT, RESULTS, Stack
from rocos_test.records import lines


def wait_for(predicate, seconds=25):
    until = time.monotonic() + seconds
    while time.monotonic() < until:
        if predicate():
            return
        time.sleep(0.1)
    raise TimeoutError("Stack did not reach expected state")


@unittest.skipUnless(os.getenv("ROCOS_TEST_SIM") == "1", "requires isolated MuJoCo stack")
class ShutdownTests(unittest.TestCase):
    def exercise(self, action, expected):
        stack = Stack(viz=False)
        stack.doctor()
        command = [sys.executable, "-m", "rocos_test"]
        proc = subprocess.Popen([*command, "up", "--no-viz"], cwd=ROOT, text=True,
                                stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
        try:
            run = Path(proc.stdout.readline().strip())
            self.assertEqual(run.parent, RESULTS)
            active = RESULTS / ".active"
            wait_for(lambda: active.exists() and active.read_text() == run.name)
            info = json.loads((run / "manifest.json").read_text())
            self.assertEqual(Path(f"/proc/{info['worker_pid']}/stat").read_text().split()[3], str(proc.pid))
            targets = {"recorder": stack.recorder, "app": stack.app, "mujoco": stack.sim}
            if action in targets:
                pid = info["pids"][action]
                self.assertEqual(Path(f"/proc/{pid}/exe").resolve(), targets[action].resolve())
                self.assertEqual(Path(f"/proc/{pid}/stat").read_text().split()[3], str(info["worker_pid"]))
                os.kill(pid, signal.SIGKILL)
            elif action == "lua_failure":
                client = stack.client
                owners = subprocess.check_output(["fuser", "-n", "tcp", str(client.control)],
                                                 stderr=subprocess.DEVNULL, text=True)
                self.assertEqual(owners.split(), [str(info["pids"]["app"])])
                self.assertFalse(client.state()["is_enabled"])
                with client.control_lease():
                    client.call("/api/script/upload", {"filename": "invalid.lua",
                                                        "source": "robot.MoveJ({}) -- marker_097"})
                    client.call("/api/script/run", {})
                    wait_for(lambda: client.call("/api/script/status")["state"] == "FAILED")
                (run / ".stop").touch()
            elif action == "down":
                subprocess.run([*command, "down"], check=True, cwd=ROOT, timeout=35)
            else:
                proc.send_signal(action)
            wait_for(lambda: (run / "result.json").exists())
            result = json.loads((run / "result.json").read_text())
            self.assertEqual(result["status"], expected, result)
            self.assertEqual(proc.wait(timeout=10) == 0, expected == "PASS")
            if action == "lua_failure":
                log = run / "data/commands.jsonl"
                self.assertNotIn("marker_097", log.read_text())
                self.assertEqual([r["code"] for r in lines(log) if r.get("code", 0) < 0], [-3006, -6002])
                self.assertIn("Unexpected fault: lua_failure", result["errors"])
            self.assertFalse(active.exists())
            self.assertTrue(all(not p.exists() for p in stack.ipc_paths))
            self.assertTrue(all(not Path(f"/proc/{pid}").exists() for pid in info["pids"].values()))
            self.assertEqual(set(json.loads((run / "manifest.json").read_text())["exits"]), set(info["pids"]))
            stack.doctor()
        finally:
            if proc.poll() is None:
                proc.terminate()
                proc.wait(timeout=25)
            proc.stdout.close()

    def test_down(self):
        self.exercise("down", "PASS")

    def test_ctrl_c(self):
        self.exercise(signal.SIGINT, "PASS")

    def test_term(self):
        self.exercise(signal.SIGTERM, "BLOCKED")

    def test_launcher_killed(self):
        self.exercise(signal.SIGKILL, "BLOCKED")

    def test_recorder_killed(self):
        self.exercise("recorder", "BLOCKED")

    def test_app_killed(self):
        self.exercise("app", "BLOCKED")

    def test_simulator_killed(self):
        self.exercise("mujoco", "BLOCKED")

    def test_lua_failure(self):
        self.exercise("lua_failure", "FAIL")
