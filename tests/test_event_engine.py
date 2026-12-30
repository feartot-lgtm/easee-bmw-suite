"""Historical migration, event gaps, and reconciliation tests."""
import json,sys,unittest,random,csv
from pathlib import Path
from datetime import datetime
from copy import deepcopy
ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT/'custom_components/easee_bmw_suite'))
from energy_engine import *
T=datetime.fromisoformat('2020-12-29T22:00:00+01:00').timestamp()
from synthetic_seed import make_seed
SEED=make_seed()
def b(reg,st='Available',tx=None,p=0):return Box(st,p,reg,tx)
def s(t,a=None,z=None,g=8,pv=0,bat=0,expires=(float('inf'),)*5):
    return Snapshot(T+t,(a or b(120.00),z or b(40.00)),g,pv,bat,'shelly',(.3663,.3663),expires)
def new(seed=SEED,stored=None):return Engine('Europe/Berlin',stored,seed,T)
def total(e,i,period='lifetime'):return tsum(e.view(i)[period])
class Historic(unittest.TestCase):
    def assertReg(self,e,i,reg):self.assertAlmostEqual(total(e,i),reg,6)
    def test_seed_exact(self):
        e=new();e.tick(s(0,b(100.00),b(40.00)))
        self.assertReg(e,0,100.00);self.assertReg(e,1,40.00)
        self.assertAlmostEqual(e.view(0)['lifetime']['pv'],30.00)
        self.assertEqual(e.view(0)['lifetime']['unknown'],0)
        self.assertEqual(e.view(0)['session']['grid'],0)
        self.assertAlmostEqual(total(e,0,'month'),40.00)
        self.assertAlmostEqual(total(e,1,'month'),30.00)
        self.assertEqual(total(e,0,'week'),0)
    def test_bridge_once_fresh(self):
        e=new();e.tick(s(0));self.assertReg(e,0,120.00);self.assertReg(e,1,40.00)
        self.assertAlmostEqual(e.view(0)['bridge_kwh'],20.00)
        self.assertEqual(e.view(0)['lifetime']['unknown'],0)
        self.assertAlmostEqual(total(e,0,'month'),60.00)
        self.assertAlmostEqual(total(e,0,'week'),16.01)
        f=Engine(stored=e.state);f.tick(s(3600));self.assertReg(f,0,120.00)
        self.assertEqual(f.view(0)['historical_seed_id'],SEED['seed_id'])
        self.assertEqual(f.view(0)['session']['grid'],0)
        self.assertAlmostEqual(f.view(0)['bridge_kwh'],20.00)
        # Passing the same file explicitly is also idempotent.
        g=new(stored=f.state);g.tick(s(7200));self.assertReg(g,0,120.00)
    def test_bridge_gap_beyond_report_unknown(self):
        e=new();e.tick(s(0,b(121.38)))
        self.assertReg(e,0,121.38);self.assertAlmostEqual(e.view(0)['bridge_kwh'],19.99)
        self.assertAlmostEqual(e.view(0)['opening_unknown_kwh'],1.39)
    def test_legacy_migration_preserves_sources_and_session(self):
        old=Engine();old.tick(s(0,b(110,'Charging','9',7)))
        old.tick(s(30,b(110.06,'Charging','9',7),g=0,pv=9))
        # interval before update used grid (8), retain that actual booked attribution
        before=deepcopy(old.state); e=new(stored=before);e.tick(s(40,b(110.06,'Charging','9',7)))
        self.assertReg(e,0,110.06);self.assertAlmostEqual(e.view(0)['bridge_kwh'],10.00)
        self.assertEqual(e.state['boxes']['oben']['session'],before['boxes']['oben']['session'])
        self.assertEqual(e.view(0)['historical_estimated_kwh'],110)
        self.assertAlmostEqual(e.view(0)['lifetime']['grid'],50.00+10.00+.06)
        self.assertReg(e,1,40.00)
        self.assertEqual(before,old.state)
    def test_legacy_overlap_refusal(self):
        old=Engine();old.tick(s(0,b(99)))
        copy=deepcopy(old.state)
        with self.assertRaises(ValueError):new(stored=old.state)
        self.assertEqual(old.state,copy)
    def test_seed_invalid_refusal(self):
        for change in ('sum','negative','unknown','future','bridge','id','unit'):
            seed=deepcopy(SEED)
            if change=='sum':seed['boxes']['oben']['lifetime']['pv']+=1
            if change=='negative':seed['boxes']['oben']['days']['2020-08-03']['grid']=-1
            if change=='unknown':seed['boxes']['oben']['lifetime']['unknown']=1
            if change=='future':seed['boxes']['oben']['days']['2021-01-01']=bucket()
            if change=='bridge':seed['bridge']['rows']['oben'][0]['kwh']=-1
            if change=='id':seed['seed_id']=''
            if change=='unit':seed['energy_unit']='Wh'
            with self.subTest(change=change):
                with self.assertRaises((ValueError,TypeError)):new(seed)
    def test_bootstrap_unavailable_then_valid(self):
        e=new();e.tick(s(0,b(None,'unavailable'),b(None,'unavailable')))
        self.assertTrue(e.view(0)['bootstrap_pending']);self.assertReg(e,0,100.00)
        f=Engine(stored=e.state);f.tick(s(60,b(90,'Available'),b(40.00)))
        self.assertTrue(f.view(0)['register_anomaly']);self.assertTrue(f.view(0)['bootstrap_pending'])
        f.tick(s(120));self.assertReg(f,0,120.00);self.assertFalse(f.view(0)['bootstrap_pending'])
    def test_calendar_without_sampling(self):
        e=new();e.tick(s(0));self.assertGreater(total(e,0,'month'),0)
        jan=datetime.fromisoformat('2021-01-01T00:00:00+01:00').timestamp()
        e.tick(s(jan-T));self.assertEqual(total(e,0,'month'),0);self.assertReg(e,0,120.00)
        mon=datetime.fromisoformat('2021-01-04T00:00:00+01:00').timestamp()
        e.tick(s(mon-T));self.assertEqual(total(e,0,'week'),0);self.assertReg(e,0,120.00)
    def test_duplicate_register_never_double_seed(self):
        e=new();e.tick(s(0));e.tick(s(1));e.tick(s(2));self.assertReg(e,0,120.00)
        e.tick(s(3,b(119.88)));self.assertReg(e,0,120.00)
        e.tick(s(4));self.assertReg(e,0,120.00)
        e.tick(s(5,b(120.02)));self.assertReg(e,0,120.02)
    def test_long_idle_then_valid_charge(self):
        e=new();e.tick(s(0));e.tick(s(86400,b(120.00,'Charging','55',7)))
        e.tick(s(86430,b(120.06,'Charging','55',7)))
        self.assertReg(e,0,120.06);self.assertAlmostEqual(e.view(0)['session']['grid'],.06)
        self.assertEqual(e.view(0)['session']['unknown'],0)
    def test_long_pause_tail_and_resume(self):
        e=new();e.tick(s(0));e.tick(s(100,b(120.00,'Charging','8',7)))
        e.tick(s(130,b(120.00,'SuspendedEV','8',7))) # register lags stop
        e.tick(s(150,b(120.06,'SuspendedEV','8',7)))
        self.assertAlmostEqual(e.view(0)['session']['grid'],.06)
        e.tick(s(7200,b(120.06,'SuspendedEV','8',7)))
        e.tick(s(7205,b(120.06,'Charging','8',7)));e.tick(s(7235,b(120.12,'Charging','8',7)))
        self.assertAlmostEqual(e.view(0)['session']['grid'],.12)
        self.assertReg(e,0,120.12)
    def test_late_old_tx_after_new(self):
        e=new();e.tick(s(0));e.tick(s(1,b(120.00,'Charging','8',7)))
        e.tick(s(31,b(120.00,'Available','8')));e.tick(s(32,b(120.00,'Preparing','9')))
        e.tick(s(33,b(120.06,'Preparing','9'))) # old tail
        self.assertEqual(e.view(0)['session_tx'],'9');self.assertEqual(tsum(e.view(0)['session']),0)
        e.tick(s(34,b(120.06,'Charging','9',7)));e.tick(s(64,b(120.12,'Charging','9',7)))
        self.assertAlmostEqual(e.view(0)['session']['grid'],.06)
        self.assertReg(e,0,120.12)
    def test_expired_sources_do_not_become_pv(self):
        e=new();e.tick(s(0));e.tick(s(1,b(120.00,'Charging','8',7),g=0,pv=9,expires=(T+10,T+10,T+10,T+100,T+100)))
        e.tick(s(31,b(120.06,'Charging','8',7),g=0,pv=9))
        self.assertAlmostEqual(e.view(0)['session']['unknown'],.06)
        self.assertReg(e,0,120.06)
    def test_incremental_period_cache_matches_full_rollup(self):
        e=new();e.tick(s(0));r=random.Random(44);reg=120.00
        for n in range(1,1000):
            reg+=r.choice((0.,.01,.02,.03));e.tick(s(n*30,b(reg,'Charging','8',7),g=r.uniform(-3,9),pv=7,bat=1))
            i=0; d=e.state['boxes']['oben']; today=datetime.fromtimestamp(T+n*30,e.tz).date()
            start=(today-timedelta(days=today.weekday())).isoformat()
            ref=sum(tsum(v) for days in (d['days'],e.state['seed']['boxes']['oben']['days']) for day,v in days.items() if start<=day<=today.isoformat())
            self.assertAlmostEqual(total(e,i,'week'),ref,6);self.assertReg(e,i,reg)
    def test_replay_synthetic_registers(self):
        e=new(); e.tick(s(0))
        for i in range(1,101):
            e.tick(s(i*30,b(120+i*0.02,'Charging','9',7)))
        self.assertReg(e,0,122)
        self.assertReg(e,1,40)
if __name__=='__main__':unittest.main(verbosity=2)
