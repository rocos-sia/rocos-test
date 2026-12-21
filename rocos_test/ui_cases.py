"""Prerequisites and the complete write budget for each real Viz workflow."""
from collections import Counter

from cases.basic import evidence, require

UI = {
    "ui-connect": "startup", "ui-power": "power", "ui-lua": "lua-read",
    "ui-jog": "owned-jog-joint", "ui-blur": "owned-jog-joint",
    "ui-preview": "http-post-robot-motion-preview", "ui-trajectory": "pause-resume",
    "ui-competition": "competition", "ui-reconnect": "startup", "ui-tooling": "owned-frames",
    "ui-debug": "script-debug", "ui-logs": "owned-fault-reset", "ui-rci": "rci-ready",
    "ui-calibration": "owned-six-point", "ui-packages": "owned-packages",
}
PREREQS = {name: (case,) for name,case in UI.items()}
PREREQS["ui-tooling"] += ("owned-payload",)
POWER = {"ui-power","ui-lua","ui-debug","ui-jog","ui-blur","ui-trajectory","ui-rci"}
REJECTIONS = {"ui-competition": ("peer","/api/control/acquire",3008),
              "ui-calibration": ("main","/api/calibration/run",4002)}
EXTRA = {
    "ui-competition": "control/acquire",
    "ui-reconnect": "control/release control/acquire",
    "ui-preview": "robot/motion/preview",
    "ui-trajectory": "robot/movej robot/pause robot/resume",
    "ui-logs": "robot/enable robot/reset",
    "ui-rci": "robot/rci/enable control/release robot/rci/disable control/acquire",
    "ui-tooling": "robot/tool_frame robot/load_params robot/load_params/save DELETE:robot/tool_frame",
    "ui-packages": "robot/tool_packages/import",
    "ui-calibration": "calibration/pose "*6+"calibration/run",
    "ui-debug": "script/breakpoint/add script/breakpoint/remove script/step script/resume",
}


def verify_links(case, links):
    evidence(any(x["path"]=="/api/robot/info" for x in links),"Missing controller info")
    expected=["control/acquire","control/release"] + EXTRA.get(case,"").split()
    if case in POWER:
        expected.extend(("robot/enable","robot/disable"))
    if case in ("ui-lua","ui-debug"):
        expected.extend(("script/upload","script/run"))
    actual=[(x["method"],x["path"]) for x in links if x["method"]!="GET" and
            (x["method"],x["path"])!=("POST","/api/control/heartbeat")]
    if case in ("ui-jog","ui-blur"):
        jog=[path for method,path in actual if method=="POST" and path.startswith("/api/robot/jog/")]
        n=jog.count("/api/robot/jog/joint")
        stops=jog.count("/api/robot/jog/stop")
        require(n>=2 and 1<=stops<=2 and jog==["/api/robot/jog/joint"]*n+["/api/robot/jog/stop"]*stops,
                "Missing jog renewal, late jog or unexpected stop count")
        expected.extend(p[5:] for p in jog)
    budget=Counter((s.rpartition(":")[0] or "POST","/api/"+s.rpartition(":")[2]) for s in expected)
    require(Counter(actual)==budget,f"Missing {budget-Counter(actual)}, unexpected {Counter(actual)-budget}")
    require(actual[0]==("POST","/api/control/acquire") and actual[-1]==("POST","/api/control/release"),
            "Writes outside control session")
