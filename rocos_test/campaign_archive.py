"""Read-only campaign import. Publish complete batches by atomic directory rename."""
import getpass
import re
from pathlib import Path
from tempfile import TemporaryDirectory

from . import ledger
from .batch import Batch, allocate, archive, copy_verified, identity, read, root, writer
from .campaign import statistics
from .feishu import configure
from .launcher import RESULTS
from .provenance import digest
from .records import save
from .report import campaign_items, now, plan_lines
from .triage import classify

FORMAL_ROUNDS = 10


def check_retest(key, cases, rounds, reason, mode):
    issue = ledger.homes().get(key)
    if not issue or issue["state"] == "已关闭":
        raise ValueError("Retest requires an open issue")
    required = {r["case"] for r in issue.get("references", {}).values() if not r["retest"]} or {issue["case"]}
    matches = list(cases) == issue.get("flow_cases") if mode == "flow" else len(cases) == 1 and cases[0] in required
    if not matches or not (reason or "").strip():
        raise ValueError("Select one associated scenario and supply --reason")
    if rounds < max(FORMAL_ROUNDS, issue.get("target", 0)) or mode != issue.get("mode", mode):
        raise ValueError("Retest must meet the original mode and round target, at least 10 rounds")


def summary_lines(s):
    stats = s["statistics"]
    return [f"## T07 批次总结 {s['batch_id']}｜{stats['status']}",
            *plan_lines(campaign_items(s)),
            f"目标 {stats['target']} 轮，执行 {stats['started']}，通过 {stats['PASS']}，"
            f"失败 {stats['FAIL']}，阻塞 {stats['BLOCKED']}，未启动 {stats['NOT_RUN']}，重试 0。",
            f"最长连续通过 {stats['longest']}，首次异常轮 {stats['first_abnormal'] or '无'}，"
            f"最慢轮 {stats['worst_ms']} ms。清理{'已核对' if s['clean'] else '未确认或存在异常'}。",
            f"关联问题 {len(s['issues'])}，未关闭 {sum(i['state']!='已关闭' for i in s['issues'].values())}。"
            "复测与处理意见不覆盖原执行结论。",
            "[逐轮原始结果](environment/summary.json)"]


def _version(inv):
    value = inv.get("build_version") or "unknown"
    if not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9.+_-]*", value):
        raise ValueError("Invalid version")
    return value


def _record(batch, group, step, number, retest, reason, related):
    s = batch.state
    name, run_id = step["case"], step.get("run_id")
    if not run_id:
        s["blocked"][name] = step.get("errors") or ["执行器未生成执行号"]
        batch.append([f"### T02 {name}｜BLOCKED", str(s["blocked"][name])], defer=True)
        return False
    if not re.fullmatch(r"\d{8}-\d{6}-\d{6}", run_id):
        raise ValueError("Invalid execution directory")
    run = group.parent/run_id
    if run.is_symlink() or not run.is_dir() or any(f.is_symlink() for f in run.rglob("*")):
        raise ValueError(f"Missing or linked evidence tree {run_id}")
    m = read(run/"manifest.json", {})
    result = read(run/"result.json", {})
    analysis = read(run/"analysis.json", {})
    if m and (m["run_id"] != run_id or identity(m) != s["build_id"]):
        raise ValueError(f"Manifest mismatch for {run_id}")
    if result and (result["run_id"], result["sequence"], result["scenario"], result["mode"],
                   result["round_start"], result["planned_rounds"]) != (
                   run_id, group.name, name, s["mode"], number, s["target"]):
        raise ValueError(f"Result mismatch for {run_id}")
    status = step["status"]
    if status != "BLOCKED" and (not m or result.get("status") != status or analysis.get("status") != status):
        raise ValueError(f"Unverified verdict for {run_id}")
    if result.get("status") == "FAIL" and status != "FAIL":
        raise ValueError(f"Lost failure for {run_id}")
    eid = f"{s['batch_id']}-E{len(s['attempts'])+1:03}"
    files = archive(batch.path, run, eid)
    if not files:
        raise ValueError(f"Missing evidence for {run_id}")
    final = read(run/"final.json", {})
    finding = classify(run, name, dict(result, status=status), analysis)
    a = dict(case=name, execution_id=eid, run_id=run_id, round=number, status=status,
             errors=step.get("errors", []), ended_at=result.get("ended_at", "未记录"),
             duration_ms=result.get("duration_ms"), end_reason=result.get("end_reason"),
             observed=f"{finding['detail']} 终态 {final.get('robot_state','未采集')}。",
             finding=finding, reason=reason, evidence_index=f"evidence/{eid}/index.json")
    # A session has one physical run. Each planned round remains in the T07 totals.
    s["attempts"].append(a)
    terminal = status != "PASS" or number == s["target"] or s["mode"] == "session"
    key = ledger.link(s, a, finding, retest if terminal else None, related if status == "FAIL" else None)
    if key:
        issue = s["issues"][key]
        issue.setdefault("mode", s["mode"])
        issue.setdefault("target", s["target"])
        if s["mode"] == "flow":
            issue.setdefault("flow_cases", s["cases"])
    label = f"第 {number} 轮" if s["mode"] != "session" else f"同会话 {s['statistics']['started']} 轮"
    batch.append([f"### T02 {eid}｜{name}｜{status}",
                  f"{label} · {run_id} · {a['ended_at']} · {a['duration_ms']} ms · {finding['category']}",
                  a["observed"], f"关联问题 {key or '无'}。本次判定不更改历史结论。"], defer=True)
    if key and not a.get("retest"):
        first = issue["first"] == eid
        batch.append([f"### {'T03 问题' if first else 'T04 关联问题'} {key}｜{issue.get('category','待判定')}｜{issue.get('title',name)}",
                      f"原执行 {issue['first']} · 本次 {eid} · 范围 {name} · {s['mode']} · {s['level']}",
                      f"预期 {issue.get('expected','符合原用例断言')}。实际 {finding['detail']}",
                      f"关联依据 {reason}" if related else "按偏差特征归类。",
                      "根因和影响范围待人工复核。未自动重跑，未关闭问题。"], defer=True)
    if a.get("retest"):
        batch.append([f"### T06 复测 {key}｜{eid}｜{s['statistics']['status']}",
                      f"原执行 {issue['first']} · 复测依据 {reason} · 需人工复核。"], defer=True)
    direct = {"data/events.jsonl": "状态事件", "data/commands.jsonl": "请求与响应",
              "runner/round-0001/network.json": "浏览器网络", "runner/round-0001/browser.log": "页面操作日志"}
    links = [f"[{label}](evidence/{eid}/{suffix})" for suffix, label in direct.items()
             if (batch.path/"evidence"/eid/suffix).is_file()]
    batch.append([f"### T04 证据 {eid}｜{key or '无关联问题'}",
                  " · ".join(links),
                  f"[索引与 SHA-256]({a['evidence_index']}) · {len(files)} 个文件 · 原件仅限本地",
                  f"[原始结果](evidence/{eid}/runner/result.json)" if result else "原始结果缺失，保留现有文件。"],
                 defer=True)
    return m.get("cleanup_errors") == []


def archive_campaign(sequence, *, historical=True, results=None, related=None, basis=None):
    """Called under batch.writer. Re-import repairs indexes without creating another issue."""
    if not re.fullmatch(r"campaign-[0-9a-f]{12}", sequence):
        raise ValueError("Invalid campaign ID")
    group = (results or RESULTS)/sequence
    if group.is_symlink() or any(p.is_symlink() for p in group.iterdir()):
        raise ValueError("Refusing linked campaign metadata")
    report, inv = read(group/"summary.json"), read(group/"inventory.json")
    if report["sequence"] != sequence or report["build_id"] != identity(inv):
        raise ValueError("Campaign inventory or sequence mismatch")
    for file in root().glob("*/B-*/batch.json"):
        if read(file).get("sequence") == sequence:
            batch = Batch(file.parent)
            if digest(group/"summary.json") != digest(batch.path/"environment/summary.json"):
                raise ValueError("Campaign changed after archiving")
            if related and related not in batch.state["issues"]:
                raise ValueError("The campaign was already archived under another issue")
            ledger.reconcile(batch)
            return Batch(batch.path)
    target, mode, cases = report["rounds"], report["mode"], report["cases"]
    retest, reason = report.get("retest"), report.get("reason")
    if related:
        if retest or related not in ledger.homes() or report["status"] != "FAIL" or not (basis or "").strip():
            raise ValueError("Link a failed campaign to a known issue with --related BUG-ID --reason BASIS")
        reason = basis
    elif basis:
        raise ValueError("--reason requires --related")
    if retest:
        check_retest(retest, cases, target, reason, mode)
    rows = report["rows"]
    attempts = report["attempts"]
    if mode not in ("session", "flow", "cold") or not cases or target < 1:
        raise ValueError("Invalid plan")
    if mode == "session":
        numbered = [(1, a) for a in attempts]
        if (len(attempts) > 1 or (rows and not attempts) or
                any(r["run_id"] != attempts[0]["run_id"] for r in rows) or
                (attempts and attempts[0]["case"] not in cases) or
                (rows and rows[-1]["status"] != attempts[0]["status"])):
            raise ValueError("Wrong session identity")
    else:
        numbered = [(r["round"], a) for r in rows for a in r["steps"]]
        if [a for _, a in numbered] != attempts:
            raise ValueError("Attempt/round mismatch")
        expected = ["http-flow"] if mode == "flow" else cases
        for row in rows:
            names = [a["case"] for a in row["steps"]]
            if row["status"] == "FAIL" and (not row["steps"] or row["steps"][-1]["status"] != "FAIL"):
                raise ValueError("Failure without a corresponding execution")
            if any(a["status"] != "PASS" for a in row["steps"][:-1]) or (
                    row["steps"] and row["steps"][-1]["status"] == "FAIL" and row["status"] != "FAIL"):
                raise ValueError("Lost failure or execution after first deviation")
            if names != expected[:len(names)] or (row["status"] == "PASS" and
                (names != expected or any(a["status"] != "PASS" for a in row["steps"]))):
                raise ValueError("Incomplete or out of order steps")
    if any(row["status"] != "PASS" for row in rows[:-1]):
        raise ValueError("Execution after first deviation")
    ids = [a["run_id"] for a in attempts if a.get("run_id")]
    if len(ids) != len(set(ids)):
        raise ValueError("Duplicate execution ID")
    key, version = allocate("B", 2), _version(inv)
    parent = root()/version
    parent.mkdir(mode=0o700, exist_ok=True)
    with TemporaryDirectory(dir=parent, prefix=".import-") as tmp:
        path = Path(tmp)/key
        path.mkdir(mode=0o700)
        for name in ("environment", "evidence", "feishu"):
            (path/name).mkdir()
        for name in ("summary.json", "inventory.json", "coverage.json", "runtime.json"):
            if (group/name).is_file():
                copy_verified(group/name, path/"environment"/name)
        (path/"sync.md").write_text("# T08 飞书同步台账\n\n批次已在本地建立。飞书同步结果按时间追加，以最后一次为准。\n")
        stats = statistics(rows, target, report["status"] != "BLOCKED")
        if stats["status"] != report["status"]:
            raise ValueError("Campaign totals disagree with raw rounds")
        save(path/"batch.json", dict(batch_id=key, version=version, sequence=sequence, build_id=report["build_id"],
             mode=mode, level=report["level"], cases=cases, created=report["created"], archived_at=now(),
             actor=getpass.getuser(), historical=historical, attempts=[], issues={}, blocked={}, pending=None,
             target=target, entries=[], statistics=stats, prerequisite=report.get("prerequisite")))
        batch = Batch(path)
        batch.append([f"## T01 {key}｜App {version}｜{report['level']}｜{sequence}",
                      f"{'历史补录' if historical else '自动归档'} · 开始 {report['created']} · {mode} · 计划 {target} 轮",
                      f"范围 {', '.join(cases)}。前置序列 {report.get('prerequisite') or '无'}。",
                      f"[冻结基线](environment/inventory.json) · {report['build_id']}",
                      "仅限隔离仿真。连续 10 轮为正式验收起点。短序列保留原始结论，仅作开发检查。"], defer=True)
        clean = [_record(batch, group, step, number, retest, reason, related) for number, step in numbered]
        batch.state["clean"] = bool(clean) and all(clean)
        if not batch.state["clean"] and stats["status"] in ("PASS","SMOKE"):
            raise ValueError("No verified cleanup for a passing campaign")
        # Freeze the batch-end issue count. Later reviews must not rewrite its T07.
        batch.state["plan_summary"] = campaign_items(batch.state)
        batch.summarize()
        path.rename(parent/key)
    batch = Batch(parent/key)
    ledger.reconcile(batch)
    return Batch(batch.path)


def execute(args, supervise):
    """Keep controller operation and report locking separate."""
    from . import campaign
    if args.retest:
        check_retest(args.retest, campaign.expand(args.scenarios), args.rounds, args.reason, args.mode)
    elif args.reason:
        raise ValueError("--reason requires --retest")
    try:
        return campaign.run(args, supervise)
    finally:
        if getattr(args, "archive_sequence", None):
            with writer():
                batch = archive_campaign(args.archive_sequence, historical=False, results=campaign.RESULTS)
                print(batch.report, flush=True)
                configure(batch.state["version"])
