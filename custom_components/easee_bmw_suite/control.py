"""Serialized event controller; durable write-ahead, no repeating global timer."""
import asyncio
import logging
import time
from collections import deque
from types import SimpleNamespace
from .policy import Policy, State, States, Event, BASE, parse, encode
from .settings import BOXES

_LOGGER=logging.getLogger(__name__)
MAX_EVENTS=512
OCPP_RPC_TIMEOUT_SECONDS=10
STATUS_QUERY_DELAY_SECONDS=5
STATUS_QUERY_TIMEOUT_SECONDS=5
STATUS_QUERY_GRACE_SECONDS=8
PENDING_RPC_COMMANDS=("w","s","d","f","x","y")

def source_map(cfg):
    ids={cfg["bmw_cable"]:"bmw",cfg["bmw_tracker"]:"location"}
    for b,w in cfg["wallboxes"].items():
        for key,prefix in (("pilot","pilot"),("online","online"),("enabled","enabled"),("reason","reason"),("status","ocpp"),("availability","available"),("control","control")):
            ids[w[key]]=prefix+"_"+b
    return ids

def closed(states,cfg):
    return all(states(w["status"])=="Unavailable" and states(w["availability"])=="off" and states(w["control"])=="off" for w in cfg["wallboxes"].values())

class Controller:
    """Injected clock, state reader, save, command and wake scheduler allow real tests."""
    def __init__(self,options,read,save,send,can_send,schedule,publish,clock=time.time,policy=None,status_query=None):
        self.policy=policy or Policy(options)
        self.active=options["mode"]=="active"
        self.initialized=False
        self.read=read;self.save=save;self.send=send;self.can_send=can_send
        self.schedule=schedule;self.publish=publish;self.clock=clock
        self.memory=BASE;self.buttons=States();self.queue=deque()
        self.stopped=False;self.storage_ok=True;self.fault="";self.inhibited=""
        self.last_plan="–";self.events=0;self.timers=0;self.writes=0;self.commands=0
        self.task=None;self.timer_cancel=None;self._button_stamp=0
        # A read-only probe is scoped to one durable command generation. It
        # never alters evidence, authorizations, or the ledger.
        self.status_query=status_query
        self.probes={};self.probe_tasks=set();self.status_queries=0;self.status_query_errors=0

    def snapshot(self):
        return States({**self.read(),**self.buttons})

    def restore(self,data):
        self.memory=encode(data)

    def start(self):
        self.enqueue(Event("reset"))

    def enqueue(self,event):
        if self.stopped:return
        if len(self.queue)>=MAX_EVENTS:
            # Drop evidence, never drop the live user stop intent. No starts from overflow.
            self.queue.clear();self.queue.append(Event("reset"))
            self.fault="event_overflow";self.publish()
        else:self.queue.append(event)
        if self.task is None or self.task.done():
            self.task=asyncio.create_task(self.drain())

    def request(self,box,kind,user):
        if self.stopped or not self.active or not self.initialized or not self.can_send() or not self.storage_ok or self.fault:
            raise RuntimeError("Ladefreigabe nicht aktiv / gesperrt")
        if not user or box not in BOXES or kind not in ("start","stop"):
            raise ValueError("Nur authentifizierter Benutzer und gültige Wallbox")
        # A later press can never share the previous millisecond; old timestamps aren't replayed.
        now=self.clock()
        ms=max(int(now*1000),self._button_stamp+1)
        self._button_stamp=ms
        key=self.policy.cfg["manual_buttons" if kind=="start" else "stop_buttons"][box]
        old=self.buttons[key].state
        self.buttons[key]=State(str(ms/1000),ms/1000,SimpleNamespace(user_id=user))
        self.enqueue(Event(("manual_" if kind=="start" else "stop_")+box,old,str(ms/1000),ms/1000))

    async def persist(self,value):
        if value==self.memory:return
        if self.active:
            try:await self.save(parse(value))
            except Exception:
                self.storage_ok=False;self.fault="storage_failure"
                _LOGGER.exception("Control store failed; blocking all new commands")
                raise
            self.writes+=1
        self.memory=value

    def pending_probes(self,now):
        if not self.status_query or not self.active or self.stopped or self.fault or not self.can_send():
            return {}
        p=parse(self.memory);s=self.snapshot();cfg=self.policy.cfg
        result={}
        for b,w in cfg["wallboxes"].items():
            c=p["command_"+b];at=p["command_at_"+b]
            if c not in PENDING_RPC_COMMANDS:continue
            if (s(w["status"]) not in cfg["nonactive_statuses"]+cfg["active_statuses"] or
                s(w["availability"]) not in cfg["known_switch_states"] or
                s(w["control"]) not in cfg["known_switch_states"]):continue
            result[b]=((c,at),at/1000+STATUS_QUERY_DELAY_SECONDS)
        return result

    def retry_hold(self,now):
        # On restart/reconnect an old negative command may already be overdue.
        # Give its status query one bounded chance before another identical
        # RPC. Never hold a new stop, a manual action, or a positive timeout fence.
        return [b for b,(generation,due) in self.pending_probes(now).items()
                if generation[0] in ("d","f","x","y") and now>=due and
                (b not in self.probes or self.probes[b][0]!=generation or now<self.probes[b][1])]

    def launch_probes(self):
        now=self.clock()
        p=parse(self.memory)
        for b,entry in list(self.probes.items()):
            if entry[0]!=(p["command_"+b],p["command_at_"+b]):
                self.probes.pop(b)
                if not entry[2].done():entry[2].cancel()
        for b,(generation,due) in self.pending_probes(now).items():
            if now<due or b in self.probes:continue
            task=asyncio.create_task(self.query_status(b,generation))
            self.probes[b]=(generation,now+STATUS_QUERY_GRACE_SECONDS,task)
            self.probe_tasks.add(task);task.add_done_callback(self.probe_tasks.discard)

    async def query_status(self,box,generation):
        # Separate task: a read-only RPC must not block the manual dispatcher.
        p=parse(self.memory)
        if self.stopped or self.fault or not self.can_send() or (p["command_"+box],p["command_at_"+box])!=generation:return
        self.status_queries+=1
        try:
            async with asyncio.timeout(STATUS_QUERY_TIMEOUT_SECONDS):
                if await self.status_query(box) is False:
                    self.status_query_errors+=1
        except Exception as exc:
            self.status_query_errors+=1
            _LOGGER.warning("OCPP status query failed for %s: %s",box,exc)
        finally:
            # Accepted is NOT confirmation. Only re-evaluate actual HA states.
            # Ignore a completion that belongs to a replaced generation.
            p=parse(self.memory)
            if not self.stopped and not self.fault and (p["command_"+box],p["command_at_"+box])==generation:
                self.enqueue(Event("tick"))

    async def drain(self):
        try:
            while self.queue and not self.stopped and not self.fault:
                event=self.queue.popleft();self.events+=1
                now=self.clock()
                # Buttons within the same ms: timestamp may be just ahead, wait until clock catches up.
                if self._button_stamp>int(now*1000):
                    await asyncio.sleep(min(0.01,(self._button_stamp/1000-now)+0.001))
                    now=self.clock()
                d=self.policy.decide(self.snapshot(),self.memory,event,now,retry_hold=self.retry_hold(now))
                await self.persist(d["memory"])
                if d["cmd"]=="-":
                    self.last_plan="–"
                else:
                    self.last_plan=d["target"]+":"+d["cmd"]+":"+d["kind"]
                    if self.active and self.can_send() and not self.stopped and not self.fault:
                        commit=self.policy.commit(d,self.clock())
                        if self.policy.guard(self.snapshot(),self.memory,d,commit,self.clock(),"prepare"):
                            await self.persist(commit)
                            # NO await between last guard and entering the service coroutine.
                            if not self.stopped and not self.fault and self.can_send() and self.policy.guard(self.snapshot(),self.memory,d,commit,self.clock(),"send"):
                                self.commands+=1
                                try:
                                    # Do not let an unreachable charger monopolize
                                    # the serialized worker. A timeout is uncertain:
                                    # the durable command remains until reconciled.
                                    async with asyncio.timeout(OCPP_RPC_TIMEOUT_SECONDS):
                                        await self.send(d["target"],d["cmd"])
                                except Exception:
                                    # A failed RPC is not proof it did not arrive. Keep write-ahead.
                                    _LOGGER.exception("OCPP command failed/uncertain; retaining interlock")
                            else:
                                await self.persist(d["memory"])
                if event.source=="reset":self.initialized=True
                self.inhibited="" if not self.active or self.can_send() else "legacy_controller_not_off"
                self.launch_probes()
                self.publish()
        except Exception:
            self.fault=self.fault or "controller_failure"
            _LOGGER.exception("Control fault; no further commands")
            self.publish()
        finally:
            self.arm()
            self.publish()
            # Events appended while the task was running are handled in the same drain.
            # No task is spawned after a fatal fault.

    def arm(self):
        if self.timer_cancel:self.timer_cancel();self.timer_cancel=None
        if self.stopped or self.fault:return
        p=parse(self.memory);s=self.snapshot();now=self.clock();cfg=self.policy.cfg
        # Only schedule the next meaningful deadline. The 5 s retry path is
        # limited to actionable, unconfirmed transitions, never steady idle/charge.
        due=[]
        def at(t):
            if t>now:due.append(t)
        phase=p["phase"]
        # Positive transitions are only valid until their own deadline.
        for k in ("bmw_event","pilot_oben_event","pilot_unten_event"):
            if p[k]:at(p[k]+cfg["initial_match_seconds"]+1)
        if phase in ("w","p","v","s","g","m","t"):at(p["phase_deadline"]+1)
        if p["manual_target"]!="none":at(p["manual_pressed_ms"]//1000+cfg["manual_request_timeout_seconds"]+1)
        if phase=="g":at(p["replug_deadline"]+1)
        busy=any(p["command_"+b]!="-" for b in BOXES)
        positive_pending=any(p["command_"+b] in ("w","s") for b in BOXES)
        for b,w in cfg["wallboxes"].items():
            c=p["command_"+b];sent=p["command_at_"+b]/1000
            status=s(w["status"]);av=s(w["availability"]);ctl=s(w["control"])
            is_closed=status=="Unavailable" and av=="off" and ctl=="off"
            local_ok=status in cfg["nonactive_statuses"] and ctl=="off" and av in cfg["known_switch_states"]
            if c in ("w","s"):
                if now<sent+cfg["ocpp_confirmation_timeout_seconds"]:at(sent+cfg["ocpp_confirmation_timeout_seconds"])
                elif local_ok:due.append(now+5)
            # An outstanding negative command is never cleared by elapsed time.
            # Only retry while the target reports a state in which that action
            # is valid. Disconnected/unknown state: wait for a state event.
            stop_requested=bool(p["stop_bits"] & (1 if b=="oben" else 2))
            if ((c in ("d","f") and local_ok and not is_closed) or
                (c in ("x","y") and stop_requested and ctl in cfg["known_switch_states"] and
                 (status in cfg["active_statuses"] or ctl=="on"))):
                retry=sent+cfg["ocpp_confirmation_timeout_seconds"]
                entry=self.probes.get(b)
                hold=entry[1] if entry and entry[0]==(c,p["command_at_"+b]) else 0
                due.append(max(retry,hold) if max(retry,hold)>now else now+5)
            if c=="q" and is_closed:due.append(max(now+0.05,sent+5))
            if c=="q" and not is_closed and local_ok:due.append(now+5)
            if c=="-" and p["stop_bits"] & (1 if b=="oben" else 2) and (local_ok or ctl=="on" or (status in cfg["active_statuses"] and ctl in cfg["known_switch_states"])):due.append(now+5)
            if not positive_pending and c=="-" and b not in (p["selected_box"],p["manual_target"]) and local_ok and not is_closed:
                due.append(max(now+0.05,p["last_off_"+b]+20,now+1))
        if p["selected_box"] in BOXES and (not busy or (phase=="m" and p["command_"+p["selected_box"]]=="-")):
            b=p["selected_box"];w=cfg["wallboxes"][b]
            status=s(w["status"]);av=s(w["availability"]);ctl=s(w["control"])
            if phase in ("w","m") and status in cfg["nonactive_statuses"] and ctl=="off" and (av=="off" or status=="Unavailable"):
                at(p["last_attempt"]+10)
            if phase in ("v","g","m") and status=="Preparing" and av=="on" and ctl=="off":
                at(s[w["status"]].last_changed+1.01)
                if phase=="v" and p["bmw_event"] and p["pilot_"+b+"_event"]:
                    at(max(p["bmw_event"],p["pilot_"+b+"_event"])+cfg["initial_collision_wait_seconds"]+0.01)
        # Re-evaluate a live-vetoed command or a queued next dispatch after a
        # command was confirmed; other state events normally do this immediately.
        if self.last_plan!="–" and self.active and self.can_send() and (not busy or (p["manual_target"] in BOXES and p["command_"+p["manual_target"]]=="-")):
            due.append(now+5)
        for b,(generation,probe_due) in self.pending_probes(now).items():
            entry=self.probes.get(b)
            if not entry or entry[0]!=generation:due.append(max(now+0.05,probe_due))
            elif entry[1]>now and generation[0] in ("d","f","x","y"):
                # The grace deadline matters only when a retry would otherwise
                # already be due; no extra timer if normal 30 s timeout is later.
                retry=generation[1]/1000+cfg["ocpp_confirmation_timeout_seconds"]
                if retry<entry[1]:due.append(entry[1])
        if not due:return
        delay=max(0.05,min(due)-now)
        self.timer_cancel=self.schedule(delay,self.timer)

    def timer(self):
        self.timer_cancel=None;self.timers+=1;self.enqueue(Event("tick"))

    async def stop(self):
        self.stopped=True
        if self.timer_cancel:self.timer_cancel();self.timer_cancel=None
        self.queue.clear()
        if self.task:await self.task
        for task in self.probe_tasks:task.cancel()
        if self.probe_tasks:await asyncio.gather(*self.probe_tasks,return_exceptions=True)
        self.probes.clear()

    def view(self):
        p=parse(self.memory)
        return {**p,"mode":"active" if self.active else "shadow","storage_ok":self.storage_ok,
                "fault":self.fault or None,"inhibited":self.inhibited or None,"last_plan":self.last_plan,
                "event_count":self.events,"timer_count":self.timers,"write_count":self.writes,
                "command_count":self.commands,"status_query_count":self.status_queries,
                "status_query_error_count":self.status_query_errors,"timer_armed":self.timer_cancel is not None,
                "initial_match_seconds":self.policy.cfg["initial_match_seconds"],
                "replug_window_seconds":self.policy.cfg["replug_window_seconds"],
                "manual_request_timeout_seconds":self.policy.cfg["manual_request_timeout_seconds"]}
