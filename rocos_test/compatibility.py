"""Checks specific to the isolated Talon simulation fixture."""
import json
import math
import time
import xml.etree.ElementTree as ET

import yaml

from .records import SHM, read_pdo, save


def require(value, why):
    if not value:
        raise ValueError(why)


def differences(reference, repos):
    warnings = []
    for key, (branch, commit) in reference["repos"].items():
        if key == "viz" and key not in repos:
            continue
        actual = repos.get(key)
        if not actual:
            warnings.append(f"{key} 未采集")
            continue
        if not actual["commit"].startswith(commit) or branch and branch != actual["branch"]:
            warnings.append(f"{key} {actual['branch']}@{actual['commit'][:7]} ≠ {branch or '*'}@{commit}")
        if actual["dirty"]:
            warnings.append(f"{key} 工作区有改动")
    return warnings


def model_checks(folder, template, period):
    require(template["robot_config"] == "robots/talon/robot.yaml"
            and template["device_config"] == "devices/talon_001/device.yaml"
            and template["user_config"] == "user.yaml"
            and template["http_host"] == template["diagnostics"]["host"] == "127.0.0.1",
            "Expected isolated Talon entry configuration")
    model = yaml.safe_load((folder / "robot.yaml").read_text())
    require((model["name"], model["hardware_config"], model["urdf"]) ==
            ("talon", "hardware.yaml", "robot.urdf"), "Unexpected Talon model inputs")
    drivers = yaml.safe_load((folder / "hardware.yaml").read_text())["hardware"]
    urdf = [j for j in ET.parse(folder / "robot.urdf").findall("joint") if j.get("type") != "fixed"]
    scene = ET.parse(folder / "mjcf/scene.xml")
    require([e.get("file") for e in scene.findall("include")] == ["talon.xml"], "Wrong MJCF include")
    mj = ET.parse(folder / "mjcf/talon.xml")
    require(float(mj.find("option").get("timestep")) * 1e6 == period, "MJCF cycle mismatch")
    joints = mj.findall("worldbody//joint")
    motors = mj.findall("actuator/position")
    require(len(drivers) == len(urdf) == len(joints) == len(motors) == 7, "Expected seven Talon axes")
    for i, (d, u, j, a) in enumerate(zip(drivers, urdf, joints, motors)):
        name = f"joint_{i+1}"
        require(d["id"] == i and d["type"] == "driver" and d["joint_name"] == u.get("name") == name
                and d.get("model_joint_name", name) == j.get("name") == a.get("joint") == name
                and u.get("type") == "revolute", f"Axis mapping mismatch: {name}")
        bounds = [d["limit"][k] for k in ("lower", "upper")]
        require(bounds == [float(u.find("limit").get(k)) for k in ("lower", "upper")]
                == list(map(float, j.get("range").split())) == list(map(float, a.get("ctrlrange").split())),
                f"Joint limits differ: {name}")
        scale = d["transform"]
        require(scale["user_unit_name"] == "rad" and math.isfinite(scale["offset_pos_cnt"])
                and all(math.isfinite(scale[k]) and scale[k] > 0 for k in
                        ("ratio", "pos_per_unit", "vel_per_unit", "torque_per_unit", "load_torque_per_unit")),
                f"Unexpected transform: {name}")
    return drivers


def check_layout(layout, axes):
    require(layout["abi"] == 2 and layout["slave_count"] == 7 and layout["instance_id"],
            "SHM ABI, instance or slave count mismatch")
    sizes = {"status_word": 2, "position_actual_value": 4, "velocity_actual_value": 4,
             "torque_actual_value": 2, "load_torque_value": 2, "secondary_position_value": 4,
             "control_word": 2, "mode_of_operation": 1, "target_position": 4,
             "target_velocity": 4, "target_torque": 2}
    entries = {}
    occupied = {"in": set(), "out": set()}
    for p in layout["pdo"]:
        key = p["slot"], p["direction"], p["name"]
        size = layout[{"in": "input_bytes", "out": "output_bytes"}[p["direction"]]]
        require(key not in entries and p["slot"] == p["slave"] and 0 <= p["slot"] < 7
                and 0 <= p["offset"] < p["offset"] + p["size"] <= size, f"Invalid PDO {key}")
        span = range(p["offset"], p["offset"] + p["size"])
        require(p["size"] <= 8 and occupied[p["direction"]].isdisjoint(span), f"Overlapping PDO {key}")
        occupied[p["direction"]].update(span)
        entries[key] = p["size"]
    for d in axes:
        require(set(d["inputs"]) | set(d["outputs"]) == sizes.keys(), "Incomplete Talon PDO mapping")
        for section, direction in (("inputs", "in"), ("outputs", "out")):
            for field, name in d[section].items():
                key = d["id"], direction, name
                require(key in entries, f"Missing {field} PDO {key}")
                require(entries[key] == sizes[field], f"Wrong PDO width {key}")


def bus_snapshot(data, axes, period, enabled=False):
    # Inspect the last complete flushed record. Never acquire a bus semaphore.
    layout = json.loads((data / "shm.json").read_text())
    check_layout(layout, axes)
    width = SHM.size + layout["input_bytes"] + layout["output_bytes"]
    with (data / "shm.bin").open("rb") as file:
        require(file.read(8) == b"ROSHM001", "SHM format mismatch")
        n = (file.seek(0, 2) - 8) // width
        require(n > 0, "Empty SHM trace")
        file.seek(8 + (n-1)*width)
        raw = file.read(width)
    h = SHM.unpack_from(raw)
    require(h[4] == layout["instance_id"] and h[8:11] == (period, 8, 7) and h[5:7] == (127, 127)
            and not h[-1] & 5 and 0 <= time.monotonic_ns() - h[0] < 250_000_000,
            "Expected recent coherent seven-axis OP frame and live heartbeat")
    words = {p["slot"]: int.from_bytes(value, "little") for p, value in read_pdo(raw, layout)
             if p["direction"] == "in" and p["name"] == axes[p["slot"]]["inputs"]["status_word"]}
    expected = 0x27 if enabled else 0x40
    require(len(words) == 7 and all(w & 0x6f == expected for w in words.values()),
            f"Unexpected CiA 402 status (enabled={enabled}): {words}")
    return dict(mono_ns=h[0], instance_id=h[4], online=h[5], op=h[6], period_us=h[8],
                master_state=h[9], connected=h[10], status_words=[words[i] for i in range(7)])


def capture_bus(stack, enabled=False):
    def ready():
        frame = bus_snapshot(stack.data, stack.axes, stack.cfg["period_us"], enabled)
        stack.compat["enabled" if enabled else "disabled"] = frame
        return True

    stack.wait("SHM OP / CiA 402", ready)
    save(stack.run / "compatibility.json", stack.compat)


def runtime(stack, effective, info, state):
    cfg = stack.cfg
    r = effective["robot"]
    master = r["master"]
    model = stack.repos["app"] / "config/robots/talon"
    sim = yaml.safe_load((stack.settings / "mujoco.yaml").read_text())
    require(r["name"] == "talon" and effective["device"]["id"] == "talon_001"
            and r["master_type"] == "mujoco" and r["ecat_id"] == master["id"] == sim["ecat_id"] == stack.master_id
            and master["cycle"] == sim["cycle_time_us"] == cfg["period_us"] and master["state"] == "op"
            and r["hardware_config"] == sim["hardware_config"] == str(model / "hardware.yaml")
            and sim["model"] == str(model / "mjcf/scene.xml") and r["urdf"] == str(model / "robot.urdf"),
            "App / simulator configuration mismatch")
    require(len(r["hardware"]) == len(state["joint_states"]) == state["hw_state"]["joint_num"] == 7,
            "Axis count mismatch")
    for d, axis, joint in zip(stack.axes, r["hardware"], state["joint_states"]):
        require(axis["id"] == joint["id"] == d["id"] and axis["joint_name"] == joint["name"] == d["joint_name"]
                and all(axis[k][key] == val for k in ("transform", "inputs", "outputs")
                        for key, val in d[k].items()), f"Effective axis mismatch: {d['joint_name']}")
    require(len(info["joint_infos"]) == 7, "Invalid robot info axis count")
    for d, joint in zip(stack.axes, info["joint_infos"]):
        require(joint["id"] == d["id"] and joint["name"] == d["joint_name"]
                and joint["unit_name"] == "rad" and joint["zero_offset"] == d["transform"]["offset_pos_cnt"]
                and all(joint[k] == d["transform"][k] for k in ("pos_per_unit", "vel_per_unit", "ratio",
                                                               "load_torque_per_unit", "torque_per_unit")),
                f"Robot info disagrees with transform for {d['joint_name']}")
    owner = stack.client.call("/api/control/status")
    require(owner["has_owner"] is False and state["robot_state"] == "IDLE"
            and all(state[k] is False for k in ("is_enabled", "is_running", "control_active", "motion_busy"))
            and not state["rci"]["enabled"] and not state["rci"]["closing"] and state["work_mode"] == "position",
            "Talon must be disabled, idle, in position mode with no HTTP owner or RCI")
    api = stack.compat["reference"]["api"]
    require(api["reviewed"] and info["controller"]["api_version"] == api["version"]
            and info["controller"]["shm_abi_version"] == 2 and info["info_schema_version"] == 2,
            "Unverified API version, robot info schema or SHM ABI")
    stack.compat.update(scope="MuJoCo Talon 7 / CSP", excluded=["实机总线时序", "真实力矩", "6061 模式反馈"],
                        http_owner=False, rci=False, fsm="IDLE", axes=[d["joint_name"] for d in stack.axes])
    capture_bus(stack)
    stack.compat["ready"] = True
    save(stack.run / "compatibility.json", stack.compat)
