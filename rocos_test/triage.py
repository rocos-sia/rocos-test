"""Classify recorded facts independently of the frozen execution verdict."""
import hashlib
import json
import re

from .batch import read
from .records import lines

CATEGORIES = ("疑似产品缺陷", "已确认产品缺陷", "正常拒绝", "预期保护", "测试问题", "环境问题", "待判定")


def classify(run, case, result, analysis):
    status = result["status"]
    if status in ("PASS", "SMOKE"):
        rejected = analysis.get("expected_rejections", 0)
        if rejected:
            category = "正常（含预期拒绝）" if case.startswith("owned-") else "正常拒绝"
            return dict(category=category, detail=f"{rejected} 次拒绝符合用例预期，执行通过。")
        if analysis.get("expected_incident") or case == "heartbeat":
            return dict(category="预期保护", detail="受控事件与恢复检查通过")
        return dict(category="正常", detail="场景断言通过")

    rows = read(run / "rounds.json", [])
    row = rows[-1] if rows else {}
    if status == "FAIL" and case in ("lua-pause-resume", "pause-resume", "ui-trajectory"):
        events = [e for e in lines(run / "data/events.jsonl", partial=True)
                  if row.get("start_ns", 0) <= e["mono_ns"] <= row.get("end_ns", 0)]
        repeats = [e for e in events if e.get("accepted") is False and
                   e["from"] == e["to"] == "PAUSED" and e["event"] == "EventSuccessed" and e["code"] == 0]
        if repeats and any(e["accepted"] and e["to"] == "PAUSED" and
                           e["mono_ns"] < repeats[0]["mono_ns"] for e in events):
            states = " → ".join(e["to"] for e in events if e["accepted"])
            return dict(category="疑似产品缺陷", signature="app:paused:rejected-EventSuccessed:v1",
                        title="暂停保持期间重复派发完成事件", expected="到达 PAUSED 后保持稳定，等待恢复或停止",
                        detail=f"PAUSED 期间拒绝 EventSuccessed 共 {len(repeats)} 次，"
                               f"首次 {repeats[0]['mono_ns']} ns。已接受状态为 {states}。"
                               "疑似控制周期持续派发完成事件，不能据此判为暂停请求失败。",
                        evidence="data/events.jsonl")

    if status == "FAIL" and case == "ui-rci":
        replies = [r for r in lines(run / "data/commands.jsonl", partial=True)
                   if r["kind"] == "response" and row.get("start_ns", 0) <= r["mono_ns"] <= row.get("end_ns", 0)]
        writes = [r for r in replies if r["path"] in ("/api/control/acquire", "/api/control/release",
                                                      "/api/robot/rci/disable", "/api/robot/disable")]
        for i, r in enumerate(writes):
            if r["path"] != "/api/robot/rci/disable" or not r.get("success"):
                continue
            tail = writes[i+1:]
            if (len(tail) >= 2 and all(x["path"] == "/api/control/release" for x in tail)
                    and tail[0].get("success") and all(x.get("code") == 3007 for x in tail[1:])
                    and read(run / "final.json", {}).get("is_enabled") is True):
                ids = "、".join(str(x["request_id"]) for x in tail)
                detail = (f"RCI 退出成功。连续释放请求 {ids}，首次成功，其余返回 3007。"
                          "失效令牌被拒绝符合预期，异常为提前释放且未完成下使能。"
                          "疑似上位机交接时序问题，根因待确认。")
                for event in lines(run / "data/events.jsonl", partial=True):
                    if event.get("code") == -2307 and event["mono_ns"] > row["end_ns"]:
                        detail += f" -2307 出现在步骤结束后 {(event['mono_ns']-row['end_ns'])/1e6:.1f} ms，单列为收尾现象。"
                        break
                return dict(category="疑似产品缺陷", signature="viz:rci-exit:premature-release:v1",
                            title="退出 RCI 后重复释放控制权，无法下使能",
                            expected="退出后保持控制权，完成下使能后再释放", detail=detail,
                            evidence="data/commands.jsonl")

    messages = result.get("failures") or result.get("errors") or ["缺少完整执行结果"]
    detail = str(messages[0])
    text = " ".join(result.get("errors", []) + messages)
    directory = row.get("directory", "")
    if re.fullmatch(r"round-\d+(?:-\d+)?", directory):
        log = run / directory / "browser.log"
        if log.is_file():
            text += " " + log.read_text(errors="replace")[:1200]
    if re.search(r"ReferenceError:|NameError:|AttributeError:|SyntaxError:|"
                 r"trace candidates|inspector cache|strict mode violation|detached from the DOM", text):
        return dict(category="测试问题", detail=detail)
    if re.search(r"Address already in use|Permission denied|No space left|FileNotFoundError|"
                 r"Missing executable|port .*busy|Sequence baseline changed|前置检查", text, re.I):
        return dict(category="环境问题", detail=detail)
    if status != "FAIL":
        return dict(category="待判定", detail=detail)
    # Only exact deviations in the same scenario share this provisional grouping.
    # Never merge on a bare error number or on the runner exit code.
    signature = hashlib.sha256(json.dumps([case, messages], ensure_ascii=False).encode()).hexdigest()
    return dict(category="待判定", signature="review:"+signature, title=f"{case} 执行偏差",
                expected="满足冻结用例的业务、状态和收尾断言", detail=detail)
