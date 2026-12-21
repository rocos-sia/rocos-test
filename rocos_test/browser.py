"""Playwright operates Viz. Python observes only the already owned controller."""
import json
import os
import signal
import subprocess
import time

from cases.basic import require, evidence
from .matrix import ROOT, SCRIPTS, calls
from .provenance import digest
from .records import frames, save


def exercise(stack, case, row, folder):
    stack.verify_owner()
    port = stack.cfg["viz_port"]
    owner = subprocess.check_output(["fuser", "-n", "tcp", str(port)], stderr=subprocess.DEVNULL)
    evidence(owner.split() == [str(stack.children["viz"].pid).encode()], "Unexpected Viz listener")
    path = SCRIPTS["lua-read"]
    args = ["node", ROOT/"rocos_test/viz.cjs", stack.repos["viz"], str(port),
            str(stack.client.control), case, folder, path]
    deadline = time.monotonic()+70
    with (folder/"browser.log").open("w") as output:
        child = subprocess.Popen(args, stdout=output, stderr=subprocess.STDOUT, start_new_session=True)
        try:
            while child.poll() is None:
                stack.check()
                if time.monotonic()>deadline:
                    raise TimeoutError("Browser timed out")
                time.sleep(.1)
        finally:
            if child.poll() is None:
                os.killpg(child.pid,signal.SIGTERM)
                try:
                    child.wait(timeout=4)
                except subprocess.TimeoutExpired:
                    os.killpg(child.pid,signal.SIGKILL)
                    child.wait()
    if child.returncode:
        if child.returncode == 2:
            require(False, "Browser assertion failed, inspect browser.log")
        raise RuntimeError("Browser unavailable or incomplete, inspect browser.log")
    if case == "ui-lua":
        status = stack.client.call("/api/script/status")
        require(status["state"] == "COMPLETED", "Unexpected script terminal state")
        row.update(script_id=status["script_id"], calls=calls(path), sha256=digest(path))
        (folder/path.name).write_bytes(path.read_bytes())
    stack.wait("Viz lease released", lambda: not stack.client.call("/api/control/status")["has_owner"])


def correlate(run, row, commands, events):
    folder = run / row["directory"]
    network = json.loads((folder/"network.json").read_text())
    responses = {r["request_id"]:r for r in commands if r["kind"]=="response"}
    matched = set()
    links = []
    for req in network["requests"]:
        path = req["path"]
        if req["method"] == "GET" and path != "/api/robot/info":
            continue
        start, end = int(req["start_ns"]), int(req.get("end_ns",0))
        # Browser event delivery may trail the kernel. Reject non-unique matches.
        candidates = [r for r in commands if r["kind"]=="request" and
                      (r["method"],r["path"]) == (req["method"],path) and
                      r["request_id"] not in matched and row["start_ns"] <= r["mono_ns"] <= row["end_ns"]
                      and start-50_000_000 <= r["mono_ns"] <= end]
        evidence(len(candidates)==1, f"{path}: {len(candidates)} trace candidates")
        trace = candidates[0]
        rid = trace["request_id"]
        res = responses[rid]
        evidence(res["mono_ns"] <= end and res["http_status"] == req["status"] and
                 res.get("success") is True, f"Response mismatch: {path}")
        if path in ("/api/script/run","/api/script/upload"):
            evidence(res.get("script_id")==row["script_id"], "UI script ID mismatch")
        if path == "/api/script/upload":
            evidence(req.get("sha256")==row["sha256"], "UI source digest mismatch")
        matched.add(rid)
        links.append(dict(path=path, method=req["method"], request_id=rid,
                          start_ns=trace["mono_ns"], end_ns=res["mono_ns"],
                          script_id=res.get("script_id"), motion_id=res["motion_id"],
                          events=[e["event"] for e in events if e["request_id"]==rid]))
    writes = {r["request_id"] for r in commands if r["kind"]=="request"
              and r.get("method") in ("POST","DELETE","PUT","PATCH")
              and row["start_ns"] <= r["mono_ns"] <= row["end_ns"]}
    evidence(writes <= matched, "Unattributed write during T1")
    required = {"/api/robot/info","/api/control/acquire","/api/control/release"}
    if row["scenario"] != "ui-connect":
        required.update(("/api/robot/enable","/api/robot/disable"))
    if row["scenario"] == "ui-lua":
        required.update(("/api/script/upload","/api/script/run"))
    evidence(required <= {x["path"] for x in links}, "Incomplete UI evidence")
    for path in required - {"/api/robot/info"}:
        require(sum(x["path"]==path for x in links)==1, f"Duplicate UI write: {path}")
    require(all(x["path"] in required or x["path"]=="/api/control/heartbeat" for x in links),
            "Unexpected UI command")
    # Keep sample ordinals and SHM instance. No timestamp interpolation across gaps.
    for stream in ("shm","control"):
        for i,(stamp,h,_) in enumerate(frames(run/"data"/(stream+".bin"),partial=True)):
            if not row["start_ns"] <= stamp <= row["end_ns"]:
                continue
            if stream=="shm" and (h[4]!=row["instance"] or h[-1]&5):
                continue
            for link in links:
                distance = max(link["start_ns"]-stamp, stamp-link["end_ns"], 0)
                if distance < link.get(stream,{}).get("distance_ns",float("inf")):
                    link[stream] = dict(index=i, mono_ns=stamp, distance_ns=distance)
    save(folder/"links.json", dict(instance=row["instance"], links=links))
    limit = json.loads((run/"manifest.json").read_text())["environment"]["stale_us"]*1000
    for link in links:
        evidence(link.get("shm",{}).get("distance_ns",float("inf")) <= limit,
                 f"No timely SHM evidence: {link['path']}")
    row["correlated"] = len(links)
