import json
import tempfile
import unittest
from pathlib import Path

from rocos_test.records import CONTROL, JOINT, SHM, analyze, archive, frames, joints, read_pdo, save


def control(stamp, *, count=1, result=0, interval=1000000, word=0):
    header = CONTROL.pack(stamp, 0, 1, 2, 3, 0, 0, interval, 0, 0, 0, 0,
                          1000, count, result, 0, b"RUNNING")
    return header + JOINT.pack(*range(10), word, 8) * count


def bus(stamp, flag=0):
    return SHM.pack(stamp, 1, stamp // 1000, stamp, 4, 1, 1, 1000.0, 1000, 8, 1, flag) + b"ab12"


class EvidenceTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.run_dir = Path(tmp.name)
        self.data = self.run_dir / "data"
        self.data.mkdir()
        self.control = self.data / "control.bin"
        self.bus = self.data / "shm.bin"
        self.settings = dict(before_s=1, after_s=1, overrun_us=20000)
        self.layout = {"abi": 2, "input_bytes": 2, "output_bytes": 2, "pdo": [
            {"direction": "in", "offset": 0, "size": 2},
            {"direction": "out", "offset": 1, "size": 1}]}
        save(self.data / "shm.json", self.layout)
        self.bus.write_bytes(b"ROSHM001" + bus(1000000000) + bus(2000000000, 7) + bus(3000000000))

    def test_layout_and_axes(self):
        self.control.write_bytes(b"ROCTRL01" + control(1, count=7))
        stamp, header, raw = next(frames(self.control))
        self.assertEqual((stamp, header[3], header[4]), (1, 2, 3))
        axes = list(joints(raw))
        self.assertEqual(len(axes), 7)
        self.assertEqual(axes[0]["following_error"], 9)
        _, _, raw = next(frames(self.bus))
        self.assertEqual([value for _, value in read_pdo(raw, self.layout)], [b"ab", b"2"])

    def test_invalid_and_truncated(self):
        for payload in (b"unknown", b"ROCTRL01" + control(1, count=51),
                        b"ROCTRL01" + control(1)[:-1], b"ROCTRL01x"):
            self.control.write_bytes(payload)
            with self.assertRaises(ValueError):
                list(frames(self.control))
        self.control.write_bytes(b"ROCTRL01" + control(1) + control(2)[:-2])
        self.assertEqual(len(list(frames(self.control, partial=True))), 1)

    def test_merged_bounds_and_partial_coverage(self):
        self.control.write_bytes(b"ROCTRL01" + control(2000000000, result=-1, word=8)
                                 + control(2001000000, result=-1, word=8)
                                 + control(6000000000, interval=21000000))
        self.assertEqual(archive(self.run_dir, self.settings), 2)
        first = self.run_dir / "faults/2000000000"
        window = json.loads((first / "window.json").read_text())
        self.assertEqual([e["reason"] for e in window["triggers"]], ["cycle_error", "drive_fault"])
        self.assertFalse(window["coverage"]["shm.bin"]["post_short"])
        self.assertTrue(window["coverage"]["control.bin"]["pre_short"])
        self.assertEqual(len(list(frames(first / "shm.bin"))), 3)
        self.assertEqual(len(list(frames(first / "control.bin"))), 2)

    def test_missing_summary_and_pending_request(self):
        save(self.run_dir / "manifest.json", dict(trace=True, blackbox=self.settings))
        self.control.write_bytes(b"ROCTRL01")
        (self.data / "commands.jsonl").write_text('{"kind":"request","request_id":7}\n')
        result = analyze(self.run_dir)
        self.assertTrue(any("Trace incomplete" in e for e in result["errors"]))
        self.assertIn("Missing responses: [7]", result["errors"])

    def test_normal_build_and_bus_flags(self):
        save(self.run_dir / "manifest.json", dict(trace=False, blackbox=self.settings))
        result = analyze(self.run_dir)
        self.assertFalse(result["errors"])
        self.assertNotIn("control", result["samples"])
        for key in ("repeated", "crossed", "stale"):
            self.assertEqual(result["samples"]["shm"][key], 1)
