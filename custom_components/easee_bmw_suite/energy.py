"""Event-driven read-only coordinator. No periodic energy polling or hardware calls."""
import asyncio
import json
import logging
from pathlib import Path
from datetime import datetime, timezone
from copy import deepcopy
from homeassistant.components.sensor import SensorEntity
from homeassistant.const import EVENT_HOMEASSISTANT_STOP, EVENT_HOMEASSISTANT_STARTED
from homeassistant.core import callback
from homeassistant.helpers.event import (
    async_track_state_change_event, async_track_time_change, async_call_later,
)
from homeassistant.helpers.storage import Store
from homeassistant.helpers import entity_registry as er
from .settings import DOMAIN, ENERGY_STORE, ENERGY_SEED, GRID, GRID_FALLBACK, PV, BATTERY, POLICY_DEFAULTS, ENERGY_ENTITIES, remap, mapped_policy, mapped_energy
from .energy_engine import (BOXES, Box, Snapshot, Engine, fresh_power, energy, tariff,
                     txid, FINISHED, EPS, SESSION_EPS, tsum, rounded, SOURCE_COALESCE_SECONDS, GRID_MAX_AGE, POWER_MAX_AGE, SOURCE_MAX_AGE)

_LOGGER=logging.getLogger(__name__)
# Central settings. No changes to the V4.6 authorization automation.
SEED_PATH=ENERGY_SEED
SHELLY=GRID
GOODWE=GRID_FALLBACK
CRITICAL=tuple(ENERGY_ENTITIES[b][suffix] for b in BOXES for suffix in
               ('status_connector','transaction_id','energy_active_import_register','cost_per_kwh'))
SOURCES=(SHELLY,GOODWE,PV,BATTERY)+tuple(ENERGY_ENTITIES[b]['power_active_import'] for b in BOXES)
LOCK_CONTEXT=tuple(e for b in BOXES for e in (POLICY_DEFAULTS['wallboxes'][b]['pilot'],POLICY_DEFAULTS['wallboxes'][b]['online']))
RETRY_SECONDS=30

def read_seed(path):
    # Bound I/O on the executor, and refuse malformed/missing input.
    with Path(path).open(encoding='utf-8') as f:
        return json.load(f)

class Coordinator:
    def __init__(self,hass,options=None):
        options=options or {}
        self.hass=hass
        self.ids=mapped_energy(options)
        self.policy=mapped_policy(options)
        self.grid=remap(GRID,options)
        self.fallback=remap(GRID_FALLBACK,options)
        self.pv=remap(PV,options)
        self.battery=remap(BATTERY,options)
        self.critical_ids=tuple(self.ids[b][k] for b in BOXES for k in ('status_connector','transaction_id','energy_active_import_register','cost_per_kwh'))
        self.price_ids={self.ids[b]['cost_per_kwh'] for b in BOXES}
        self.source_ids=(self.grid,self.fallback,self.pv,self.battery)+tuple(self.ids[b]['power_active_import'] for b in BOXES)
        self.lock_context_ids=tuple(self.policy['wallboxes'][b][k] for b in BOXES for k in ('pilot','online'))
        self.store=Store(hass,1,ENERGY_STORE)
        self.entities=[]
        self.unsub=[]
        self.start_unsub=None;self.stop_unsub=None
        self.source_unsub=None
        self.lock_unsub=None
        self.flush_cancel=None
        self.retry_cancel=None
        self.writer=None
        self.stopped=False
        self.storage_ok=True
        self.engine=None
        self.ingest_count=0
        self.save_count=0
        self.source_event_count=0
        self.lock_ids={b:None for b in BOXES}
        self.cloud_session_ids={b:None for b in BOXES}

    async def start(self):
        data=await self.store.async_load()
        if data is not None and (not isinstance(data,dict) or 'boxes' not in data or set(data['boxes'])!=set(BOXES)):
            raise ValueError('Easee energy: ledger invalid; refusing to overwrite')
        seed=None
        if data is None or 'seed' not in data:
            # One-time installation only. After persistence, no file reads on reload.
            seed=await self.hass.async_add_executor_job(read_seed,self.hass.config.path(SEED_PATH))
        self.engine=Engine(self.hass.config.time_zone,data,seed,datetime.now(timezone.utc).timestamp())
        self.unsub.append(async_track_state_change_event(self.hass,self.critical_ids,self.critical))
        self.unsub.append(async_track_state_change_event(self.hass,self.lock_context_ids,self.lock_context))
        self.unsub.append(async_track_state_change_event(self.hass,tuple(self.ids[b]['energy_session'] for b in BOXES),self.lock_event))
        self.unsub.append(async_track_time_change(self.hass,self.midnight,hour=0,minute=0,second=0))
        self.start_unsub=self.hass.bus.async_listen_once(EVENT_HOMEASSISTANT_STARTED,self.on_started)
        self.stop_unsub=self.hass.bus.async_listen_once(EVENT_HOMEASSISTANT_STOP,self._stopping)
        self._discover_locks()
        self.ingest()
        # Persist migration before exposing the new entities. Fail visibly on I/O error.
        if self.writer:
            await self.writer
        if not self.storage_ok:
            raise OSError('Easee energy: initial ledger save failed')

    async def _stopping(self,_event):
        self.stop_unsub=None
        await self.stop()

    async def stop(self,*_):
        if self.stopped:return
        self.stopped=True
        for fn in (self.start_unsub,self.stop_unsub):
            if fn:fn()
        self.start_unsub=self.stop_unsub=None
        for cancel in (self.source_unsub,self.lock_unsub,self.flush_cancel,self.retry_cancel):
            if cancel:cancel()
        self.source_unsub=self.lock_unsub=self.flush_cancel=self.retry_cancel=None
        for fn in self.unsub:
            try:fn()
            except ValueError:pass # one-shot HA event listener may already be removed
        self.unsub.clear()
        if self.writer:
            try:await self.writer
            except asyncio.CancelledError:
                if self.engine:self.engine.dirty=True
        if self.engine and self.engine.dirty:
            # Final attempt. Never silently discard a dirty ledger.
            self.engine.dirty=False
            try:
                await self.store.async_save(deepcopy(self.engine.state))
                self.storage_ok=True
            except Exception:
                self.engine.dirty=True;self.storage_ok=False
                _LOGGER.exception('Easee energy ledger final save failed')

    def state(self,e): return self.hass.states.get(e)

    def power_read(self,id,now,max_age,signed=False):
        s=self.state(id)
        if s is None:return None,0.
        reported=getattr(s,'last_reported',None) or s.last_updated
        stamp=reported.timestamp()
        age=now-stamp
        value=fresh_power(s.state,s.attributes.get('unit_of_measurement'),age,max_age,signed)
        return value,stamp+max_age if value is not None else 0.

    def power(self,id,now,max_age,signed=False):
        return self.power_read(id,now,max_age,signed)[0]

    @callback
    def _discover_locks(self):
        registry=er.async_get(self.hass)
        found={};sessions={}
        for box in BOXES:
            pilot=registry.async_get(self.policy['wallboxes'][box]['pilot'])
            candidates=[];cloud=[]
            if pilot and pilot.device_id:
                for entry in er.async_entries_for_device(registry,pilot.device_id):
                    if entry.platform!='easee' or getattr(entry,'disabled_by',None) is not None:continue
                    s=self.state(entry.entity_id)
                    if entry.entity_id.startswith('sensor.') and (
                            getattr(entry,'translation_key',None)=='session_energy'
                            or entry.entity_id.endswith('_session_energy')):
                        if (s and s.attributes.get('device_class')=='energy') or (not s and getattr(entry,'translation_key',None)=='session_energy'):
                            cloud.append(entry.entity_id)
                    if not entry.entity_id.startswith('binary_sensor.'):continue
                    cls=s.attributes.get('device_class') if s else None
                    if cls=='lock' or (not s and (getattr(entry,'device_class',None) or getattr(entry,'original_device_class',None))=='lock'):
                        candidates.append(entry.entity_id)
            found[box]=candidates[0] if len(candidates)==1 else None
            sessions[box]=cloud[0] if len(cloud)==1 else None
        if found==self.lock_ids and sessions==self.cloud_session_ids:return
        if self.lock_unsub:self.lock_unsub()
        ids=tuple(v for v in set((*found.values(),*sessions.values())) if v)
        self.lock_ids=found;self.cloud_session_ids=sessions
        self.lock_unsub=async_track_state_change_event(self.hass,ids,self.lock_event) if ids else None

    def cable_lock(self,box):
        id=self.lock_ids[box]
        s=self.state(id) if id else None
        online=self.state(self.policy['wallboxes'][box]['online'])
        if not s or not online or online.state!='on':return None,id
        # Home Assistant device_class=lock: on means UNLOCKED, off means LOCKED.
        # Pilot a only describes the vehicle end, not the socket's mechanical lock.
        if s.attributes.get('device_class')!='lock':return None,id
        return {'off':'locked','on':'unlocked'}.get(s.state),id

    def last_session(self,i):
        # Presentation fallback only: do not feed a cloud total into the ledger.
        b=BOXES[i];snap=self.engine.prev
        status=self.state(self.ids[b]['status_connector'])
        tx=self.state(self.ids[b]['transaction_id'])
        if not snap or not status or status.state not in FINISHED or (tx and txid(tx.state)):
            return None
        d=self.engine.state['boxes'][b]
        raw=self.meter(self.ids[b]['energy_session'])
        if raw is not None and raw>EPS:return None  # OCPP always wins
        if not self.storage_ok or d.get('reg_low') or d.get('bootstrap_pending'):return None
        reg=self.meter(self.ids[b]['energy_active_import_register'])
        if reg is None or d['reg'] is None or abs(reg-d['reg'])>SESSION_EPS:return None
        if d['tx']:
            kwh=tsum(d['session'])
            # Never mix an unverified Easee session with a known OCPP transaction.
            return {'kwh':round(kwh,8),'source':'ledger','parts':rounded(d['session'])} if kwh>EPS else None
        online=self.state(self.policy['wallboxes'][b]['online'])
        if not online or online.state!='on':return None
        id=self.cloud_session_ids[b]
        kwh=self.meter(id) if id else None
        if kwh is None or kwh<=EPS or kwh>reg+SESSION_EPS:return None
        parts=self.engine.historical_session(i,kwh)
        result={'kwh':round(kwh,8),'source':'historical' if parts else 'easee','parts':parts,'entity':id}
        if parts:
            result['day']=max(self.engine.state['seed']['boxes'][b]['days'])
            dates=d.get('historical_session_dates')
            if dates and abs(dates['kwh']-kwh)<=SESSION_EPS and abs(dates['register']-reg)<=SESSION_EPS:
                result.update(start=dates['start'],end=dates['end'])
        return result

    async def set_historical_session_dates(self,box,register_kwh,session_kwh,start,end):
        if self.stopped or not self.storage_ok or self.retry_cancel:
            raise RuntimeError('Energy ledger is not ready')
        i=BOXES.index(box)
        # Recheck the live snapshot and matching Easee measurement, not stale UI data.
        b=self.snapshot().boxes[i];last=self.last_session(i)
        if (b.tx or b.status not in FINISHED or b.register is None
                or abs(b.register-register_kwh)>SESSION_EPS or not last or last['source']!='historical'
                or abs(last['kwh']-session_kwh)>SESSION_EPS):
            raise ValueError('Historical last-session evidence no longer matches')
        changed=self.engine.set_historical_session_dates(i,register_kwh,session_kwh,start,end)
        if changed:
            self._request_save()
            self.publish()
            if self.writer:await self.writer
            if not self.storage_ok:raise RuntimeError('Session dates not yet persisted; retry pending')
        return changed

    async def reconcile_last_session_grid(self,box,transaction,register_kwh,session_kwh,day,price):
        if self.stopped or not self.storage_ok or self.retry_cancel:
            raise RuntimeError('Energy ledger is not ready for repair')
        i=BOXES.index(box)
        # Snapshot and mutation are synchronous; state changes cannot interleave.
        changed=self.engine.reconcile_last_session_grid(i,self.snapshot().boxes[i],
                    transaction,register_kwh,session_kwh,day,price)
        if changed:
            self._request_save()
            self.publish()
            if self.writer:await self.writer
            if not self.storage_ok:raise RuntimeError('Ledger repair not yet persisted; retry pending')
            _LOGGER.info('Verified last-session grid correction saved for %s',box)
        return changed

    def meter(self,id):
        s=self.state(id)
        return energy(s.state,s.attributes.get('unit_of_measurement')) if s else None

    def snapshot(self):
        now=datetime.now(timezone.utc).timestamp()
        grid,gexp=self.power_read(self.grid,now,GRID_MAX_AGE,True); source='shelly'
        if grid is None:
            v,gexp=self.power_read(self.fallback,now,GRID_MAX_AGE,True)
            grid=None if v is None else -v;source='goodwe' if v is not None else 'none'
        boxes=[];prices=[];exps=[]
        for b in BOXES:
            ids=self.ids[b]
            status=self.state(ids['status_connector']);tx=self.state(ids['transaction_id'])
            power,pexp=self.power_read(ids['power_active_import'],now,POWER_MAX_AGE)
            st=status.state if status else 'unknown'
            # Avoid a stale non-zero power reading surviving a pause/new Charging transition.
            # Near-simultaneous power-before-status (5s) is permitted.
            if st=='Charging' and power is not None and status and getattr(status,'last_changed',None):
                if pexp-POWER_MAX_AGE < status.last_changed.timestamp()-SOURCE_COALESCE_SECONDS:
                    power=None;pexp=0.
            boxes.append(Box(st,power,self.meter(ids['energy_active_import_register']),
                             txid(tx.state) if tx else None,self.meter(ids['energy_session']),
                             bool(tx and tx.state=='0')))
            exps.append(pexp)
            p=self.state(ids['cost_per_kwh'])
            prices.append(tariff(p.attributes.get('site_costPerKWh',p.state),p.attributes.get('site_currencyId',p.attributes.get('unit_of_measurement'))) if p and p.state not in ('unknown','unavailable') else None)
        pv,pexp=self.power_read(self.pv,now,SOURCE_MAX_AGE)
        battery,bexp=self.power_read(self.battery,now,SOURCE_MAX_AGE,True)
        return Snapshot(now,tuple(boxes),grid,pv,battery,source,tuple(prices),(gexp,pexp,bexp,*exps))

    @callback
    def _active(self):
        return any((s:=self.state(self.ids[b]['status_connector'])) is not None and s.state=='Charging' for b in BOXES)

    @callback
    def _subscriptions(self):
        if self._active():
            if self.source_unsub is None:
                self.source_unsub=async_track_state_change_event(self.hass,self.source_ids,self.source_event)
        elif self.source_unsub:
            self.source_unsub();self.source_unsub=None
        # No source listener or periodic energy timer in pause/idle.

    @callback
    def _cancel_flush(self):
        if self.flush_cancel:self.flush_cancel();self.flush_cancel=None

    @callback
    def critical(self,event):
        if self.stopped:return
        # Ignore attribute-only changes to status/tx/register when numeric state is unchanged.
        # Price attributes may change independently of the displayed rounded price.
        data=event.data
        old,new=data.get('old_state'),data.get('new_state')
        if old is not None and new is not None and old.state==new.state:
            fields=('unit_of_measurement','site_costPerKWh','site_currencyId') if data['entity_id'] in self.price_ids else ('unit_of_measurement',)
            if all(old.attributes.get(f)==new.attributes.get(f) for f in fields):return
        self._cancel_flush()
        self.ingest()

    @callback
    def source_event(self,_event):
        self.source_event_count+=1
        if self.stopped or not self._active() or self.flush_cancel:return
        # One-shot coalescing, NOT a repeating 5s polling timer.
        self.flush_cancel=async_call_later(self.hass,SOURCE_COALESCE_SECONDS,self.flush)

    @callback
    def flush(self,_now):
        self.flush_cancel=None
        if not self.stopped and self._active():self.ingest()

    @callback
    def midnight(self,_now):
        if not self.stopped:
            self._cancel_flush();self.ingest()

    @callback
    def lock_context(self,_event):
        if not self.stopped:
            self._discover_locks();self.publish()

    @callback
    def lock_event(self,_event):
        if not self.stopped:self.publish()

    @callback
    def on_started(self,_event):
        self.start_unsub=None
        if not self.stopped:
            self._discover_locks();self.ingest()

    @callback
    def ingest(self):
        if self.stopped:return
        # Single event loop, no await between sampling, accounting and subscription
        # decisions. Critical events cannot be dropped during a Store write.
        self.ingest_count+=1
        self.engine.tick(self.snapshot())
        self._subscriptions()
        self._request_save()
        self.publish()

    @callback
    def publish(self):
        for e in list(self.entities):e.refresh()

    @callback
    def _request_save(self):
        if self.stopped or not self.engine.dirty or self.retry_cancel:return
        if self.writer is None or self.writer.done():
            self.writer=self.hass.async_create_task(self._save_loop())

    @callback
    def _retry(self,_now):
        self.retry_cancel=None;self._request_save()

    async def _save_loop(self):
        while self.engine.dirty:
            # Mark this snapshot clean BEFORE awaiting I/O. Any events during save
            # set dirty again and the same writer persists the newest state afterward.
            data=deepcopy(self.engine.state)
            self.engine.dirty=False
            try:
                await self.store.async_save(data)
                self.save_count+=1
            except asyncio.CancelledError:
                self.engine.dirty=True
                raise
            except Exception:
                self.engine.dirty=True;self.storage_ok=False
                _LOGGER.exception('Easee energy ledger save failed; retry scheduled')
                if not self.stopped and not self.retry_cancel:
                    self.retry_cancel=async_call_later(self.hass,RETRY_SECONDS,self._retry)
                self.publish()
                return
            if not self.storage_ok:
                self.storage_ok=True;self.publish()

class EnergyEntity(SensorEntity):
    _attr_should_poll=False
    _unrecorded_attributes=frozenset({"source_event_count","ingest_count","save_count","live_source_listener","live_at"})
    _attr_native_unit_of_measurement='kWh'
    _attr_icon='mdi:ev-station'
    def __init__(self,c,i):
        self.c=c;self.i=i;self._last=None
        b=BOXES[i];self._attr_name='Easee BMW Energie '+b.capitalize()
        self._attr_unique_id=DOMAIN+'_'+b
        self.entity_id='sensor.easee_bmw_energie_'+b
        self._refresh_fields()

    def _refresh_fields(self):
        a=self.c.engine.view(self.i)
        a['storage_ok']=self.c.storage_ok
        a['live_source_listener']=self.c.source_unsub is not None
        a['ingest_count']=self.c.ingest_count
        a['source_event_count']=self.c.source_event_count
        a['save_count']=self.c.save_count
        a['cable_lock'],a['cable_lock_entity']=self.c.cable_lock(BOXES[self.i])
        a['last_session_fallback']=self.c.last_session(self.i)
        self._attr_native_value=round(sum(a.get('lifetime',{}).get(k,0) for k in ('grid','pv','battery','unknown')),4)
        self._attr_extra_state_attributes=a
        return a

    async def async_added_to_hass(self):
        await super().async_added_to_hass()
        self.c.entities.append(self)
        self.async_on_remove(lambda: self.c.entities.remove(self) if self in self.c.entities else None)
        self._last=self._refresh_fields()

    @callback
    def refresh(self):
        new=self._refresh_fields()
        if new!=self._last:
            self._last=new
            self.async_write_ha_state()
