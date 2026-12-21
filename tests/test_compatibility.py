import json
from pathlib import Path
import tempfile
import time
import unittest

from rocos_test.compatibility import bus_snapshot, check_layout, differences
from rocos_test.records import SHM, save


class CompatibilityTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name)
        self.axes = []
        layout = []
        sizes = {"in": 0, "out": 0}
        for slot in range(7):
            axis = dict(id=slot, inputs={}, outputs={})
            for key, size in [("status_word", 2), ("position_actual_value", 4),
                              ("velocity_actual_value", 4), ("torque_actual_value", 2),
                              ("load_torque_value", 2), ("secondary_position_value", 4),
                              ("control_word", 2), ("mode_of_operation", 1),
                              ("target_position", 4), ("target_velocity", 4), ("target_torque", 2)]:
                direction = "in" if key == "status_word" or key.endswith("_value") else "out"
                axis["inputs" if direction == "in" else "outputs"][key] = key
                layout.append(dict(slave=slot, slot=slot, direction=direction, offset=sizes[direction],
                                   size=size, name=key))
                sizes[direction] += size
            self.axes.append(axis)
        self.meta = dict(abi=2, slave_count=7, instance_id=515, input_bytes=sizes["in"],
                         output_bytes=sizes["out"], pdo=layout)
        save(self.path / "shm.json", self.meta)

    def sample(self, word=0x240, op=127, period=1000, flags=0, instance=515):
        now = time.monotonic_ns()
        header = SHM.pack(now, 0, 1, now, instance, 127, op, 1000, period, 8, 7, flags)
        data = bytearray(self.meta["input_bytes"] + self.meta["output_bytes"])
        for field in self.meta["pdo"]:
            if field["name"] == "status_word":
                i = field["offset"]
                data[i:i+2] = word.to_bytes(2, "little")
        (self.path / "shm.bin").write_bytes(b"ROSHM001" + header + data)

    def test_separate_op_and_drive_states(self):
        self.sample()
        self.assertEqual(bus_snapshot(self.path, self.axes, 1000)["status_words"], [576]*7)
        self.sample(word=0x227)
        with self.assertRaises(ValueError):
            bus_snapshot(self.path, self.axes, 1000)
        self.assertEqual(bus_snapshot(self.path, self.axes, 1000, enabled=True)["connected"], 7)

    def test_bad_preconditions(self):
        for error in (dict(period=500), dict(op=126), dict(flags=4), dict(flags=1),
                      dict(instance=516), dict(word=8)):
            self.sample(**error)
            with self.subTest(error=error), self.assertRaises(ValueError):
                bus_snapshot(self.path, self.axes, 1000)

    def test_bad_layout(self):
        for error in (dict(size=1), dict(name="other"), dict(slot=1), dict(offset=1)):
            layout = json.loads((self.path / "shm.json").read_text())
            layout["pdo"][0].update(error)
            with self.subTest(error=error), self.assertRaises(ValueError):
                check_layout(layout, self.axes)

    def test_branch_is_advisory(self):
        baseline = {"repos": {"app": ["v3", "abc"], "viz": ["v3", "def"]}}
        repos = {"app": dict(branch="next", commit="1234567", dirty=True)}
        self.assertEqual(len(differences(baseline, repos)), 2)
