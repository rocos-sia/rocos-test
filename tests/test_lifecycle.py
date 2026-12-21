"""Exercise the acceptance rules without launching a robot or server."""
import json
import tempfile
import unittest
from pathlib import Path

from rocos_test.records import analyze, save
from test_records import bus, control


class LifecycleTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.run_dir = Path(temp.name)
        self.data = self.run_dir / "data"
        self.data.mkdir()
        self.manifest = dict(format=2, run_id="unit", case="up", trace=True,
                             blackbox=dict(before_s=1, after_s=1, overrun_us=20000))
        save(self.run_dir / "execution.json", {"errors": []})
        save(self.run_dir / "diagnostics.json", [])
        save(self.run_dir / "final.json", {"robot_state": "STOPPED"})
        save(self.data / "shm.json", dict(abi=2, input_bytes=2, output_bytes=2))
        (self.data / "shm.bin").write_bytes(b"ROSHM001" + bus(1000000) + bus(2000000))
        (self.data / "bus.jsonl").touch()
        (self.data / "control.bin").write_bytes(b"ROCTRL01" + control(15))
        self.commands = [
            dict(kind="request", request_id=3, method="POST", path="/api/robot/movej", mono_ns=1),
            dict(kind="response", request_id=3, path="/api/robot/movej", mono_ns=12,
                 motion_id=2, success=True, code=0, http_status=200, elapsed_ns=11, parameters={"joints": [0.1]}),
            dict(kind="summary", mono_ns=30, requests=1, events=3, cycles=1, dropped_cycles=0,
                 dropped_events=0, write_error=False)]
        self.events = [
            dict(event=name, to=dest, mono_ns=10+i*5, elapsed_ns=i*5, code=0, motion_id=2,
                 request_id=3, origin_id=3, accepted=True, terminal=i == 2, **{"from": src})
            for i, (name, src, dest) in enumerate([
                ("EventStartReq", "STOPPED", "STARTING"), ("EventRunning", "STARTING", "RUNNING"),
                ("EventSuccessed", "RUNNING", "STOPPED")])]
        self.events[-1]["outcome"] = "completed"

    def analyze(self):
        save(self.run_dir / "manifest.json", self.manifest)
        for name, items in (("commands", self.commands), ("events", self.events)):
            (self.data / (name + ".jsonl")).write_text(
                "".join(json.dumps(dict(run_id="unit", **row)) + "\n" for row in items))
        return analyze(self.run_dir)

    def test_completed(self):
        a = self.analyze()
        self.assertFalse(a["errors"])
        self.assertEqual(a["motions"][0]["outcome"], "completed")

    def test_missing_request(self):
        self.commands.pop(0)
        self.assertIn("Missing requests: [3]", self.analyze()["errors"])

    def test_duplicate_response(self):
        self.commands.insert(2, self.commands[1])
        self.assertIn("Duplicate or invalid response ID 3", self.analyze()["errors"])

    def test_missing_pair(self):
        self.commands = self.commands[-1:]
        self.assertIn("Request count mismatch", self.analyze()["errors"])

    def test_failed_terminal_with_stopped_state(self):
        self.events[-1].update(code=-1008, accepted=False, event="EventErrorOccurred")
        a = self.analyze()
        self.assertTrue(a["errors"])
        self.assertEqual(a["motions"][0]["outcome"], "failed")

    def test_missing_terminal(self):
        self.events[-1]["terminal"] = False
        self.assertIn("Motion 2 missing or invalid terminal event", self.analyze()["errors"])

    def test_wrong_origin(self):
        self.events[1]["origin_id"] = 77
        self.assertIn("Motion 2 has no consistent origin request", self.analyze()["errors"])

    def test_unexpected_cycle_error(self):
        (self.data / "control.bin").write_bytes(b"ROCTRL01" + control(15, result=-1008))
        self.assertIn("Unexpected fault: cycle_error", self.analyze()["errors"])

    def test_rejection_is_case_specific(self):
        self.commands[1].update(success=False, code=1003, reason="wrong size", motion_id=0,
                                parameters={"joints": []})
        self.assertTrue(any("1003" in e for e in self.analyze()["errors"]))

    def test_lua_attribution_and_error(self):
        self.commands[0].update(method="LUA", parent_id=1, line=4, script_id="s",
                                path="lua/MoveJ", parameters={"joints": [0.1]})
        self.commands[1].update(parent_id=1, path="lua/MoveJ", mono_ns=21, elapsed_ns=20)
        self.commands[:0] = [
            dict(kind="request", request_id=1, method="POST", path="/api/script/run", mono_ns=0),
            dict(kind="lua_started", request_id=1, script_id="s", mono_ns=1),
            dict(kind="response", request_id=1, path="/api/script/run", mono_ns=3,
                 motion_id=0, success=True, code=0, http_status=200, elapsed_ns=3, script_id="s")]
        self.commands.insert(-1, dict(kind="lua_finished", request_id=1, script_id="s",
                                      mono_ns=22, elapsed_ns=21, code=0, status="completed"))
        self.commands[-1]["requests"] = 2
        self.assertFalse(self.analyze()["errors"])
        self.commands[-2].update(status="failed", code=-6002)
        self.assertIn("Unexpected fault: lua_failure", self.analyze()["errors"])
        self.commands.pop(-2)
        self.assertIn("Missing Lua start or finish", self.analyze()["errors"])

    def test_unexpected_diagnostic(self):
        save(self.run_dir / "diagnostics.json",
             [dict(module="Hardware", level="error", code=-1008, message="timeout")])
        self.assertTrue(any("Diagnostics" in e for e in self.analyze()["errors"]))

    def test_interrupted_replay(self):
        save(self.run_dir / "execution.json", {"errors": ["killed"]})
        self.assertIn("killed", self.analyze()["errors"])
