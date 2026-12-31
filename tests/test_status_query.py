"""Regression for a real Easee Accepted response with missing StatusNotification.

The simulator changes HA states only when the simulated charger reports them.
An RPC return alone never changes a state or grants authorization.
"""
import asyncio
import unittest
from unittest.mock import patch
from test_controller import Sim
from easee_bmw_suite.policy import BASE, State, parse
from easee_bmw_suite.settings import BOXES

class ProbeSim(Sim):
    def __init__(self,*args,**kwargs):
        super().__init__(*args,**kwargs)
        self.c.status_query=self.query
        self.queries=[]
        self.responses={}
    async def query(self,b):
        self.queries.append((b,self.t))
        if b in self.responses:return await self.responses[b]()
        return True
    async def wait(self):
        # Run the async read-only probe and any events it generates. A hanging
        # probe is deliberately not awaited by the serialized control worker.
        for _ in range(4):
            await asyncio.sleep(0)
            await super().wait()
    async def lost_off(self,b):
        self.delay.add((b,"d"));await self.advance(1)
        self.box(b,status="Available",availability="on",enabled="on")
        await self.wait()
        self.assert_pending(b,"d")
    def assert_pending(self,b,cmd):
        assert self.c.view()["command_"+b]==cmd,self.c.view()
    async def report_closed(self,b):
        self.box(b,status="Unavailable",availability="off",control="off",enabled="off")
        return True

class StatusQueryTests(unittest.IsolatedAsyncioTestCase):
    async def test_real_missing_status_recovers_both(self):
        for b in BOXES:
            s=ProbeSim();await s.start()
            s.responses[b]=lambda: s.report_closed(b)
            await s.lost_off(b)
            await s.advance(4.9);self.assertEqual(s.queries,[])
            await s.advance(.2)
            self.assertEqual(len(s.queries),1);self.assertEqual(s.log,[(b,"d")])
            s.assert_pending(b,"-")
            self.assertFalse(s.c.view()["timer_armed"])
            await s.advance(86400);self.assertEqual(len(s.queries),1);self.assertFalse(s.starts())
            await s.c.stop()

    async def test_natural_ack_no_query_idle_or_pause(self):
        for b in BOXES:
            s=ProbeSim();await s.start();await s.advance(86400)
            self.assertFalse(s.queries);self.assertFalse(s.c.view()["timer_armed"])
            await s.arrive(b);self.assertEqual(s.starts(),[b])
            s.box(b,status="SuspendedEV");await s.wait();await s.advance(86400)
            self.assertFalse(s.queries);self.assertFalse(s.c.view()["timer_armed"])
            await s.c.stop()

    async def test_natural_late_ack_before_probe(self):
        s=ProbeSim();await s.start();await s.lost_off("oben")
        await s.advance(4);await s.report_closed("oben");await s.wait();await s.advance(90)
        self.assertEqual(s.queries,[]);self.assertEqual(s.log,[("oben","d")])
        self.assertFalse(s.c.view()["timer_armed"]);await s.c.stop()

    async def test_accepted_without_actual_state_is_not_confirmation(self):
        for b in BOXES:
            s=ProbeSim();await s.start();await s.lost_off(b)
            await s.advance(29);self.assertEqual(len(s.queries),1);self.assertEqual(s.log,[(b,"d")])
            s.assert_pending(b,"d")
            await s.advance(1.1);self.assertEqual(s.log,[(b,"d"),(b,"d")])
            await s.advance(5.1);self.assertEqual(len(s.queries),2)
            self.assertFalse(s.starts());await s.c.stop()

    async def test_rpc_rejected_or_unavailable_service_preserves_interlock(self):
        for mode in ("error","unsupported","timeout"):
            s=ProbeSim();await s.start();await s.lost_off("oben")
            async def fail():
                if mode=="error":raise RuntimeError("rejected")
                if mode=="timeout":await asyncio.Event().wait()
                return False
            s.responses["oben"]=fail
            with patch("easee_bmw_suite.control.STATUS_QUERY_TIMEOUT_SECONDS",.02):
                await s.advance(6);await asyncio.sleep(.03);await s.wait()
                self.assertEqual(s.c.view()["status_query_error_count"],1)
                s.assert_pending("oben","d");self.assertFalse(s.starts())
                s.delay.clear();await s.advance(26)
                self.assertEqual(s.log.count(("oben","d")),2)
                s.assert_pending("oben","-");self.assertFalse(s.c.view()["timer_armed"])
            await s.c.stop()

    async def test_restart_overdue_query_before_retry(self):
        for b in BOXES:
            s=ProbeSim();p=parse(BASE);p["command_"+b]="d";p["command_at_"+b]=int((s.t-1000)*1000)
            s.c.restore(p);w=s.cfg["wallboxes"][b]
            for k,v in dict(status="Available",availability="on",enabled="on").items():s.states[w[k]]=State(v,s.t)
            s.responses[b]=lambda:s.report_closed(b)
            await s.start();await s.advance(1)
            self.assertEqual(len(s.queries),1);self.assertEqual(s.log,[])
            s.assert_pending(b,"-");self.assertFalse(s.c.view()["timer_armed"]);await s.c.stop()

    async def test_disconnect_no_poll_then_reconnect_query_before_retry(self):
        for b in BOXES:
            s=ProbeSim();await s.start();await s.lost_off(b)
            s.box(b,status="unavailable",availability="unavailable",control="unavailable");await s.wait()
            await s.advance(86400);self.assertEqual(s.queries,[])
            self.assertFalse(s.c.view()["timer_armed"])
            s.responses[b]=lambda:s.report_closed(b)
            s.box(b,status="Available",availability="on",control="off");await s.wait()
            await s.advance(9);self.assertEqual(len(s.queries),1);self.assertEqual(s.log,[(b,"d")])
            s.assert_pending(b,"-");await s.c.stop()

    async def test_overdue_unconfirmed_retries_after_bounded_grace(self):
        s=ProbeSim();await s.start();await s.lost_off("oben")
        s.box("oben",status="unavailable",availability="unavailable",control="unavailable");await s.wait()
        await s.advance(1000)
        s.box("oben",status="Available",availability="on",control="off");await s.wait()
        self.assertEqual(len(s.queries),1);self.assertEqual(len(s.log),1)
        await s.advance(7.9);self.assertEqual(len(s.log),1)
        s.delay.clear();await s.advance(.2)
        self.assertEqual(len(s.log),2);s.assert_pending("oben","-");await s.c.stop()

    async def test_wake_status_query_preserves_manual_start(self):
        for b in BOXES:
            s=ProbeSim();await s.start();s.physical[b]=True;s.delay.add((b,"w"))
            async def response():
                s.box(b,availability="on",status="Preparing");return True
            s.responses[b]=response
            await s.request(b,"start");s.assert_pending(b,"w")
            await s.advance(9)
            self.assertEqual(s.starts(),[b]);self.assertEqual(s.log.count((b,"w")),1)
            self.assertEqual(len(s.queries),1);await s.c.stop()

    async def test_start_ack_query_and_no_replay(self):
        for b in BOXES:
            s=ProbeSim();await s.start();s.physical[b]=True;s.delay.add((b,"s"))
            async def response():
                s.box(b,status="Charging",control="on");return True
            s.responses[b]=response
            await s.request(b,"start");await s.advance(10)
            self.assertEqual(s.starts(),[b]);self.assertEqual(len(s.queries),1)
            s.assert_pending(b,"-");self.assertFalse(s.c.view()["timer_armed"])
            await s.c.stop()

    async def test_positive_timeout_never_blindly_repeats(self):
        for b in BOXES:
            for cmd in ("w","s"):
                s=ProbeSim();await s.start();s.physical[b]=True;s.delay.update({(b,cmd),(b,"f")})
                await s.request(b,"start");await s.advance(40)
                self.assertEqual(s.log.count((b,cmd)),1)
                self.assertTrue(any(x==(b,"f") for x in s.log))
                await s.c.stop()

    async def test_hanging_query_other_box_manual_parallel(self):
        for b in BOXES:
            other=next(x for x in BOXES if x!=b)
            s=ProbeSim();await s.start();await s.lost_off(b)
            entered=asyncio.Event()
            async def hang():
                entered.set();await asyncio.Event().wait()
            s.responses[b]=hang
            await s.advance(6);self.assertTrue(entered.is_set())
            s.physical[other]=True;s.cloud=False
            s.global_(bmw_cable="unknown",bmw_tracker="unknown")
            s.box(other,online="off",pilot="unavailable");await s.wait()
            await asyncio.wait_for(s.request(other,"start"),1)
            await s.advance(3);self.assertEqual(s.starts(),[other]);s.assert_pending(b,"d")
            await s.c.stop();self.assertFalse(s.c.probe_tasks)

    async def test_same_target_manual_overrides_pending_disable_probe(self):
        for b in BOXES:
            s=ProbeSim();await s.start();await s.lost_off(b)
            entered=asyncio.Event()
            async def hang():
                entered.set();await asyncio.Event().wait()
            s.responses[b]=hang
            await s.advance(6);self.assertTrue(entered.is_set())
            s.physical[b]=True;s.box(b,status="Preparing",pilot="b");await s.wait()
            await s.request(b,"start");await s.advance(3)
            self.assertEqual(s.starts(),[b]);s.assert_pending(b,"-")
            self.assertFalse(s.c.probe_tasks);await s.c.stop()

    async def test_stop_during_wake_probe_late_report_no_start(self):
        for b in BOXES:
            s=ProbeSim();await s.start();s.physical[b]=True;s.delay.add((b,"w"))
            entered=asyncio.Event()
            async def hang():
                entered.set();await asyncio.Event().wait()
            s.responses[b]=hang
            await s.request(b,"start");await s.advance(6);self.assertTrue(entered.is_set())
            await s.request(b,"stop")
            s.box(b,availability="on",status="Preparing");await s.wait();await s.advance(40)
            self.assertFalse(s.starts())
            self.assertEqual(s.states(s.cfg["wallboxes"][b]["status"]),"Unavailable")
            await s.c.stop()

    async def test_two_pending_queries_independent(self):
        s=ProbeSim();await s.start()
        for b in BOXES:
            s.responses[b]=lambda target=b:s.report_closed(target)
            await s.lost_off(b)
        await s.advance(10)
        self.assertEqual([x[0] for x in s.queries],list(BOXES))
        self.assertEqual(s.log,[(b,"d") for b in BOXES]);self.assertFalse(s.c.view()["timer_armed"])
        await s.c.stop()

    async def test_lost_explicit_stop_status_refresh_no_duplicate_stop(self):
        for b in BOXES:
            s=ProbeSim();await s.start();s.physical[b]=True
            await s.request(b,"start");await s.advance(3)
            s.delay.add((b,"x"))
            async def response():
                s.box(b,status="Finishing",control="off");return True
            s.responses[b]=response
            await s.request(b,"stop");await s.advance(10)
            self.assertEqual(s.log.count((b,"x")),1)
            self.assertEqual(s.states(s.cfg["wallboxes"][b]["status"]),"Unavailable")
            self.assertEqual(s.starts(),[b]);await s.c.stop()

    async def test_shadow_never_probes(self):
        s=ProbeSim("shadow");p=parse(BASE);p["command_oben"]="d";p["command_at_oben"]=int((s.t-60)*1000)
        s.c.restore(p);w=s.cfg["wallboxes"]["oben"]
        s.states[w["status"]]=State("Available",s.t)
        s.states[w["availability"]]=State("on",s.t)
        await s.start();await s.advance(90)
        self.assertFalse(s.queries);self.assertFalse(s.log);await s.c.stop()
