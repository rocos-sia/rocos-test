"""Independent Trace and motion evidence for private cold fixtures."""
import json

from cases.basic import evidence, require
from cases.owned import OWNED,LUA_PATHS
from .records import frames, joints

NO_POWER={"owned-frames","owned-payload","owned-packages","owned-workmode","owned-script-control"}
MOVE=["STARTING","RUNNING","STOPPED"]
STOP=["STOPPING","STOPPED"]
RESET=("owned-fault-reset","lua-reset")


def middle(case):
    if case in LUA_PATHS or case.startswith(("owned-movel","owned-movej","owned-movec")):
        return MOVE*2
    if case=="owned-six-point":
        return MOVE*6
    if case.startswith("owned-jog-"):
        return ([] if case=="owned-jog-joint" else MOVE)+MOVE[:2]+STOP
    if case=="owned-servo":
        return ["SERVOING"]+STOP
    if case=="lua-pause-resume":
        return MOVE[:2]+["PAUSING","PAUSED","RESUMING","RUNNING","STOPPED"]
    if case=="lua-stop":
        return MOVE[:2]+STOP
    raise ValueError(f"Unspecified trajectory: {case}")


def verify_business(run,row,states,commands):
    case=row["scenario"]
    if case in NO_POWER:
        expected=[]
    elif case in RESET:
        expected=["ENABLING","STOPPED","ERROR_STATE","RESETTING","IDLE"]
    else:
        expected=["ENABLING","STOPPED"]+middle(case)+["DISABLING","IDLE"]
    require(states==expected,f"{case} expected {expected}, got {states}")
    requests={c["request_id"]:c for c in commands if c["kind"]=="request"}
    successes={(requests[c["request_id"]]["method"],c["path"].split("?")[0])
               for c in commands if c["kind"]=="response" and c.get("success") is True and
               c["request_id"] in requests}
    if case=="owned-packages":
        downloads=json.loads((run/row["directory"]/"http.json").read_text())
        for suffix,media in (("asset","xml"),("installation","yaml"),("export","zip")):
            path="/api/robot/tool_package/"+suffix
            for reply in commands:
                if reply["kind"]!="response" or "success" in reply or reply["http_status"]!=200:
                    continue
                req=requests[reply["request_id"]]
                if req["method"]=="GET" and req["path"]==path and any(
                    d["method"]=="GET" and d["path"]==path and d["media"]=="application/"+media
                    and d["size"]>0 and d["start_ns"]<=req["mono_ns"]<=reply["mono_ns"]<=d["end_ns"]
                    for d in downloads):
                    successes.add(("GET",path))
    missing=set(OWNED.get(case,[]))-successes
    evidence(not missing, f"Missing successful Trace operations {sorted(missing)}")
    if case in NO_POWER or case in RESET or case=="owned-servo":
        return
    lo,hi=row["start_ns"],row["end_ns"]
    # Use the final motion's own window so setup motion cannot pass the tested path.
    origins=[c for c in requests.values() if c["path"].startswith(("lua/Move","/api/robot/move","/api/robot/jog/"))
             and not c["path"].endswith(("status","/stop")) and c["method"] in ("LUA","POST")]
    evidence(origins,"No movement request")
    lo=max(lo,origins[-1]["mono_ns"])
    samples=[[j["position"] for j in joints(raw)] for stamp,_,raw in frames(run/"data/control.bin")
             if lo<=stamp<=hi]
    evidence(len(samples)>1 and all(len(q)==7 for q in samples),"Missing control samples")
    row["observed_excursion_rad"]=max(abs(x-y) for q in samples for x,y in zip(q,samples[0]))
    require(row["observed_excursion_rad"]>.00001,"No measured motion during the tested command")
