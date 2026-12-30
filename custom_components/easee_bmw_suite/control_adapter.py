"""HA lifecycle adapter. Separate from authorization policy and energy accounting."""
import logging
from pathlib import Path
from homeassistant.core import callback
from homeassistant.const import EVENT_HOMEASSISTANT_STARTED, EVENT_HOMEASSISTANT_STOP
from homeassistant.helpers.event import async_track_state_change_event, async_call_later
from homeassistant.helpers.storage import Store
from .control import Controller, source_map, closed
from .policy import State, States, Event, parse, BASE
from .settings import CONTROL_STORE, LEGACY_HELPER, remap

_LOGGER=logging.getLogger(__name__)

class ControlAdapter:
    def __init__(self,hass,options,policy=None):
        self.hass=hass;self.options=options;self.entities=[];self.unsub=[]
        self.store=Store(hass,1,CONTROL_STORE)
        self.migrated=False;self.started=False;self.error=None;self.stopped=False;self.suspending=False
        self.core=Controller(options,self.read,self.save,self.send,self.allowed,self.schedule,self.publish,policy=policy)
        self.sources=source_map(self.core.policy.cfg)

    def read(self):
        out=States()
        for e in self.sources:
            s=self.hass.states.get(e)
            if s:out[e]=State(s.state,s.last_changed.timestamp(),s.context)
        return out

    def allowed(self):
        if self.stopped or self.suspending or not self.started or not self.migrated:return False
        legacy=self.options["legacy_automation"]
        s=self.hass.states.get(legacy) if legacy!="none" else None
        return (legacy=="none" or (s is not None and s.state=="off"))

    async def save(self,data):
        await self.store.async_save({"schema":1,"migrated":True,"state":data})

    async def send(self,box,cmd):
        w=self.core.policy.cfg["wallboxes"][box]
        entity=w["control" if cmd in ("s","x","y") else "availability"]
        await self.hass.services.async_call("switch","turn_on" if cmd in ("w","s") else "turn_off",
                                            {"entity_id":entity},blocking=True)

    def schedule(self,delay,fn):
        @callback
        def fire(_now):fn()
        return async_call_later(self.hass,delay,fire)

    @callback
    def publish(self):
        for entity in self.entities:entity.refresh()

    async def start(self):
        self.unsub.append(self.hass.bus.async_listen_once(EVENT_HOMEASSISTANT_STOP,self.stop))
        if self.hass.is_running:await self.activate()
        else:self.unsub.append(self.hass.bus.async_listen_once(EVENT_HOMEASSISTANT_STARTED,self._started))

    async def _started(self,_event):await self.activate()

    async def activate(self):
        if self.stopped:return
        try:
            if self.core.active:
                data=await self.store.async_load()
                if data is not None:
                    if data.get("schema")!=1 or data.get("migrated") is not True:raise ValueError("Steuerspeicher ungültig")
                    self.core.restore(data["state"])
                    self.migrated=True
                else:
                    # First switch-over only when both physical connectors are demonstrably
                    # idle and the former controller's durable state is free of commands.
                    legacy=self.hass.states.get(self.options["legacy_automation"])
                    helper=self.hass.states.get(remap(LEGACY_HELPER,self.options))
                    if legacy is None or legacy.state!="off" or helper is None:
                        raise ValueError("V4.6 muss deaktiviert sein; alter Speicher fehlt")
                    old=parse(helper.state)
                    if old["phase"]!="i" or old["manual_target"]!="none" or old["stop_bits"] or any(old["command_"+b]!="-" for b in ("oben","unten")):
                        raise ValueError("V4.6 hat noch Sitzung/Befehl/Stop offen")
                    s=self.read()
                    if not closed(s,self.core.policy.cfg) or any(s(w["pilot"]).lower()!="a" for w in self.core.policy.cfg["wallboxes"].values()) or s(self.core.policy.cfg["bmw_cable"])!="off":
                        raise ValueError("Beide Wallboxen müssen abgesteckt und OCPP-bestätigt AUS sein")
                    new=parse(BASE);new["blocked_bits"]=old["blocked_bits"]
                    await self.save(new)
                    self.core.restore(new);self.migrated=True
            self.started=True
            if self.core.active and not self.allowed():
                self.started=False
                raise ValueError("Alte Automatisierung nicht bestätigt AUS")
            self.unsub.append(async_track_state_change_event(self.hass,list(self.sources),self.event))
            legacy=self.options["legacy_automation"]
            if legacy!="none":self.unsub.append(async_track_state_change_event(self.hass,[legacy],self.legacy_event))
            self.core.start()
        except Exception as exc:
            self.error=str(exc);_LOGGER.exception("Easee Ladefreigabe initialisierung blockiert")
        self.publish()

    @callback
    def event(self,event):
        d=event.data
        old,new=d.get("old_state"),d.get("new_state")
        if old is None or new is None:
            # Entity creation/removal cannot generate positive evidence, but reconsider safety.
            self.core.enqueue(Event("tick"));return
        if old.state!=new.state:
            self.core.enqueue(Event(self.sources[d["entity_id"]],old.state,new.state,new.last_changed.timestamp()))

    @callback
    def legacy_event(self,event):
        # If both controllers overlap, block and discard all positive evidence.
        if not self.core.active:return
        new=event.data.get("new_state");old=event.data.get("old_state")
        if old is not None and new is not None and old.state==new.state:return
        if new is None or new.state!="off" or not self.allowed():
            self.core.fault="legacy_controller_enabled"
            self.core.inhibited="legacy_controller_not_off"
            self.core.arm();self.publish()
        else:self.core.enqueue(Event("reset"))

    def request(self,box,kind,user):
        if not self.allowed():raise RuntimeError("Alte Automatisierung nicht bestätigt AUS / Migration blockiert")
        return self.core.request(box,kind,user)

    def view(self):
        return {**self.core.view(),"migration_complete":self.migrated,
                "ready":self.started and self.core.initialized and (not self.core.active or self.allowed()),
                "setup_error":self.error}

    async def stop(self,*_):
        if self.stopped:return
        self.stopped=True
        for fn in self.unsub:
            try:fn()
            except ValueError:pass
        self.unsub.clear()
        await self.core.stop()
