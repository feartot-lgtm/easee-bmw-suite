"""Frozen V4.6 transition policy. Pure snapshot in / decision out, no HA I/O.

The original, audited Jinja expressions are intentionally retained in this module.
All orchestration and persistence are Python. The wire format exists only at this
compatibility boundary; no input_text is used at runtime.
"""
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace
from jinja2 import StrictUndefined
from jinja2.nativetypes import NativeEnvironment
from .settings import POLICY_DEFAULTS, mapped_policy

FIELDS = ("version","bmw_event","pilot_oben_event","pilot_unten_event","selected_box",
          "phase","phase_deadline","replug_deadline","last_attempt","last_off_oben","last_off_unten",
          "blocked_bits","command_oben","command_at_oben","command_unten","command_at_unten",
          "manual_target","manual_pressed_ms","auth_cutoff","consumed_start_oben","consumed_start_unten",
          "consumed_stop_oben","consumed_stop_unten","stop_bits","manual_result","manual_result_box","stop_latch_bits")
NUM = (1,2,3,6,7,8,9,10,11,13,15,17,18,19,20,21,22,23,26)
BASE = "v46|0|0|0|none|i|0|0|0|0|0|0|-|0|-|0|none|0|0|0|0|0|0|0|idle|none|0"

def parse(value):
    p = value.split("|")
    if len(p)==26: p.append("0")  # V5.0.3 and legacy persisted state
    if len(p)!=27 or p[0]!="v46" or p[4] not in ("oben","unten","none") or p[5] not in "iwpvsagmtj" or len(p[5])!=1 or ((p[4]=="none")!=(p[5]=="i")) or p[12] not in ("-","w","s","d","x","y","f","q") or p[14] not in ("-","w","s","d","x","y","f","q") or p[16] not in ("none","oben","unten") or p[25] not in ("none","oben","unten"):
        raise ValueError("Invalid control state")
    for i in NUM:
        p[i]=int(p[i])
        if p[i]<0: raise ValueError("Negative timestamp")
    if p[11]>3 or p[23]>3 or p[26]>3: raise ValueError("Invalid stop flags")
    return dict(zip(FIELDS,p))

def encode(data):
    value="|".join(str(data.get(k,0) if k=="stop_latch_bits" else data[k]) for k in FIELDS)
    parse(value)
    return value

def stamp(value, default=0):
    try:
        if isinstance(value,datetime): return value.timestamp()
        return float(value)
    except (TypeError,ValueError):
        try:return datetime.fromisoformat(value.replace("Z","+00:00")).timestamp()
        except (TypeError,ValueError,AttributeError):return default

@dataclass(frozen=True)
class State:
    state: str
    last_changed: float=0
    context: object=None

class States(dict):
    def __call__(self,key):
        return self[key].state
    def __missing__(self,key):
        return State("unknown",0,SimpleNamespace(user_id=None))

@dataclass(frozen=True)
class Event:
    source: str
    old: str="unknown"
    new: str="unknown"
    at: float=0

class Policy:
    def __init__(self,options):
        self.cfg={**mapped_policy(options), **{k:options[k] for k in ("initial_match_seconds","replug_window_seconds","manual_request_timeout_seconds") if k in options}}
        env=NativeEnvironment(undefined=StrictUndefined)
        path=Path(__file__).parent
        self.decision=env.from_string((path/"policy.jinja").read_text())
        self.guard_template=env.from_string((path/"guard.jinja").read_text())
        self.scan=env.from_string((path/"button_scan.jinja").read_text())

    def context(self,states,memory,event,now):
        s=States(states)
        s[self.cfg["memory"]]=State(memory)
        ctx=dict(self.cfg, states=s, is_state=lambda k,v:s(k)==v, now=lambda:now,
                 as_timestamp=stamp, source=event.source, old_s=event.old,new_s=event.new,
                 event_time=event.at,event_ts=int(event.at),ts=int(now))
        return ctx

    def decide(self,states,memory,event,now,retry_hold=()):
        ctx=self.context(states,memory,event,now)
        ctx["button_scan"]=self.scan.render(ctx)
        ctx["retry_hold"]=retry_hold
        d=self.decision.render(ctx)
        if not isinstance(d,dict):raise ValueError("Invalid decision")
        parse(d["memory"]);parse(d["commit"])
        return d

    def guard(self,states,memory,d,commit,now,stage):
        ctx=self.context(states,memory,Event("tick"),now)
        return bool(self.guard_template.render(**ctx,decision=d,command_memory=commit,repeat=SimpleNamespace(item=stage)))

    def commit(self,d,now):
        p=parse(d["commit"])
        ms=int(now*1000)
        p["command_at_"+d["target"]]=ms
        if d["cmd"]=="s":p["auth_cutoff"]=ms
        return encode(p)
