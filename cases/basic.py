"""Bootstrap checks against the private MuJoCo subprocess only."""
import json
import math
import signal
import time

from rocos_test.compatibility import capture_bus
from rocos_test.records import frames, joints, lines, save


class Deviation(AssertionError):
    """An observed deviation, as distinct from unavailable evidence."""


def require(condition, message):
    if not condition:
        raise Deviation(message)


def startup(stack):
    state = stack.client.state()
    require(state["robot_state"] == "IDLE" and not state["is_enabled"], "Invalid initial state")
    require(len(state["joint_states"]) == 7, "Unexpected joint count")
    require(not state["is_running"] and not state["motion_busy"], "Unexpected activity")
    with stack.client.control_lease():
        stack.client.call("/api/control/heartbeat", {})
    require(stack.client.call("/api/control/status")["has_owner"] is False, "Control lease not released")
    stack.compat["lease_checked"] = True
    save(stack.run / "compatibility.json", stack.compat)
    save(stack.run / "diagnostics.json", stack.client.call("/api/logs"))


def motion(stack, run_lua=False):
    """Exercise one short motion after confirming this run owns the simulator."""
    startup(stack)
    stack.verify_owner()
    client = stack.client
    with client.control_lease():
        try:
            client.call("/api/robot/enable", {})
            stack.wait("enable", lambda: client.state()["robot_state"] == "STOPPED")
            capture_bus(stack, enabled=True)
            state = client.state()
            require(state["is_enabled"] and state["robot_state"] == "STOPPED"
                    and not state["motion_busy"], "Expected enabled holding state")
            target = [j["position"] for j in state["joint_states"]]
            target[0] += 0.01
            if run_lua:
                run_script(stack, target)
            else:
                client.call("/api/robot/movej", {"joints": target, "velocity": 0.1,
                                                  "acceleration": 0.5, "jerk": 2.0})
                # Invalid joint count must fail at validation without starting another motion.
                rejected = json.loads(client.read(client.control, "/api/robot/movej", {"joints": []}))
                require(not rejected["success"] and rejected["code"] == 1003, "Missing parameter rejection")
            stack.wait("motion complete", lambda: client.state()["robot_state"] == "STOPPED")
        finally:
            state = client.state()
            if state["motion_busy"]:
                client.call("/api/robot/stop", {})
                stack.wait("stop", lambda: not client.state()["motion_busy"])
            if client.state()["is_enabled"]:
                client.call("/api/robot/disable", {})
    stack.wait("disabled", lambda: client.state()["robot_state"] == "IDLE")


def trace(stack):
    motion(stack)


def lua(stack):
    motion(stack, run_lua=True)


def run_script(stack, target):
    client = stack.client
    back = target.copy()
    back[0] -= 0.01
    def move(q):
        return "robot.MoveJ({" + ",".join(str(x) for x in q) + "}, 0.1, 0.5, 2)"
    loaded = client.call("/api/script/upload", {"filename": "trace_check.lua",
                                                 "source": move(target) + "\n" + move(back)})
    require(loaded["state"] == "LOADED", "Script did not load")
    client.call("/api/script/run", {})

    def completed():
        status = client.call("/api/script/status")
        require(status["script_id"] == loaded["script_id"], "Script changed")
        require(status["state"] not in ("FAILED", "STOPPED"), "Script execution failed")
        return status["state"] == "COMPLETED"

    try:
        stack.wait("Lua completion", completed)
    except BaseException:
        client.call("/api/script/stop", {})
        raise


def collect(stack, seconds):
    deadline = time.monotonic() + seconds + 0.2
    while time.monotonic() < deadline:
        stack.check()
        time.sleep(0.05)


def heartbeat(stack):
    startup(stack)
    collect(stack, stack.cfg["blackbox"]["before_s"])
    stack.verify_owner()
    state = stack.client.state()
    require(not state["is_enabled"] and state["robot_state"] == "IDLE", "Unsafe fault injection state")
    sim = stack.children["mujoco"]
    stack.check()
    cursor = stack.client.call("/api/logs")["next_id"]

    def events():
        return stack.client.call("/api/logs?after=" + cursor)["events"]

    try:
        sim.send_signal(signal.SIGSTOP)
        stack.wait("heartbeat timeout", lambda: any(e["code"] == -1008 for e in events()))
    finally:
        sim.send_signal(signal.SIGCONT)
    stack.wait("master resumed", lambda: any(e["kind"] == "heartbeat_resumed"
                                              for e in lines(stack.data / "bus.jsonl", partial=True)))
    save(stack.run / "diagnostics.json", events())
    collect(stack, stack.cfg["blackbox"]["after_s"])


def verify_movej(data, motions, checks):
    # These smoke cases intentionally command a nonzero J1 displacement.
    # Check direction and progress, without imposing a trajectory tolerance.
    samples = {}
    for _, header, raw in frames(data / "control.bin"):
        if not header[3]:
            continue
        key = (header[3], header[4])
        require(header[13] == 7, f"Incorrect axis count for {key}")
        axis = next(joints(raw))
        position = axis["position"]
        require(axis["mode"] == 8 and math.isfinite(position), f"Invalid J1 feedback for {key}")
        first = samples.get(key, (position,))[0]
        samples[key] = first, position
    for move in motions:
        key = move["motion_id"], move["request_id"]
        if key not in samples:
            raise ValueError(f"No control frames for {key}")
        first, last = samples[key]
        target = move["parameters"]["joints"][0]
        checks.append(dict(step=f"MoveJ {key}", metric="J1 末次绝对偏差", operator="<",
                           expected=abs(first-target), actual=abs(last-target), unit="rad",
                           first=first, last=last, target=target, source="data/control.bin",
                           raw_result="PASS" if abs(last-target) < abs(first-target) else "FAIL"))
        require(abs(last - target) < abs(first - target), f"No J1 progress toward target for {key}")


def evidence(condition, message):
    if not condition:
        raise ValueError(message)


def verify(run, case, analysis):
    data = run / "data"
    if case == "heartbeat":
        evidence(analysis["fault_windows"] >= 1 and analysis["samples"]["shm"]["stale"],
                "Missing stale bus capture")
        windows = [json.loads(p.read_text()) for p in (run / "faults").glob("*/window.json")]
        evidence(any(not w["coverage"]["shm.bin"]["pre_short"]
                    and not w["coverage"]["shm.bin"]["post_short"]
                    and any(t["reason"] == "heartbeat_timeout" for t in w["triggers"]) for w in windows),
                "Missing full pre/post-trigger SHM history")
        if "control" in analysis["samples"]:
            evidence(any(e.get("reason") == "heartbeat_timeout"
                        for e in lines(data / "blackbox/index.jsonl")), "Missing live heartbeat trigger")
    if case in ("trace", "lua"):
        verify_movej(data, analysis["motions"], analysis.setdefault("checks", []))
    if case == "lua":
        calls = [r for r in lines(data / "commands.jsonl") if r.get("method") == "LUA"]
        evidence(analysis["lua_scripts"] == 1 and len(calls) == 2 and
                [r["line"] for r in calls] == [1, 2] and
                len({r["parent_id"] for r in calls}) == 1 and
                all(r["path"] == "lua/MoveJ" for r in calls), "Missing Lua command attribution")
        evidence([m["request_id"] for m in analysis["motions"]] == [r["request_id"] for r in calls]
                and all(m["outcome"] == "completed" for m in analysis["motions"]),
                "Lua motions did not both complete")
        return
    if case != "trace":
        return
    evidence(len(analysis["motions"]) == 1 and analysis["motions"][0]["outcome"] == "completed",
            "Expected exactly one completed MoveJ")
    clip = next(e["clip"] for e in lines(data / "blackbox/index.jsonl")
                if e.get("reason") == "command_failure")
    rejected = next(e for e in lines(data / "commands.jsonl") if e.get("code") == 1003)
    captured = [stamp for stamp, _, _ in frames(data / f"blackbox/{clip}.bin")]
    evidence(captured and max(captured) > rejected["mono_ns"] and rejected["reason"],
            "Missing black box data after rejection")
    response = next(row for row in lines(data / "commands.jsonl")
                    if row["kind"] == "response" and row["path"] == "/api/robot/movej")
    motion = response["motion_id"]
    require(motion and response["success"] and response["code"] == 0, "MoveJ was not accepted")
    events = [e for e in lines(data / "events.jsonl") if e["motion_id"] == motion]
    require([e["to"] for e in events] == ["STARTING", "RUNNING", "STOPPED"],
            f"Unexpected FSM path: {events}")
    evidence(events[-1]["terminal"] and events[-1]["origin_id"] == response["request_id"],
            "Lost motion/request correlation")
