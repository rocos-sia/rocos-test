"""T0 business effects. All mutations are local to a cold, disposable Talon stack."""
import io
import json
import signal
import socket
import time
import urllib.request
from zipfile import ZipFile

import yaml
from cases.basic import require, evidence
from rocos_test.compatibility import capture_bus
from rocos_test.records import save, lines

ROBOT = "/api/robot/"
# Each entry names the positive operations which must appear in Trace.
OPERATIONS = {
    "frames": "tool_frame object_frame active_tool_frame active_object_frame frames/save frames/load "
              "DELETE:tool_frame DELETE:object_frame /calibration/tool /calibration/object",
    "payload": "load_params load_params/save",
    "packages": "tool_packages/import tool_packages/reload tool_package/overrides tool_package/installation "
                "GET:tool_package/export GET:tool_package/installation GET:tool_package/asset",
    "six-point": "/calibration/pose /calibration/run GET:/calibration/result /calibration/save",
    "workmode": "workmode servo/mode",
    "servo": "servo/start servo/stop",
    "script-control": "/script/upload /script/run /script/pause /script/resume /script/stop",
    "fault-reset": "reset",
    **{"jog-"+k: "jog/"+k+" jog/stop" for k in ("joint","cartesian","nullspace","svd")},
    **{k: k.split("-")[0]+" wait_move" for k in ("movel","movel_fk","movej_ik","movec-center","movec-points")},
}


def operation(token):
    verb, _, path = token.rpartition(":")
    return (verb or "POST", "/api"+path if path.startswith("/") else ROBOT+path)


OWNED = {"owned-"+key: [operation(t) for t in value.split()] for key,value in OPERATIONS.items()}
SEED = [0, .18, 0, -.36, 0, .18, 0]
HOME = [0.0]*7
JOINT = dict(velocity=.35, acceleration=1., jerk=5.)
LINE = dict(velocity=.012, acceleration=.08, jerk=.5)
LUA_PATHS = {"lua-"+k:k for k in ("movel","movel_fk","movej_ik","movec-center","movec-points")}
LUA_CONTROL = ("lua-pause-resume", "lua-stop", "lua-reset")
NEW_LUA = (*LUA_PATHS, *LUA_CONTROL)


def pose(x=0.,y=0.,z=0.,orientation=None):
    return dict(position=dict(x=x,y=y,z=z), orientation=orientation or dict(x=0.,y=0.,z=0.,w=1.))


def xyz(frame):
    return [frame["position"][k] for k in "xyz"]


def joints(state):
    return [s["position"] for s in state["joint_states"]]


def is_close(a,b,tolerance):
    return len(a)==len(b) and all(abs(x-y)<=tolerance for x,y in zip(a,b))


def example_tool():
    # Small synthetic tool, no product assets or local files in the upload.
    stream = io.BytesIO()
    with ZipFile(stream,"w") as z:
        z.writestr("test_fixture/tool.yaml", "schema_version: 1\nname: test_fixture\npackage_version: 1.0.0\n"
                   "model: {urdf: fixture.urdf}\ntcp: {position: [0,0,0.02], orientation: [0,0,0,1]}\n")
        z.writestr("test_fixture/fixture.urdf", '<robot name="fixture"><link name="base"><visual><geometry>'
                   '<box size="0.01 0.01 0.02"/></geometry></visual></link></robot>')
    return stream.getvalue()


class TestClient:
    def __init__(self, stack, row, folder):
        self.stack, self.row, self.folder = stack,row,folder
        self.client = stack.client
        self.log = []

    def call(self, path, body=None, *, method=None, reject=None, binary=False):
        url = "/api"+path if path.startswith("/") else ROBOT+path
        method = method or ("GET" if body is None else "POST")
        self.stack.check()
        headers = dict(self.client.headers)
        evidence(headers and url.startswith("/api/"), "Expected the stack's own control lease")
        raw = isinstance(body,bytes)
        if body is not None:
            headers["Content-Type"] = "application/octet-stream" if raw else "application/json"
        data = body if raw or body is None else json.dumps(body,allow_nan=False).encode()
        req = urllib.request.Request(f"http://127.0.0.1:{self.client.control}{url}",data,headers,method=method)
        item = dict(method=method,path=url.split("?")[0],start_ns=time.monotonic_ns(),expected=reject or 0)
        self.log.append(item)
        save(self.folder/"http.json", self.log)
        with self.client.http.open(req,timeout=8) as r:
            payload = r.read(4*1024**2+1)
            require(len(payload)<=4*1024**2 and r.status==200 and r.url==req.full_url,"Unexpected HTTP response")
            item.update(end_ns=time.monotonic_ns(),media=r.headers.get_content_type(),size=len(payload))
        if binary and item["media"]!="application/json":
            save(self.folder/"http.json", self.log)
            return payload
        reply = json.loads(payload)
        item["code"] = reply["code"]
        save(self.folder/"http.json", self.log)
        require(not binary and reply["success"] is (reject is None) and reply["code"]==(reject or 0),
                f"{method} {url.split('?')[0]} expected {reject or 0}, got {reply['code']} {reply.get('message','')}")
        if reject is not None:
            self.row.setdefault("reject",[]).append([method,item["path"],reject])
        return reply.get("data")

    def wait(self,state):
        self.stack.wait(state,lambda:self.client.state()["robot_state"]==state)

    def preview(self, kind, **command):
        start = joints(self.client.state())
        result = self.call("motion/preview",dict(motion_type=kind,start_joints=start,**command))
        pts = result["points"]
        require(len(pts)>1 and is_close(pts[0]["positions"],start,1e-5) and
                all(len(p["positions"])==7 and all(abs(v)<.8 for v in p["positions"]) for p in pts)
                and all(a["time_from_start"]<b["time_from_start"] for a,b in zip(pts,pts[1:])),
                "Invalid or out-of-fixture Talon preview")
        return pts[-1]["flange"]

    def move(self,q):
        evidence(len(q)==7 and all(abs(v)<=.5 for v in q),"Non-fixture joint target")
        command=dict(joints=q,**JOINT)
        target=self.preview("MoveJ",**command)
        self.call("movej",command)
        self.wait("RUNNING")
        self.wait("STOPPED")
        self.stack.wait("joint convergence",lambda:is_close(joints(self.client.state()),q,.002))
        return target


def frame_cases(t):
    c=t.call
    for kind in ("tool","object"):
        path=kind+"_frame"
        name="fixture_"+kind
        base=c(path+"s")
        require(name not in base["names"],"Existing fixture name")
        c(path,dict(name=name),reject=1001)
        require(c(path+"s")["names"]==base["names"],"Rejected input changed registry")
        c(path,dict(name=name,frame=pose(.01)))
        require(xyz(c(path+"?name="+name)["frame"])==[.01,0,0],"Frame create")
        c("/calibration/"+kind,dict(name=name,frame=pose(.02)))
        require(xyz(c(path+"?name="+name)["frame"])==[.02,0,0],"Frame update")
        c("active_"+path,dict(name=name))
        require(c(path+"s")["active"]==name,"Activation not applied")
        out=t.folder/(kind+".yaml")
        c("frames/save",dict(path=str(out)))
        evidence(out.is_file() and out.stat().st_size,"Missing frames file")
        c("active_"+path,dict(name=base["active"]))
        c(path+"?name="+name,method="DELETE")
        require(name not in c(path+"s")["names"],"Deletion not applied")
        c("frames/load",dict(path=str(out)))
        require(c(path+"s")["active"]==name and xyz(c(path+"?name="+name)["frame"])[0]==.02,"Reload failed")
        c("active_"+path,dict(name=base["active"]))
        c(path+"?name="+name,method="DELETE")
        require(c(path+"s")==base,"Did not restore frame registry")


def payload(t):
    c=t.call
    base=c("load_params")
    c("load_params",dict(mass=.2,com=[0]),reject=1001)
    require(c("load_params")==base,"Rejected payload changed state")
    arg=dict(mass=.25,com=[0,0,.01])
    c("load_params",arg)
    require(c("load_params")==dict(valid=True,**arg),"Payload readback")
    out=t.folder/"payload.yaml"
    c("load_params/save",dict(path=str(out)))
    evidence(out.is_file() and yaml.safe_load(out.read_text()),"Missing payload file")
    if base["valid"]:
        c("load_params",dict(mass=base["mass"],com=base["com"]))
        require(c("load_params")==base,"Payload restore failed")


def packages(t):
    c=t.call
    name="test_fixture"
    def registry():
        return {x["name"]:x for x in c("tool_packages")["tools"]}
    require(not registry(),"Expected empty private tool library")
    archive=example_tool()
    (t.folder/"fixture.zip").write_bytes(archive)
    c("tool_packages/import",archive)
    initial=registry()[name]
    query="?name="+name
    exported=c("tool_package/export"+query,binary=True)
    with ZipFile(io.BytesIO(exported)) as z:
        require(z.testzip() is None and any(n.endswith("tool.yaml") for n in z.namelist()),"Incomplete ZIP")
        member=next(n for n in z.namelist() if n.endswith("fixture.urdf"))
        asset=c("tool_package/asset"+query+"&digest="+initial["digest"]+"&path=fixture.urdf",binary=True)
        require(asset==z.read(member),"Tool asset mismatch")
    (t.folder/"export.zip").write_bytes(exported)
    install=c("tool_package/installation"+query,binary=True)
    (t.folder/"installation.yaml").write_bytes(install)
    c("tool_package/overrides",dict(name=name,mount=initial["mount"],tcp=pose(z=.03),
                                    revision=initial["revision"],digest=initial["digest"]))
    changed=registry()[name]
    require(xyz(changed["tcp"])[2]==.03 and changed["revision"]>initial["revision"],"Package override")
    c("tool_package/overrides",dict(name=name,mount=initial["mount"],tcp=pose(z=.04),
                                  revision=initial["revision"],digest=initial["digest"]),reject=1001)
    require(registry()[name]==changed,"Stale revision changed the live package")
    c("tool_package/installation",install)
    c("tool_packages/reload",{})
    restored=registry()[name]
    require(restored["digest"]==initial["digest"] and restored["tcp"]==initial["tcp"],"Installation restore")


def calibrate(t):
    # Rotate the wrist about its invariant pivot (TCP z = -230 mm). Points 5/6
    # change the arm position while joint 6 compensates the flange orientation.
    samples=[[0,0,0,0,0,.12,0],[0,0,0,0,0,-.12,0],[0,0,0,0,.15,0,0],HOME,
             [0,-.04,0,0,0,.04,0],SEED]
    body=dict(name="fixture_calibration")
    t.call("/calibration/pose",dict(body,index=0),reject=1001)
    for index,q in enumerate(samples,1):
        t.move(q)
        stable_since=None
        def stationary():
            nonlocal stable_since
            state=t.client.state()
            if state["robot_state"]!="STOPPED" or not all(
                    abs(j["velocity"])<=.0008 for j in state["joint_states"]):
                stable_since=None
                return False
            stable_since=stable_since or time.monotonic()
            return time.monotonic()-stable_since>=.1
        t.stack.wait("stationary calibration pose",stationary)
        point=t.call("/calibration/pose",dict(body,index=index))
        if index==1:
            body["session_id"]=point["session_id"]
            for action in ("run","save"):
                t.call("/calibration/"+action,{"session_id":body["session_id"]},reject=4001)
        require(point["session_id"]==body["session_id"] and point["captured"]==index and
                is_close(point["samples"][index-1]["joints"],q,.002),"Calibration point mismatch")
    result=t.call("/calibration/run",{"session_id":body["session_id"]})
    require(t.call("/calibration/result?session_id="+body["session_id"])==result,
            "Calibration result differs on readback")
    save(t.folder/"calibration.json",result)
    solution=result["result"]
    require(solution["metrics"]["max_error"]<=.001 and is_close(xyz(solution["pose"]),[0,0,-.23],.002),
            "Incorrect wrist TCP")
    t.call("/calibration/save",{"session_id":body["session_id"]})
    saved=t.call("tool_frame?name="+body["name"])
    require(is_close(xyz(saved["frame"]),xyz(solution["pose"]),1e-6),"Saved TCP mismatch")


def jog(t,kind):
    if kind!="joint":
        t.move(SEED)
    q0=joints(t.client.state())
    path="jog/"+kind
    field,vec={"joint":("joints",[1]+[0]*6),"cartesian":("twist",[0,1,0,0,0,0]),
               "nullspace":("joints",[1]+[0]*6),"svd":("dim_speeds",[.01])}[kind]
    t.call(path,{field:vec,"timeout":0},reject=1001)
    require(t.client.state()["robot_state"]=="STOPPED","Invalid jog initiated motion")
    body={field:vec,"timeout":.35}
    if kind!="svd":
        body["speed"]=.01
    t.call(path,body)
    try:
        t.wait("RUNNING")
        t.stack.wait("Jog displacement",lambda:not is_close(joints(t.client.state()),q0,.0001))
    finally:
        t.call("jog/stop",{})
    t.wait("STOPPED")
    final=joints(t.client.state())
    require(not is_close(final,q0,.0001) and is_close(final,q0,.1),"Unbounded or absent jog")
    if kind=="joint":
        require(final[0]>q0[0],"Wrong joint jog direction")
    t.row["displacement"]=[b-a for a,b in zip(q0,final)]


def script_control(t):
    src="for i=1,500 do\n  robot.Sleep(20)\nend\n"
    (t.folder/"control.lua").write_text(src)
    c=t.call
    ident=c("/script/upload",dict(filename="control.lua",source=src))["script_id"]
    for op,state in [("run","RUNNING"),("pause","PAUSED"),("resume","RUNNING"),("stop","STOPPED")]:
        c("/script/"+op,{})
        def reached():
            status=c("/script/status")
            require(status["script_id"]==ident,"Unexpected script replacement")
            return status["state"]==state
        t.stack.wait("script "+state,reached)
    t.row["script_id"]=ident


def servo(t):
    with socket.socket(socket.AF_INET,socket.SOCK_DGRAM) as probe:
        probe.bind(("127.0.0.1",0))
        port=probe.getsockname()[1]
    t.call("servo/start",dict(port=0),reject=1001)
    started=t.call("servo/start",dict(port=port))
    try:
        require(started["port"]==port and started["session_id"],"Missing private servo session")
        t.wait("SERVOING")
    finally:
        t.call("servo/stop",{})
    t.wait("STOPPED")


def modes(t):
    t.call("workmode",{},reject=1001)
    t.call("workmode",dict(mode="position"))
    require(t.client.state()["work_mode"]=="position","Work mode not applied")
    t.call("servo/mode",{},reject=1001)
    for mode in ("cartesian","joint"):
        result=t.call("servo/mode",dict(mode=mode))
        require(result["mode"]==mode,"Wrong servo mode")


def fault(t):
    # Only the owned stationary simulator is suspended. Never write SHM or inject on physical hardware.
    stack=t.stack
    stack.verify_owner()
    state=t.client.state()
    sim=stack.children["mujoco"]
    evidence(state["robot_state"]=="STOPPED" and state["is_enabled"] and not state["motion_busy"]
             and stack.compat["ready"] and sim.poll() is None,"Unsafe fault fixture")
    capture_bus(stack,enabled=True)
    t.row["fault_begin"]=time.monotonic_ns()
    try:
        sim.send_signal(signal.SIGSTOP)
        deadline=time.monotonic()+.5
        while time.monotonic()<deadline:
            stack.check()
            if t.client.state()["robot_state"]=="ERROR_STATE":
                break
            time.sleep(.005)
    finally:
        sim.send_signal(signal.SIGCONT)
    stack.wait("simulator recovery",lambda:any(x["kind"]=="heartbeat_resumed" for x in
                                               lines(stack.data/"bus.jsonl",partial=True)))
    evidence(t.client.state()["robot_state"]=="ERROR_STATE","No controlled ERROR_STATE, reset not attempted")
    t.row["fault_end"]=time.monotonic_ns()


def execute(stack,case,row,folder):
    from cases.extended import lease
    name=case.removeprefix("owned-")
    t=TestClient(stack,row,folder)
    with lease(stack,name not in ("frames","payload","packages","workmode","script-control")):
        if name.startswith("jog-"):
            jog(t,name[4:])
        elif name=="fault-reset":
            fault(t)
            t.call("reset",{})
            t.wait("IDLE")
            require(not t.client.state()["is_enabled"] and t.client.state()["work_mode"]=="position","Unsafe reset")
        elif name in LUA_PATHS.values():
            from .paths import run_path
            run_path(t,name,False)
        else:
            {"frames":frame_cases,"payload":payload,"packages":packages,"six-point":calibrate,
             "workmode":modes,"script-control":script_control,"servo":servo}[name](t)
