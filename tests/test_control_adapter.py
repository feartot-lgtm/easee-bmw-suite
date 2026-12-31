import sys,types,unittest,asyncio
from pathlib import Path
from datetime import datetime,timezone
from types import SimpleNamespace as NS
from copy import deepcopy
# Reuse HA event/storage mocks from the energy adapter tests.
from test_adapter import FakeHA, FakeStore
from easee_bmw_suite.control_adapter import ControlAdapter
from easee_bmw_suite.policy import parse,encode,BASE
from easee_bmw_suite.settings import DEFAULT_OPTIONS,LEGACY_HELPER,POLICY_DEFAULTS
class MigrationGuard(unittest.IsolatedAsyncioTestCase):
    def fixture(self):
        h=FakeHA();h.is_running=True
        h.services=NS(async_call=self.unexpected_send)
        h.config.time_zone="Europe/Berlin"
        h.set(DEFAULT_OPTIONS["legacy_automation"],"off",emit=False)
        h.set(LEGACY_HELPER,BASE,emit=False)
        h.set(POLICY_DEFAULTS["bmw_cable"],"off",emit=False);h.set(POLICY_DEFAULTS["bmw_tracker"],"home",emit=False)
        for w in POLICY_DEFAULTS["wallboxes"].values():
            for field,value in dict(pilot="a",online="on",enabled="off",reason="charger_disabled",status="Unavailable",availability="off",control="off").items():
                h.set(w[field],value,emit=False)
        for s in h.data.values():s.context=NS(user_id=None)
        return h
    async def unexpected_send(self,*a,**kw):raise AssertionError("Unexpected OCPP")
    async def test_safe_first_activation(self):
        h=self.fixture();c=ControlAdapter(h,{**DEFAULT_OPTIONS,"mode":"active"})
        await c.start();await c.core.task
        self.assertTrue(c.view()["ready"]);self.assertTrue(c.view()["migration_complete"])
        self.assertEqual(h.store.saved["schema"],1);self.assertEqual(c.view()["command_count"],0)
        await c.stop()
    async def test_first_activation_rejects_pending_or_not_closed(self):
        for kind in ("legacy_on","pending","cable","unknown"):
            h=self.fixture()
            if kind=="legacy_on":h.set(DEFAULT_OPTIONS["legacy_automation"],"on",emit=False)
            elif kind=="pending":
                p=parse(BASE);p["command_oben"]="s";h.set(LEGACY_HELPER,encode(p),emit=False)
            elif kind=="cable":h.set(POLICY_DEFAULTS["bmw_cable"],"on",emit=False)
            else:h.set(POLICY_DEFAULTS["wallboxes"]["unten"]["status"],"unknown",emit=False)
            for s in h.data.values():s.context=NS(user_id=None)
            c=ControlAdapter(h,{**DEFAULT_OPTIONS,"mode":"active"})
            await c.start();self.assertFalse(c.view()["ready"]);self.assertFalse(c.migrated);self.assertEqual(h.store.saves,0)
            await c.stop()
    async def test_restart_after_legacy_removed(self):
        h=self.fixture();h.store.saved={"schema":1,"migrated":True,"state":parse(BASE)}
        c=ControlAdapter(h,{**DEFAULT_OPTIONS,"mode":"active","legacy_automation":"none"})
        await c.start();await c.core.task;self.assertTrue(c.view()["ready"]);await c.stop()

    async def test_query_service_uses_actual_ocpp_id_after_entity_rename(self):
        from unittest.mock import patch
        from easee_bmw_suite import control_adapter as adapter
        h=self.fixture();calls=[]
        async def service(*args,**kw):calls.append((args,kw))
        h.services=NS(async_call=service,has_service=lambda *a:True)
        c=ControlAdapter(h,{**DEFAULT_OPTIONS,"mode":"active"})
        await c.start();await c.core.task
        with patch.object(adapter.er,"async_get",lambda h:NS(async_get=lambda id:NS(
                platform="ocpp",unique_id="switch.ocpp.actual_upper.availability"))):
            self.assertTrue(await c.query_status("oben"))
        self.assertEqual(calls,[(("ocpp","trigger_custom_message",{
            "devid":"actual_upper","requested_message":"StatusNotification"}),{"blocking":True})])
        calls.clear()
        h.services.has_service=lambda *a:False
        self.assertFalse(await c.query_status("oben"));self.assertFalse(calls)
        await c.stop()
        self.assertFalse(await c.query_status("oben"))

    async def test_query_named_entities_fallback(self):
        h=self.fixture();c=ControlAdapter(h,{**DEFAULT_OPTIONS,"mode":"active",
            "entity_map":{"switch.example_oben_availability":"switch.oben_availability",
                          "sensor.example_oben_status_connector":"sensor.oben_status_connector"}})
        self.assertEqual(c.ocpp_id("oben"),"oben")

    async def test_ha_one_shot_lifecycle_unsubscribes_only_once(self):
        h=self.fixture();h.is_running=False;listeners={}
        def once(id,fn):
            listeners[id]=fn
            def remove():
                if id not in listeners:raise AssertionError("HA listener double unsubscribe")
                del listeners[id]
            return remove
        h.bus=NS(async_listen_once=once)
        c=ControlAdapter(h,{**DEFAULT_OPTIONS,"mode":"active"});await c.start()
        self.assertEqual(set(listeners),{"stop","started"})
        # The real HA bus removes these BEFORE invoking callback.
        await listeners.pop("started")(None);await c.core.task
        self.assertTrue(c.view()["ready"])
        await listeners.pop("stop")(None)
        self.assertEqual(listeners,{});self.assertTrue(c.stopped)
        await c.stop()
