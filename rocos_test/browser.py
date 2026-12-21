"""Playwright operates Viz. Python observes only the already owned controller."""
import json
import os
import signal
import subprocess
import time

from cases.basic import require, evidence
from .ui_cases import REJECTIONS, verify_links
from .matrix import ROOT, SCRIPTS, calls
from .provenance import digest
from .records import frames, save


def exercise(stack, case, row, folder):
    stack.verify_owner()
    port = stack.cfg["viz_port"]
    owner = subprocess.check_output(["fuser", "-n", "tcp", str(port)], stderr=subprocess.DEVNULL)
    evidence(owner.split() == [str(stack.children["viz"].pid).encode()], "Unexpected Viz listener")
    if case=="ui-packages":
        from cases.owned import example_tool
        (folder/"fixture.zip").write_bytes(example_tool())
    if case in REJECTIONS:
        _,target,code=REJECTIONS[case]
        row["reject"]=[["POST",target,code]]
    path = SCRIPTS["lua-read"]
    args = ["node", ROOT/"rocos_test/viz.cjs", stack.repos["viz"], str(port),
            str(stack.client.control), case, folder, path]
    deadline = time.monotonic()+70
    with (folder/"browser.log").open("w") as output:
        child = subprocess.Popen(args, stdout=output, stderr=subprocess.STDOUT, start_new_session=True)
        try:
            while child.poll() is None:
                stack.check()
                if case=="ui-logs" and "fault_begin" not in row and (folder/"stationary.ready").exists():
                    from cases.owned import TestClient, fault
                    fault(TestClient(stack,row,folder))
                    (folder/"recovered.ready").touch(exist_ok=False)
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
    if case=="ui-tooling":
        require(stack.client.call("/api/robot/load_params")["mass"]==.25 and
                "ui_fixture" not in stack.client.call("/api/robot/tool_frames")["names"],"Tooling readback")
    if case=="ui-packages":
        tools=stack.client.call("/api/robot/tool_packages")["tools"]
        require([tool["name"] for tool in tools]==["test_fixture"],"Imported package not registered")
        from zipfile import ZipFile
        with ZipFile(folder/"fixture.zip") as sent, ZipFile(folder/"export.zip") as saved:
            for name in sent.namelist():
                require(saved.read(name)==sent.read(name),"Exported tool content mismatch")
    if case in ("ui-lua","ui-debug"):
        status = stack.client.call("/api/script/status")
        require(status["state"] == "COMPLETED", "Unexpected script terminal state")
        row.update(script_id=status["script_id"], calls=calls(path), sha256=digest(path))
        (folder/path.name).write_bytes(path.read_bytes())
    stack.wait("Viz lease released", lambda: not stack.client.call("/api/control/status")["has_owner"])


def match_requests(network, row, commands):
    """Resolve overlaps only when the entire assignment is unique.

    Two stop requests can overlap while the renderer is processing a jog
    release. A later singleton can disambiguate an earlier interval. Never
    guess by request order or nearest timestamp.
    """
    pool={r["request_id"]:r for r in commands if r["kind"]=="request" and
          row["start_ns"]<=r["mono_ns"]<=row["end_ns"]}
    requests=[req for req in network["requests"]
              if req["method"]!="GET" or req["path"]=="/api/robot/info"]
    pending={}
    for index,req in enumerate(requests):
        start,end=int(req["start_ns"]),int(req.get("end_ns",0))
        skew=0 if "client" in req else 50_000_000
        pending[index]={rid for rid,r in pool.items() if
                        (req["method"],req["path"])==(r["method"],r["path"]) and
                        start-skew<=r["mono_ns"]<=end}
    resolved={}
    while pending:
        index=min(pending,key=lambda i:len(pending[i]))
        choices=pending.pop(index)
        evidence(len(choices)==1, f"{requests[index]['path']}: {len(choices)} trace candidates")
        rid=choices.pop()
        resolved[index]=pool[rid]
        for remaining in pending.values():
            remaining.discard(rid)
    return [(req,resolved[i]) for i,req in enumerate(requests)]


def correlate(run, row, commands, events):
    folder = run / row["directory"]
    network = json.loads((folder/"network.json").read_text())
    responses = {r["request_id"]:r for r in commands if r["kind"]=="response"}
    matched = set()
    links = []
    for req,trace in match_requests(network,row,commands):
        path,end=req["path"],int(req["end_ns"])
        rid = trace["request_id"]
        res = responses[rid]
        expected=REJECTIONS.get(row["scenario"])
        rejected=expected and (req.get("client"),path)==expected[:2]
        evidence(res["mono_ns"] <= end and res["http_status"] == req["status"] and
                 (res.get("success") is False and res.get("code")==expected[2] if rejected else
                  res.get("success") is True), f"Response mismatch: {path}")
        if path in ("/api/script/run","/api/script/upload"):
            evidence(res.get("script_id")==row["script_id"], "UI script ID mismatch")
        if path == "/api/script/upload":
            evidence(req.get("sha256")==row["sha256"], "UI source digest mismatch")
        matched.add(rid)
        links.append(dict(client=req.get("client"),code=res.get("code"),path=path, method=req["method"], request_id=rid,
                          start_ns=trace["mono_ns"], end_ns=res["mono_ns"],
                          script_id=res.get("script_id"), motion_id=res["motion_id"],
                          events=[e["event"] for e in events if e["request_id"]==rid]))
    writes = {r["request_id"] for r in commands if r["kind"]=="request"
              and r.get("method") in ("POST","DELETE","PUT","PATCH")
              and row["start_ns"] <= r["mono_ns"] <= row["end_ns"]}
    evidence(writes <= matched, "Unattributed write during T1")
    verify_links(row["scenario"],links)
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
