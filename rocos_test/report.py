"""Local Chinese records. Human decisions remain explicit, independent of runner exits."""
from collections import Counter
from datetime import datetime

CASES = {
    "startup": ("ENV-BOOT-001", "IDLE 下使能、7 轴 OP、控制权申请/续约/释放及诊断正常"),
    "trace": ("MOT-JNT-001", "J1 +0.01 rad，完成 1 次 MoveJ，末次偏差 < 初始偏差，空数组仅拒绝 1 次（1003）"),
    "lua": ("LUA-JNT-001", "J1 +0.01 rad 后返回，2 行 MoveJ 均完成且各自末次偏差 < 初始偏差"),
    "heartbeat": ("COM-HBT-001", "IDLE 下 1 次心跳超时（-1008）并恢复，SHM 触发前后窗口完整"),
    "up": ("ENV-MAN-001", "交互运行，检查进程、诊断及采集完整性"),
}


def now(ns=None):
    return (datetime.now() if ns is None else datetime.fromtimestamp(ns/1e9)).astimezone().isoformat(
        timespec="milliseconds")


def plan(case):
    return CASES[case][0] + "@P01"


def ratio(n, d):
    return f"{n}/{d} ({n/d:.1%})" if d else "不适用"


def statistics(state):
    results = {}
    first = {}
    failed = set()
    unresolved = set()
    for case in state["cases"]:
        results[case] = "BLOCKED" if case in state["blocked"] else "NOT_RUN"
    for row in state["attempts"]:
        case, status = row["case"], row["status"]
        first.setdefault(case, status)
        if status == "FAIL":
            failed.add(case)
            unresolved.add(case)
        if status == "PASS" and row.get("reviewed"):
            unresolved.discard(case)
        if case in unresolved:
            status = "FAIL"
        results[case] = status
    counts = Counter(results.values())
    judged = counts["PASS"] + counts["FAIL"]
    return dict(results=results, planned=len(results), judged=judged,
                counts={k: counts[k] for k in ("PASS", "FAIL", "BLOCKED", "NOT_RUN")},
                attempts=len(state["attempts"]), retries=len(state["attempts"]) - len(first),
                recovered=sum(results[k] == "PASS" for k in failed),
                coverage=ratio(judged, len(results)), pass_rate=ratio(counts["PASS"], judged),
                first_pass_rate=ratio(list(first.values()).count("PASS"), len(first)))


def header(s, inv):
    cfg = inv.get("environment", {})
    versions = "，".join(f"{k} {v['branch']}@{v['commit'][:7]}{'*' if v['dirty'] else ''}"
                         for k, v in inv.get("repos", {}).items())
    return [
        f"## T01 批次 {s['batch_id']}｜MuJoCo Talon 7｜{s['version']}",
        f"启动 {s['created']} · 记录人 {s['actor']} · 节点 {s['node']} · {s['source']}",
        f"构建 {s['build_id']} · Trace {inv.get('trace')} · Viz {inv.get('viz', '未记录')} · {inv.get('system')}",
        versions + "（* 工作区有改动），详见 [环境清单](environment/inventory.json)。",
        "参考差异：" + ("，".join(inv["differences"]) or "无") if "differences" in inv else "历史基线差异未采集。",
        "契约来源：" + inv.get("contract", {}).get("label", "历史未记录"),
        f"主站 {cfg.get('master_id')} · 周期 {cfg.get('period_us')} µs · 等待上限 {cfg.get('timeout_s')} s · "
        f"黑匣子 {cfg.get('blackbox')} · 本机单调时钟 ns，墙钟带时区。",
        "目标为基础链路回归。限隔离仿真，不覆盖真实驱动、力矩精度和硬实时。配置与启动参数见各次清单。",
        "计划 v1，依据 cases/basic.py 与 rocos_test/lifecycle.py 的本次版本。串行，每项一次，"
        "异常停本次，禁止自动重试。复测需说明依据，已确认失败保留至人工复核。",
        "原件仅限本地账户，保管与跟进由执行账户负责，业务责任人待确认。", "",
        "\n".join(["|计划项|场景|输入与合格条件|", "|---|---|---|",
                   *[f"|{plan(c)}|{c}|{CASES[c][1]}|" for c in s["cases"]]])]


def execution(a, analysis, manifest, final):
    eid, case = a["execution_id"], a["case"]
    checks = analysis.get("compatibility", {})
    return [
        f"### T02 执行 {eid}｜{plan(case)}｜{a['status']}",
        f"{a['started_at']} 至 {a['ended_at']} · {a['duration_ms']} ms · 第 {a['attempt']} 次 · "
        f"{a['actor']} · {a['end_reason']} · run_id {a['run_id']}",
        f"预期 {CASES[case][1]}。实际 {a['observed']}。证据见 [索引](evidence/{eid}/index.json)。问题 {a.get('issue') or '无'}。",
        *[f"{label} · 在线 {frame['connected']} 轴 · 周期 {frame['period_us']} µs · "
          f"OP 掩码 {frame['op']:#x} · 状态字 {', '.join(hex(word) for word in frame['status_words'])}"
          for k, label in (("disabled", "IDLE"), ("enabled", "STOPPED")) if (frame := checks.get(k))],
        *[f"{m['step']} · {m['metric']} {m['actual']} {m['unit']}，要求 {m['operator']} "
          f"{m['expected']} {m['unit']}，{m['raw_result']}（{m['source']}）" for m in analysis.get("checks", [])],
        *[f"运动 {m['motion_id']} · 请求 {m['request_id']} · {m.get('path')} · {m['outcome']} · "
          f"{m['elapsed_ns']} ns · 错误码 {m['code']} · 输入 {m['parameters']}" for m in analysis.get("motions", [])],
        f"最终状态 {final.get('robot_state', '未取得')} · 退出 {manifest.get('exits', '未取得')} · "
        f"清理 {manifest.get('cleanup_errors', '未核实')}",
        f"关联原执行 {a.get('previous') or '无'} · 原因 {a.get('reason') or '首次执行'}",
        *[f"- {e}" for e in a["errors"]]]


def summary(s):
    stats = statistics(s)
    unresolved = [k for k, v in s["issues"].items() if v["state"] != "已关闭"]
    rows = []
    for case, status in stats["results"].items():
        latest = next((a for a in reversed(s["attempts"]) if a["case"] == case), None)
        reason = s["blocked"].get(case, "尚未启动")
        if latest:
            reason = f"最近 {latest['execution_id']} {latest['status']} · " + (
                latest.get("issue") or (latest["errors"] or ["详见 T02"])[0])
        rows.append(f"- {plan(case)} {status} · {reason}")
    severity = Counter(s["issues"][k]["severity"] for k in unresolved)
    durations = [a["duration_ms"] for a in s["attempts"] if isinstance(a.get("duration_ms"), (int, float))]
    duration = f"{sum(durations):.3f} ms" if durations else "未记录"
    done = "完成" if stats["judged"] == stats["planned"] else "部分完成"
    if s["attempts"] and s["attempts"][-1]["end_reason"] in ("主动中止", "子进程提前退出", "执行器异常"):
        done = "中止"
    return [
        f"## T07 批次总结 {s['batch_id']}｜{done}｜{now()}",
        f"构建 {s['version']} · 开始 {s['created']} · 已记录用时合计 {duration} · "
        f"未解决问题分级 {dict(severity) or '无'}",
        f"计划 {stats['planned']} · 已判定 {stats['judged']} · " +
        " · ".join(f"{k} {v}" for k, v in stats["counts"].items()),
        f"实际执行 {stats['attempts']} · 重试 {stats['retries']} · 失败后通过 {stats['recovered']}",
        f"新增问题 {sum(i['batch'] == s['batch_id'] for i in s['issues'].values())} · "
        f"关联历史问题 {sum(i['batch'] != s['batch_id'] for i in s['issues'].values())} · "
        f"待复核 {sum(i['state'] == '待复测' for i in s['issues'].values())}",
        f"判定覆盖率 {stats['coverage']} · 已判定项通过率 {stats['pass_rate']} · 首次通过率 {stats['first_pass_rate']}",
        f"未解决 {len(unresolved)} · 跟进 {s['actor']} · 复查时间待确认。仅限 T01 范围，"
        "设备终态与清理见 T02，证据索引见 T04。飞书同步状态见本地 T08。",
        *rows, *[f"- {k} {v['state']} · {v['severity']} / {v['priority']} · {v['owner']}"
                 for k, v in s["issues"].items()]]


def percent(n, total):
    return f"{n / total:.1%}（{n}/{total}）" if total else "不适用"


def campaign_items(s):
    """V1.2 §7.1. One configured scenario/parameter pair, independent of its round count."""
    # A flow is a single end-to-end assertion. Steps are not additional plan items.
    cases = ["http-flow"] if s["mode"] == "flow" else s["cases"]
    groups = {case: [] for case in cases}
    attempts = {}
    for row in s["attempts"]:
        if row["execution_id"] in attempts:
            raise ValueError("Duplicate campaign execution")
        attempts[row["execution_id"]] = row
        groups[row["case"]].append(row["status"])
    results = {}
    for case, history in groups.items():
        if "FAIL" in history:
            status = "FAIL"
        elif case in s.get("blocked", {}) or "BLOCKED" in history:
            status = "BLOCKED"
        elif not history:
            status = "NOT_RUN"
        elif s["mode"] != "session" and len(history) < s["target"]:
            status = "BLOCKED"
        elif s["mode"] == "session" and s["statistics"]["started"] < s["target"]:
            status = "BLOCKED"
        else:
            status = "PASS"
        results[case] = status
    counts = Counter(results.values())
    judged = counts["PASS"] + counts["FAIL"]
    started = [history[0] for history in groups.values() if history]
    return dict(planned=len(groups), judged=judged, executions=len(attempts),
                counts={k: counts[k] for k in ("PASS", "FAIL", "BLOCKED", "NOT_RUN")},
                coverage=percent(judged, len(groups)), pass_rate=percent(counts["PASS"], judged),
                first_pass_rate=percent(started.count("PASS"), len(started)),
                unresolved=sum(i["state"] != "已关闭" for i in s["issues"].values()),
                triage={k: {name: i[name] for name in
                            ("severity", "suggested_severity", "owner", "suggested_role") if name in i}
                        for k, i in s["issues"].items()},
                results=results)


def plan_lines(m):
    c = m["counts"]
    return [
        f"计划 {m['planned']} 项，已判定 {m['judged']} 项。通过 {c['PASS']}，失败 {c['FAIL']}，"
        f"阻塞 {c['BLOCKED']}，未测 {c['NOT_RUN']}。实际执行 {m['executions']} 次。",
        f"计划项判定覆盖率 {m['coverage']} · 已判定项通过率 {m['pass_rate']} · 首次通过率 {m['first_pass_rate']}。",
        f"截至本次汇总，未解决问题 {m['unresolved']} 个（按主问题号去重）。"
    ]
