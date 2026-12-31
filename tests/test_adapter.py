"""HA coordinator API mocks: event subscriptions, I/O races, and shutdown. No HA runtime."""
import asyncio,sys,types,unittest,json
from pathlib import Path
from datetime import datetime,timezone,timedelta
from copy import deepcopy
from unittest.mock import patch
from synthetic_seed import make_seed
from types import SimpleNamespace as NS
ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT/'custom_components'))
def mod(name,**kwargs):
 m=types.ModuleType(name);m.__dict__.update(kwargs);sys.modules[name]=m;return m
mod('homeassistant');mod('homeassistant.components');mod('homeassistant.components.sensor',SensorEntity=object)
mod('homeassistant.const',EVENT_HOMEASSISTANT_STOP='stop',EVENT_HOMEASSISTANT_STARTED='started',Platform=NS(SENSOR='sensor'))
mod('homeassistant.core',callback=lambda f:f)
mod('homeassistant.exceptions',ConfigEntryNotReady=type('ConfigEntryNotReady',(Exception,),{}))
mod('homeassistant.helpers')
def change(h,ids,fn):return h.subscribe(ids,fn)
def later(h,seconds,fn):return h.schedule(seconds,fn)
def midnight(h,fn,**kw):return h.subscribe(('midnight',),fn)
mod('homeassistant.helpers.event',async_track_state_change_event=change,async_call_later=later,async_track_time_change=midnight)
mod('homeassistant.helpers.storage',Store=lambda h,*args:h.store)
registry=NS(async_get=lambda id:NS(device_id='UP' if 'oben' in id else 'DOWN'))
entries={'UP':[NS(platform='easee',entity_id='binary_sensor.actual_lock'),NS(platform='easee',entity_id='switch.permanent_lock')],
         'DOWN':[NS(platform='easee',entity_id='binary_sensor.lower_lock')]}
mod('homeassistant.helpers.entity_registry',async_get=lambda h:registry,async_entries_for_device=lambda r,d:entries[d])
_pkg=types.ModuleType("easee_bmw_suite")
_pkg.__path__=[str(ROOT/"custom_components"/"easee_bmw_suite")]
sys.modules["easee_bmw_suite"]=_pkg
from easee_bmw_suite.energy import Coordinator, SOURCES, SEED_PATH
from easee_bmw_suite.energy_engine import tsum
import easee_bmw_suite.energy as sm
T=datetime.fromisoformat('2020-12-29T22:00:00+01:00')
class FakeStore:
 def __init__(self):self.saved=None;self.saves=0;self.gate=None;self.fail=False
 async def async_load(self):return deepcopy(self.saved)
 async def async_save(self,data):
  self.saves+=1
  if self.gate:await self.gate.wait()
  if self.fail:raise OSError('simulated disk error')
  self.saved=deepcopy(data)
class FakeHA:
 def __init__(self):
  self.data={};self.states=NS(get=self.data.get);self.store=FakeStore()
  self.config=NS(time_zone='Europe/Berlin',path=lambda name:name)
  self.bus=NS(async_listen_once=lambda id,fn:self.subscribe((id,),fn))
  self.listeners=[];self.timers=[];self.now=T;self.reads=0
 def subscribe(self,ids,fn):
  if isinstance(ids,str):ids=(ids,)
  entry=[set(ids),fn,True];self.listeners.append(entry)
  return lambda:entry.__setitem__(2,False)
 def schedule(self,seconds,fn):
  entry=[self.now+timedelta(seconds=seconds),fn,True];self.timers.append(entry)
  return lambda:entry.__setitem__(2,False)
 def async_create_task(self,coro):return asyncio.create_task(coro)
 async def async_add_executor_job(self,fn,*args):
  self.reads+=1
  if fn is sm.read_seed:return make_seed()
  return fn(*args)
 def set(self,id,v,unit=None,age=0,emit=True,**attrs):
  old=self.data.get(id);stamp=self.now-timedelta(seconds=age)
  new=NS(entity_id=id,state=str(v),attributes={'unit_of_measurement':unit,**attrs},last_reported=stamp,last_updated=stamp,last_changed=stamp if old is None or old.state!=str(v) else old.last_changed)
  self.data[id]=new
  if emit:
   for ids,fn,enabled in list(self.listeners):
    if enabled and id in ids:fn(NS(data={'entity_id':id,'old_state':old,'new_state':new}))
 def emit(self,id):
  for ids,fn,enabled in list(self.listeners):
   if enabled and id in ids:fn(self.now)
 def advance(self,seconds):
  self.now+=timedelta(seconds=seconds)
  for t in sorted(self.timers,key=lambda v:v[0]):
   if t[2] and t[0]<=self.now:t[2]=False;t[1](self.now)
 def source_count(self):return sum(1 for ids,fn,on in self.listeners if on and set(SOURCES)==ids)
 def pending_timers(self):return sum(t[2] for t in self.timers)
 def fixture(self):
  for box,reg in [('oben',120.00),('unten',40.00)]:
   pre=f'sensor.example_{box}_'
   self.set(pre+'status_connector','Available',emit=False)
   self.set(pre+'transaction_id','0',emit=False)
   self.set(pre+'energy_active_import_register',reg,'kWh',emit=False)
   self.set(pre+'power_active_import',0,'kW',emit=False)
   self.set(pre+'cost_per_kwh',.3663,'EUR',emit=False)
   self.set(f'binary_sensor.example_easee_{box}_online','on',emit=False)
  self.set('binary_sensor.actual_lock','off',device_class='lock',emit=False)
  self.set('binary_sensor.lower_lock','on',device_class='lock',emit=False)
  self.set('sensor.example_grid_power',7400,'W',emit=False)
  self.set('sensor.example_grid_fallback',-7300,'W',emit=False)
  self.set('sensor.example_pv_power',0,'W',emit=False)
  self.set('sensor.example_battery_power',0,'W',emit=False)
class Tests(unittest.IsolatedAsyncioTestCase):
 async def asyncSetUp(self):
  self.h=FakeHA();self.h.fixture()
  h=self.h
  class Clock(datetime):
   @classmethod
   def now(cls,tz=None):return h.now.astimezone(tz) if tz else h.now.replace(tzinfo=None)
  self.p=patch.object(sm,'datetime',Clock);self.p.start()
  self.c=Coordinator(h);await self.c.start()
  self.ticks=0;orig=self.c.engine.tick
  def tick(s):self.ticks+=1;return orig(s)
  self.c.engine.tick=tick
 async def asyncTearDown(self):
  self.h.store.fail=False
  if self.h.store.gate:self.h.store.gate.set()
  await self.c.stop();self.p.stop()
 async def settle(self):
  await asyncio.sleep(0)
  if self.c.writer:await self.c.writer
 def reg(self,box='oben'):return self.c.engine.state['boxes'][box]['reg']
 def energy(self,box='oben',kind='session'):return tsum(self.c.engine.view(0 if box=='oben' else 1)[kind])
 def start(self,box='oben',tx='123'):
  self.h.advance(1)
  self.h.set(f'sensor.example_{box}_transaction_id',tx)
  self.h.advance(.01)
  self.h.set(f'sensor.example_{box}_status_connector','Charging')
  self.h.set(f'sensor.example_{box}_power_active_import',7.4,'kW')
  self.h.set('sensor.example_grid_power',8000,'W')
  self.h.set('sensor.example_pv_power',0,'W')
  self.h.set('sensor.example_battery_power',0,'W')
  self.h.advance(5)
 async def test_idle_10000_grid_events_no_compute_or_disk(self):
  self.assertEqual(self.h.source_count(),0);before=self.h.store.saves
  for i in range(10000):
   self.h.advance(.001);self.h.set('sensor.example_grid_power',i,'W')
  self.assertEqual(self.ticks,0);self.assertEqual(self.h.store.saves,before);self.assertEqual(self.h.pending_timers(),0)
 async def test_source_burst_coalesced_and_removed_on_pause(self):
  self.start();self.assertEqual(self.h.source_count(),1)
  before=self.ticks
  for i in range(100):
   self.h.advance(.01);self.h.set('sensor.example_grid_power',7400+i,'W')
  self.assertEqual(self.ticks,before);self.assertEqual(self.h.pending_timers(),1)
  self.h.advance(5);self.assertEqual(self.ticks,before+1)
  self.h.advance(1);self.h.set('sensor.example_oben_status_connector','SuspendedEV')
  self.assertEqual(self.h.source_count(),0);before=self.ticks
  for i in range(100):self.h.set('sensor.example_pv_power',i,'W')
  self.assertEqual(self.ticks,before);self.assertEqual(self.h.pending_timers(),0)
 async def test_late_meter_after_pause(self):
  self.start();self.h.advance(25);self.h.set('sensor.example_oben_status_connector','SuspendedEV')
  self.h.advance(20);self.h.set('sensor.example_oben_energy_active_import_register',120.06,'kWh')
  self.assertAlmostEqual(self.energy(),.06);self.assertEqual(self.h.source_count(),0)
  await self.settle();self.assertAlmostEqual(self.h.store.saved['boxes']['oben']['reg'],120.06)
 async def test_manual_transfer_both_directions(self):
  for a,z in [('oben','unten'),('unten','oben')]:
   self.start(a,tx='123' if a=='oben' else '124')
   self.h.advance(25);self.h.set(f'sensor.example_{a}_energy_active_import_register',self.reg(a)+.06,'kWh')
   self.h.advance(.01);self.h.set(f'sensor.example_{a}_status_connector','Available')
   self.h.set(f'sensor.example_{a}_transaction_id','0')
   self.start(z,tx='125' if z=='unten' else '126')
   self.h.advance(25);self.h.set(f'sensor.example_{z}_energy_active_import_register',self.reg(z)+.06,'kWh')
   self.h.advance(.01);self.h.set(f'sensor.example_{z}_status_connector','Available')
   self.h.set(f'sensor.example_{z}_transaction_id','0')
   self.assertEqual(self.h.source_count(),0)
  self.assertAlmostEqual(self.reg('oben'),120.12);self.assertAlmostEqual(self.reg('unten'),40.12)
 async def test_during_save_new_events_not_lost(self):
  self.start();await self.settle()
  self.h.store.gate=asyncio.Event()
  self.h.advance(25);self.h.set('sensor.example_oben_energy_active_import_register',120.06,'kWh')
  await asyncio.sleep(0) # writer now blocked
  self.h.advance(30);self.h.set('sensor.example_oben_energy_active_import_register',120.12,'kWh')
  self.h.advance(.01);self.h.set('sensor.example_oben_status_connector','SuspendedEV')
  self.assertAlmostEqual(self.reg(),120.12)
  self.h.store.gate.set();await self.settle()
  self.assertAlmostEqual(self.h.store.saved['boxes']['oben']['reg'],120.12)
  self.assertAlmostEqual(self.energy(),.12)
 async def test_save_failure_then_retry(self):
  self.start();await self.settle()
  self.h.store.fail=True
  self.h.advance(25);self.h.set('sensor.example_oben_energy_active_import_register',120.06,'kWh')
  await self.settle();self.assertFalse(self.c.storage_ok);self.assertTrue(self.c.engine.dirty)
  self.h.store.fail=False
  self.h.advance(30);await self.settle()
  self.assertTrue(self.c.storage_ok);self.assertFalse(self.c.engine.dirty)
  self.assertAlmostEqual(self.h.store.saved['boxes']['oben']['reg'],120.06)
 async def test_restart_no_file_read_and_no_seed_double(self):
  self.assertEqual(self.h.reads,1);before=self.energy(kind='lifetime')
  await self.c.stop()
  self.c=Coordinator(self.h);await self.c.start()
  self.assertEqual(self.h.reads,1)
  self.assertAlmostEqual(self.energy(kind='lifetime'),before)
 async def test_lock_updates_idle(self):
  self.assertEqual(self.c.cable_lock('oben'),('locked','binary_sensor.actual_lock'))
  self.h.set('binary_sensor.actual_lock','on',device_class='lock')
  self.assertEqual(self.c.cable_lock('oben')[0],'unlocked');self.assertEqual(self.ticks,0)
  self.h.set('binary_sensor.example_easee_oben_online','off')
  self.assertIsNone(self.c.cable_lock('oben')[0]);self.assertEqual(self.ticks,0)
 async def test_cloud_historical_session_discovery_idle_no_compute(self):
  # Same-device discovery supports renamed entity via registry translation key.
  entry=NS(platform='easee',entity_id='sensor.renamed_energy',translation_key='session_energy')
  entries['DOWN'].append(entry)
  try:
   self.h.set('sensor.renamed_energy',30,'kWh',device_class='energy',emit=False)
   self.c._discover_locks()
   before=self.h.store.saves
   a=self.c.last_session(1)
   self.assertEqual(a['source'],'historical');self.assertEqual(a['parts']['grid'],30)
   self.assertEqual(self.energy('unten','lifetime'),40)
   self.assertEqual(a['day'],'2020-12-27')
   dates=dict(box='unten',register_kwh=40,session_kwh=30,start='2020-12-26T23:10:00+01:00',end='2020-12-27T15:23:00+01:00')
   self.assertTrue(await self.c.set_historical_session_dates(**dates))
   self.assertFalse(await self.c.set_historical_session_dates(**dates))
   self.assertIn('start',self.c.last_session(1));self.assertIn('end',self.c.last_session(1))
   self.assertEqual(self.energy('unten','lifetime'),40)
   before=self.h.store.saves
   self.h.set('sensor.renamed_energy',29,'kWh',device_class='energy')
   self.assertEqual(self.c.last_session(1)['source'],'easee')
   self.assertIsNone(self.c.last_session(1)['parts'])
   self.h.set('sensor.example_unten_energy_session',12,'kWh')
   self.assertIsNone(self.c.last_session(1))
   self.h.set('sensor.example_unten_energy_session','unknown','kWh')
   self.h.set('binary_sensor.example_easee_unten_online','off')
   self.assertIsNone(self.c.last_session(1))
   self.assertEqual(self.ticks,0);self.assertEqual(self.h.store.saves,before)
   self.h.set('binary_sensor.example_easee_unten_online','on')
   self.start('unten','999');self.assertIsNone(self.c.last_session(1))
  finally:entries['DOWN'].remove(entry)
 async def test_lock_class_and_pilot_independent(self):
  self.h.set('sensor.example_oben_pilot_mode','a')
  self.assertEqual(self.c.cable_lock('oben')[0],'locked')
  self.h.set('sensor.example_oben_pilot_mode','c')
  self.assertEqual(self.c.cable_lock('oben')[0],'locked')
  self.h.set('binary_sensor.actual_lock','off',device_class='door')
  self.assertIsNone(self.c.cable_lock('oben')[0]);self.assertEqual(self.ticks,0)
 async def test_repair_persistence_and_duplicate_request(self):
  self.start('oben','123')
  self.h.advance(25);self.h.set('sensor.example_oben_status_connector','Unavailable')
  self.h.advance(.01);self.h.set('sensor.example_oben_energy_active_import_register',120.06,'kWh')
  self.h.advance(.01);self.h.set('sensor.example_oben_transaction_id','0')
  self.h.advance(.01);self.h.set('sensor.example_oben_energy_active_import_register',120.08,'kWh')
  self.h.set('sensor.example_oben_energy_session',.08,'kWh')
  await self.settle()
  old=self.c.engine.view(0)
  self.assertAlmostEqual(old['session']['grid'],.06)
  self.assertAlmostEqual(old['lifetime']['unknown'],.02)
  writes=self.h.store.saves
  self.assertTrue(await self.c.reconcile_last_session_grid('oben','123',120.08,.08,'2020-12-29',.3663))
  self.assertEqual(self.h.store.saves,writes+1)
  self.assertAlmostEqual(self.h.store.saved['boxes']['oben']['session']['grid'],.08)
  self.assertFalse(await self.c.reconcile_last_session_grid('oben','123',120.08,.08,'2020-12-29',.3663))
  self.assertEqual(self.h.store.saves,writes+1)
  self.assertEqual(self.h.source_count(),0)
 async def test_grid_fallback_and_expiry(self):
  self.h.set('sensor.example_grid_power',7400,'W',age=46)
  self.assertEqual(self.c.snapshot().grid,7.3)
  self.h.set('sensor.example_grid_fallback',-7300,'W',age=46)
  self.assertIsNone(self.c.snapshot().grid)
 async def test_stop_cancels_all_listeners_and_queued_sample(self):
  self.start();self.h.set('sensor.example_pv_power',7,'W');self.assertGreater(self.h.pending_timers(),0)
  await self.c.stop();self.assertEqual(self.h.source_count(),0);self.assertEqual(self.h.pending_timers(),0)
  before=self.ticks;self.h.advance(60);self.h.set('sensor.example_oben_energy_active_import_register',1024,'kWh')
  self.assertEqual(self.ticks,before)
 async def test_midnight_idle_updates_periods_no_source_listener(self):
  self.h.now=datetime.fromisoformat('2021-01-01T00:00:00+01:00')
  self.h.emit('midnight');self.assertEqual(self.energy(kind='month'),0);self.assertEqual(self.h.source_count(),0)
 async def test_unchanged_critical_events_ignored(self):
  self.h.set('sensor.example_oben_status_connector','Available',extra='new')
  self.h.set('sensor.example_oben_energy_active_import_register',120.00,'kWh',extra='new')
  self.assertEqual(self.ticks,0)
if __name__=='__main__':unittest.main(verbosity=2)

class LifecycleTests(unittest.IsolatedAsyncioTestCase):
 async def test_one_shot_start_stop_no_double_unsubscribe(self):
  h=FakeHA();h.fixture();listeners={}
  def once(id,fn):
   listeners[id]=fn
   def remove():
    if id not in listeners:raise AssertionError("HA listener double unsubscribe")
    del listeners[id]
   return remove
  h.bus=NS(async_listen_once=once)
  c=Coordinator(h);await c.start()
  listeners.pop("started")(None)
  await listeners.pop("stop")(None)
  self.assertEqual(listeners,{})
  self.assertTrue(c.stopped)
  await c.stop()
