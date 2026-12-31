"""Pure, read-only accounting. Energies kWh, powers kW, times UNIX seconds."""
from dataclasses import dataclass
from datetime import datetime, timedelta, date
from math import isfinite
from zoneinfo import ZoneInfo
from collections import defaultdict
from copy import deepcopy

BOXES = ('oben', 'unten')
SOURCES = ('grid', 'pv', 'battery', 'unknown')
PV_PRICE = 0.07
INITIAL_PRICE = 0.35
SOURCE_COALESCE_SECONDS = 5
GRID_MAX_AGE = 45
POWER_MAX_AGE = 75
SOURCE_MAX_AGE = 90
START_LOOKBACK = 45
MAX_GAP = 45
MAX_PENDING = 720
INACTIVE = frozenset(('Available','Preparing','SuspendedEV','SuspendedEVSE','Finishing','Unavailable','Reserved'))
EPS = 1e-8
SESSION_EPS = .0005
FINISHED = frozenset(('Available','Unavailable','Finishing','Reserved'))

def num(value, signed=False):
    try:
        if isinstance(value, bool): return None
        v = float(value)
        return v if isfinite(v) and (signed or v >= 0) else None
    except (ValueError,TypeError,OverflowError):
        return None

def txid(value):
    s = str(value)
    return s if s.isdigit() and int(s)>0 else None

def fresh_power(value, unit, age, limit=GRID_MAX_AGE, signed=False):
    v = num(value, signed)
    if v is None or not isfinite(age) or age<0 or age>limit: return None
    if unit == 'W': return v/1000
    if unit == 'kW': return v
    return None

def energy(value,unit):
    v=num(value)
    return None if v is None else v if unit=='kWh' else v/1000 if unit=='Wh' else None

def tariff(value, currency):
    v=num(value)
    return v if currency=='EUR' and v is not None and 0<v<=5 else None

@dataclass(frozen=True)
class Box:
    status: str
    power: float|None
    register: float|None
    tx: str|None
    session: float|None = None
    tx_idle: bool = False  # Explicit OCPP transaction ID 0, not missing/unknown.

@dataclass(frozen=True)
class Snapshot:
    at: float
    boxes: tuple[Box,Box]
    grid: float|None
    pv: float|None
    battery: float|None # Positive = discharge (GoodWe DC-side approximation)
    grid_source: str = 'none'
    prices: tuple = (None,None)
    # Absolute expiry timestamps for grid, PV, battery, upper/lower power.
    expires: tuple = (float("inf"),)*5


def box_power(box):
    if box.status in INACTIVE: return 0.0
    p=num(box.power)
    if box.status == 'Charging' and p is not None and p>0.05:
        return p
    return None


def allocation(powers, grid, pv, battery):
    """Marginal household-first convention; unknown is never silently PV."""
    p=tuple(num(x) for x in powers)
    if any(x is None for x in p):
        return tuple(None if x is None else (0.,0.,0.,x) for x in p)
    total=sum(p)
    if total<=EPS: return ((0.,)*4,(0.,)*4)
    grid=num(grid,True);pv=num(pv);battery=num(battery,True)
    if grid is None:
        return tuple((0.,0.,0.,x) for x in p)
    net=min(total,max(0.,grid))
    rest=total-net
    discharge=0. if battery is None else max(0.,battery)
    batt=min(rest,max(0.,discharge-max(0.,-grid))) if battery is not None else 0.
    left=rest-batt
    # PV can be proven only with valid storage telemetry; limit by measured production.
    solar=min(left,max(0.,pv-max(0.,-grid-discharge))) if pv is not None and battery is not None else 0.
    unknown=max(0.,left-solar)
    return tuple(tuple(x*w/total for x in (net,solar,batt,unknown)) for w in p)


def bucket(): return dict(grid=0.,pv=0.,battery=0.,unknown=0.,cost=0.)

def add(target, parts, cost):
    for k,v in zip(SOURCES,parts): target[k]+=v
    target['cost']+=cost

def tsum(b): return sum(b[k] for k in SOURCES)

def rounded(b): return {k:round(v,8) for k,v in b.items()}

def check_bucket(b):
    if not isinstance(b,dict) or any(k not in b or not isinstance(b[k],(int,float)) or num(b[k]) is None for k in (*SOURCES,'cost')):
        raise ValueError('Invalid energy bucket')
    return {k:float(b[k]) for k in (*SOURCES,'cost')}


def validate_seed(seed,timezone):
    """Validate all input before Store writes; keep only canonical immutable fields."""
    if not isinstance(seed,dict) or seed.get('schema_version')!=1 or seed.get('kind')!='easee_bmw_historical_seed' or not isinstance(seed.get('seed_id'),str) or not seed['seed_id'].strip():
        raise ValueError('Expected a named historical seed')
    if seed.get('timezone')!=timezone or seed.get('energy_unit')!='kWh' or seed.get('cost_currency')!='EUR':
        raise ValueError('Historical seed cutoff/time zone/units mismatch')
    cutoff=datetime.fromisoformat(seed['cutoff_utc'])
    if cutoff.tzinfo is None: raise ValueError('Historical cutoff must carry a time zone')
    cutoff_day=cutoff.astimezone(ZoneInfo(timezone)).date().isoformat()
    raw=seed.get('boxes')
    if not isinstance(raw,dict) or set(raw)!=set(BOXES): raise ValueError('Seed must contain exactly two boxes')
    boxes={}
    for name in BOXES:
        r=raw[name]; opening=num(r.get('register_at_cutoff_kwh'))
        if opening is None: raise ValueError('Invalid historical register')
        b=check_bucket(r.get('lifetime')); days=r.get('days')
        if not isinstance(days,dict): raise ValueError('Invalid historical day buckets')
        ds={}
        for day,x in days.items():
            if date.fromisoformat(day).isoformat()!=day or day>cutoff_day: raise ValueError('Historical day beyond cutoff')
            ds[day]=check_bucket(x)
            if ds[day]['unknown']>EPS: raise ValueError('V4 historical seed must be fully allocated')
        if any(abs(sum(x[k] for x in ds.values())-b[k])>1e-5 for k in (*SOURCES,'cost')) or abs(tsum(b)-opening)>1e-5 or b['unknown']>EPS:
            raise ValueError('Historical energy reconciliation failed')
        boxes[name]={'register_at_cutoff_kwh':opening,'lifetime':b,'days':ds}
    br=seed.get('bridge',{'rows':{n:[] for n in BOXES}})
    if not isinstance(br,dict) or not isinstance(br.get('rows'),dict) or set(br['rows'])!=set(BOXES): raise ValueError('Invalid bridge boxes')
    rows={}
    for name in BOXES:
        rawrows=br['rows'][name]
        if not isinstance(rawrows,list): raise ValueError('Invalid bridge rows')
        last=cutoff; rows[name]=[]
        for row in rawrows:
            end=datetime.fromisoformat(row['end']); kwh=num(row.get('kwh'))
            if end.tzinfo is None or end<last or end<=cutoff or kwh is None or kwh>1000: raise ValueError('Invalid bridge row')
            last=end;rows[name].append({'end':end.isoformat(),'kwh':kwh})
    return {'schema_version':1,'kind':seed['kind'],'seed_id':seed['seed_id'],'cutoff_utc':seed['cutoff_utc'],
            'timezone':timezone,'energy_unit':'kWh','cost_currency':'EUR','boxes':boxes,'bridge':{'rows':rows}}


class Engine:
    def __init__(self,timezone='Europe/Berlin',stored=None,seed=None,now=None):
        self.tz=ZoneInfo(timezone)
        self.state=deepcopy(stored) if stored else {
            'price':INITIAL_PRICE,'price_confirmed':False,'started':None,
            'boxes':{x:{'reg':None,'tx':None,'session':bucket(),'lifetime':bucket(), 'days':{},'resets':0,'reg_low':False,'old_txs':[]} for x in BOXES}}
        self.prev=None
        self.pending=[[],[]]
        # Transaction identity is independent of valid power/source samples.
        self.pending_txs=[set(),set()]
        self.lost=[False,False]
        self.unavailable=[False,False]
        self.dirty=False
        self.price_source='cached' if self.state['price_confirmed'] else 'initial'
        self.revision=[0,0]
        self._history_cache={}
        self._period_cache={}
        self._validate_ledger()
        if 'seed' in self.state:
            # Persistent seed wins. Never re-add it, even if a file is still present.
            self.state['seed']=validate_seed(self.state['seed'],timezone)
            if seed is not None and validate_seed(seed,timezone)!=self.state['seed']:
                raise ValueError('Different historical seed: automatic re-import forbidden')
        elif seed is not None:
            self._import_seed(seed,now)
    
    def _validate_ledger(self):
        if not isinstance(self.state,dict) or set(self.state.get('boxes',{}))!=set(BOXES):
            raise ValueError('Invalid ledger box structure')
        if num(self.state.get('price')) is None or not 0<self.state['price']<=5:
            raise ValueError('Invalid ledger price')
        for d in self.state['boxes'].values():
            if d.get('reg') is not None and num(d['reg']) is None:
                raise ValueError('Invalid register baseline')
            for key in ('session','lifetime'):
                check_bucket(d.get(key))
            days=d.get('days')
            if not isinstance(days,dict): raise ValueError('Invalid ledger days')
            for day,b in days.items():
                if date.fromisoformat(day).isoformat()!=day: raise ValueError('Invalid ledger day')
                check_bucket(b)
            if any(sum(b[k] for b in days.values())>d['lifetime'][k]+1e-5 for k in (*SOURCES,'cost')):
                raise ValueError('Day ledger exceeds lifetime')
            if d.get('reg') is None and tsum(d['lifetime'])>EPS:
                raise ValueError('Energy without register baseline')

    def _import_seed(self,seed,now):
        if now is None or not isfinite(now): raise ValueError('Need import timestamp')
        canon=validate_seed(seed,self.tz.key)
        if datetime.fromisoformat(canon['cutoff_utc']).timestamp()>now:
            raise ValueError('Historical cutoff is in the future')
        # Validate BOTH legacy baselines before mutating anything.
        for name in BOXES:
            d=self.state['boxes'][name]; opening=canon['boxes'][name]['register_at_cutoff_kwh']
            if d['reg'] is not None and d['reg']-tsum(d['lifetime']) < opening-EPS:
                raise ValueError(f'{name}: existing ledger overlaps historical register; restore/check backup')
        self.state['seed']=canon
        for i,name in enumerate(BOXES):
            d=self.state['boxes'][name]
            opening=canon['boxes'][name]['register_at_cutoff_kwh']
            d['bridge_kwh']=0.;d['opening_unknown_kwh']=0.
            if d['reg'] is None:
                # The first valid register completes the opening, possibly after OCPP reconnect.
                d['reg']=opening; d['bootstrap_pending']=True
            else:
                baseline=d['reg']-tsum(d['lifetime'])
                d['bootstrap_pending']=False
                self._fill_opening(i,baseline-opening,now)
        self.dirty=True

    def _fill_opening(self,i,gap,now):
        # Only the not-yet-accounted prefix of the separately supplied later report.
        # It is historical assumption, never a current transaction.
        seed=self.state['seed']; name=BOXES[i]; d=self.state['boxes'][name]
        remaining=max(0.,gap)
        for row in seed['bridge']['rows'][name]:
            if remaining<=EPS: break
            if datetime.fromisoformat(row['end']).timestamp()>now: break
            kwh=min(remaining,row['kwh'])
            if kwh>EPS:
                day=self.day(datetime.fromisoformat(row['end']).timestamp())
                self._book(i,{day:((kwh,0.,0.,0.),kwh*INITIAL_PRICE)},None)
                d['bridge_kwh']+=kwh;remaining-=kwh
        # A cent-kWh difference between summed portal sessions and OCPP is normal.
        # Only if all provided rows were consumed, put <=0.02 kWh rounding residue
        # on the last known report day under the same historical grid assumption.
        rows=seed['bridge']['rows'][name]
        if EPS<remaining<=.02000001 and rows and abs(d['bridge_kwh']-sum(r['kwh'] for r in rows))<1e-6 and datetime.fromisoformat(rows[-1]['end']).timestamp()<=now:
            day=self.day(datetime.fromisoformat(rows[-1]['end']).timestamp())
            self._book(i,{day:((remaining,0.,0.,0.),remaining*INITIAL_PRICE)},None)
            d['bridge_kwh']+=remaining;remaining=0.
        if remaining>EPS:
            # No invented date/source for excess beyond the supplied report.
            self._book(i,{self.day(now):((0.,0.,0.,remaining),0.)},None)
            d['opening_unknown_kwh']+=remaining
        self.dirty=True


    def day(self,t): return datetime.fromtimestamp(t,self.tz).date().isoformat()
    def price(self,snap):
        vals=[x for x in snap.prices if x is not None]
        if len(vals)==2 and abs(vals[0]-vals[1])>0.00005:
            self.price_source='conflict'; return self.state['price']
        if vals:
            if self.state['price']!=vals[0] or not self.state['price_confirmed']:
                self.state['price']=vals[0];self.state['price_confirmed']=True;self.dirty=True
            self.price_source='easee'
        else: self.price_source='cached' if self.state['price_confirmed'] else 'initial'
        return self.state['price']

    def _book(self,i,parts_by_day,tx):
        d=self.state['boxes'][BOXES[i]]
        for day,(parts,cost) in parts_by_day.items():
            add(d['days'].setdefault(day,bucket()),parts,cost)
            add(d['lifetime'],parts,cost)
            if tx is not None and tx==d['tx']: add(d['session'],parts,cost)
        # Week/month require at most 31 previous days; retain 65 for diagnostics.
        cutoff=(datetime.fromtimestamp(self.prev.at if self.prev else 0,self.tz).date()-timedelta(days=65)).isoformat() if self.prev else ''
        d['days']={k:v for k,v in d['days'].items() if k>=cutoff}
        cached=self._period_cache.get(i)
        if cached and cached[0][1]==self.revision[i]:
            end=cached[0][0]; today=date.fromisoformat(end)
            week=(today-timedelta(days=today.weekday())).isoformat()
            month=today.replace(day=1).isoformat()
            values=cached[1]
            for day,(parts,cost) in parts_by_day.items():
                if week<=day<=end:add(values[0],parts,cost)
                if month<=day<=end:add(values[1],parts,cost)
                add(values[2],parts,cost)
            self._period_cache[i]=((end,self.revision[i]+1),values)
        self.revision[i]+=1
        self.dirty=True

    def _split_days(self,t0,t1):
        while t0<t1-EPS:
            dt=datetime.fromtimestamp(t0,self.tz)
            tomorrow=(dt.replace(hour=0,minute=0,second=0,microsecond=0)+timedelta(days=1)).timestamp()
            stop=min(t1,tomorrow)
            yield self.day(t0),stop-t0
            t0=stop

    def _allocate_delta(self,i,delta,snap):
        segments=self.pending[i]; d=self.state['boxes'][BOXES[i]]
        weights=defaultdict(bucket); txs=set(self.pending_txs[i]); incomplete=self.lost[i]
        # A charging status may precede its first positive OCPP power update by <=30 s.
        # Retrospective use of a positive reading is limited to the SAME observed transaction.
        def resolve(k,j):
            b=segments[k][2].boxes[j]; p=box_power(b)
            if p is not None and (p<=EPS or segments[k][1]<=segments[k][2].expires[3+j]): return p
            if b.status!='Charging' or not b.tx: return None
            for following in [r[2] for r in segments[k+1:]]+[snap]:
                f=following.boxes[j]
                if following.at-segments[k][0]>START_LOOKBACK or f.tx!=b.tx or f.status!='Charging': break
                v=box_power(f)
                if v is not None: return v
            return None
        for k,(t0,t1,s,price) in enumerate(segments):
            powers=tuple(resolve(k,j) for j in range(2))
            if powers[i] is None:
                incomplete=True;continue
            if powers[i]<=EPS: continue
            values=[value if t1<=s.expires[j] else None for j,value in enumerate((s.grid,s.pv,s.battery))]
            parts=allocation(powers,*values)[i]
            for day,dt in self._split_days(t0,t1):
                e=tuple(p*dt/3600 for p in parts)
                add(weights[day],e,(e[0]+e[2])*price+e[1]*PV_PRICE)
        weight=sum(tsum(b) for b in weights.values())
        # Meter advancement is authoritative. When duration/source data are missing, do not
        # infer time or origin from the grid spike; record all affected energy as unknown.
        tx=next(iter(txs)) if len(txs)==1 and None not in txs else None
        if not txs and not segments:
            # Even without source provenance, a continuous, known transaction
            # can receive unknown energy. Never attach an old tail to a new ID.
            prior=self.prev.boxes[i] if self.prev else None
            b=snap.boxes[i]
            if d['tx'] and prior and prior.tx==b.tx==d['tx']:
                tx=d['tx']
            elif (d['tx'] and prior and prior.tx==d['tx'] and b.tx is None
                    and b.status in FINISHED and b.session is not None
                    and abs(b.session-tsum(d['session'])-delta)<=SESSION_EPS):
                tx=d['tx']
            # No transaction assignment from restart alone.
        if incomplete or weight<=EPS:
            self._book(i,{self.day(snap.at):((0.,0.,0.,delta),0.)},tx)
        else:
            factor=delta/weight
            result={day:(tuple(b[k]*factor for k in SOURCES),b['cost']*factor) for day,b in weights.items()}
            assert abs(sum(sum(v[0]) for v in result.values())-delta)<1e-6
            self._book(i,result,tx)

    def tick(self,snap):
        if not isfinite(snap.at) or (self.prev and snap.at<=self.prev.at): return
        prev=self.prev
        old_price=self.state['price']
        self.price(snap)
        if self.state['started'] is None:
            self.state['started']=snap.at;self.dirty=True
        for i,name in enumerate(BOXES):
            b=snap.boxes[i]; d=self.state['boxes'][name]
            if b.tx and b.tx!=d['tx'] and b.tx not in d.get('old_txs',[]):
                if d['tx']:
                    d['old_txs']=(d.get('old_txs',[])+[d['tx']])[-32:]
                d['tx']=b.tx;d['session']=bucket();self.dirty=True
                prior=prev.boxes[i] if prev else None
                d['session_start']=(snap.at if prior and (prior.tx_idle or prior.tx)
                                    and prior.status in INACTIVE|{'Charging'} else None)
                d['session_end']=None
                d.pop('historical_session_dates',None)
            if prev and d['tx']:
                prior=prev.boxes[i]
                if b.tx_idle and prior.tx==d['tx'] and prior.status in INACTIVE|{'Charging'}:
                    d['session_end']=snap.at;self.dirty=True
                elif b.tx==d['tx'] and d.get('session_end') is not None:
                    d['session_end']=None;self.dirty=True
            if prev is not None:
                dt=snap.at-prev.at
                prior=prev.boxes[i]
                if prior.status=='Charging':
                    if len(self.pending_txs[i])<2:self.pending_txs[i].add(prior.tx)
                    elif prior.tx not in self.pending_txs[i]:self.pending_txs[i].add(None)
                    if dt>MAX_GAP: self.lost[i]=True
                    else: self.pending[i].append((prev.at,snap.at,prev,old_price))
                elif prior.status not in INACTIVE:
                    # An unknown connector interval cannot establish source provenance.
                    # If the identity is also unknown, do not attach it to a later ID.
                    self.pending_txs[i].add(None)
                    self.lost[i]=True
                if prior.status=='Charging' and dt<=MAX_GAP:
                    if len(self.pending[i])>MAX_PENDING:
                        self.pending[i].pop(0);self.lost[i]=True
            elif d['reg'] is not None and b.register!=d['reg']:
                # Restart: never synthesize missing power history.
                self.lost[i]=True
            if b.register is None:
                self.unavailable[i]=True
                continue
            if d.get('bootstrap_pending',False):
                if b.register < d['reg']-EPS:
                    if not d.get('reg_low'):
                        d['reg_low']=True;d['resets']+=1;self.dirty=True
                    continue
                self._fill_opening(i,b.register-d['reg'],snap.at)
                d['reg']=b.register;d['bootstrap_pending']=False;d['reg_low']=False
                self.pending[i]=[];self.pending_txs[i].clear();self.lost[i]=False;self.unavailable[i]=False
                self.dirty=True
                continue
            if d['reg'] is None:
                d['reg']=b.register;self.dirty=True
                self.pending[i]=[];self.pending_txs[i].clear();self.lost[i]=False
            else:
                delta=b.register-d['reg']
                if delta>EPS:
                    if d.get('reg_low',False): self.lost[i]=True
                    self._allocate_delta(i,delta,snap)
                    d['reg']=b.register;d['reg_low']=False;self.dirty=True
                    self.pending[i]=[];self.pending_txs[i].clear();self.lost[i]=False
                elif delta < -EPS:
                    # Retain the high-water mark to reject stale/reordered meter values.
                    if not d.get('reg_low',False):
                        d['resets']+=1;d['reg_low']=True;self.dirty=True
                    self.pending[i]=[];self.pending_txs[i].clear();self.lost[i]=True
                elif d.get('reg_low',False):
                    d['reg_low']=False;self.dirty=True
                    self.pending[i]=[];self.pending_txs[i].clear();self.lost[i]=True
                elif b.status in INACTIVE and not self.pending[i] and not (self.pending_txs[i]-{None}) and self.unavailable[i]:
                    # Recovery with no register advancement and no observed charge.
                    self.pending[i]=[];self.pending_txs[i].clear();self.lost[i]=False
                elif b.status in INACTIVE and not self.pending[i] and not (self.pending_txs[i]-{None}) and prev and prev.boxes[i].status in INACTIVE:
                    self.pending_txs[i].clear();self.lost[i]=False
            self.unavailable[i]=False
        self.prev=snap

    def historical_session(self,i,cloud_kwh):
        """Only an untouched seed and an exact last-day match may supply an estimate.
        The cloud measurement identifies the energy, not its source. Never book it."""
        d=self.state['boxes'][BOXES[i]]; seed=self.state.get('seed')
        b=self.prev.boxes[i] if self.prev else None
        if (not seed or not b or b.status not in FINISHED or b.tx or d['tx']
                or d.get('bootstrap_pending') or d.get('reg_low')
                or d.get('bridge_kwh',0)>EPS or tsum(d['lifetime'])>EPS
                or num(cloud_kwh) is None or cloud_kwh<=EPS or b.register is None):
            return None
        hist=seed['boxes'][BOXES[i]]
        if (d['reg'] is None or abs(d['reg']-hist['register_at_cutoff_kwh'])>SESSION_EPS
                or abs(b.register-d['reg'])>SESSION_EPS or not hist['days']):
            return None
        last=hist['days'][max(hist['days'])]
        if abs(tsum(last)-cloud_kwh)>SESSION_EPS:return None
        return rounded(last)

    def set_historical_session_dates(self,i,register_kwh,session_kwh,start,end):
        # Manual evidence from a portal export; metadata only, no energy mutations.
        if self.historical_session(i,session_kwh) is None:
            raise ValueError('Historical last-session identity not confirmed')
        d=self.state['boxes'][BOXES[i]]
        if num(register_kwh) is None or abs(d['reg']-register_kwh)>SESSION_EPS:
            raise ValueError('Register no longer matches')
        begin,finish=(datetime.fromisoformat(x) for x in (start,end))
        if begin.tzinfo is None or finish.tzinfo is None:
            raise ValueError('Explicit time zone required')
        last_day=max(self.state['seed']['boxes'][BOXES[i]]['days'])
        cutoff=datetime.fromisoformat(self.state['seed']['cutoff_utc'])
        if not begin<finish<=cutoff or finish.astimezone(self.tz).date().isoformat()!=last_day:
            raise ValueError('Dates do not match historical last day/cutoff')
        dates={'start':begin.timestamp(),'end':finish.timestamp(),'kwh':session_kwh,'register':register_kwh}
        if d.get('historical_session_dates')==dates:return False
        d['historical_session_dates']=dates;self.dirty=True
        return True

    def reconcile_last_session_grid(self,i,b,expected_tx,register_kwh,session_kwh,day,price):
        """Explicit, guarded repair of the sole post-import session's unassigned delta.
        A caller must independently verify the source and tariff for the given day.
        Moves existing unknown energy, never increases register totals or edits seed."""
        d=self.state['boxes'][BOXES[i]];seed=self.state.get('seed')
        same=lambda a,z: a is not None and z is not None and abs(a-z)<=SESSION_EPS
        if (not seed or not txid(expected_tx) or d['tx']!=expected_tx
                or b.status not in FINISHED or (b.tx and b.tx!=expected_tx)
                or d.get('bootstrap_pending') or d.get('reg_low')
                or not same(d['reg'],register_kwh) or not same(b.register,register_kwh)
                or not same(b.session,session_kwh) or not tariff(price,'EUR')
                or num(session_kwh) is None or session_kwh<=EPS):
            raise ValueError('Session/register/status/price no longer matches verified evidence')
        if date.fromisoformat(day).isoformat()!=day:raise ValueError('Invalid day')
        opening=seed['boxes'][BOXES[i]]['register_at_cutoff_kwh']+d.get('bridge_kwh',0)
        if (d.get('opening_unknown_kwh',0)>EPS or not same(register_kwh-opening,session_kwh)
                or not same(tsum(d['lifetime'])-d.get('bridge_kwh',0),session_kwh)):
            raise ValueError('Repair requires the sole post-import session')
        gap=session_kwh-tsum(d['session'])
        if abs(gap)<=SESSION_EPS:return False  # idempotent
        target=d['days'].get(day)
        if (gap<=0 or not target or d['session']['unknown']>EPS
                or not same(d['lifetime']['unknown'],gap)
                or not same(target['unknown'],gap)):
            raise ValueError('Unassigned delta or day is not unique')
        amount=d['lifetime']['unknown']
        if abs(target['unknown']-amount)>EPS:raise ValueError('Day and lifetime unknown differ')
        for bucket_ in (target,d['lifetime']):
            bucket_['unknown']=0.;bucket_['grid']+=amount;bucket_['cost']+=amount*price
        add(d['session'],(amount,0.,0.,0.),amount*price)
        self.revision[i]+=1;self._period_cache.pop(i,None);self.dirty=True
        return True

    def _periods(self,i,today):
        name=BOXES[i]; d=self.state['boxes'][name]
        dates=((today-timedelta(days=today.weekday())).isoformat(),today.replace(day=1).isoformat())
        end=today.isoformat()
        def roll(days,start):
            a=bucket()
            for day,b in days.items():
                if start<=day<=end: add(a,tuple(b[k] for k in SOURCES),b['cost'])
            return a
        seed=self.state.get('seed')
        key=(name,end)
        # Recompute static history only on the calendar day change, never per sample.
        if key not in self._history_cache:
            self._history_cache={k:v for k,v in self._history_cache.items() if k[1]==end}
            historical_days=seed['boxes'][name]['days'] if seed else {}
            self._history_cache[key]=tuple(roll(historical_days,start) for start in dates)
        cachekey=(end,self.revision[i])
        if self._period_cache.get(i,(None,None))[0]!=cachekey:
            hist=self._history_cache[key]
            result=[]
            for j,start in enumerate(dates):
                a=roll(d['days'],start)
                add(a,tuple(hist[j][k] for k in SOURCES),hist[j]['cost'])
                result.append(a)
            life=deepcopy(d['lifetime'])
            if seed:
                b=seed['boxes'][name]['lifetime'];add(life,tuple(b[k] for k in SOURCES),b['cost'])
            self._period_cache[i]=(cachekey,(*result,life))
        return tuple(rounded(a) for a in self._period_cache[i][1])

    def view(self,i):
        s=self.prev; name=BOXES[i]; d=self.state['boxes'][name]
        if s is None: return {}
        today=datetime.fromtimestamp(s.at,self.tz).date()
        week,month,life=self._periods(i,today)
        powers=tuple(box_power(b) for b in s.boxes)
        parts=(0.,)*4 if powers[i]==0 else allocation(powers,s.grid,s.pv,s.battery)[i]
        seed=self.state.get('seed')
        return {'energy_mode':'ledger_v2','live_status':s.boxes[i].status,'live_tx':s.boxes[i].tx,
                'live_kw':None if parts is None else [round(v,4) for v in parts],
                'live_at':s.at if s.boxes[i].status=='Charging' else None,
                'house_grid_kw':None if s.grid is None or s.boxes[i].status!='Charging' else round(s.grid,3),
                'grid_source':s.grid_source if s.boxes[i].status=='Charging' else 'idle','price_eur_kwh':round(self.state['price'],4),
                'price_source':self.price_source,'started':self.state['started'],
                'session_tx':d['tx'],'session_start':d.get('session_start'),'session_end':d.get('session_end'),
                'session':rounded(d['session']),'week':week,
                'month':month,'lifetime':life,'register_resets':d['resets'],'register_anomaly':d.get('reg_low',False),
                'historical_seed_id':seed['seed_id'] if seed else None,
                'historical_cutoff':seed['cutoff_utc'] if seed else None,
                'historical_estimated_kwh':round(seed['boxes'][name]['register_at_cutoff_kwh']+d.get('bridge_kwh',0.),4) if seed else 0.,
                'bridge_kwh':round(d.get('bridge_kwh',0.),4),
                'opening_unknown_kwh':round(d.get('opening_unknown_kwh',0.),4),
                'bootstrap_pending':d.get('bootstrap_pending',False),
                'register_kwh':d['reg']}
