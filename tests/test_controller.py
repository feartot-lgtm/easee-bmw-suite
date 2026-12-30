"""Actual V5 async controller regression: no YAML automation runner."""
import asyncio,sys,types,unittest
from pathlib import Path
from copy import deepcopy
from types import SimpleNamespace
pkg=types.ModuleType("easee_bmw_suite");pkg.__path__=[str(Path(__file__).resolve().parents[1]/"custom_components"/"easee_bmw_suite")];sys.modules["easee_bmw_suite"]=pkg
from easee_bmw_suite.control import Controller,source_map
from easee_bmw_suite.policy import State,States,Event,parse,BASE
from easee_bmw_suite.settings import DEFAULT_OPTIONS,BOXES

class Sim:
    def __init__(self,mode="active",**opts):
        self.t=1800000000.;self.states=States();self.log=[];self.saved=None;self.saves=[]
        self.gate=None;self.fail=False;self.allowed=True;self.delay=set();self.physical={}
        self.cloud=True;self.timers=[];self.publish_count=0;self.on_save=None
        self.c=Controller({**DEFAULT_OPTIONS,"mode":mode,**opts},lambda:self.states,self.save,self.send,lambda:self.allowed,self.schedule,self.publish,clock=lambda:self.t)
        self.cfg=self.c.policy.cfg;self.src=source_map(self.cfg)
        self.states[self.cfg["bmw_cable"]]=State("off",self.t)
        self.states[self.cfg["bmw_tracker"]]=State("home",self.t)
        for b,w in self.cfg["wallboxes"].items():
            for k,v in dict(pilot="a",online="on",enabled="off",reason="charger_disabled",status="Unavailable",availability="off",control="off").items():
                self.states[w[k]]=State(v,self.t)
    def publish(self):self.publish_count+=1
    def schedule(self,delay,fn):
        e=[self.t+delay,fn,True];self.timers.append(e)
        return lambda:e.__setitem__(2,False)
    async def save(self,data):
        if self.on_save:self.on_save(data)
        if self.gate:await self.gate.wait()
        if self.fail:raise OSError("test disk failure")
        self.saved=deepcopy(data);self.saves.append(self.saved)
    def set(self,e,v):
        old=self.states[e]
        if old.state!=v:
            self.states[e]=State(v,self.t)
            self.c.enqueue(Event(self.src[e],old.state,v,self.t))
    def box(self,b,**kw):
        for k,v in kw.items():self.set(self.cfg["wallboxes"][b][k],v)
    def global_(self,**kw):
        for k,v in kw.items():self.set(self.cfg[k],v)
    async def send(self,b,cmd):
        # Every actual command must have its durable interlock BEFORE being sent.
        assert self.saved["command_"+b]==cmd
        self.log.append((b,cmd))
        if (b,cmd) in self.delay:return
        if cmd=="w":
            self.box(b,availability="on",status="Preparing" if self.physical.get(b,self.states(self.cfg["wallboxes"][b]["pilot"]) in ["b","c"]) else "Available")
            if self.cloud:self.box(b,enabled="on",reason="awaiting_authorization")
        elif cmd=="s":
            self.box(b,control="on",status="Charging")
        elif cmd in ("x","y"):self.box(b,control="off",status="Finishing")
        else:
            assert self.states(self.cfg["wallboxes"][b]["status"]) not in ("Charging","SuspendedEV","SuspendedEVSE")
            self.box(b,availability="off",status="Unavailable")
            if self.cloud:self.box(b,enabled="off",reason="charger_disabled")
    async def wait(self):
        if self.c.task:await self.c.task
    async def advance(self,secs):
        goal=self.t+secs
        for _ in range(500):
            due=[e for e in self.timers if e[2] and e[0]<=goal]
            if not due:break
            e=min(due,key=lambda x:x[0]);self.t=e[0];e[2]=False;e[1]();await self.wait()
        else:raise AssertionError("timer storm")
        self.t=goal;await self.wait()
    async def start(self):
        self.c.start();await self.wait()
    async def arrive(self,b,first="pilot",missing=None):
        await self.advance(10)
        if first=="pilot" and missing!="pilot":self.box(b,pilot="b");await self.wait()
        elif first=="bmw" and missing!="bmw":self.global_(bmw_cable="on");await self.wait()
        await self.advance(3)
        if first=="pilot" and missing!="bmw":self.global_(bmw_cable="on");await self.wait()
        elif first=="bmw" and missing!="pilot":self.box(b,pilot="b");await self.wait()
        await self.advance(7)
    async def unplug(self,b,cloud=True):
        self.box(b,status="Available",control="off")
        if cloud:self.box(b,pilot="a");self.global_(bmw_cable="off")
        await self.wait()
    def starts(self):return [b for b,c in self.log if c=="s"]
    async def request(self,b,kind):
        await self.advance(.1);self.c.request(b,kind,"admin");await self.wait()

class Cases(unittest.IsolatedAsyncioTestCase):
    async def test_initial_and_transfer_both_directions(self):
        for old,new in (("oben","unten"),("unten","oben")):
            for first in ("pilot","bmw"):
                s=Sim();await s.start();await s.arrive(old,first);self.assertEqual(s.starts(),[old])
                await s.advance(30);await s.unplug(old);await s.arrive(new,first)
                self.assertEqual(s.starts(),[old,new]);self.assertLess(s.log.index((old,"d")),s.log.index((new,"w")))
                self.assertFalse(s.c.view()["fault"]);self.assertFalse(s.c.view()["timer_armed"])
                await s.c.stop()
    async def test_missing_cloud_both_directions(self):
        for old,new in (("oben","unten"),("unten","oben")):
            for missing in ("bmw","pilot"):
                s=Sim();await s.start();await s.arrive(old);await s.unplug(old);await s.arrive(new,missing=missing)
                await s.advance(190);self.assertEqual(s.starts(),[old]);self.assertFalse(s.c.view()["timer_armed"]);await s.c.stop()
    async def test_delayed_off_confirmation(self):
        for old,new in (("oben","unten"),("unten","oben")):
            for late in (False,True):
                s=Sim();await s.start();await s.arrive(old);await s.unplug(old)
                s.delay.add((old,"d"));await s.arrive(new);await s.advance(30 if not late else 190)
                self.assertEqual(s.starts(),[old])
                s.box(old,availability="off",status="Unavailable",enabled="off");await s.wait();await s.advance(7)
                self.assertEqual(s.starts(),[old] if late else [old,new]);await s.c.stop()
    async def test_replug_and_pause(self):
        for b in BOXES:
            s=Sim();await s.start();await s.arrive(b)
            s.box(b,status="SuspendedEV");await s.wait();await s.advance(1000)
            self.assertEqual(s.starts(),[b]);self.assertFalse(s.c.view()["timer_armed"])
            await s.unplug(b,False);await s.advance(4);s.box(b,status="Preparing");await s.wait();await s.advance(2)
            self.assertEqual(s.starts(),[b,b]);await s.c.stop()
    async def test_replug_60s_expiry(self):
        for b in BOXES:
            s=Sim();await s.start();await s.arrive(b);await s.unplug(b,False)
            await s.advance(61.5)
            self.assertEqual(s.states(s.cfg["wallboxes"][b]["status"]),"Unavailable")
            self.assertEqual(s.starts(),[b])
            self.assertFalse(s.c.view()["timer_armed"]);await s.c.stop()

    async def test_manual_without_cloud_and_stop(self):
        for b in BOXES:
            s=Sim();await s.start();s.cloud=False;s.physical[b]=True
            s.global_(bmw_cable="unknown",bmw_tracker="unknown")
            for x in BOXES:s.box(x,online="off",pilot="unavailable")
            await s.wait();await s.request(b,"start");await s.advance(3)
            self.assertEqual(s.starts(),[b]);await s.request(b,"stop");await s.advance(5)
            self.assertEqual(s.states(s.cfg["wallboxes"][b]["status"]),"Unavailable");await s.c.stop()
    async def test_stop_during_start_writeahead(self):
        for b in BOXES:
            s=Sim();await s.start();await s.advance(1)
            s.physical[b]=True;entered=asyncio.Event();gate=asyncio.Event()
            def hook(d):
                if d["command_"+b]=="s" and not entered.is_set():s.gate=gate;entered.set()
            s.on_save=hook
            await s.request(b,"start")
            # advance to eligible Preparing; block durable commit in the actual worker.
            timer=min((x for x in s.timers if x[2]),key=lambda x:x[0]);s.t=timer[0];timer[2]=False;timer[1]()
            await asyncio.wait_for(entered.wait(),2)
            s.t+=.1;s.c.request(b,"stop","admin");gate.set();s.gate=None
            await s.wait();await s.advance(10)
            self.assertEqual(s.starts(),[]);self.assertEqual(s.states(s.cfg["wallboxes"][b]["status"]),"Unavailable");await s.c.stop()
    async def test_late_start_ack_after_manual_stop(self):
        for b in BOXES:
            s=Sim();await s.start();s.physical[b]=True;s.delay.add((b,"s"))
            await s.request(b,"start");await s.advance(3);self.assertEqual(s.starts(),[b])
            s.delay.add((b,"f"));await s.request(b,"stop")
            s.box(b,status="Charging",control="on");await s.wait();await s.advance(5)
            self.assertTrue(any(x==(b,"y") or x==(b,"x") for x in s.log));self.assertNotEqual(s.states(s.cfg["wallboxes"][b]["control"]),"on");await s.c.stop()
    async def test_manual_during_automatic_authorization(self):
        for target in BOXES:
            other="unten" if target=="oben" else "oben"
            for requested in (target,other):
                s=Sim();await s.start();s.delay.add((target,"w"))
                await s.advance(10);s.box(target,pilot="b");s.global_(bmw_cable="on");await s.wait()
                self.assertIn((target,"w"),s.log)
                s.physical[requested]=True
                await s.request(requested,"start")
                # Delayed wake on original target, then explicit local off if transfer.
                s.box(target,availability="on",status="Preparing",enabled="on");await s.wait()
                await s.advance(8)
                self.assertEqual(s.starts(),[requested]);await s.c.stop()

    async def test_manual_during_transfer_missing_old_off(self):
        for old,new in (("oben","unten"),("unten","oben")):
            s=Sim();await s.start();await s.arrive(old);await s.unplug(old)
            s.delay.add((old,"d"));await s.arrive(new)
            s.physical[new]=True;await s.request(new,"start");await s.advance(10)
            self.assertEqual(s.starts(),[old])
            s.box(old,availability="off",status="Unavailable",enabled="off");await s.wait();await s.advance(8)
            self.assertEqual(s.starts(),[old,new]);await s.c.stop()

    async def test_idle_24h_no_timer_or_write(self):
        s=Sim();await s.start();cnt=(s.c.events,s.c.writes,s.c.timers)
        await s.advance(86400);self.assertEqual((s.c.events,s.c.writes,s.c.timers),cnt)
        self.assertFalse(s.c.view()["timer_armed"]);await s.c.stop()
    async def test_shadow_never_sends_or_saves(self):
        s=Sim("shadow");await s.start();await s.arrive("oben");self.assertFalse(s.log);self.assertFalse(s.saves)
        with self.assertRaises(RuntimeError):s.c.request("oben","start","admin")
        await s.c.stop()
    async def test_no_user_and_storage_failure(self):
        s=Sim();await s.start()
        with self.assertRaises(ValueError):s.c.request("oben","start",None)
        s.fail=True;await s.advance(1);s.box("oben",pilot="b");await s.wait()
        self.assertEqual(s.c.view()["fault"],"storage_failure");self.assertFalse(s.log);await s.c.stop()
    async def test_restart_no_old_authorization(self):
        s=Sim();await s.start();await s.advance(1);s.box("oben",pilot="b");await s.wait()
        saved=deepcopy(s.saved);await s.c.stop()
        n=Sim();n.states=deepcopy(s.states);n.c.restore(saved);await n.start()
        n.global_(bmw_cable="on");await n.wait();await n.advance(200);self.assertFalse(n.starts());await n.c.stop()
    async def test_inhibit_between_prepare_and_send(self):
        s=Sim();await s.start();s.physical["oben"]=True
        def hook(d):
            if d["command_oben"]=="w":s.allowed=False
        s.on_save=hook
        await s.request("oben","start");await s.advance(3);self.assertFalse(s.log);await s.c.stop()

if __name__=="__main__":unittest.main()
