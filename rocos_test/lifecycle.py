"""Correlate HTTP and Lua requests with asynchronous controller outcomes."""
from collections import defaultdict
import json
import re

MOTION_PATHS = {"/api/robot/" + name for name in ("movej", "movej_ik", "movel", "movel_fk", "movec")}
START_EVENTS = {"EventStartReq", "EventServoReq"}
TERMINAL_STATES = {"STOPPED", "IDLE", "DISABLING", "RCI", "ERROR_STATE"}


IDLE_ERRORS = (
    r"Pause rejected: current motion does not support pausing; state=IDLE, motion_ptr=0x[0-9a-f]+[.]",
    r"Resume rejected: current motion does not support resuming; state=IDLE, motion_ptr=0x[0-9a-f]+[.]",
    r"Stop rejected: current motion does not support stopping; state=IDLE, motion_ptr=0x[0-9a-f]+[.]",
    r"ResetFault rejected: state=IDLE is not ERROR_STATE[.]",
)


def idle_errors(events):
    # Only the four intended Robot diagnostics, in order, from a dedicated script window.
    return len(events)==4 and all(
        e["level"]=="error" and e["module"]=="Robot" and e.get("code") is None and
        re.fullmatch(pattern,e["message"]) for e,pattern in zip(events,IDLE_ERRORS))


def validate(run, manifest, analysis, lines):
    data = run / "data"
    case = manifest.get("case")
    if not case and (run / "result.json").exists():
        case = json.loads((run / "result.json").read_text()).get("case")
    strict = manifest.get("format", 1) >= 2
    errors = analysis["errors"]

    def failure(message):
        analysis["failures"].append(message)
        errors.append(message)

    if manifest.get("format", 1) >= 3:
        path = run / "compatibility.json"
        compatibility = json.loads(path.read_text()) if path.exists() else {}
        analysis["compatibility"] = {}
        for key in ("disabled", "enabled"):
            frame = compatibility.get(key)
            if not frame:
                continue
            expect = 0x40 if key == "disabled" else 0x27
            if ((frame.get("online"), frame.get("op"), frame.get("connected"), frame.get("period_us"),
                 frame.get("master_state")) == (127, 127, 7, 1000, 8)
                    and len(frame.get("status_words", [])) == 7
                    and all(word & 0x6f == expect for word in frame["status_words"])):
                analysis["compatibility"][key] = frame
            else:
                errors.append(f"Invalid {key} bus evidence")
        if not compatibility.get("ready") or not compatibility.get("disabled"):
            errors.append("Missing compatibility checks")
        if case not in ("up", "campaign") and not compatibility.get("lease_checked"):
            errors.append("Missing HTTP lease evidence")
        if case in ("trace", "lua") and not compatibility.get("enabled"):
            errors.append("Missing drive enable evidence")
        if compatibility.get("ready"):
            if not compatibility.get("reference", {}).get("api", {}).get("reviewed"):
                errors.append("Missing API contract reference")
        for filename in ("info.json", "initial.json", "configuration/effective.yaml"):
            if not (run / filename).is_file():
                errors.append(f"Missing {filename}")

    rounds = []
    if case == "campaign" and (run / "rounds.json").exists():
        rounds = json.loads((run / "rounds.json").read_text())
    incident = analysis.get("expected_incident", {})
    interrupted = False
    simulator_lost = manifest.get("exits", {}).get("mujoco", 0) not in (0, -15)
    for name in ("execution", "final", "diagnostics"):
        path = run / (name + ".json")
        if not path.exists():
            if strict:
                errors.append(f"Missing {name}.json")
            continue
        info = json.loads(path.read_text())
        if name == "execution":
            interrupted = bool(info["errors"])
            errors.extend(info["errors"])
            analysis["failures"].extend(info.get("failures", []))
        elif name == "final":
            if info.get("robot_state") == "ERROR_STATE":
                failure("Controller ended in ERROR_STATE")
            if case != "up":
                if not info.get("robot_state") or not isinstance(info.get("is_enabled"), bool):
                    errors.append("Incomplete final state")
                elif info["is_enabled"] or info["robot_state"] != "IDLE":
                    report = errors.append if interrupted else failure
                    report("Controller did not return to disabled IDLE")
        else:
            if isinstance(info, dict) and info.get("gap"):
                errors.append(f"Diagnostics lost: {info['gap']}")
            events = info if isinstance(info, list) else info["events"]
            expected_ids = set()
            if "error_state" in incident:
                from .incidents import fault_diagnostics, feedback_warning
                expected_ids = fault_diagnostics(events)
                if not expected_ids:
                    errors.append("Missing exact injected fault diagnostics")
                else:
                    expected_ids.update(feedback_warning(events, incident, run))
            for step in rounds:
                if step["scenario"]=="lua-idle" and step.get("script_state")=="COMPLETED":
                    ids = step.get("diagnostic_ids",[])
                    selected = [e for e in events if e["id"] in ids]
                    if not idle_errors(selected) or len(set(ids))!=4 or expected_ids.intersection(ids):
                        errors.append("Missing scoped idle diagnostics")
                    else:
                        expected_ids.update(ids)
            for event in events:
                if event.get("id") in expected_ids:
                    continue
                if event["level"] in ("error", "critical") or (
                        event.get("code") == -1008 and case != "heartbeat"):
                    report = errors.append if simulator_lost and event.get("code") == -1008 else failure
                    report(f"Diagnostics {event['module']} {event.get('code')}: {event['message']}")

    if strict and not (data / "bus.jsonl").exists():
        errors.append("Missing bus.jsonl")
    bus = list(lines(data / "bus.jsonl"))
    if case == "heartbeat":
        if [e["kind"] for e in bus] != ["heartbeat_timeout", "heartbeat_resumed"]:
            errors.append("Expected exactly one bus timeout and recovery")
    elif "error_state" not in incident and (bus or analysis["samples"]["shm"]["stale"]):
        if case or strict:
            errors.append("Unexpected stale master or bus event")
    if not manifest["trace"]:
        return

    planned = []
    for row in rounds:
        for method, path, code in row.get("reject", []):
            planned.append((method, path, code, row["start_ns"], row["end_ns"]))
    expected_count = len(planned) + int(case == "trace")
    requests, responses, started, finished = {}, {}, {}, {}
    kinds = {"request": requests, "response": responses, "lua_started": started, "lua_finished": finished}
    summary = None
    heartbeat = []
    for row in lines(data / "commands.jsonl"):
        kind = row["kind"]
        if strict and row.get("run_id") != manifest["run_id"]:
            errors.append("Command belongs to a different run")
            continue
        if kind in kinds:
            rid = row["request_id"]
            if not rid or rid in kinds[kind]:
                errors.append(f"Duplicate or invalid {kind} ID {rid}")
            kinds[kind][rid] = row
        elif kind == "summary":
            if summary is not None:
                errors.append("Duplicate trace summary")
            summary = row
        elif kind.startswith("heartbeat_"):
            heartbeat.append((kind, row["code"]))
        else:
            errors.append(f"Unknown command record: {kind}")
    if case == "heartbeat":
        if heartbeat != [("heartbeat_timeout", -1008), ("heartbeat_resumed", 0)]:
            errors.append("Expected exactly one App timeout and recovery")
    elif heartbeat and not ("error_state" in incident and heartbeat == [("heartbeat_timeout",-1008),("heartbeat_resumed",0)]):
        errors.append("Unexpected App heartbeat loss")
    if not summary or summary["write_error"] or summary["dropped_cycles"] or summary["dropped_events"]:
        errors.append("Trace incomplete: check writer summary")
    elif summary["cycles"] != analysis["samples"]["control"]["count"]:
        errors.append("Control record count mismatch")
    if requests.keys() - responses.keys():
        errors.append(f"Missing responses: {sorted(requests.keys() - responses.keys())}")
    if responses.keys() - requests.keys():
        errors.append(f"Missing requests: {sorted(responses.keys() - requests.keys())}")
    if strict and (not requests or not summary or summary.get("requests") != len(requests)):
        errors.append("Request count mismatch")

    analysis.update(requests=len(requests), lua_scripts=len(started), lua_calls=0,
                    motions=[], expected_rejections=0)
    for rid in sorted(requests.keys() & responses.keys()):
        req, res = requests[rid], responses[rid]
        path = req["path"]
        lua = req["method"] == "LUA"
        if (path != res["path"] or req["mono_ns"] > res["mono_ns"] or res.get("elapsed_ns", -1) < 0
                or not lua and not 200 <= res.get("http_status", 0) < 300):
            errors.append(f"Invalid response for request {rid} {path}")
        if lua:
            analysis["lua_calls"] += 1
            parent = req["parent_id"]
            if (res.get("parent_id") != parent or parent not in started or parent not in finished
                    or req.get("script_id") != started[parent].get("script_id")
                    or not started[parent]["mono_ns"] <= req["mono_ns"] <= res["mono_ns"] <= finished[parent]["mono_ns"]
                    or not isinstance(req.get("parameters"), dict) or req.get("line", 0) <= 0
                    or path.startswith("lua/Move") and not req["parameters"]):
                errors.append(f"Invalid Lua parent or call metadata for request {rid}")
        if res.get("success") is False:
            expected = (case == "trace" and path == "/api/robot/movej" and req["method"] == "POST"
                        and res.get("code") == 1003 and res.get("parameters") == {"joints": []}
                        and res.get("motion_id") == 0 and res.get("reason"))
            for rule in planned:
                if (rule[:3] == (req["method"], path, res.get("code")) and
                        rule[3] <= req["mono_ns"] <= res["mono_ns"] <= rule[4] and
                        res.get("motion_id") == 0 and res.get("reason")):
                    planned.remove(rule)
                    expected = True
                    break
            if expected:
                analysis["expected_rejections"] += 1
            else:
                report = errors.append if res.get("code") == 3008 else failure
                report(f"Request {rid} {path} failed: {res.get('code')} {res.get('reason', '')}")
        elif req["method"] != "GET" and (res.get("success") is not True or res.get("code") not in (0, 100)):
            errors.append(f"Missing or invalid business result for request {rid} {path}")
        if res.get("success") and path in MOTION_PATHS and not res.get("parameters"):
            errors.append(f"Motion request {rid} missing parameters")
        if res.get("success") and path == "/api/script/run" and rid not in started:
            errors.append(f"Script run {rid} has no worker trace")
    if case == "trace":
        for rid, response in responses.items():
            if (requests.get(rid, {}).get("path") == "/api/robot/movej"
                    and response.get("parameters") == {"joints": []} and response.get("success")):
                failure(f"Invalid MoveJ accepted for request {rid}")
    if analysis["expected_rejections"] != expected_count:
        errors.append("Missing planned command rejection" if case == "campaign" else
                      "Expected exactly one invalid MoveJ rejection in trace case")
    if set(started) != set(finished):
        errors.append("Missing Lua start or finish")
    for rid in started.keys() & finished.keys():
        start, end = started[rid], finished[rid]
        if (requests.get(rid, {}).get("path") not in ("/api/script/run", "/api/script/step")
                or responses.get(rid, {}).get("script_id") != start["script_id"]
                or start["script_id"] != end["script_id"] or start["mono_ns"] > end["mono_ns"]
                or ((end["status"] != "completed" or end["code"] != 0) and incident.get("stop_request") != rid)
                or end.get("elapsed_ns", -1) < 0):
            errors.append(f"Script {rid} {end.get('status')} code={end.get('code')}")

    groups = defaultdict(list)
    previous = None
    for event in lines(data / "events.jsonl"):
        analysis["events"] += 1
        if strict and event.get("run_id") != manifest["run_id"]:
            errors.append("Event belongs to a different run")
            continue
        if previous and (event["from"] != previous["to"] or event["mono_ns"] < previous["mono_ns"]):
            errors.append(f"Broken FSM sequence at {event['event']}")
        previous = event
        if not event["accepted"] or ((event["code"] or event["to"] == "ERROR_STATE")
                                     and incident.get("error_state") != event["mono_ns"]):
            failure(f"FSM {event['event']} {event['from']} -> {event['to']} code={event['code']}")
        if event["request_id"] and event["request_id"] not in requests:
            errors.append(f"FSM references unknown request {event['request_id']}")
        if event["motion_id"]:
            groups[event["motion_id"]].append(event)
        elif event["terminal"] or event["event"] in START_EVENTS:
            errors.append(f"Missing motion ID for {event['event']}")
    if not analysis["events"]:
        errors.append("No FSM events")
    if strict and summary and summary.get("events") != analysis["events"]:
        errors.append("FSM record count mismatch")
    if strict and previous and case != "up" and previous["to"] != "IDLE":
        errors.append("FSM trace did not end in IDLE")
    for rid, res in responses.items():
        if res["motion_id"] and res["motion_id"] not in groups:
            errors.append(f"Request {rid} references unknown motion {res['motion_id']}")
        if res.get("success") and (res["path"] in MOTION_PATHS or res["path"].startswith("lua/Move")):
            if not res["motion_id"] or not groups.get(res["motion_id"]) or groups[res["motion_id"]][0]["origin_id"] != rid:
                errors.append(f"Request {rid} has no correlated motion")
    for motion, events in groups.items():
        first, last = events[0], events[-1]
        rid = first["origin_id"]
        req, res = requests.get(rid, {}), responses.get(rid, {})
        if (not rid or first["request_id"] != rid or first["event"] not in START_EVENTS
                or first["to"] not in ("STARTING", "SERVOING") or not res.get("success")
                or res.get("motion_id") != motion or first["mono_ns"] < req.get("mono_ns", 0)
                or any(e["origin_id"] != rid for e in events)):
            errors.append(f"Motion {motion} has no consistent origin request")
        if (sum(e["terminal"] for e in events) != 1 or not last["terminal"]
                or last["to"] not in TERMINAL_STATES or last["elapsed_ns"] != last["mono_ns"] - first["mono_ns"]):
            errors.append(f"Motion {motion} missing or invalid terminal event")
            continue
        stopped = last["from"] == "STOPPING" or last["event"] == "EventStopped"
        failed = any(e["code"] or not e["accepted"] or e["to"] == "ERROR_STATE" for e in events)
        outcome = "failed" if failed else "stopped" if stopped else "completed"
        if (last.get("outcome", None if strict else outcome) != outcome
                or outcome == "completed" and last["event"] not in ("EventSuccessed", "EventAtTarget")
                or outcome == "stopped" and case != "up" and not any(
                    (row["scenario"] in ("pause-stop", "lua-stop", "owned-servo", "ui-jog", "ui-blur") or row["scenario"].startswith("owned-jog-")) and row["start_ns"] <= first["mono_ns"]
                    <= last["mono_ns"] <= row["end_ns"] for row in rounds)):
            errors.append(f"Motion {motion} unexpected terminal outcome {last['event']}")
        analysis["motions"].append(dict(motion_id=motion, request_id=rid, parent_id=req.get("parent_id"),
                                        script_id=req.get("script_id"), line=req.get("line"),
                                        path=req.get("path"), outcome=outcome, code=last["code"],
                                        request_elapsed_ns=res.get("elapsed_ns"),
                                        elapsed_ns=last["elapsed_ns"], event=last["event"],
                                        parameters=req.get("parameters", res.get("parameters", {}))))
    analysis["motions_finished"] = len(analysis["motions"])
