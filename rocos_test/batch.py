"""Append-only batch reporting and offline evidence copies. No controller calls."""
from contextlib import contextmanager
from datetime import date
import getpass
import hashlib
import json
import os
from pathlib import Path
import platform
import re
import shutil

from .environment import reports
from .provenance import digest
from .records import save
from .report import CASES, execution, header, now, plan, statistics, summary

STATES = ("新建", "定位中", "修复中", "待复测", "已关闭", "重新打开", "暂缓")


def root():
    folder = reports()
    folder.mkdir(mode=0o700, parents=True, exist_ok=True)
    return folder


@contextmanager
def writer():
    import fcntl
    # The checkout lock alone cannot serialize two test checkouts sharing a report root.
    with (root() / ".writer.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        yield


def read(path, default=None):
    if not path.exists() and default is not None:
        return default
    return json.loads(path.read_text())


def identity(inv):
    fields = {k: inv.get(k) for k in ("repos", "environment", "system", "python", "trace", "viz",
                                      "reference", "contract", "versions", "inputs", "executables", "build_version", "node")}
    return hashlib.sha256(json.dumps(fields, sort_keys=True).encode()).hexdigest()


def allocate(prefix, width):
    day = date.today().strftime("%Y%m%d")
    for i in range(1, 100000):
        key = f"{prefix}-{day}-{i:0{width}d}"
        if prefix == "B" and any(root().glob(f"*/{key}")):
            continue
        if prefix == "BUG" and not (root() / (".id-" + key)).exists():
            if any(key in read(p)["issues"] for p in root().glob("*/B-*/batch.json")):
                continue
        try:
            (root() / (".id-" + key)).touch(mode=0o600, exist_ok=False)
            return key
        except FileExistsError:
            continue
    raise RuntimeError("Local ID range exhausted")


def copy_verified(src, dst):
    dst.parent.mkdir(parents=True, exist_ok=True)
    if not dst.exists():
        tmp = dst.with_name(dst.name + ".partial")
        shutil.copy2(src, tmp)
        tmp.replace(dst)
    sha = digest(dst)
    if sha != digest(src):
        raise OSError(f"Evidence changed: {src}")
    return sha


def archive(folder, run, eid):
    base = folder / "evidence" / eid
    files = []
    for src in sorted(run.rglob("*")):
        if not src.is_file() or src.is_symlink():
            continue
        path = src.relative_to(run)
        group = path.parts[0]
        if group in ("home", ".stop") or src.name.endswith(".tmp"):
            continue
        if group in ("configuration", "inputs"):
            dest = folder / "environment" / eid / path
        elif group == "logs":
            dest = base / "controller" / src.name
        elif group in ("faults", "data"):
            dest = base / path
        else:
            dest = base / "runner" / path
        sha = copy_verified(src, dest)
        files.append(dict(evidence_id=f"{eid}-A{len(files)+1:02}", location=str(dest.relative_to(folder)),
                          bytes=dest.stat().st_size, sha256=sha, modified=now(dest.stat().st_mtime_ns)))
    base.mkdir(parents=True, exist_ok=True)
    save(base / "index.json", files)
    return files


class Batch:
    def __init__(self, path):
        self.path = path
        self.state = read(path / "batch.json")
        self.report = path / "report.md"

    @classmethod
    def open(cls, key):
        if not re.fullmatch(r"B-\d{8}-\d{2,}", key):
            raise ValueError("Invalid batch ID")
        found = list(root().glob("*/" + key))
        if len(found) != 1:
            raise ValueError(f"Unknown or ambiguous batch: {key}")
        return cls(found[0])

    @classmethod
    def create(cls, cases, inv, historical=False):
        if not cases or len(set(cases)) != len(cases) or not set(cases) <= CASES.keys():
            raise ValueError("Expected distinct known cases")
        key = allocate("B", 2)
        version = inv.get("build_version") or inv.get("controller", {}).get("app_version") or "unknown"
        if not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9.+_-]*", version):
            raise ValueError("Invalid build version")
        path = root() / version / key
        path.mkdir(mode=0o700, parents=True)
        for name in ("environment", "evidence", "feishu"):
            (path / name).mkdir()
        save(path / "environment/inventory.json", inv)
        save(path / "batch.json", dict(batch_id=key, version=version, cases=cases, created=now(),
             source="历史离线归档" if historical else "本机手工触发", historical=historical,
             node=inv.get("node", "未记录"), actor=getpass.getuser(), build_id=identity(inv),
             attempts=[], blocked={}, issues={}, entries=[], pending=None))
        (path / "sync.md").write_text("# T08 本地同步台账\n\n批次已在本地建立。飞书同步结果按时间追加，以最后一次为准。\n")
        batch = cls(path)
        batch.append(header(batch.state, inv), defer=True)
        batch.summarize()
        return batch

    def append(self, lines, *, defer=False):
        # Keep each entry immutable. Regenerate missing tail after an interrupted append.
        s = self.state
        rec = f"REC-{s['batch_id']}-{len(s['entries'])+1:04}"
        s["entries"].append(dict(id=rec, at=now(), body="\n\n".join(lines)))
        if not defer:
            save(self.path / "batch.json", s)
            self.flush()

    def flush(self):
        existing = self.report.read_text() if self.report.exists() else ""
        with self.report.open("a") as stream:
            for entry in self.state["entries"]:
                marker = f"<!-- {entry['id']} -->"
                if marker not in existing:
                    stream.write(f"\n{entry['body']}\n\n条目 {entry['id']} · {entry['at']}\n{marker}\n")

    def summarize(self):
        if self.state.get("sequence"):
            from .campaign_archive import summary_lines
            self.append(summary_lines(self.state))
            return
        self.state["statistics"] = statistics(self.state)
        self.append(summary(self.state))

    def block(self, case, reason):
        s = self.state
        if s.get("sequence"):
            raise ValueError("Archived campaign plans are immutable")
        if case not in s["cases"] or any(a["case"] == case for a in s["attempts"]) or s["pending"]:
            raise ValueError("Only unstarted plan items can be blocked")
        if not reason.strip():
            raise ValueError("Provide the dependency and recovery condition")
        s["blocked"][case] = reason
        self.summarize()

    def begin(self, case, run, inv, reason=None, retest=None):
        s = self.state
        if s.get("sequence"):
            raise ValueError("Use campaign --retest for archived sequences")
        if s["pending"] or case not in s["cases"]:
            raise ValueError("Unknown plan item or incomplete attempt, check batch show/recover")
        if identity(inv) != s["build_id"]:
            raise ValueError("Build, environment or configuration changed. Start a new batch.")
        prior = [a for a in s["attempts"] if a["case"] == case]
        if (prior or retest or case in s["blocked"]) and not (reason or "").strip():
            raise ValueError("Explicit --reason required to retry, retest or resume")
        if prior and prior[-1].get("issue") and not retest and s["issues"][prior[-1]["issue"]]["state"] != "已关闭":
            raise ValueError("Link the issue via --retest BUG-ID")
        origin = None
        if retest:
            origin = find_issue(retest).state["issues"][retest]
            if "target" in origin:
                raise ValueError("Campaign issues require campaign --retest")
            if prior and prior[-1].get("issue") and retest != prior[-1]["issue"]:
                raise ValueError("Use the issue linked to this plan item")
            if origin["case"] != case or origin["state"] == "已关闭":
                raise ValueError("Retest needs the original case and an open issue")
        eid = f"{s['batch_id']}-E{len(s['attempts'])+1:03}"
        s["pending"] = dict(execution_id=eid, case=case, plan=plan(case), run_id=run.name,
                            actor=getpass.getuser(), attempt=len(prior)+1, reason=reason, issue=retest,
                            previous=origin["first"] if origin else prior[-1]["execution_id"] if prior else None,
                            started_at=now(inv["started_ns"]) if s["historical"] and inv.get("started_ns") else now())
        save(self.path / "batch.json", s)
        return eid

    def check_runtime(self, inv):
        s = self.state
        if identity(inv) != s["build_id"]:
            raise ValueError("Inputs changed during startup")
        runtime = dict(libraries=inv["libraries"], controller=inv["controller"])
        if s["version"] != "unknown" and runtime["controller"]["app_version"] != s["version"]:
            raise ValueError("Running App version differs from build header")
        if s.setdefault("runtime", runtime) != runtime:
            raise ValueError("Detected changed runtime libraries or controller, start a new batch")
        save(self.path / "batch.json", s)

    def finish(self, run, result, analysis, manifest):
        s = self.state
        a = s["pending"]
        if not a or a["run_id"] != run.name or result["case"] != a["case"]:
            raise ValueError("Result does not match pending attempt")
        eid = a["execution_id"]
        if result.get("execution_id", eid) != eid:
            raise ValueError("Wrong execution ID")
        from . import ledger
        from .triage import classify
        finding = classify(run, a["case"], result, analysis)
        a.update(finding=finding, retest=bool(a.get("issue")))
        if not a.get("issue") and finding.get("signature") and "new_issue" not in a:
            a["new_issue"] = ledger.existing(finding) or allocate("BUG", 3)
            save(self.path / "batch.json", s)
        result["issue"] = a["issue"] or a.get("new_issue")
        save(run / "result.json", result)
        files = archive(self.path, run, eid)
        try:
            final = read(run / "final.json", {})
        except ValueError:
            final = {}
        status = result["status"]
        a.update(status=status, end_reason=result["end_reason"], duration_ms=result.get("duration_ms", "未记录"),
                 ended_at=result.get("ended_at", now()), errors=result["errors"], checks=analysis.get("checks", []),
                 observed=f"终态 {final.get('robot_state','未取得')}，SHM 帧 "
                          f"{analysis.get('samples', {}).get('shm', {}).get('count', '未采集')}，"
                          f"运动完成记录 {analysis.get('motions_finished','未取得')}，"
                          f"故障窗口 {analysis.get('fault_windows','未取得')}")
        a["evidence_index"] = f"evidence/{eid}/index.json"
        original = a["issue"]
        if original:
            home = find_issue(original)
            issue = home.state["issues"][original]
            issue.update(state="重新打开" if status == "FAIL" else "待复测",
                         last_retest=eid, last_status=status)
            s["issues"][original] = issue
        elif a.get("new_issue"):
            a["issue"] = a.pop("new_issue")
            s["issues"][a["issue"]] = (ledger.homes().get(a["issue"]) or
                                       ledger.new_issue(s, a, finding))
        s["pending"] = None
        s["blocked"].pop(a["case"], None)
        s["attempts"].append(a)
        self.append(execution(a, analysis, manifest, final) + [f"分类 {finding['category']} · {finding['detail']}"], defer=True)
        if a["issue"] and not original and s["issues"][a["issue"]]["first"] == eid:
            self.append([f"### T03 问题 {a['issue']}｜{a['plan']}｜新建",
                         f"{eid} · {a['ended_at']} · 记录人 {a['actor']} · 构建和环境见 T01。",
                         f"首个偏差 {finding['detail']}。预期 {CASES[a['case']][1]}。实际 {a['observed']}。",
                         f"复现条件见 {eid} 的配置、命令及 T02。证据 {eid}-A01 起。未自动复现。",
                         "影响限本次检查，类别、根因、严重度、优先级和负责人待确认。下一步核对首个偏差与原始时序。"], defer=True)
        self.append([f"### T04 证据 {eid}｜{a['issue'] or '无关联问题'}",
                     f"{a['started_at']} 至 {a['ended_at']} · {s['node']} · 采集 {a['actor']} · 原件未脱敏，仅限本地。",
                     f"[文件索引、大小、时间和 SHA-256](evidence/{eid}/index.json) · "
                     f"单调时钟 ns · 采样范围 {analysis.get('samples', '未取得')}",
                     "缺口与异常见 T02。阻塞时由执行人核对缺失前提或证据，恢复后另行安排。",
                     "\n".join(f"- [{f['evidence_id']}]({f['location']}) · {f['location']}" for f in files)],
                    defer=True)
        if original:
            note = [f"### T06 复测 {original}｜{eid}｜{status}",
                    f"原执行 {issue['first']}（{issue['version']}）→ {eid}（{s['version']}） · {a['reason']}",
                    f"原观测 {issue['observed']} · 本次 {a['observed']} · 验收与证据见 T02/T04。",
                    f"状态 {issue['state']}，回归范围、可比性与关闭条件待人工复核。"]
            self.append(note, defer=True)
            if home.path != self.path:
                home.append(note, defer=True)
                home.summarize()
        self.summarize()
        ledger.reconcile(self)
        self.state = read(self.path/"batch.json")
        return a


def find_issue(key):
    if not re.fullmatch(r"BUG-\d{8}-\d{3,}", key):
        raise ValueError("Invalid issue ID")
    for path in root().glob("*/B-*/batch.json"):
        item = read(path)["issues"].get(key)
        if item and item["batch"] == path.parent.name:
            return Batch(path.parent)
    raise ValueError(f"Unknown issue: {key}")


def update_issue(args):
    home = find_issue(args.issue)
    issue = home.state["issues"][args.issue]
    previous = issue["state"]
    if not args.note.strip() or not args.owner.strip():
        raise ValueError("Provide reviewer and basis")
    if args.state == "已关闭" and issue.get("last_status") != "PASS":
        raise ValueError("Closing requires an explicitly linked passing retest")
    if args.state == "已关闭" and issue.get("references"):
        required = {r["case"] for r in issue["references"].values() if not r["retest"]}
        if any(issue.get("retest_results", {}).get(c) != "PASS" for c in required):
            raise ValueError("Every affected case needs a passing retest since the last failure")
    category = getattr(args, "category", None) or issue.get("category", "待判定")
    from .feishu_sync import auto_sync
    from .feishu_report import public_note
    issue.setdefault("reviews", []).append(dict(at=now(), state=args.state, previous=previous, owner=args.owner,
                                                 retest=issue.get("last_retest"),
                                                 public_note=public_note(getattr(args, "public_note", None)),
                                                 note=args.note, category=category,
                                                 severity=args.severity or issue["severity"],
                                                 priority=args.priority or issue["priority"]))
    issue.update(state=args.state, owner=args.owner, category=category,
                 severity=args.severity or issue["severity"], priority=args.priority or issue["priority"])
    for path in root().glob("*/B-*/batch.json"):
        batch = Batch(path.parent)
        if args.issue not in batch.state["issues"]:
            continue
        batch.state["issues"][args.issue] = issue
        if args.state == "已关闭":
            for a in batch.state["attempts"]:
                if a["execution_id"] == issue["last_retest"]:
                    a["reviewed"] = True
        batch.append([f"### T05 处理 {args.issue}｜{now()}｜{getpass.getuser()}",
                      f"{previous} → {args.state} · {category} · 负责人 {args.owner} · {issue['severity']} / {issue['priority']}",
                      args.note], defer=True)
        if args.state == "已关闭":
            batch.append([f"### T06 关闭 {args.issue}｜{issue['last_retest']}｜{args.owner}", args.note], defer=True)
        batch.summarize()
    from .ledger import refresh
    refresh()
    auto_sync([issue["version"]])
    return home.report
