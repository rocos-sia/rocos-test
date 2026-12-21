from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from rocos_test import campaign, matrix
from rocos_test.browser import correlate
from rocos_test.records import save


class SequenceTests(unittest.TestCase):
    def test_catalog(self):
        self.assertEqual(len(matrix.HTTP), 88)
        self.assertEqual(len({(v["method"],v["path"]) for v in matrix.HTTP.values()}),88)
        self.assertEqual(sum(op["lease"] for op in matrix.HTTP.values()),57)
        self.assertEqual(len({n for p in matrix.SCRIPTS.values() for _,n in matrix.calls(p)}),60)
        self.assertEqual(len(matrix.EDGES),53)
        for case in matrix.HTTP.values():
            if case["lease"]:
                self.assertEqual(matrix.rejection(case)[0],3006)
        self.assertEqual(campaign.expand(["http-all","http-read"]),list(matrix.HTTP))
        with self.assertRaises(ValueError):
            campaign.expand(["unknown"])

    def test_contiguous(self):
        rows = [dict(status="PASS",round=i+1) for i in range(10)]
        stats = campaign.statistics(rows,10,True)
        self.assertEqual((stats["status"], stats["longest"],stats["retries"]),("PASS",10,0))
        self.assertEqual(campaign.statistics(rows[:1],1,True)["status"],"SMOKE")
        self.assertEqual(campaign.statistics(rows[:9],10,True)["status"],"INCOMPLETE")
        self.assertEqual(campaign.statistics(rows,10,False)["status"],"BLOCKED")
        with self.assertRaises(ValueError):
            campaign.statistics(rows[1:],10,True)
        rows[3]["status"] = "FAIL"
        failed = campaign.statistics(rows[:4],10,False)
        self.assertEqual((failed["first_abnormal"],failed["NOT_RUN"],failed["status"]),(4,6,"FAIL"))

    def test_only_parent_advances(self):
        from rocos_test.cli import supervise
        from argparse import Namespace
        import os
        parent = os.getpid()
        with patch("rocos_test.cli.session",return_value=3):
            rc = supervise(Namespace(normal=False,no_viz=True))
        if os.getpid() != parent:
            os._exit(96)
        self.assertEqual(rc,3)

    def test_ambiguous_request_never_correlates(self):
        with TemporaryDirectory() as tmp:
            folder = Path(tmp)
            req = dict(method="POST",path="/api/control/acquire",start_ns="100",end_ns="200")
            save(folder/"network.json",dict(requests=[req]))
            commands=[dict(req,kind="request",request_id=i,mono_ns=101) for i in (1,2)]
            with self.assertRaisesRegex(ValueError,"2 trace candidates"):
                correlate(folder,dict(directory=".",start_ns=0,end_ns=300),commands,[])

    def test_singleton_script_diagnostic_scope(self):
        from rocos_test.lifecycle import idle_errors
        messages = ["Pause rejected: current motion does not support pausing; state=IDLE, motion_ptr=0xaa.",
                    "Resume rejected: current motion does not support resuming; state=IDLE, motion_ptr=0xaa.",
                    "Stop rejected: current motion does not support stopping; state=IDLE, motion_ptr=0xaa.",
                    "ResetFault rejected: state=IDLE is not ERROR_STATE."]
        events = [dict(module="Robot",level="error",message=m) for m in messages]
        self.assertTrue(idle_errors(events))
        self.assertFalse(idle_errors(events[:-1]))
        self.assertFalse(idle_errors(events+[events[0]]))
        self.assertFalse(idle_errors(events[::-1]))
        events[1]["code"] = -2307
        self.assertFalse(idle_errors(events))

    def test_runtime_must_not_drift(self):
        from argparse import Namespace
        from rocos_test.batch import identity
        with TemporaryDirectory() as tmp:
            inv = dict(controller={"app_version":"a"},build_version="a",libraries={"app":"hash"})
            args = Namespace(ticket=Path(tmp)/"active.json",baseline=identity(inv))
            campaign.check_runtime(inv,args)
            inv["libraries"]["app"]="changed"
            with self.assertRaisesRegex(ValueError,"libraries changed"):
                campaign.check_runtime(inv,args)

    def test_failure_stops_without_new_attempts(self):
        from argparse import Namespace
        with TemporaryDirectory() as tmp, patch.object(campaign, "RESULTS", Path(tmp)), \
                patch.object(campaign.Stack, "inventory", return_value={}), patch("builtins.print"):
            args = Namespace(scenarios=["startup"],mode="cold",rounds=10,no_viz=True)
            def fake(arg):
                folder = Path(tmp) / f"run-{arg.offset}"
                folder.mkdir()
                save(arg.ticket,dict(run_id=folder.name))
                save(folder / "result.json",dict(status="FAIL" if arg.offset==2 else "PASS"))
                save(folder / "manifest.json",dict(cleanup_errors=[]))
                return int(arg.offset==2)
            self.assertEqual(campaign.run(args, fake),1)
            report = campaign.read(args.ticket.parent / "summary.json")
            self.assertEqual((report["first_abnormal"],report["NOT_RUN"],report["retries"]),(3,7,0))
            self.assertEqual(report["longest"],2)
            self.assertEqual(campaign.read(args.ticket.parent/"coverage.json")["continuous_cases"],[])

    def test_ui_needs_a_real_matching_sequence(self):
        from argparse import Namespace
        with TemporaryDirectory() as tmp, patch.object(campaign,"RESULTS",Path(tmp)), \
                patch.object(campaign.Stack,"inventory",return_value={}),patch("builtins.print"):
            args = Namespace(scenarios=["ui-connect"],mode="cold",rounds=2,no_viz=False,prerequisite=None)
            with self.assertRaisesRegex(ValueError,"prerequisite"):
                campaign.run(args,lambda _:self.fail("browser started without T0"))
