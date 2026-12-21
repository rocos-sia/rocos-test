"""Only exact, terminally verified injected incidents qualify as expected."""
import json
import re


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
    return dict(error_state=incident["mono_ns"],begin=first,end=last)


def fault_diagnostics(events):
    bad=[e for e in events if e["level"]=="error"]
    if len(bad)==2 and all(e["module"]=="Robot" for e in bad) and any(
            e.get("code")==-1008 and re.fullmatch(r"Control cycle \d+ failed: LostHeartbeat \(-1008\)\.",e["message"])
            for e in bad) and any(e["message"]=="Robot entered the error state." and e.get("code") is None for e in bad):
        return {e["id"] for e in bad}
    return set()
