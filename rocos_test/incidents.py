"""Only exact, terminally verified injected incidents qualify as expected."""
import json
import re
from datetime import datetime

import yaml


def scheduled(run, manifest, lines):
    if manifest.get("case") != "campaign" or not (run/"rounds.json").exists():
        return {}
    rows=json.loads((run/"rounds.json").read_text())
    if len(rows)!=1 or rows[0].get("state")!="CHECKED":
        return {}
    row=rows[0]
    case=row.get("scenario")
    if case not in ("owned-script-control","owned-fault-reset","lua-reset","ui-logs"):
        return {}
    def within(r):
        return row["start_ns"]<=r["mono_ns"]<=row["end_ns"]
    commands=[r for r in lines(run/"data/commands.jsonl") if within(r)]
    if case=="owned-script-control":
        sid=row["script_id"]
        stops=[r for r in commands if r.get("path")=="/api/script/stop" and r["kind"]=="request"]
        if len(stops)!=1:
            return {}
        sent=stops[0]
        replies=[r for r in commands if r["kind"]=="response" and r["request_id"]==sent["request_id"]
                 and r.get("script_id")==sid and r.get("success") and r["code"]==0]
        ends=[r for r in commands if r["kind"]=="lua_finished" and r["script_id"]==sid
              and r["status"]=="stopped" and r["code"]==-6005 and r["mono_ns"]>=sent["mono_ns"]]
        if len(replies)==len(ends)==1:
            return {"stop_request":ends[0]["request_id"],"lua_failure":ends[0]["mono_ns"]}
        return {}
    first,last=row["fault_begin"],row["fault_end"]
    bus=list(lines(run/"data/bus.jsonl"))
    if [x["kind"] for x in bus]!=["heartbeat_timeout","heartbeat_resumed"] or not (
            row["start_ns"]<=first<=bus[0]["mono_ns"]<bus[1]["mono_ns"]<=last<row["end_ns"]):
        return {}
    events=[e for e in lines(run/"data/events.jsonl") if within(e)]
    if [e["to"] for e in events]!=["ENABLING","STOPPED","ERROR_STATE","RESETTING","IDLE"]:
        return {}
    incident=events[2]
    if not (all(e["accepted"] for e in events) and incident["from"]=="STOPPED" and
            incident["event"]=="EventErrorOccurred" and incident["code"]==-1008 and
            first<=incident["mono_ns"]<=last<events[3]["mono_ns"] and events[3]["event"]=="EventResetReq"):
        return {}
    expected=dict(error_state=incident["mono_ns"],begin=first,end=last)
    # The App's 50 ms monitor may miss a short injection or observe recovery after SIGCONT.
    beats=[c for c in commands if c["kind"].startswith("heartbeat_")]
    if ([(c["kind"],c.get("code")) for c in beats]==[("heartbeat_timeout",-1008),("heartbeat_resumed",0)]
            and first<=beats[0]["mono_ns"]<=last and beats[0]["mono_ns"]<beats[1]["mono_ns"]
            and all(c.get("run_id")==row["run_id"] for c in beats)):
        expected["app_timeout"]={k:beats[0].get(k) for k in ("mono_ns","unix_us")}
    return expected


def feedback_warning(events, incident, run):
    """Match only the warning emitted just before the injected App timeout trace."""
    timeout=incident.get("app_timeout")
    warnings=[e for e in events if e.get("code")==-1008 and e["level"]=="warn"]
    if not timeout or len(warnings)!=1 or warnings[0]["module"]!="Hardware":
        return set()
    warning=warnings[0]
    if not warning.get("id") or sum(e.get("id")==warning["id"] for e in events)!=1:
        return set()
    try:
        robot=yaml.safe_load((run/"configuration/effective.yaml").read_text())["robot"]
        limit=robot["master"]["cycle"]*robot["servo"]["max_missing_cycles"]
        stamp=datetime.fromisoformat(warning["timestamp"])
        # Diagnostics have millisecond precision. Map the injection window to the App clock.
        end_us=timeout["unix_us"]
        begin_us=end_us-(timeout["mono_ns"]-incident["begin"])//1000
        if (warning["message"]==f"Stale master feedback (limit={limit} us)" and stamp.tzinfo
                and begin_us//1000<=round(stamp.timestamp()*1000)<=end_us//1000):
            return {warning["id"]}
    except (OSError, KeyError, TypeError, ValueError, yaml.YAMLError):
        pass  # Incomplete evidence leaves the warning unexpected.
    return set()


def fault_diagnostics(events):
    bad=[e for e in events if e["level"]=="error"]
    if len(bad)==2 and all(e["module"]=="Robot" for e in bad) and any(
            e.get("code")==-1008 and re.fullmatch(r"Control cycle \d+ failed: LostHeartbeat \(-1008\)\.",e["message"])
            for e in bad) and any(e["message"]=="Robot entered the error state." and e.get("code") is None for e in bad):
        return {e["id"] for e in bad}
    return set()
