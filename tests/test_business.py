import json
import unittest
from argparse import Namespace
from pathlib import Path
from tempfile import TemporaryDirectory

from cases.basic import Deviation
from cases.owned import NEW_LUA, OWNED
from rocos_test import campaign, matrix
from rocos_test.browser import match_requests
from rocos_test.business import verify_business
from rocos_test.incidents import fault_diagnostics, scheduled
from rocos_test.ui_cases import PREREQS, UI, verify_links


class Conditions(unittest.TestCase):
    def test_positive_mapping_is_separate_from_rejection(self):
        rows=[row for row in matrix.inventory() if row["level"]=="T0"]
        routes={(r["method"],r["path"]) for r in rows}
        self.assertTrue({op for ops in OWNED.values() for op in ops} <= routes)
        self.assertEqual({r["path"] for r in rows if r["lease"] and not r["positive_cases"]},
                         {"/api/robot/"+s for s in ["stiffness","damping","drag/start","drag/stop"]})
        for row in rows:
            if row["lease"]:
                self.assertEqual(row["expect"],3006)
            for case in row["positive_cases"]:
                self.assertEqual(campaign.expand([case]),[case])

    def test_lua_has_enabled_paths_as_well_as_negative_examples(self):
        rows={r["object"][6:]:r for r in matrix.inventory() if r["level"]=="Lua"}
        for func in ("MoveL","MoveL_FK","MoveJ_IK","MoveCByCenter","MoveCByPoints","PauseMotion",
                     "ResumeMotion","StopMotion","ResetFault"):
            self.assertFalse(rows[func]["negative_only"])
            self.assertTrue(set(NEW_LUA).intersection(rows[func]["cases"]))
            self.assertTrue({"lua-invalid","lua-idle"}.intersection(rows[func]["cases"]))

    def test_prerequisites_and_isolation(self):
        self.assertEqual(set(campaign.expand(["t1-ready"])),{k for group in PREREQS.values() for k in group})
        self.assertEqual(set(PREREQS["ui-tooling"]),{"owned-frames","owned-payload"})
        self.assertEqual(set(UI),set(campaign.expand(["t1"])))
        for name in [*NEW_LUA,*OWNED,"ui-jog","ui-logs","ui-tooling"]:
            with self.assertRaisesRegex(ValueError,"cold isolation"):
                campaign.run(Namespace(mode="session",scenarios=[name],rounds=2),self.fail)

    def test_success_response_required_for_every_write(self):
        row={"scenario":"owned-payload"}
        commands=[]
        for rid,(method,path) in enumerate(OWNED[row["scenario"]]):
            commands += [dict(request_id=rid,kind="request",method=method,path=path),
                         dict(request_id=rid,kind="response",success=True,path=path)]
        verify_business(None,row,[],commands)
        commands[-1]["success"]=False
        with self.assertRaisesRegex(ValueError,"Missing successful"):
            verify_business(None,row,[],commands)

    def test_preview_cannot_execute_real_motion(self):
        links=[dict(method="GET",path="/api/robot/info")]+[
            dict(method="POST",path="/api/"+p) for p in
            ("control/acquire","robot/motion/preview","control/release")]
        verify_links("ui-preview",links)
        for path in ("robot/movej","robot/enable","robot/motion/preview"):
            with self.assertRaises(Deviation):
                verify_links("ui-preview",links[:2]+[dict(method="POST",path="/api/"+path)]+links[2:])

    def test_overlapping_stop_windows_require_unique_assignment(self):
        req=dict(path="/api/robot/jog/stop",method="POST",client="main")
        row=dict(start_ns=0,end_ns=250)
        cmds=[dict(req,kind="request",mono_ns=t,request_id=t) for t in (80,120)]
        network=dict(requests=[dict(req,start_ns=50,end_ns=130),dict(req,start_ns=110,end_ns=150)])
        self.assertEqual([t["request_id"] for r,t in match_requests(network,row,cmds)],[80,120])
        network["requests"][1]["start_ns"]=75
        with self.assertRaisesRegex(ValueError,"2 trace candidates"):
            match_requests(network,row,cmds)
        network["requests"][1]["start_ns"]=140
        with self.assertRaisesRegex(ValueError,"0 trace candidates"):
            match_requests(network,row,cmds)

    def test_release_stops_renewal(self):
        def links(*jog):
            return [dict(method="GET",path="/api/robot/info")]+[
                dict(method="POST",path="/api/"+p) for p in
                ("control/acquire","robot/enable",*("robot/jog/"+k for k in jog),
                 "robot/disable","control/release")]
        verify_links("ui-jog",links("joint","joint","stop"))
        for sequence in (("joint","stop","joint"),("joint","joint"),("joint","stop"),
                         ("joint","joint","stop","stop","stop")):
            with self.assertRaises(Deviation):
                verify_links("ui-blur",links(*sequence))


class IncidentScope(unittest.TestCase):
    def test_diagnostics_are_exact(self):
        events=[dict(module="Robot",level="error",id=1,code=-1008,
                     message="Control cycle 222 failed: LostHeartbeat (-1008)."),
                dict(module="Robot",level="error",id=2,message="Robot entered the error state.")]
        self.assertEqual(fault_diagnostics(events),{1,2})
        self.assertFalse(fault_diagnostics(events+events[:1]))
        events[0]["code"]=-9999
        self.assertFalse(fault_diagnostics(events))

    def test_fault_requires_window_and_recovery(self):
        row=dict(scenario="lua-reset",state="CHECKED",start_ns=10,end_ns=100,fault_begin=30,fault_end=60)
        events=[dict(to=state,mono_ns=stamp,accepted=True) for state,stamp in
                zip(["ENABLING","STOPPED","ERROR_STATE","RESETTING","IDLE"],[12,20,42,70,80])]
        events[2].update({"from":"STOPPED","event":"EventErrorOccurred","code":-1008})
        events[3].update(event="EventResetReq")
        bus=[dict(kind="heartbeat_timeout",mono_ns=40),dict(kind="heartbeat_resumed",mono_ns=50)]
        def lines(path):
            return {"commands.jsonl":[],"events.jsonl":events,"bus.jsonl":bus}[path.name]
        with TemporaryDirectory() as tmp:
            run=Path(tmp)
            (run/"rounds.json").write_text(json.dumps([row]))
            def inspect():
                return scheduled(run,{"case":"campaign"},lines)
            self.assertEqual(inspect()["error_state"],42)
            events[2]["accepted"]=False
            self.assertFalse(inspect())
            events[2]["accepted"]=True
            bus[1]["mono_ns"]=61
            self.assertFalse(inspect())
            bus.pop()
            self.assertFalse(inspect())
