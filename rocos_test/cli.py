import argparse
import json
import os
import shutil
import tempfile
from pathlib import Path
import signal
import sys
import time

from cases import basic
from .launcher import RESULTS, Stack, exclusive
from .batch import Batch, STATES, read, update_issue, writer
from .report import CASES, now, plan
from .records import analyze, save

RUN_CASES = tuple(c for c in CASES if c != "up")


def supervise(args):
    # The session owner reaps its own children, even if the foreground CLI
    # is killed without running Python finally blocks. Fork before any threads.
    parent = os.getpid()
    signals = {signal.SIGINT, signal.SIGTERM, signal.SIGHUP}
    old = signal.pthread_sigmask(signal.SIG_BLOCK, signals)
    sys.stdout.flush()
    sys.stderr.flush()
    pid = os.fork()
    if not pid:
        os.setsid()
        stack = Stack(trace=not args.normal, viz=not args.no_viz)
        stack.supervisor = parent
        for sig in signals:
            signal.signal(sig, stack.interrupted_by)
        signal.pthread_sigmask(signal.SIG_SETMASK, old)
        # A worker must never return into the parent campaign loop.
        try:
            code = session(args, stack)
        except BaseException:
            import traceback
            traceback.print_exc()
            code = 1
        sys.stdout.flush()
        sys.stderr.flush()
        os._exit(code)

    def forward(sig, _frame):
        try:
            os.kill(pid, sig)
        except ProcessLookupError:
            pass

    previous = {sig: signal.signal(sig, forward) for sig in signals}
    signal.pthread_sigmask(signal.SIG_SETMASK, old)
    status = os.waitstatus_to_exitcode(os.waitpid(pid, 0)[1])
    for sig, handler in previous.items():
        signal.signal(sig, handler)
    return status if status >= 0 else 128 - status


def evaluate(run):
    analysis = {"errors": [], "failures": []}
    execution = {}
    try:
        execution = read(run / "execution.json", {})
        manifest = read(run / "manifest.json")
        analyze(run, analysis)
        if not manifest.get("case") or manifest.get("format", 1) < 2:
            analysis["errors"].append("Legacy run lacks required case or execution evidence")
        elif manifest["case"] == "campaign" and manifest["run_id"] == run.name:
            from .campaign import verify
            verify(run, analysis)
        elif manifest["case"] not in CASES or manifest["run_id"] != run.name:
            analysis["errors"].append("Unknown scenario or mismatched run ID")
        elif not analysis["errors"] or (manifest["case"] in ("trace", "lua") and analysis.get("motions")):
            basic.verify(run, manifest["case"], analysis)
    except basic.Deviation as exc:
        analysis["failures"].append(str(exc))
    except Exception as exc:
        analysis["errors"].append(f"Evidence: {type(exc).__name__}: {exc}")
    failures = list(dict.fromkeys(execution.get("failures", []) + analysis["failures"]))
    errors = list(dict.fromkeys(execution.get("errors", []) + analysis["errors"] + failures))
    analysis.update(errors=errors, failures=failures, status="FAIL" if failures else "BLOCKED" if errors else "PASS")
    save(run / "analysis.json", analysis)
    return analysis


def session(args, stack=None):
    stack = stack or Stack(trace=not args.normal, viz=not args.no_viz)
    case = getattr(args, "case", "up")
    stack.case = case
    batch = None
    ids = {}
    if args.action == "run":
        inv = stack.inventory()
        batch = Batch.open(args.batch) if args.batch else Batch.create([case], inv)
        if batch.state["historical"]:
            raise ValueError("Offline batches cannot run live cases")
        eid = batch.begin(case, stack.run, inv, args.reason, args.retest)
        ids = dict(batch_id=batch.path.name, execution_id=eid, plan=plan(case), report=str(batch.report),
                   attempt=batch.state["pending"]["attempt"], started_at=batch.state["pending"]["started_at"])
        print(batch.report, flush=True)
    started = time.monotonic_ns()
    phase = "前置检查"
    end_reason = "正常结束"
    failures = []
    errors = []
    active = RESULTS / ".active"
    try:
        stack.run.mkdir(mode=0o700)
        if case in ("trace", "lua") and args.normal:
            raise ValueError("This case requires the trace build")
        if args.action == "campaign":
            from .batch import identity
            ids.update(sequence=args.sequence, scenario=args.scenario, mode=args.mode,
                       round_start=args.offset+1, planned_rounds=args.rounds)
            save(args.ticket, dict(scenario=args.scenario, run_id=stack.run.name))
            if identity(stack.inventory()) != args.baseline:
                raise ValueError("Sequence baseline changed")
        stack.start()
        if args.action == "campaign":
            from .campaign import check_runtime
            check_runtime(stack.manifest, args)
        if batch:
            batch.check_runtime(stack.manifest)
        phase = "用例执行"
        if case == "up":
            active.write_text(stack.run.name)
            print("Ctrl+C or python3 -m rocos_test down", flush=True)
            while not (stack.run / ".stop").exists():
                stack.check()
                time.sleep(0.2)
        else:
            if case == "campaign":
                from .campaign import execute_rounds
                execute_rounds(stack, args)
            else:
                getattr(basic, case)(stack)
        stack.check()
    except KeyboardInterrupt:
        if case != "up":
            errors.append("Interrupted")
            end_reason = "主动中止"
    except Exception as exc:
        errors.append(f"{phase} {type(exc).__name__}: {exc}")
        if isinstance(exc, basic.Deviation):
            failures.append(errors[-1])
            end_reason = "验收断言失败"
        elif isinstance(exc, InterruptedError):
            end_reason = "主动中止" if stack.interrupted else "执行器异常"
        elif isinstance(exc, TimeoutError):
            end_reason = "超时"
        elif any(p.poll() is not None for p in stack.children.values()):
            end_reason = "子进程提前退出"
        else:
            end_reason = "前置检查未通过" if phase == "前置检查" else "执行器异常"
    finally:
        try:
            active.unlink(missing_ok=True)
            if (stack.run / "initial.json").exists() and stack.children["app"].poll() is None:
                save(stack.run / "final.json", stack.client.state())
                save(stack.run / "diagnostics.json", stack.client.diagnostics_snapshot())
        except Exception as exc:
            errors.append(f"Final snapshot: {exc}")
        try:
            errors.extend(stack.stop())
        except OSError as exc:
            errors.append(f"Shutdown: {exc}")
    if errors and end_reason == "正常结束":
        end_reason = "收尾异常"
    execution = dict(case=case, errors=errors, failures=failures, end_reason=end_reason, **ids,
                     ended_at=now(), duration_ms=(time.monotonic_ns()-started)/1e6)
    save(stack.run / "execution.json", execution)
    analysis = evaluate(stack.run)
    result = {**execution, "run_id": stack.run.name, "status": analysis["status"],
              "errors": analysis["errors"], "failures": analysis["failures"]}
    save(stack.run / "result.json", result)
    if batch:
        batch.finish(stack.run, result, analysis, getattr(stack, "manifest", {}))
    print(json.dumps(result, ensure_ascii=False))
    return int(result["status"] != "PASS")


def run_path(key):
    if not key or "/" in key or key.startswith(".") or not (RESULTS / key).is_dir() or (RESULTS / key).is_symlink():
        raise ValueError("Expected a run ID under results")
    return RESULTS / key


def offline(batch, run, inv):
    # Never change the original historical result, fault windows or analysis.
    with tempfile.TemporaryDirectory() as tmp:
        replay = Path(tmp) / run.name
        if any(p.is_symlink() for p in run.rglob("*")):
            raise ValueError("Refusing to replay a linked evidence tree")
        shutil.copytree(run, replay)
        analysis = evaluate(replay)
        original = read(run / "result.json", {})
        if not batch.state["historical"] and not original:
            analysis["errors"].append("Worker interrupted before result was persisted")
            if not analysis["failures"]:
                analysis["status"] = "BLOCKED"
        pending = batch.state["pending"]
        if original.get("failures"):
            analysis["errors"] = list(dict.fromkeys(original["failures"] + analysis["errors"]))
            analysis["status"] = "FAIL"
            analysis["failures"] = list(dict.fromkeys(original["failures"] + analysis["failures"]))
        result = dict(**pending, status=analysis["status"], errors=analysis["errors"],
                      failures=analysis["failures"], end_reason=original.get("end_reason", "历史结束方式未记录"),
                      duration_ms=original.get("duration_ms", "未记录"),
                      ended_at=original.get("ended_at") or (now(inv["ended_ns"]) if inv.get("ended_ns") else "未记录"))
        for name in ("result", "analysis"):
            old = run / (name + ".json")
            if old.exists():
                shutil.copy2(old, replay / ("original-" + old.name))
        save(replay / "result.json", result)
        save(replay / "analysis.json", analysis)
        batch.finish(replay, result, analysis, inv)


def batch_command(args):
    action = args.operation
    if action == "issues":
        from .ledger import refresh
        from .batch import root
        issues = refresh()
        print(json.dumps(issues, ensure_ascii=False, indent=2) if args.json else (root()/"issues.md").read_text())
        return 0
    if action == "new":
        batch = Batch.create(args.cases, Stack(trace=not args.normal, viz=not args.no_viz).inventory())
    elif action == "issue":
        print(update_issue(args))
        return 0
    elif action == "import" and args.run_id.startswith("campaign-"):
        from .campaign_archive import archive_campaign
        batch = archive_campaign(args.run_id, related=args.related, basis=args.reason)
    elif action == "import":
        if args.related or args.reason:
            raise ValueError("--related requires a campaign ID")
        run = run_path(args.run_id)
        inv = read(run / "manifest.json")
        case = inv.get("case") or read(run / "result.json")["case"]
        if case == "campaign":
            raise ValueError("Import the full sequence using batch import campaign-ID")
        if inv["run_id"] != run.name:
            raise ValueError("Run ID mismatch")
        if any(p.is_symlink() for p in run.rglob("*")):
            raise ValueError("Refusing to replay a linked evidence tree")
        batch = Batch.create([case], inv, historical=True)
        batch.begin(case, run, inv)
        offline(batch, run, inv)
    else:
        batch = Batch.open(args.batch)
        if action == "block":
            batch.block(args.case, args.reason)
        elif action == "recover":
            if batch.state["pending"]:
                run = run_path(batch.state["pending"]["run_id"])
                inv = read(run / "manifest.json", {})
                if (run / "result.json").exists() and not batch.state["historical"]:
                    batch.finish(run, read(run / "result.json"), read(run / "analysis.json", {}), inv)
                else:
                    offline(batch, run, inv)
            else:
                batch.flush()
    print(json.dumps(dict(batch_id=batch.path.name, report=str(batch.report), pending=batch.state["pending"],
                          **batch.state["statistics"]), ensure_ascii=False))
    return 0


def main():
    parser = argparse.ArgumentParser(prog="rocos-test")
    commands = parser.add_subparsers(required=True, dest="action")
    catalog = commands.add_parser("matrix")
    catalog.add_argument("--json", action="store_true")
    series = commands.add_parser("campaign", help="Run independent planned cycles, stop at first failure")
    series.add_argument("scenarios", nargs="+", help="case IDs or groups from matrix")
    series.add_argument("--rounds", type=int, default=10, help="1 = smoke only")
    series.add_argument("--mode", choices=("cold","session","flow"), default="cold")
    series.add_argument("--no-viz", action="store_true")
    series.add_argument("--prerequisite", help="T0 campaign ID for real T1")
    series.add_argument("--archive", action="store_true", help="Also archive a short development sequence")
    series.add_argument("--retest", help="Link a planned retest to an existing BUG-ID")
    series.add_argument("--reason")
    feishu = commands.add_parser("feishu", help="Configure and sync the Feishu issue ledger")
    feishu.add_argument("version")
    target = feishu.add_mutually_exclusive_group()
    target.add_argument("--prompt", action="store_true")
    target.add_argument("--target")
    target.add_argument("--clear", action="store_true")
    for flag in ("preview", "sync", "enable-auto", "disable-auto", "retry-unverified"):
        target.add_argument("--" + flag, action="store_true")
    commands.add_parser("down")
    commands.add_parser("analyze").add_argument("run_id")
    batches = commands.add_parser("batch").add_subparsers(required=True, dest="operation")
    new = batches.add_parser("new")
    new.add_argument("cases", choices=RUN_CASES, nargs="+")
    new.add_argument("--normal", action="store_true")
    new.add_argument("--no-viz", action="store_true")
    for name in ("show", "recover", "block"):
        cmd = batches.add_parser(name)
        cmd.add_argument("batch")
        if name == "block":
            cmd.add_argument("case", choices=CASES)
            cmd.add_argument("--reason", required=True)
    importer = batches.add_parser("import")
    importer.add_argument("run_id")
    importer.add_argument("--related", help="Associate a new historical failure with an existing BUG-ID")
    importer.add_argument("--reason")
    from .triage import CATEGORIES
    batches.add_parser("issues").add_argument("--json", action="store_true")
    issue = batches.add_parser("issue")
    issue.add_argument("--category", choices=CATEGORIES)
    issue.add_argument("issue")
    issue.add_argument("state", choices=STATES)
    issue.add_argument("--owner", required=True)
    issue.add_argument("--note", required=True)
    issue.add_argument("--public-note", help="Optional sanitized short summary for Feishu")
    issue.add_argument("--severity", choices=("S1", "S2", "S3", "S4"))
    issue.add_argument("--priority", choices=("P0", "P1", "P2", "P3"))
    for name in ("doctor", "up", "run"):
        cmd = commands.add_parser(name)
        cmd.add_argument("--no-viz", action="store_true")
        cmd.add_argument("--normal", action="store_true", help="use App compiled without Trace")
        if name == "doctor":
            cmd.add_argument("--json", action="store_true")
        if name == "run":
            cmd.add_argument("--batch")
            cmd.add_argument("--retest")
            cmd.add_argument("--reason")
            cmd.add_argument("case", choices=RUN_CASES, default="startup", nargs="?")
    args = parser.parse_args()
    try:
        if args.action == "feishu":
            from .feishu_sync import command
            with writer():
                command(args)
            return 0
        if args.action == "doctor":
            from .doctor import output
            return output(args)
        if args.action == "matrix":
            from . import matrix, contract
            rows = matrix.inventory()
            from .environment import branch
            app = Stack().repos["app"]
            if branch(app) != "v3":
                raise ValueError(f"Expected App v3 at {app}")
            drift = matrix.audit(app)
            if args.json:
                print(json.dumps(dict(rows=rows, drift=drift, contract=contract.source()), ensure_ascii=False, indent=2))
            else:
                for row in rows:
                    print(row["level"], row["object"], row.get("case") or ",".join(row.get("cases",{})),
                          row["condition"], *row.get("positive_cases",[]), *row.get("prerequisites",[]))
                print("Flows:", *matrix.FLOWS, "Groups:", *matrix.GROUPS)
                print("Drift:", drift)
            return int(any(drift.values()))
        if args.action == "down":
            active = RESULTS / ".active"
            if not active.exists():
                print("No active foreground stack")
                return 0
            run = RESULTS / active.read_text().strip()
            (run / ".stop").touch()
            for _ in range(150):
                if (run / "result.json").exists():
                    return int(json.loads((run / "result.json").read_text())["status"] != "PASS")
                time.sleep(0.2)
            raise TimeoutError("Waiting for shutdown and archive")
        if sys.platform != "linux":
            from .doctor import PLATFORM
            raise RuntimeError(PLATFORM)
        with exclusive():
            if args.action == "campaign":
                from .campaign_archive import execute
                return execute(args, supervise)
            if args.action == "batch":
                with writer():
                    return batch_command(args)
            if args.action == "analyze":
                result = evaluate(run_path(args.run_id))
                print(json.dumps(result, indent=2))
                return int(bool(result["errors"]))
            if args.action == "run":
                with writer():
                    return supervise(args)
            return supervise(args)
    except (OSError, RuntimeError, ValueError, KeyError, TypeError) as exc:
        print(exc, file=sys.stderr)
        return 1
