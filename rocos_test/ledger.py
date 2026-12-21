"""Shared issue identities. Call under the report writer lock."""
from .batch import Batch, allocate, read, root
from .records import save


def homes():
    result = {}
    for file in sorted(root().glob("*/B-*/batch.json")):
        state = read(file)
        for key, issue in state["issues"].items():
            if issue["batch"] == state["batch_id"]:
                if key in result:
                    raise ValueError(f"Duplicate issue ID {key}")
                result[key] = issue
    return result


def existing(finding):
    if not finding.get("signature"):
        return None
    return next((k for k, v in homes().items() if v.get("signature") == finding["signature"]), None)


def suggested_triage(signature):
    if signature == "app:paused:rejected-EventSuccessed:v1":
        return dict(suggested_severity="S3", suggested_role="控制器状态机开发",
                    severity_basis="暂停期间出现未列入预期的事件拒绝，需检查状态机派发条件。")
    if signature == "viz:rci-exit:premature-release:v1":
        return dict(suggested_severity="S2", suggested_role="Viz 控制权管理开发",
                    severity_basis="退出 RCI 后未完成下使能，核心收尾流程受阻。")
    return {}


def new_issue(state, attempt, finding):
    return dict(initial_category=finding.get("category","待判定"), state="新建", owner="待确认", severity="待确认", priority="待确认",
                case=attempt["case"], first=attempt["execution_id"], batch=state["batch_id"],
                version=state["version"], deviation=finding["detail"], observed=attempt["observed"],
                **suggested_triage(finding.get("signature")), **finding)


def link(state, attempt, finding, retest=None, related=None):
    """Prepare the issue on the new batch before the directory becomes visible."""
    key = retest or related or existing(finding)
    if not key and not finding.get("signature"):
        return
    if key:
        issue = homes()[key]
        if related and (not attempt.get("reason") or not attempt["reason"].strip()):
            raise ValueError("Linking a related issue requires --reason")
    else:
        key = allocate("BUG", 3)
        issue = new_issue(state, attempt, finding)
    state["issues"][key] = issue
    attempt["issue"] = key
    attempt["retest"] = bool(retest)
    return key


def reconcile(batch):
    """Replay missing associations after an interrupted import, never replay a robot command."""
    s = batch.state
    for key, local in s["issues"].items():
        home = Batch.open(local["batch"])
        issue = home.state["issues"][key]
        changed = False
        for a in s["attempts"]:
            if a.get("issue") != key:
                continue
            eid = a["execution_id"]
            refs = issue.setdefault("references", {})
            if eid in refs:
                continue
            changed = True
            retest = a.get("retest", False)
            status = s["statistics"]["status"] if retest and s.get("sequence") else a["status"]
            refs[eid] = dict(batch=s["batch_id"], version=s["version"], case=a["case"],
                             run_id=a["run_id"], status=status, retest=retest, reason=a.get("reason"),
                             at=a.get("ended_at"), observed=a.get("observed"))
            if retest:
                issue.setdefault("retest_results", {})[a["case"]] = status
                issue.update(last_retest=eid, last_status=status,
                             state="重新打开" if status == "FAIL" else "待复测")
            elif status == "FAIL":
                issue.pop("last_status", None)
                issue.pop("retest_results", None)
                if issue["state"] == "已关闭":
                    issue["state"] = "重新打开"
            if home.path != batch.path:
                home.append([f"### {'T06 复测' if retest else 'T04 关联证据'} {key}｜{eid}｜{status}",
                             f"{a['case']} · {s['version']} · {a.get('reason') or a['observed']}",
                             f"[批次报告](../../{s['version']}/{s['batch_id']}/report.md)"], defer=True)
        if changed:
            if home.path == batch.path:
                # The just-published T07 already reflects this execution.
                save(home.path/"batch.json", home.state)
            else:
                home.summarize()
        # Every local batch points at the same current issue. Original entries and
        # execution verdicts are immutable even when a later retest succeeds.
        for file in root().glob("*/B-*/batch.json"):
            other = Batch(file.parent)
            if key in other.state["issues"] and other.state["issues"][key] != issue:
                other.state["issues"][key] = issue
                if other.path == batch.path and local["state"] == issue["state"]:
                    save(other.path/"batch.json", other.state)
                else:
                    other.summarize()
    issues = refresh()
    from .feishu_sync import auto_sync
    auto_sync(issues[key]["version"] for key in s["issues"])
    return issues


def refresh():
    folder = root()
    issues = homes()
    save(folder/"issues.json", issues)
    lines = ["# ROCOS 问题台账", "", f"共 {len(issues)} 项，未关闭 {sum(i['state']!='已关闭' for i in issues.values())} 项。",
             "", "分类是证据复核意见。原始执行结果保留在各版本批次中。", ""]
    for key, item in sorted(issues.items()):
        lines += [f"## {key} · {item.get('title', item['case'])}", "",
                  f"{item.get('category','待判定')} · {item['state']} · 负责人 {item['owner']} · "
                  f"严重度 {item['severity']} · 优先级 {item['priority']}", "",
                  f"首见 {item['version']} · [{item['first']}]({item['version']}/{item['batch']}/report.md)",
                  "", item["deviation"], ""]
        if item.get("suggested_severity"):
            lines += [f"建议 {item['suggested_severity']} · 建议跟进岗位 {item['suggested_role']}。"
                      f"{item['severity_basis']}", ""]
        for eid, r in item.get("references", {}).items():
            lines.append(f"- {'复测' if r['retest'] else '执行'} [{eid}]({r['version']}/{r['batch']}/report.md)"
                         f" · {r['case']} · {r['status']} · {r['at']} · {r['observed']}")
            if r.get("reason"):
                lines.append(f"  - 关联依据 {r['reason']}")
        for review in item.get("reviews", []):
            lines.append(f"- {review['at']} · {review['state']} · {review['owner']} · {review['note']}")
        lines.append("")
    tmp = folder/".issues.md.tmp"
    tmp.write_text("\n".join(lines))
    tmp.replace(folder/"issues.md")
    return issues
