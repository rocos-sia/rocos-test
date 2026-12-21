"""Public, structured projections of the local ROCOS issue templates T01–T07."""
from dataclasses import dataclass
from datetime import datetime, timezone, timedelta
from hashlib import sha256
import re

from .batch import Batch, read
from .ledger import homes
from .provenance import digest as file_digest
from .records import lines
from .report import plan_lines


class SyncError(RuntimeError):
    pass


def digest(text):
    return sha256(text.encode()).hexdigest()


def field(value):
    # Only short labels, never raw logs, free-form notes, URLs, paths or CLI output.
    value = str(value or "")
    if (re.fullmatch(r"[\u4e00-\u9fffA-Za-z0-9 ._+（），、。-]{1,64}", value)
            and not re.search(r"(?i)secret|password|token|bearer|cookie|[a-z0-9]{24}|\d{11}", value)):
        return value
    return "详见本地台账"


def public_note(value):
    if value and (field(value) != value or re.search(r"密码|密钥|令牌|凭证|手机号|验证码|https?\b", value, re.I)):
        raise ValueError("飞书公开摘要限 64 字纯文本，请移除敏感信息和链接")
    return value


def observation(ref):
    text = ref.get("observed") or ""
    count = re.search(r"PAUSED 期间拒绝 EventSuccessed 共 (\d+) 次", text)
    if count:
        result = f"进入 PAUSED 后，状态机拒绝了 {count[1]} 次 EventSuccessed。"
        if "PAUSED → RESUMING → RUNNING" in text and "终态 IDLE" in text:
            result += "恢复后进入 RUNNING，最终回到 IDLE。暂停和恢复请求均已生效。"
        return result
    releases = re.search(r"RCI 退出成功。连续释放请求 (\d+(?:、\d+)+)，首次成功，其余返回 3007", text)
    if releases:
        result = (f"RCI 退出成功。释放请求 {releases[1]} 中首次成功，后续返回 3007。"
                  "失效令牌被拒绝符合预期，异常在于控制权提前释放，未完成下使能。")
        if "终态 STOPPED" in text:
            result += "终态为 STOPPED。"
        delay = re.search(r"-2307 出现在步骤结束后 (\d+\.\d+) ms", text)
        if delay:
            result += f"步骤结束 {delay[1]} ms 后出现 -2307，因果关系待确认。"
        return result
    return "完整断言和证据保存在本地批次报告。"


@dataclass(frozen=True)
class Entry:
    bug: str
    batch: str
    marker: str
    text: str
    kind: str
    eid: str = ""
    legacy: str = ""
    source: str = ""

    @property
    def first(self):
        return self.kind == "T03"


def timestamp(value):
    return value if re.fullmatch(r"[0-9T:.+Z-]{10,35}", value or "") else "时间见本地"


VERDICT = {"FAIL": "失败", "PASS": "通过", "BLOCKED": "阻塞", "NOT_RUN": "未测"}


def build_info(inv, name):
    repo = inv.get("repos", {}).get(name, {})
    commit = repo.get("commit") or ""
    if not re.fullmatch("[0-9a-f]{7,64}", commit):
        return "未采集"
    return f"{field(repo.get('branch'))} {commit[:12]}" + ("（有本地改动）" if repo.get("dirty") else "（干净）")


def evidence(batch, a):
    """Use registered evidence identifiers. Only emit whitelisted facts from checked files."""
    eid = a["execution_id"]
    base = batch.path / "evidence" / eid
    index = read(base/"index.json", [])
    files = {}
    for item in index:
        rel = item["location"]
        for suffix in ("data/events.jsonl", "data/commands.jsonl", "runner/rounds.json",
                       "runner/result.json", "runner/manifest.json", "runner/final.json"):
            if rel != f"evidence/{eid}/{suffix}":
                continue
            path = base/suffix
            if not path.is_file() or file_digest(path) != item["sha256"]:
                raise SyncError(f"{eid} 证据缺失或哈希不符")
            if not re.fullmatch(re.escape(eid)+r"-A\d+", item["evidence_id"]):
                raise SyncError(f"{eid} 证据编号不符")
            files[suffix] = (item["evidence_id"], path)

    def obj(name, fallback=None):
        key = "runner/"+name+".json"
        return read(files[key][1]) if key in files else fallback

    manifest = obj("manifest", {})
    start = a.get("started_at")
    if manifest.get("started_ns"):
        start = datetime.fromtimestamp(manifest["started_ns"]/1e9, timezone(timedelta(hours=8))).isoformat(
            timespec="milliseconds")
    row = (obj("rounds", []) or [{}])[-1]
    initial = "七轴初始位置均为 0 rad" if row.get("before") == [0]*7 else "初始位置见受限参数快照"
    final = obj("final", {})
    end = field(final.get("robot_state", "未采集"))
    if isinstance(final.get("is_enabled"), bool):
        end += "，已使能" if final["is_enabled"] else "，未使能"
    loc = []
    details = []
    for name in ("data/events.jsonl", "data/commands.jsonl", "runner/result.json"):
        if name not in files:
            continue
        key, path = files[name]
        loc.append(f"{key} {path.name}")
        if name.endswith("json"):
            for failure in obj("result", {}).get("failures", []):
                if isinstance(failure, str) and re.fullmatch(
                        r"FSM EventSuccessed PAUSED -> PAUSED code=0|Unlisted FSM transition|"
                        r"Request \d+ /api/control/release failed: 3007 control token invalid|"
                        r"FSM EventErrorOccurred STOPPED -> ERROR_STATE code=-2307", failure):
                    details.append(f"{key} 断言原文「{failure}」")
            continue
        matches = []
        for n, e in enumerate(lines(path, partial=True), 1):
            t = e.get("mono_ns", 0)
            if not isinstance(t, int) or t < row.get("start_ns", 0):
                continue
            if name.endswith("events.jsonl"):
                if e.get("code") == -2307:
                    details.append(f"{key} 第 {n} 行，-2307，{t} ns")
                if (e.get("accepted") is False and e.get("from") == e.get("to") == "PAUSED"
                        and e.get("event") == "EventSuccessed" and e.get("code") == 0
                        and t <= row.get("end_ns", t)):
                    matches.append((n, t))
            elif (a["case"] == "ui-rci" and e.get("kind") == "response"
                  and e.get("path") in ("/api/robot/rci/disable", "/api/control/release")
                  and t <= row.get("end_ns", t) and isinstance(e.get("request_id"), int)
                  and isinstance(e.get("code"), int)):
                if e["path"].endswith("rci/disable"):
                    matches = []
                matches.append(f"第 {n} 行 请求 {e['request_id']} 返回 {e['code']}（{t} ns）")
        if matches and name.endswith("events.jsonl"):
            details.append(f"{key} 第 {matches[0][0]} 至 {matches[-1][0]} 行，首次 {matches[0][1]} ns，"
                           f"末次 {matches[-1][1]} ns，PAUSED 拒绝 EventSuccessed 共 {len(matches)} 次，code=0。")
        elif matches:
            details.append(key+" "+"，".join(matches))
    return timestamp(start), initial, end, "、".join(loc) or "索引未采集", details


def record(batch, kind, label, bug, eid, paragraphs, source, fallback, old=""):
    bid = batch.state["batch_id"]
    marker = source["id"] if source else f"REC-{bid}-{fallback:04}"
    if not re.fullmatch(f"REC-{bid}-[0-9]{{4,}}", marker):
        raise SyncError(f"{bid} 条目号无效")
    level = "##" if kind in ("T01", "T07") else "###"
    if "plan_summary" in batch.state:
        title = f"{level} {label} · {kind}｜{marker}"
    else:
        title = f"{level} {marker}｜{bid}｜{kind} {label}"
    if bug:
        title += f"｜{bug}"
    if old:
        paragraphs = [f"补充原摘要 {old} 的规范字段，原结论不变。", *paragraphs]
    return Entry(bug, bid, marker, "\n\n".join([title, *paragraphs]), kind, eid, old,
                 source["id"] if source else eid or bug or bid)


def local_entry(s, kind, *keys):
    return next((r for r in s["entries"] if kind in r["body"].splitlines()[0]
                 and all(k in r["body"] for k in keys)), None)


def batch_entries(batch, items, legacy):
    s = batch.state
    bid, version = s["batch_id"], field(s["version"])
    inv = read(batch.path/"environment/inventory.json", {})
    model = "Talon" if any("/talon/" in p for p in inv.get("inputs", {})) else "机型待确认"
    app = f"App {version} · {build_info(inv,'app')}"
    env = f"MuJoCo 隔离仿真 · {model} · 快照 {s['build_id'][:12]}"
    mode = field(s.get("mode", "单项"))
    suite = build_info(inv, "test")
    scope = "、".join(map(field, s["cases"]))
    target = s.get("target", 1)
    dependency = field(s.get("prerequisite") or "无单独序列")
    plan = ["| 计划项 | 参数与前置 | 检查点 | 依据 | 负责人 |", "| --- | --- | --- | --- | --- |"]
    for name in s["cases"]:
        check = next((field(i["expected"]) for _, i, _, r in items
                      if r["case"] == name and i.get("expected")), "业务、状态和收尾断言")
        plan.append(f"| {field(name)} | {mode} · {dependency} | {check} | 冻结用例 | 待确认 |")
    yield record(batch, "T01", "批次计划", "", "", [
        f"{app} · {env}。构建与改动清单见本地冻结清单，Trace {'开启' if inv.get('trace') else '未确认'}。",
        f"开始 {timestamp(s.get('created'))} · {field(s.get('level','单项'))} · {mode} · "
        f"任务 {field(s.get('sequence','手工触发'))} · 负责人待确认。",
        f"仿真器 {build_info(inv,'simulator')} · Viz {build_info(inv,'viz')} · 测试套件 {suite}。",
        f"计划项 {scope} · 前置 {field(s.get('prerequisite') or '无单独序列')} · 计划 {target} 轮。",
        "\n".join(plan),
        "按冻结用例检查业务、状态流转和收尾。出现异常保留首个现场，正式验收至少连续通过 10 轮。"
        "范围限本批次，未验证真机。原始配置和证据按批次号在测试机受限归档，保管人待确认。"
    ], local_entry(s, "T01"), 9000)
    for bug, issue, eid, ref in items:
        a = next(a for a in s["attempts"] if a["execution_id"] == eid)
        first = eid == issue["first"]
        code = int(eid.split("-E")[-1])
        case = field(ref["case"])
        expected = field(issue.get("expected", "满足冻结用例的业务和状态断言"))
        observed = observation(ref)
        status = VERDICT.get(ref["status"], "待判定")
        when = timestamp(ref.get("at"))
        start, initial, final, loc, detail = evidence(batch, a)
        span = f"{start} 至 {when}"
        duration = a.get("duration_ms")
        elapsed = f"{duration} ms" if isinstance(duration, (int, float)) else "未采集"
        facts = f"{eid} · {case} · {version} · {status}（{field(ref['status'])}）"
        old = f"REC-{eid}-{'T03' if first else 'T04'}"
        old = old if old in legacy else ""
        stage = "暂停保持" if "EventSuccessed" in observed else "退出 RCI 后交接控制权" if "RCI" in observed else "用例断言"
        check = ("核对暂停态完成事件的派发条件与频率" if stage == "暂停保持" else
                 "核对退出 RCI 后的控制权释放顺序与下使能条件" if "RCI" in stage else "核对原始断言与现场")
        yield record(batch, "T02", f"{status}｜{case}", bug, eid, [
            facts, f"{span} · 耗时 {elapsed} · 第 {a.get('round',a.get('attempt',1))} 次 · "
            f"运行 {field(a.get('run_id'))} · {field(a.get('end_reason','未采集'))}。",
            f"{mode} · {initial}。预期为{expected}。实际为{observed}",
            f"检查点为{stage}。结束快照为 {final}。证据见 {loc}。",
            f"原执行 {issue['first']}。下一步{check}，跟进人待确认。"
        ], local_entry(s, "T02", eid), 9000+code*5)
        if first:
            category = issue.get("initial_category") or (
                "疑似产品缺陷" if issue.get("signature","").startswith(("app:", "viz:")) else "待判定")
            title = field(issue.get("title", case))
            if stage == "暂停保持":
                title = "暂停保持期间重复拒绝 EventSuccessed"
            steps = {
                "lua-pause-resume": "使能后上传并运行暂停恢复脚本，在运动中暂停，保持后恢复，再停止并下使能",
                "pause-resume": "使能并启动运动，通过 HTTP 暂停，保持后恢复，再停止并下使能",
                "ui-rci": "通过 Viz 申请控制权、使能并进入 RCI，退出后检查控制权并尝试下使能",
            }
            procedure = steps.get(case, f"按冻结计划执行 {case}")
            if issue.get("suggested_severity") and not old:
                headline = [f"**{title}**",
                    f"建议 {field(issue['suggested_severity'])} · 未指派 · 建议跟进岗位 {field(issue['suggested_role'])}",
                    field(issue['severity_basis']),
                    f"首报 · {when} · 运行 {field(a.get('run_id'))} · 新建 · {field(category)}",
                    f"{bid} · {case} · {eid} · 首个偏差在{stage}。关联问题待核实。",
                    f"{app} · {env}。影响限本次仿真，结束方式为{field(a.get('end_reason','未采集'))}。"]
            else:
                headline = [
                    f"{case}｜{title}",
                    f"首报 · 发现于 {when}（执行结束时间）。自动化任务 {field(a.get('run_id'))}，负责人待确认，初始状态为新建。",
                    f"批次 {bid} · 计划项 {case} · 首次执行 {eid} · 首个偏差在{stage}。其他关联问题待确认。",
                    f"{app} · {env}。类别为{field(category)}，严重度和优先级待确认。影响限本次仿真判定，"
                    f"结束方式为{field(a.get('end_reason','未采集'))}。"]
            yield record(batch, "T03", "首报补充" if old else "新建", bug, eid, [
                *headline,
                f"验收依据为冻结用例的状态及收尾断言。预期为{expected}。实际为{observed}结束快照为 {final}。",
                f"证据定位见 {loc}。缺口为根因与影响范围，下一步{check}。",
                f"复现条件 · {initial}，测试套件 {suite}。在 {mode} 模式启动同一快照，核对初始状态和前置任务。",
                f"触发步骤 · {procedure}。在{stage}时对照请求、状态事件和最终快照。",
                "首报时观察到 1 次，未独立重复验证，不据此计算必现率。受影响轴、下游任务及规避方式待核实。",
                "分析和处理 · 根因、目标版本、复查时间及责任人待确认。尚无修复或关闭结论。"
            ], local_entry(s, "T03", bug), 9001+code*5, old)
        yield record(batch, "T04", "关键证据", bug, eid, [
            f"{facts} · 受限归档 {bid} · {loc}。",
            f"采集范围 {span} · 触发步骤为{stage}。自动化采集，节点以批次号代称。"
            "事件采用本机单调时钟，单位 ns。跨时钟误差、丢样及截断情况待核实。",
            "仅摘录断言及白名单字段。已去除路径、凭据和脚本正文，原件限本地授权人员访问，保管人待确认。",
            *(detail or ["原始断言未提取，须在本地核对。"]),
            f"观察事实 · {observed}结束快照为 {final}。",
            f"分析假设 · 根因未确认，下一步{check}。"
        ], local_entry(s, "T04 证据", eid), 9002+code*5, old if not first else "")
        if ref["retest"]:
            state = "重新打开" if ref["status"] == "FAIL" else "待复测"
            yield record(batch, "T06", "复测", bug, eid, [
                f"{facts} · {when} · 复测人待确认。",
                f"原批次 {issue['batch']} · {issue['first']} · {field(issue['version'])} → {bid} · {app}。",
                f"原入口 {field(issue['case'])}，本次 {case}。配置与修复提交差异及可比性待复核。",
                f"预期为{expected}。原始观测为{observation(issue['references'][issue['first']])}本次为{observed}",
                f"批次通过轮数 {s.get('statistics',{}).get('PASS','待确认')} · 证据 {loc}。相邻回归和残余风险待核实。",
                f"结论为{status}，问题状态为{state}。依据见本次执行断言。确认人、时间及后续跟进人待确认，未自动关闭。"
            ], local_entry(s, "T06 复测", eid), 9003+code*5)
        elif not first:
            yield record(batch, "T05", "同类现象关联", bug, eid, [
                f"{when} · 自动化归档 · 沿用原问题号，不重复建单。负责人、优先级待确认。",
                f"原执行 {issue['first']} · {field(issue['case'])}。{observation(issue['references'][issue['first']])}",
                f"关联执行 {facts}。{observed}证据见 {loc}。",
                f"两次执行的入口和参数需分别核对，事件数不代表复现次数。下一步{check}，复查时间待确认。"
            ], local_entry(s, "T04 关联问题", eid), 9003+code*5)
    if s.get("sequence") and s.get("statistics"):
        stats = s["statistics"]
        last = s["attempts"][-1]
        source = local_entry(s, "T07")
        new = len({k for k, i, e, r in items if i["first"] == e})
        keys = sorted({x[0] for x in items})
        table = ["| 问题号 | 计划项 | 本批结论 | 影响等级 | 负责人 | 复查时间 |",
                 "| --- | --- | --- | --- | --- | --- |"]
        for k, issue, _, r in items:
            if "plan_summary" in s:
                triage = s["plan_summary"].get("triage", {}).get(k, {})
                severity = triage.get("severity", "待确认")
                if severity == "待确认" and triage.get("suggested_severity"):
                    severity = "建议 " + triage["suggested_severity"]
                owner = triage.get("owner", "未指派")
                if owner in ("待确认", "未指派") and triage.get("suggested_role"):
                    owner = "未指派，建议由" + triage["suggested_role"] + "跟进"
            else:
                severity = owner = "待确认"
            table.append(f"| {k} | {field(r['case'])} | {VERDICT.get(r['status'],'待确认')} | "
                         f"{field(severity)} | {field(owner)} | 待确认 |")
        if "plan_summary" in s:
            m = s["plan_summary"]
            summary = [*plan_lines(m),
                       f"轮次进度 · 计划 {stats['target']} 轮，启动 {stats['started']} 轮，未启动 {stats['NOT_RUN']} 轮。"
                       f"重试 {stats['retries']} 次，最长连续通过 {stats['longest']} 轮。",
                       f"新增问题 {new} 个，关联历史问题 {len(keys)-new} 个。"]
        else:
            # Preserve verified historical records byte for byte. Corrections use new IDs.
            judged = stats["PASS"]+stats["FAIL"]

            def rate(n, d):
                return f"{n}/{d}" if d else "不适用"

            summary = [
                f"计划 {stats['target']} 轮，已判定 {judged} 轮，通过 {stats['PASS']}，失败 {stats['FAIL']}，"
                f"阻塞 {stats['BLOCKED']}，未启动 {stats['NOT_RUN']}。实际启动 {stats['started']}，重试 {stats['retries']}。",
                f"判定覆盖 {rate(judged,stats['target'])} · 已判定通过 {rate(stats['PASS'],judged)} · "
                f"最长连续通过 {stats['longest']} 轮。新增问题 {new} 个，关联历史问题 {len(keys)-new} 个。",
            ]
        yield record(batch, "T07", "批次总结", "", "", [
            f"{app} · {env} · {timestamp(s['created'])} 至 {timestamp(last.get('ended_at'))} · "
            f"汇总于 {timestamp(source['at']) if source else '未采集'}。有效时长见各 T02，负责人待确认。",
            *summary,
            "\n".join(table),
            f"问题索引 {'、'.join(keys)}。逐项偏差与设备快照见 T02，证据编号见 T04。"
            f"清理{'完成' if s.get('clean') else '待核实'}，配置恢复与交接待确认。同步状态见本地 T08。",
            f"批次结论为{VERDICT.get(stats['status'],'待判定')}。范围限 {scope}，未覆盖项与严重度待复核。"
            "下一步按原条件复查并满足连续验收要求。评审人和时间待确认。"
        ], source, 9004+code*5)
    elif not s.get("sequence"):
        # Manual batches have multiple T07 snapshots, including one before execution.
        # Only project the numeric fields of each immutable post-execution snapshot.
        pending = None
        for source in s["entries"]:
            body = source["body"]
            if body.startswith("### T02 "):
                pending = next((e for _, _, e, _ in items if e in body.splitlines()[0]), None)
            if not pending or not body.startswith("## T07 "):
                continue
            metrics = [row for row in body.splitlines()
                       if row.startswith(("计划 ", "实际执行 ", "新增问题 ", "判定覆盖率 "))
                       and re.fullmatch(r"[\u4e00-\u9fff0-9A-Z_ .·/%（）()-]+", row)]
            yield record(batch, "T07", "批次阶段总结", "", pending, [
                f"{app} · {env} · 截至 {timestamp(source['at'])} · 最近关联执行 {pending}。",
                *metrics, "本次仅覆盖计划内仿真。设备状态与证据见 T02 和 T04，交接、评审及复查时间待确认。"
            ], source, 0)
            pending = None


def entries(version, legacy=()):
    grouped = {}
    reviews = []
    for bug, issue in sorted(homes().items()):
        if issue["version"] != version:
            continue
        if not re.fullmatch(r"BUG-\d{8}-\d{3,}", bug):
            raise SyncError("问题号无效")
        refs = issue.get("references", {})
        if issue["first"] not in refs:
            raise SyncError(f"{bug} 缺少首次执行记录，请先核对本地台账")
        for eid, ref in refs.items():
            if not re.fullmatch(r"B-\d{8}-\d{2,}-E\d+", eid) or not eid.startswith(ref["batch"]+"-E"):
                raise SyncError(f"{bug} 执行号无效")
            grouped.setdefault(ref["batch"], []).append((bug, issue, eid, ref))
        home = Batch.open(issue["batch"])
        sources = [e for e in home.state["entries"] if f"T05 处理 {bug}｜" in e["body"].splitlines()[0]]
        for n, review in enumerate(issue.get("reviews", [])):
            summary = public_note(review.get("public_note")) or "处理依据仅保存在本地，公开摘要待补充。"
            reviews.append(record(home, "T05", "处理动态", bug, "", [
                f"{timestamp(review['at'])} · 记录人待确认 · 关联首次执行 {issue['first']}。",
                f"状态 {field(review.get('previous','待确认'))} → {field(review['state'])} · "
                f"负责人 {field(review['owner'])} · {field(review['category'])} · "
                f"严重度 {field(review.get('severity','待确认'))} · 优先级 {field(review.get('priority','待确认'))}。",
                summary, "优先级依据、修复交付、回归范围和复查时间以人工复核记录为准。"
            ], sources[n] if n < len(sources) else None, 8000+n))
            if review["state"] == "已关闭" and review.get("retest"):
                eid = review["retest"]
                result = refs[eid]
                if not result["retest"] or result["status"] != "PASS":
                    raise SyncError(f"{bug} 关闭记录缺少通过的复测")
                source = local_entry(home.state, "T06 关闭", bug, eid)
                reviews.append(record(home, "T06", "关闭确认", bug, eid, [
                    f"原执行 {issue['first']} · {field(issue['version'])} → 复测 {eid} · {field(result['version'])}。",
                    f"通过后人工复核，状态为已关闭。负责人 {field(review['owner'])}，确认时间 {timestamp(review['at'])}。",
                    f"复测判据及证据见 {eid} 的 T02、T04、T06。{summary}"
                ], source, 8500+n))
    for bid, items in sorted(grouped.items()):
        yield from batch_entries(Batch.open(bid), sorted(items, key=lambda x:x[2]), legacy)
    yield from reviews
