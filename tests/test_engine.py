import sys, unittest, csv, random
from pathlib import Path
from datetime import datetime
from copy import deepcopy
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'custom_components/easee_bmw_suite'))
from energy_engine import *
T=datetime.fromisoformat('2026-12-29T12:00:00+01:00').timestamp()
def idle(reg=100,tx=None,status='Available'): return Box(status,0,reg,tx)
def charge(reg=100,tx='123',p=7.2,status='Charging'): return Box(status,p,reg,tx)
def snap(t, a=idle(),b=idle(200),grid=8,pv=0,batt=0,prices=(.3663,.3663)):
    return Snapshot(T+t,(a,b),grid,pv,batt,'shelly',prices)
def accumulate(e,start,end,a,b=idle(200),**kw):
    for t in range(start,end+1,5): e.tick(snap(t,a,b,**kw))
class Tests(unittest.TestCase):
    def sums(self,e,i,expected): self.assertAlmostEqual(tsum(e.view(i)['lifetime']),expected,7)
    def test_grid(self): self.assertEqual(allocation((7,0),9,0,0)[0],(7,0,0,0))
    def test_pv(self): self.assertEqual(allocation((7,0),-2,10,0)[0],(0,7,0,0))
    def test_mixed(self): self.assertEqual(allocation((7,0),3,3,2)[0],(3,2,2,0))
    def test_battery_charge(self): self.assertEqual(allocation((7,0),2,8,-2)[0],(2,5,0,0))
    def test_export_battery(self): self.assertEqual(allocation((7,0),-2,6,3)[0],(0,6,1,0))
    def test_missing_grid(self): self.assertEqual(allocation((7,0),None,10,0)[0],(0,0,0,7))
    def test_missing_battery(self): self.assertEqual(allocation((7,0),2,8,None)[0],(2,0,0,5))
    def test_missing_pv(self): self.assertEqual(allocation((7,0),2,None,3)[0],(2,0,3,2))
    def test_invalid_nan(self): self.assertEqual(allocation((7,0),float('nan'),0,0)[0],(0,0,0,7))
    def test_pv_cap(self): self.assertEqual(allocation((7,0),2,1,0)[0],(2,1,0,4))
    def test_other_unknown(self): self.assertEqual(allocation((7,None),2,6,0),((0,0,0,7),None))
    def test_simultaneous(self):
        a,b=allocation((6,3),3,9,3)
        self.assertEqual(a,(2,2,2,0));self.assertEqual(b,(1,1,1,0))
    def test_random_invariants(self):
        r=random.Random(46)
        for _ in range(10000):
            X,Y,G,P,B=(r.uniform(0,22),r.uniform(0,22),r.uniform(-30,30),r.uniform(0,30),r.uniform(-10,10))
            a,b=allocation((X,Y),G,P,B)
            self.assertAlmostEqual(sum(a),X);self.assertAlmostEqual(sum(b),Y)
            self.assertAlmostEqual(a[0]+b[0],min(X+Y,max(0,G)))
            self.assertTrue(all(x>=0 for x in a+b))
    def test_unpack_units(self):
        self.assertEqual(fresh_power(-3500,'W',1,signed=True),-3.5)
        self.assertIsNone(fresh_power(5,'kW',46));self.assertIsNone(fresh_power(5,'A',0))
        self.assertEqual(energy('120000','Wh'),120.00);self.assertIsNone(energy('unknown','kWh'))
        self.assertEqual(tariff('.3663','EUR'),.3663);self.assertIsNone(tariff('NaN','EUR'));self.assertIsNone(tariff(.4,'USD'))
    def test_meter_authoritative(self):
        e=Engine();accumulate(e,0,25,charge(),grid=3,pv=3,batt=2)
        e.tick(snap(30,charge(100.06),grid=3,pv=3,batt=2))
        self.sums(e,0,.06);a=e.view(0)['session'];self.assertAlmostEqual(a['grid'],.025);self.assertAlmostEqual(a['battery'],.06*2/7.2)
        self.assertAlmostEqual(a['cost'],(a['grid']+a['battery'])*.3663+a['pv']*.07,7)
    def test_pause_resume(self):
        e=Engine();accumulate(e,0,25,charge());e.tick(snap(30,charge(100.06,status='SuspendedEV')))
        accumulate(e,35,90,charge(100.06,status='SuspendedEV'));self.sums(e,0,.06)
        accumulate(e,95,120,charge(100.06));e.tick(snap(125,charge(100.12)));self.sums(e,0,.12)
    def test_delayed_meter_start(self):
        e=Engine();accumulate(e,0,25,charge(p=0));e.tick(snap(30,charge(100.06)));self.sums(e,0,.06);self.assertAlmostEqual(e.view(0)['session']['grid'],.06)
    def test_delayed_tx_no_fabrication(self):
        e=Engine();accumulate(e,0,25,charge(tx=None,p=0));e.tick(snap(30,charge(100.06)));self.sums(e,0,.06);self.assertAlmostEqual(e.view(0)['lifetime']['unknown'],.06)
    def test_cloud_outage_cached_price(self):
        e=Engine();accumulate(e,0,25,charge(),prices=(.4,.4));e.tick(snap(30,charge(100.06),prices=(None,None)))
        self.assertEqual(e.view(0)['price_source'],'cached');self.assertAlmostEqual(e.view(0)['session']['cost'],.024)
    def test_price_change(self):
        e=Engine();accumulate(e,0,10,charge(),prices=(.3,.3));accumulate(e,15,25,charge(),prices=(.5,.5));e.tick(snap(30,charge(100.06),prices=(.5,.5)))
        self.assertAlmostEqual(e.view(0)['session']['cost'],.024)
    def test_conflict(self):
        e=Engine();e.tick(snap(0,prices=(.4,.4)));e.tick(snap(5,prices=(.5,.6)));self.assertEqual(e.view(0)['price_eur_kwh'],.4);self.assertEqual(e.view(0)['price_source'],'conflict')
    def test_restart_unknown(self):
        e=Engine();accumulate(e,0,25,charge());e.tick(snap(30,charge(100.06)))
        f=Engine(stored=e.state);f.tick(snap(60,charge(100.12)));self.sums(f,0,.12);self.assertAlmostEqual(f.view(0)['lifetime']['unknown'],.06)
    def test_restart_equal(self):
        e=Engine();e.tick(snap(0));f=Engine(stored=e.state);f.tick(snap(60));self.sums(f,0,0)
    def test_duplicate_and_out_of_order(self):
        e=Engine();accumulate(e,0,25,charge());e.tick(snap(30,charge(100.06)));e.tick(snap(30,charge(100.10)));e.tick(snap(29,charge(100.1)));self.sums(e,0,.06)
    def test_stale_low_register(self):
        e=Engine();accumulate(e,0,25,charge());e.tick(snap(30,charge(100.06)));e.tick(snap(35,charge(100.0)));e.tick(snap(40,charge(100.06)));self.sums(e,0,.06)
        e.tick(snap(45,charge(100.12)));self.sums(e,0,.12);self.assertEqual(e.view(0)['register_resets'],1)
    def test_gap(self):
        e=Engine();e.tick(snap(0,charge()));e.tick(snap(60,charge(100.12)));self.sums(e,0,.12);self.assertAlmostEqual(e.view(0)['lifetime']['unknown'],.12)
    def test_missing_register(self):
        e=Engine();e.tick(snap(0,charge()));accumulate(e,5,25,charge(None));e.tick(snap(30,charge(100.06)));self.sums(e,0,.06)
    def test_initial_session_not_backfilled(self):
        e=Engine();e.tick(snap(0,Box('SuspendedEV',0,120.00,'123456',2.50)));self.sums(e,0,0);self.assertEqual(tsum(e.view(0)['session']),0)
    def test_transfer_both_directions(self):
        for i in [0,1]:
            e=Engine();rs=[100,200];b=[idle(rs[0]),idle(rs[1])];b[i]=charge(rs[i],tx='1');accumulate(e,0,25,*b);rs[i]+=.06;b[i]=idle(rs[i],'1');e.tick(snap(30,*b))
            j=1-i;b[j]=charge(rs[j],tx='2');accumulate(e,35,60,*b);rs[j]+=.06;b[j]=idle(rs[j],'2');e.tick(snap(65,*b));self.sums(e,0,.06);self.sums(e,1,.06)
    def test_late_old_tx(self):
        e=Engine();accumulate(e,0,25,charge());e.tick(snap(30,charge(100.06)));e.tick(snap(35,charge(100.06,'456')));e.tick(snap(40,charge(100.06,'123')));self.assertEqual(e.view(0)['session_tx'],'456');self.assertEqual(tsum(e.view(0)['session']),0)
    def test_period_boundary(self):
        global T
        orig=T;T=datetime.fromisoformat('2027-01-31T23:59:45+01:00').timestamp()
        try:
            e=Engine();accumulate(e,0,25,charge());e.tick(snap(30,charge(100.06)));self.sums(e,0,.06);self.assertAlmostEqual(tsum(e.view(0)['week']),.03);self.assertAlmostEqual(tsum(e.view(0)['month']),.03)
        finally:T=orig
    def test_real_register_replay(self):
        p=Path(__file__).resolve().parents[2]/'upload/history_neu.csv'
        if not p.exists():self.skipTest('Original HA CSV nicht im Archiv (private Messdaten)')
        with p.open() as f: rows=sorted((r for r in csv.DictReader(f) if r['entity_id'].endswith('energy_active_import_register')),key=lambda r:r['last_changed'])
        a=[None,None];e=Engine()
        for r in rows:
            a[0 if '.oben_' in r['entity_id'] else 1]=num(r['state']);t=datetime.fromisoformat(r['last_changed']).timestamp()
            e.tick(Snapshot(t,(Box('unknown',None,a[0],None),Box('unknown',None,a[1],None)),None,None,None))
        self.sums(e,0,29.7);self.sums(e,1,0);self.assertAlmostEqual(e.view(0)['lifetime']['unknown'],29.7)
if __name__=='__main__':unittest.main(verbosity=2)
