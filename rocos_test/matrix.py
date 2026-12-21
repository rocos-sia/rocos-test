"""Versioned coverage inventory. Discovery is never counted as a pass."""
import json
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
LUA = ROOT / "cases/lua"
CONTRACT = json.loads((ROOT / "config/http.json").read_text())
EDGES = json.loads((ROOT / "config/fsm.json").read_text())


def key(op):
    return "http-" + op["method"].lower() + "-" + op["path"][5:].replace("/", "-")


HTTP = {key(op): op for op in CONTRACT["operations"]}
SCRIPTS = {"lua-" + p.stem: p for p in sorted(LUA.glob("*.lua"))}
UI = {"ui-connect": "startup", "ui-power": "power", "ui-lua": "lua-read"}
FLOWS = ("power", "competition", "pause-resume", "pause-stop", "script-debug", "rci-ready")
GROUPS = {"http-all": tuple(HTTP), "http-read": tuple(k for k,v in HTTP.items() if v["method"] == "GET"),
          "http-auth": tuple(k for k,v in HTTP.items() if v["lease"]), "lua-all": tuple(SCRIPTS),
          "fsm": FLOWS, "t1": tuple(UI)}


def rejection(op):
    if op["lease"]:
        return 3006, "无控制权，不发送身份头"
    if op["path"] in ("/api/robot/rci/start", "/api/robot/rci/stop"):
        return -1018, "RCI 未开启"
    if op["query"] and op["path"] not in ("/api/robot/urdf/mesh", "/api/script/download"):
        return 1001, "省略必填查询参数 " + ",".join(op["query"])
    return 0, "成功响应与状态回读"


def calls(path):
    return [(i, name) for i, line in enumerate(path.read_text().splitlines(), 1)
            for name in re.findall(r"\brobot\.(\w+)\s*\(", line.split("--")[0])]


def inventory():
    rows = []
    for case, op in HTTP.items():
        code, scenario = rejection(op)
        rows.append(dict(level="T0", object=op["method"]+" "+op["path"], **op,
                         condition=scenario, expect=code, case=case,
                         gaps=(["持权正向", "错误身份", "状态冲突"] if op["lease"] else
                               ["正常输入"] if code else []) + ["边界", "重复与恢复"]))
    scripts = {}
    for case, path in SCRIPTS.items():
        for line, name in calls(path):
            scripts.setdefault(name, {}).setdefault(case, []).append(line)
    for name, cases in sorted(scripts.items()):
        rows.append(dict(level="Lua", object="robot."+name, cases=cases,
                         condition="脚本断言、终态和副作用", gaps=["逐参数边界与状态组合", "T1 独立验收"],
                         negative_only=all(c in ("lua-invalid", "lua-idle") for c in cases)))
    for edge in EDGES:
        start, event, guard, end = edge.split()
        rows.append(dict(level="FSM", object=edge, pre=start, event=event, guard=guard,
                         expect=end, condition="按 Trace 事件核对前后态与触发事件"))
    for case, prerequisite in UI.items():
        rows.append(dict(level="T1", object=case, case=case, prerequisite=prerequisite,
                         condition="真实操作、浏览器请求、控制器事件、SHM 与释放控制权"))
    for task in ("点动与释放", "运动预览隔离", "轨迹与暂停恢复", "控制权冲突", "断线重连",
                 "坐标系与负载", "程序断点及单步", "诊断与告警", "RCI 与伺服", "标定及工具包"):
        rows.append(dict(level="T1", object=task, case=None, condition="正常、取消、异常和恢复"))
    return rows


def audit(app):
    bindings = (app / "src/lua_script_engine.cpp").read_text()
    robot = (app / "src/robot.cpp").read_text()
    actual = set(re.findall(r'robot_table_\.set_function\(\s*"(\w+)"', bindings))
    covered = {n for p in SCRIPTS.values() for _, n in calls(p)}
    edges = {" ".join((a,b,c or "-",d)) for a,b,c,d in re.findall(
        r"^\s*\*?state<class (\w+)>\s*\+\s*event<(\w+)>\s*(?:\[(\w+)\])?\s*=\s*state<class (\w+)>", robot, re.M)}
    routes = set()
    for file in ("robot_http_server.cpp", "diagnostics_http_server.cpp"):
        source = (app / "src" / file).read_text()
        routes.update((m.upper(),p) for m,p in re.findall(
            r'(?:->|\.)(Get|Post|Delete)\("(/api/[^"]+)"',source))
        for paths,method in re.findall(r'for \(const auto\* path : \{([^}]+)\}\)\s*server_->(Get|Post|Delete)\(path,',source):
            routes.update((method.upper(),p) for p in re.findall(r'"(/api/[^"]+)"',paths))
    documented = {(v["method"],v["path"]) for v in HTTP.values()}
    return dict(missing_routes=sorted(documented-routes), undocumented_routes=sorted(routes-documented),
                missing_lua=sorted(actual-covered), obsolete_lua=sorted(covered-actual),
                new_edges=sorted(edges-set(EDGES)), obsolete_edges=sorted(set(EDGES)-edges))
