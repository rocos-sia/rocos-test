"""Independent planned rounds. Batch retries retain their original semantics."""
import json
from pathlib import Path
import time
import uuid

from cases import basic, extended
from cases.owned import OWNED, NEW_LUA
from .batch import identity, read
from .launcher import Stack, RESULTS
from .ui_cases import PREREQS, POWER
from .matrix import GROUPS, UI, SCRIPTS, HTTP, FLOWS, EDGES, calls
from .records import lines, save
from .report import now

LEGACY = ("startup", "lua", "trace", "heartbeat")


def expand(keys):
    valid = set(LEGACY) | HTTP.keys() | SCRIPTS.keys() | UI.keys() | set(FLOWS) | OWNED.keys()
    names = list(dict.fromkeys(k for name in keys for k in GROUPS.get(name, [name])))
    if not names or set(names) - valid:
        raise ValueError(f"Unknown scenario(s): {set(names)-valid}")
    return names


def statistics(rows, target, clean):
    streak = best = 0
    counts = {s: 0 for s in ("PASS", "FAIL", "BLOCKED")}
    first = None
    for expected, row in enumerate(rows, 1):
        if row["round"] != expected or expected > target:
            raise ValueError("Non-contiguous round sequence")
        status = row["status"]
        counts[status] += 1
        if status != "PASS" and first is None:
            first = expected
        streak = streak + 1 if status == "PASS" else 0
        best = max(best, streak)
    finished = clean and streak == target and target >= 2
    status = ("FAIL" if counts["FAIL"] else "BLOCKED" if counts["BLOCKED"] or not clean else
              "PASS" if finished else "SMOKE" if target == 1 and streak else "INCOMPLETE")
    return dict(target=target, started=len(rows), **counts, NOT_RUN=target-len(rows), retries=0,
                consecutive=streak, longest=best, first_abnormal=first, status=status,
                worst_ms=max((r.get("duration_ms",0) for r in rows), default=None))


def check_runtime(manifest, args):
    if identity(manifest) != args.baseline:
        raise ValueError("Campaign inputs changed during startup")
    runtime = {k:manifest[k] for k in ("controller","libraries")}
    if runtime["controller"]["app_version"] != manifest["build_version"]:
        raise ValueError("Running App differs from build header")
    path = args.ticket.with_name("runtime.json")
    if path.exists():
        if read(path) != runtime:
            raise ValueError("Controller or loaded libraries changed")
    else:
        save(path, runtime)


def execute_rounds(stack, args):
    from .browser import exercise
    journal = []
    count = args.rounds if args.mode == "session" else 1
    steps = args.flow if args.mode=="flow" else [args.scenario]*count
    for i, name in enumerate(steps):
        number = args.offset + (1 if args.mode=="flow" else i+1)
        suffix = f"-{i+1:03}" if args.mode=="flow" else ""
        folder = stack.run / f"round-{number:04}{suffix}"
        folder.mkdir()
        row = dict(round=number, run_id=stack.run.name, scenario=name,
                   directory=folder.name, start_ns=time.monotonic_ns(), state="STARTED")
        journal.append(row)
        save(stack.run / "rounds.json", journal)
        try:
            row["before"] = extended.idle(stack)
            row["instance"] = stack.compat["disabled"]["instance_id"]
            if name in UI:
                exercise(stack, name, row, folder)
            else:
                extended.execute(stack, name, row, folder)
            row["after"] = extended.idle(stack)
            if name in UI:
                delta=[abs(a-b) for a,b in zip(row["before"],row["after"])]
                basic.require(len(delta)==7 and max(delta[1:])<.002, "Unexpected secondary axis motion")
                if name in ("ui-jog","ui-blur"):
                    basic.require(.0001<row["after"][0]-row["before"][0]<.1,"Jog excursion or direction")
                elif name=="ui-trajectory":
                    basic.require(abs(row["after"][0]-.034906585)<.002, "Wrong J1 endpoint")
                else:
                    basic.require(delta[0]<.0005, "Unexpected J1 motion")
            row["end_ns"] = time.monotonic_ns()
            row["state"] = "CHECKED"
            if len(steps) > 1:
                diagnostics = stack.client.diagnostics_snapshot()
                basic.evidence(isinstance(diagnostics,list), "Incomplete live diagnostics")
                expected_ids = {eid for part in journal for eid in part.get("diagnostic_ids",[])}
                basic.require(not any(e["level"] in ("error","critical") and e["id"] not in expected_ids
                                      for e in diagnostics), "New unexpected diagnostic")
                # Sync a non-state read with the recorder before authorizing another step.
                stack.client.call("/api/control/status")
                stack.wait("Trace barrier", lambda: any(
                    r["kind"]=="response" and r.get("path")=="/api/control/status"
                    and r["mono_ns"] > row["end_ns"]
                    for r in lines(stack.data/"commands.jsonl",partial=True)))
                verify(stack.run, {}, live=row)
                row["verified_live"] = True
        except BaseException as exc:
            row.update(state="FAIL" if isinstance(exc, basic.Deviation) else "BLOCKED",
                       error=str(exc))
            raise
        finally:
            row.setdefault("end_ns", time.monotonic_ns())
            row["duration_ms"] = (row["end_ns"]-row["start_ns"])/1e6
            save(stack.run / "rounds.json", journal)


def verify(run, analysis, live=None):
    from .browser import correlate
    journal = [live] if live else read(run / "rounds.json")
    events = list(lines(run / "data/events.jsonl",partial=bool(live)))
    requests = list(lines(run / "data/commands.jsonl",partial=bool(live)))
    valid = {(s,e,t) for s,e,g,t in (edge.split() for edge in EDGES)}
    for row in journal:
        if row["state"] != "CHECKED":
            raise ValueError("Incomplete live checks")
        basic.evidence(row["run_id"]==run.name and Path(row["directory"]).name==row["directory"] and
                       row["directory"].startswith("round-"), "Invalid step identity")
        case = row["scenario"]
        def within(record):
            return row["start_ns"] <= record["mono_ns"] <= row["end_ns"]
        if live:
            sent = {r["request_id"]:r for r in requests if r["kind"]=="request" and within(r)}
            replies = {r["request_id"]:r for r in requests if r["kind"]=="response" and within(r)}
            basic.evidence(sent.keys()==replies.keys(), "Incomplete live HTTP/Lua trace")
            rejected = [(sent[k]["method"], r["path"], r.get("code")) for k,r in replies.items()
                        if r.get("success") is False]
            basic.require(rejected == [tuple(x) for x in row.get("reject",[])], "Unplanned rejection")
            basic.require(not any(within(e) and (e["code"] or not e["accepted"]) for e in events),
                          "Unexpected FSM error")
            basic.evidence(not any(lines(run/"data/bus.jsonl",partial=True)), "Bus incident in sequence")
        observed = [(e["from"],e["event"],e["to"]) for e in events if within(e)]
        basic.require(all(edge in valid for edge in observed), "Unlisted FSM transition")
        states = [edge[-1] for edge in observed]
        if case in OWNED or case in NEW_LUA:
            from .business import verify_business
            verify_business(run,row,states,[r for r in requests if within(r)])
        elif case=="ui-logs":
            basic.require(states==["ENABLING","STOPPED","ERROR_STATE","RESETTING","IDLE"],
                          f"UI alarm and recovery: {states}")
        elif case in POWER or case in ("power","lua-power","pause-stop","pause-resume","rci-ready","lua-movej"):
            basic.require(states[:2] == ["ENABLING","STOPPED"] and states[-2:] == ["DISABLING","IDLE"],
                          f"Power sequence: {states}")
            if case.startswith("pause-") or case=="ui-trajectory":
                middle = ["STARTING","RUNNING","PAUSING","PAUSED"]
                middle += ["STOPPING","STOPPED"] if case=="pause-stop" else ["RESUMING","RUNNING","STOPPED"]
                basic.require(states[2:-2] == middle, f"Pause sequence: {states}")
            elif case in ("ui-jog","ui-blur"):
                basic.require(states[2:-2]==["STARTING","RUNNING","STOPPING","STOPPED"],f"Jog sequence: {states}")
            elif case in ("rci-ready","ui-rci"):
                basic.require(states[2:-2] == ["RCI","STOPPED"], f"RCI sequence: {states}")
            elif case == "lua-movej":
                basic.require(states[2:-2] == ["STARTING","RUNNING","STOPPED"]*2, f"Move sequence: {states}")
            else:
                basic.require(len(states) == 4, f"Unexpected transitions: {states}")
        else:
            basic.require(not states, f"Unexpected FSM activity: {states}")
        if case in SCRIPTS or case in ("ui-lua","ui-debug","script-debug"):
            from .provenance import digest
            source = SCRIPTS.get(case, SCRIPTS["lua-read"]).name
            basic.evidence(digest(run / row["directory"] / source) == row["sha256"],
                           "Lua source snapshot changed")
            starts = [r for r in requests if r["kind"] == "lua_started" and within(r)]
            basic.evidence(len(starts)==1 and starts[0]["script_id"]==row["script_id"], "Missing script identity")
            actual = [r["path"][4:] for r in requests if r.get("method")=="LUA" and within(r)]
            expected = [name for _,name in row["calls"] if name.startswith("Move") or name.endswith("Motion")]
            basic.require(actual == expected, f"Lua calls {actual}, expected {expected}")
        row["edges"] = observed
        if case in UI:
            correlate(run, row, requests, events)
        save(run / row["directory"] / "evidence.json", row)
    if not live and journal[0]["scenario"] == "lua-movej":
        basic.verify_movej(run / "data", analysis["motions"], analysis.setdefault("checks", []))
    analysis["rounds"] = journal


def coverage(report):
    """Only count conditions with execution evidence. No inference from script text alone."""
    observations = []
    for attempt in report["attempts"]:
        if not attempt.get("run_id"):
            continue
        run = RESULTS / attempt["run_id"]
        journal = read(run/"rounds.json", [])
        for step in journal:
            case = step["scenario"]
            evidence = run / step["directory"] / "evidence.json"
            item = dict(case=case, run_id=run.name, round=step["round"], state=step["state"])
            if evidence.exists() and step["state"]=="CHECKED":
                detail = read(evidence)
                item["evidence"] = str(evidence.relative_to(RESULTS))
                item["edges"] = detail.get("edges",[])
                if case in OWNED:
                    item["owned"]=[" ".join(op) for op in OWNED[case]]
                if case in HTTP:
                    item["http"] = HTTP[case]["method"]+" "+HTTP[case]["path"]
                if case in SCRIPTS or case in ("ui-lua","ui-debug"):
                    item["script_assertions"] = sorted({f for _,f in detail.get("calls",[])})
                if case in UI:
                    item["requests_linked"] = detail.get("correlated",0)
            observations.append(item)
    def unique(key):
        return sorted({f for item in observations for f in item.get(key,[])})
    return dict(sequence=report["sequence"], level=report["level"], status=report["status"],
                http_checked=sorted({i["http"] for i in observations if "http" in i}),
                http_total=len(HTTP), owned_checked=unique("owned"), lua_in_checked_scripts=unique("script_assertions"),
                lua_total=len({n for p in SCRIPTS.values() for _,n in calls(p)}),
                edges_observed=sorted({" ".join(edge) for item in observations for edge in item.get("edges",[])}),
                edges_total=len(EDGES), observations=observations,
                continuous_cases=report["cases"] if report["status"]=="PASS" else [])


def run(args, supervise):
    names = expand(args.scenarios)
    if args.mode != "cold" and set(names).intersection((*OWNED,*NEW_LUA)):
        raise ValueError("Owned and Lua motion fixtures require cold isolation")
    if args.mode == "flow" and not set(names) <= HTTP.keys():
        raise ValueError("flow combines HTTP contract checks in a single isolated stack per round")
    args.flow = names
    if args.mode == "session" and len(names) != 1:
        raise ValueError("Select one scenario for a same-session campaign")
    if args.rounds < 1:
        raise ValueError("Expected positive --rounds")
    if args.mode == "session" and set(names).intersection(("trace","heartbeat","lua","pause-stop",
                                                          "pause-resume","lua-payload")):
        raise ValueError("These cases require cold isolation. Use lua-movej for same-session round trips.")
    if args.mode!="cold" and any(k in UI and k not in ("ui-connect","ui-lua","ui-power") for k in names):
        raise ValueError("Extended Viz fixtures require cold isolation")
    if args.no_viz and any(k in UI for k in names):
        raise ValueError("T1 requires Viz")
    group = RESULTS / ("campaign-" + uuid.uuid4().hex[:12])
    group.mkdir(mode=0o700)
    print(group, flush=True)
    args.normal = False
    inv = Stack(viz=not args.no_viz).inventory()
    args.baseline = identity(inv)
    report = dict(sequence=group.name, level="T1" if any(k in UI for k in names) else "T0",
                  cases=names, mode=args.mode, rounds=args.rounds, build_id=args.baseline,
                  created=now(), contract=inv.get("contract"), rows=[], status="INCOMPLETE", attempts=[])
    save(group / "inventory.json", inv)
    save(group / "summary.json", report)
    if report["level"]=="T1":
        if any(k not in UI for k in names):
            raise ValueError("Run T0 and T1 separately")
        if not args.prerequisite or not args.prerequisite.startswith("campaign-") or Path(args.prerequisite).name != args.prerequisite:
            raise ValueError("Supply the passed T0 campaign-ID via --prerequisite")
        prerequisite = read(RESULTS / args.prerequisite / "summary.json")
        if (prerequisite.get("status") != "PASS" or prerequisite.get("build_id") != args.baseline
                or prerequisite.get("level")!="T0" or prerequisite.get("sequence")!=args.prerequisite
                or statistics(prerequisite["rows"],prerequisite["rounds"],True)["status"] != "PASS"
                or prerequisite["rounds"] < args.rounds or prerequisite["mode"] != args.mode
                or not {v for k in names for v in PREREQS[k]} <= set(prerequisite["cases"])):
            raise ValueError("T1 requires --prerequisite campaign-ID with matching passed T0 cases, mode and build")
        report["prerequisite"] = prerequisite["sequence"]
    from .campaign_archive import FORMAL_ROUNDS
    if getattr(args, "retest", None):
        report.update(retest=args.retest, reason=args.reason)
    save(group / "summary.json", report)
    if args.rounds >= FORMAL_ROUNDS or getattr(args, "archive", False):
        args.archive_sequence = group.name
    clean = True
    for i in range(1 if args.mode=="session" else args.rounds):
        row = dict(round=i+1, status="BLOCKED", steps=[])
        started = time.monotonic_ns()
        for name in (["http-flow"] if args.mode=="flow" else names):
            args.scenario, args.offset = name, i
            args.sequence = group.name
            args.case = name if name in LEGACY and args.mode=="cold" else "campaign"
            args.ticket = group / "active.json"
            save(args.ticket, dict(scenario=name, round=i+1))
            rc = supervise(args)
            ticket = read(args.ticket)
            run_id = ticket.get("run_id")
            result = read(RESULTS / run_id / "result.json", {}) if run_id else {}
            status = result.get("status", "BLOCKED")
            if rc and status=="PASS":
                status="BLOCKED"
            step = dict(case=name, run_id=run_id, status=status, errors=result.get("errors",[]))
            report["attempts"].append(step)
            row["steps"].append(step)
            row["status"] = status
            clean &= bool(run_id and result and read(RESULTS / run_id / "manifest.json",{}).get("cleanup_errors")==[])
            if args.mode=="session":
                journal = read(RESULTS / run_id / "rounds.json",[]) if run_id else []
                if not journal:
                    journal = [dict(round=1, state="BLOCKED")]
                for j,entry in enumerate(journal):
                    verdict = status if j==len(journal)-1 else "PASS" if entry.get("verified_live") else "BLOCKED"
                    report["rows"].append(dict(round=entry["round"], status=verdict, run_id=run_id,
                                               duration_ms=entry.get("duration_ms",0), directory=entry.get("directory")))
            if args.mode == "flow":
                journal = read(RESULTS/run_id/"rounds.json",[]) if run_id else []
                step["conditions"] = {r["scenario"]:r["state"] for r in journal}
                step["not_run"] = [k for k in names if k not in step["conditions"]]
                if status == "PASS" and list(step["conditions"]) != names:
                    status = row["status"] = "BLOCKED"
            if status == "PASS" and not clean:
                row["status"] = "BLOCKED"
            if status != "PASS" or not clean:
                break
        if args.mode!="session":
            row["duration_ms"] = (time.monotonic_ns()-started)/1e6
            report["rows"].append(row)
        report.update(statistics(report["rows"], args.rounds, clean))
        save(group / "coverage.json", coverage(report))
        save(group / "summary.json", report)
        if row["status"]!="PASS" or not clean:
            break
    print(json.dumps({k:v for k,v in report.items() if k not in ("rows","attempts","cases")},ensure_ascii=False))
    return int(report["status"] not in ("PASS","SMOKE"))
