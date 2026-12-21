"""Live scenarios. Only the supervisor's private Stack can be targeted."""
from contextlib import contextmanager, nullcontext
import hashlib
import json
import urllib.error
import urllib.request
import uuid
from xml.etree import ElementTree

from cases.basic import require, startup
from rocos_test.compatibility import capture_bus
from rocos_test.lifecycle import idle_errors
from rocos_test.matrix import HTTP, SCRIPTS, calls, rejection


def idle(stack):
    stack.verify_owner()
    state = stack.client.state()
    require(state["robot_state"] == "IDLE" and not any(state[k] for k in
            ("is_enabled", "motion_busy", "control_active", "is_running")) and
            not state["rci"]["enabled"] and not state["rci"]["closing"] and
            state["work_mode"] == "position", "Expected inactive position-mode IDLE")
    require(not stack.client.call("/api/control/status")["has_owner"], "Unexpected control owner")
    capture_bus(stack)
    return [j["position"] for j in state["joint_states"]]


def preview(client, start, target):
    data = client.call("/api/robot/motion/preview", dict(motion_type="MoveJ", start_joints=start,
                       joints=target, velocity=0.1, acceleration=0.5, jerk=2))
    points = data.get("points", [])
    require(len(points) >= 2 and all(len(p["positions"]) == 7 for p in points) and
            all(a["time_from_start"] < b["time_from_start"] for a,b in zip(points,points[1:])) and
            all(abs(a-b)<1e-8 for a,b in zip(points[-1]["positions"],target)),
            "Invalid preview samples or endpoint")
    return data


def exchange(stack, op, row):
    """One explicit method, no implicit redirects or retries. Never archive raw responses."""
    client = stack.client
    code, condition = rejection(op)
    path, method = op["path"], op["method"]
    row.update(condition=condition, method=method, path=path, expected_code=code)
    if path in ("/api/control/acquire", "/api/control/takeover"):
        # Both clients are ours. Never take control from a pre-existing owner.
        first = client.call("/api/control/acquire", {"client_id": str(uuid.uuid4())})
        owner = first
        try:
            if path.endswith("takeover"):
                require(client.call("/api/control/status")["owner_client_id"] == first["client_id"],
                        "Lost the original test lease")
                owner = client.call(path, {"client_id": str(uuid.uuid4())})
                require(owner["client_id"] != first["client_id"] and owner["token"] != first["token"],
                        "Lease did not change")
            status = client.call("/api/control/status")
            require(status["has_owner"] and status["owner_client_id"] == owner["client_id"],
                    "Owner readback mismatch")
        finally:
            client.headers = {"X-Rocos-Client-Id": owner["client_id"], "X-Rocos-Control-Token": owner["token"]}
            try:
                client.call("/api/control/release", {})
            finally:
                client.headers = {}
        return
    if path.endswith("/preview"):
        q = row["before"]
        preview(client, q, [q[0]+0.01, *q[1:]])
        return
    query = ""
    if path.endswith("/mesh"):
        query = "?path=meshes/base_link.STL"
    if path == "/api/script/download":
        query = "?filename=probe.lua"
        (stack.settings / "scripts/probe.lua").write_text("return 42\n")
    port = client.diagnostics if path.startswith("/api/logs") else client.control
    body = b"{}" if method == "POST" else None
    headers = {}
    if op["body"] == "application/octet-stream":
        # Non-empty inert bytes, no importable package.
        body = b"not-a-zip"
    if body:
        headers["Content-Type"] = op["body"] if op["body"] != "none" else "application/json"
    request = urllib.request.Request(f"http://127.0.0.1:{port}{path}{query}", body, headers, method=method)
    try:
        response = client.http.open(request, timeout=6)
    except urllib.error.HTTPError as exc:
        row["http"] = exc.code
        with exc:
            if exc.headers.get_content_type() == "application/json":
                try:
                    payload = json.loads(exc.read(65536))
                    if isinstance(payload, dict):
                        row["code"] = payload.get("code")
                except (UnicodeError, json.JSONDecodeError):
                    row["invalid_error_json"] = True
        require(False, f"{method} {path}: HTTP {exc.code}, code {row.get('code')}, expected HTTP 200 / {code}")
    with response:
        mime = response.headers.get_content_type()
        row.update(http=response.status, media=mime)
        require(response.status == 200 and response.geturl() == request.full_url, "Unexpected HTTP result")
        require(mime == ("application/json" if code else op["media"]), f"{path}: content type {mime}")
        if mime == "text/event-stream":
            return
        raw = response.read(16*1024**2+1)
        require(len(raw) <= 16*1024**2, "Oversized response")
        row.update(bytes=len(raw), sha256=hashlib.sha256(raw).hexdigest())
        if mime != "application/json":
            require(bool(raw), "Empty download")
            if path.endswith("/urdf"):
                require(ElementTree.fromstring(raw).tag == "robot", "Invalid robot XML")
            if path.endswith("/mesh"):
                mesh = stack.repos["app"] / "config/robots/talon/meshes/base_link.STL"
                require(raw == mesh.read_bytes(), "Mesh differs from target model")
            if path.endswith("/download"):
                require(raw == b"return 42\n", "Script download mismatch")
            if path.endswith("/latest"):
                require(bool(response.headers.get("X-Rocos-Log-Snapshot-Time")), "Missing snapshot time")
            return
        payload = json.loads(raw)
    row["code"] = payload.get("code")
    require(payload.get("success") is (code == 0) and type(row["code"]) is int and
            row["code"] == code and isinstance(payload.get("message"), str),
            f"{method} {path}: expected {code}, received {row['code']}")
    if code:
        require(bool(payload["message"]), "Missing rejection reason")
        row["reject"] = [[method, path, code]]
        return
    data = payload.get("data")
    require(isinstance(data, dict) and not set(op["fields"]).difference(data), f"Invalid data: {path}")
    if path.endswith("/state"):
        require(data["robot_state"] == "IDLE" and len(data["joint_states"]) == 7, "Invalid idle state")
    if path.endswith("/enabled"):
        require(data["enabled"] is False, "Unexpected enable feedback")
    if path.endswith("/info"):
        require(len(data["joint_infos"]) == 7, "Wrong model")
    row["keys"] = sorted(data)


@contextmanager
def lease(stack, power=False):
    c = stack.client
    with c.control_lease():
        try:
            if power:
                stack.verify_owner()
                c.call("/api/robot/enable", {})
                stack.wait("STOPPED", lambda: c.state()["robot_state"] == "STOPPED")
                capture_bus(stack, enabled=True)
            yield
        finally:
            state = c.state()
            if state["rci"]["enabled"]:
                c.call("/api/robot/rci/disable", {})
                stack.wait("RCI close", lambda: not c.state()["rci"]["enabled"])
            if c.state()["motion_busy"]:
                c.call("/api/robot/stop", {})
                stack.wait("motion stop", lambda: not c.state()["motion_busy"])
            if c.state()["is_enabled"]:
                c.call("/api/robot/disable", {})
                stack.wait("disable", lambda: c.state()["robot_state"] == "IDLE")


def script(stack, case, row, folder, already_owned=False):
    debug = case == "script-debug"
    path = SCRIPTS["lua-read" if debug else case]
    source = path.read_text()
    (folder / path.name).write_text(source)
    row.update(source=path.name, sha256=hashlib.sha256(source.encode()).hexdigest(), calls=calls(path))
    c = stack.client
    if case == "lua-movej":
        require(max(map(abs,row["before"])) < .001, "MoveJ fixture requires the Talon origin")
        q = [.01] + [0]*6
        preview(c, row["before"], q)
        preview(c, q, [0]*7)
    with nullcontext() if already_owned else lease(stack, case == "lua-movej"):
        def send(op, **args):
            return c.call("/api/script/"+op, args)

        loaded = send("upload", filename=path.name, source=source)
        require(loaded["state"] == "LOADED", "Script failed to load")
        row["script_id"] = loaded["script_id"]

        def reached(state):
            status = c.call("/api/script/status")
            require(status["script_id"] == row["script_id"], "Script changed")
            require(status["state"] not in ("FAILED", "STOPPED"), f"{case} failed at line {status['line']}")
            row["script_state"] = status["state"]
            row["line"] = status["line"]
            return status["state"] == state

        if case == "lua-idle":
            cursor = c.call("/api/logs")["next_id"]
        if debug:
            send("breakpoint/add", filename=path.name, line=6)
        try:
            send("run")
            if debug:
                stack.wait("breakpoint", lambda: reached("PAUSED"))
                require(row["line"] == 6, "Wrong breakpoint line")
                send("breakpoint/remove", filename=path.name, line=6)
                send("step")
                stack.wait("single step", lambda: reached("PAUSED") and row["line"] != 6)
                send("breakpoint/clear")
                send("resume")
            stack.wait("script completion", lambda: reached("COMPLETED"))
        finally:
            state = c.call("/api/script/status")
            if state["script_id"] == row["script_id"] and state["state"] in ("RUNNING","PAUSED","PAUSING"):
                send("stop")
                stack.wait("script stop", lambda: c.call("/api/script/status")["state"] in
                           ("STOPPED","COMPLETED","FAILED"))
        if case == "lua-idle":
            def diagnostics():
                page = c.call("/api/logs?after="+cursor)
                require(not page["gap"], "Diagnostic gap in idle test")
                if len(page["events"]) < 4:
                    return False
                require(idle_errors(page["events"]), "Unrelated or malformed rejection diagnosis")
                row["diagnostic_ids"] = [e["id"] for e in page["events"]]
                return True
            stack.wait("expected idle rejections",diagnostics)
        if case in ("lua-invalid", "lua-idle"):
            row["reject"] = [["LUA", "lua/"+n, -3006] for _, n in calls(path)
                             if n.startswith("Move") or n.endswith("Motion")]
        if case in ("lua-frames", "lua-payload"):
            snapshot = stack.run / ("test-frames.yaml" if case == "lua-frames" else "test-load.yaml")
            require(snapshot.is_file() and snapshot.stat().st_size > 0, "No isolated file evidence")
            (folder / snapshot.name).write_bytes(snapshot.read_bytes())


def execute(stack, case, row, folder):
    c = stack.client
    from . import owned, paths
    if case in owned.OWNED:
        owned.execute(stack,case,row,folder)
    elif case in owned.NEW_LUA:
        paths.execute_lua(stack,case,row,folder)
    elif case in HTTP:
        exchange(stack, HTTP[case], row)
    elif case in SCRIPTS or case == "script-debug":
        script(stack, case, row, folder)
    elif case == "startup":
        startup(stack)
    elif case == "competition":
        with lease(stack):
            owner = c.call("/api/control/status")["owner_client_id"]
            other = type(c)(stack.cfg)
            response = json.loads(other.read(other.control, "/api/control/acquire", {"client_id":str(uuid.uuid4())}))
            require(response["success"] is False and response["code"] == 3008 and
                    c.call("/api/control/status")["owner_client_id"] == owner, "Competition was not rejected")
            row["reject"] = [["POST", "/api/control/acquire", 3008]]
    elif case in ("power","pause-resume","pause-stop","rci-ready"):
        with lease(stack, True):
            if case == "rci-ready":
                c.call("/api/robot/rci/enable", {})
                stack.wait("RCI", lambda: c.state()["robot_state"] == "RCI")
                require(c.call("/api/robot/rci/status")["enabled"], "Missing RCI standby")
                c.call("/api/robot/rci/disable", {})
                stack.wait("RCI exit", lambda: c.state()["robot_state"] == "STOPPED")
            elif case.startswith("pause-"):
                start = row["before"]
                require(max(map(abs,start)) < .001, "Expected Talon origin")
                target = [.01]+[0]*6
                preview(c,start,target)
                c.call("/api/robot/movej", dict(joints=target,velocity=.005,acceleration=.5,jerk=2))
                stack.wait("RUNNING", lambda: c.state()["robot_state"] == "RUNNING")
                c.call("/api/robot/pause", {})
                stack.wait("PAUSED", lambda: c.state()["robot_state"] == "PAUSED")
                require(c.state()["motion_busy"], "Task lost during pause")
                c.call("/api/robot/"+case.split("-")[1], {})
                stack.wait("motion terminal", lambda: c.state()["robot_state"] == "STOPPED")
    else:
        raise ValueError(case)
