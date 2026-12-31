"""Regression cases for V5.0.2. All identities and energy readings invented."""
import sys,unittest
from datetime import datetime
from pathlib import Path
from copy import deepcopy
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'custom_components/easee_bmw_suite'))
from energy_engine import *
from synthetic_seed import make_seed
T=datetime.fromisoformat('2020-12-29T22:00:00+01:00').timestamp()
DAY='2020-12-29'
def snap(t,reg=120,tx=None,status='Available',power=0,session=None,grid=8):
    return Snapshot(T+t,(Box(status,power,reg,tx,session,tx is None and status in FINISHED),Box('Unavailable',0,40,None)),grid,0,0,'shelly',(.4,.4))
def imported():
    e=Engine(seed=make_seed(),now=T);e.tick(snap(0));return e
class SessionTests(unittest.TestCase):
    def test_gap_known_tx_unknown_still_session(self):
        e=imported();e.tick(snap(1,tx='9',status='Charging',power=7))
        e.tick(snap(65,120.1,'9','Charging',7))
        self.assertAlmostEqual(e.view(0)['session']['unknown'],.1)
        self.assertAlmostEqual(e.view(0)['lifetime']['unknown'],.1)
    def test_missing_power_then_stop_and_clear_tx(self):
        e=imported();e.tick(snap(1,tx='9',status='Charging',power=None))
        e.tick(snap(31,tx=None,status='Unavailable',session=.06))
        e.tick(snap(35,120.06,session=.06))
        self.assertAlmostEqual(e.view(0)['session']['unknown'],.06)
        self.assertAlmostEqual(tsum(e.view(0)['lifetime']),120.06)
    def test_known_tx_then_missing_tx_ambiguous(self):
        e=imported();e.tick(snap(1,tx='9',status='Charging',power=7))
        e.tick(snap(10,status='Charging',power=7))
        e.tick(snap(20,120.06,'9','Charging',7))
        self.assertEqual(tsum(e.view(0)['session']),0)
        self.assertAlmostEqual(tsum(e.view(0)['lifetime']),120.06)
    def test_lost_old_tx_not_new_session(self):
        e=imported();e.tick(snap(1,tx='9',status='Charging',power=7))
        e.tick(snap(65,tx=None,status='Unavailable'))
        e.tick(snap(66,tx='10',status='Preparing'))
        e.tick(snap(67,120.1,'10','Preparing'))
        self.assertEqual(tsum(e.view(0)['session']),0)
        self.assertAlmostEqual(e.view(0)['lifetime']['unknown'],.1)
    def test_no_active_samples_tail_matching_meter(self):
        e=imported();e.tick(snap(1,tx='9',status='Charging',power=7))
        e.tick(snap(31,120.06,'9','Finishing',0,.06))
        e.tick(snap(35,120.08,None,'Available',0,.08))
        self.assertAlmostEqual(e.view(0)['session']['grid'],.06)
        self.assertAlmostEqual(e.view(0)['session']['unknown'],.02)
    def test_no_active_samples_tail_mismatching_meter(self):
        e=imported();e.tick(snap(1,tx='9',status='Charging',power=7))
        e.tick(snap(31,120.06,'9','Finishing',0,.06))
        e.tick(snap(35,120.08,None,'Available',0,.9))
        self.assertAlmostEqual(tsum(e.view(0)['session']),.06)
        self.assertAlmostEqual(tsum(e.view(0)['lifetime']),120.08)
    def test_restart_unknown_doesnt_invent_tx(self):
        e=imported();e.tick(snap(1,tx='9',status='Charging',power=7))
        f=Engine(stored=e.state);f.tick(snap(120,120.1,None,'Unavailable',0,.1))
        self.assertEqual(tsum(f.view(0)['session']),0)
        self.assertAlmostEqual(f.view(0)['lifetime']['unknown'],.1)
    def test_idle_unchanged_sources_no_repair(self):
        e=imported();e.tick(snap(1));e.dirty=False
        for t in range(2,200):
            e.tick(snap(t))
        self.assertFalse(e.dirty)
    def test_historical_last_session_exact_match_only(self):
        e=imported()
        a=e.historical_session(1,30)
        self.assertEqual(a['grid'],30)
        before=deepcopy(e.state)
        self.assertIsNone(e.historical_session(1,29.99))
        self.assertIsNone(e.historical_session(0,40)) # bridge
        self.assertEqual(e.state,before)
        e.tick(Snapshot(T+1,(Box('Available',0,120,None),Box('Charging',7,40,'1')),8,0,0))
        self.assertIsNone(e.historical_session(1,30))
        e.tick(Snapshot(T+31,(Box('Available',0,120,None),Box('Available',0,40.06,None)),8,0,0))
        self.assertIsNone(e.historical_session(1,30))
    def test_session_time_persisted_and_resumed(self):
        e=imported();e.tick(snap(1,tx='9',status='Charging',power=7))
        self.assertEqual(e.view(0)['session_start'],T+1)
        e.tick(snap(31,120.06,'9','Finishing',0,.06))
        e.tick(snap(32,120.06,None,'Available',0,.06))
        self.assertEqual(e.view(0)['session_end'],T+32)
        f=Engine(stored=e.state);f.tick(snap(100,120.06,None,'Available',0,.06))
        self.assertEqual(f.view(0)['session_start'],T+1);self.assertEqual(f.view(0)['session_end'],T+32)
        f.tick(snap(101,120.06,'9','Charging',7))
        self.assertIsNone(f.view(0)['session_end']);self.assertEqual(f.view(0)['session_start'],T+1)
        f.tick(snap(102,120.06,'10','Charging',7))
        self.assertEqual(f.view(0)['session_start'],T+102);self.assertIsNone(f.view(0)['session_end'])
    def test_timestamp_unknown_and_restart_no_guess(self):
        e=imported();e.tick(snap(1,status='unknown'))
        e.tick(snap(2,tx='9',status='Charging',power=7))
        self.assertIsNone(e.view(0)['session_start'])
        e.tick(snap(3,status='unknown'))
        e.tick(snap(4,status='Available'))
        self.assertIsNone(e.view(0)['session_end'])
        f=Engine(stored=e.state);f.tick(snap(100,tx='10',status='Charging',power=7))
        self.assertIsNone(f.view(0)['session_start'])
    def test_historical_dates_idempotent_and_no_rebooking(self):
        e=imported();before=e.view(1)
        args=(1,40,30,'2020-12-26T23:10:00+01:00','2020-12-27T15:23:00+01:00')
        self.assertTrue(e.set_historical_session_dates(*args))
        self.assertFalse(e.set_historical_session_dates(*args))
        self.assertEqual(e.view(1),before)
        f=Engine(stored=e.state);f.tick(snap(100))
        self.assertEqual(f.state['boxes']['unten']['historical_session_dates'],e.state['boxes']['unten']['historical_session_dates'])
        for bad in [(1,41,*args[2:]), (1,40,31,*args[3:]), (1,40,30,'2020-12-26T23:10:00',args[4]), (1,40,30,args[3],'2020-12-28T15:23:00+01:00'),(1,40,float('nan'),*args[3:])]:
            before=deepcopy(f.state)
            with self.assertRaises((ValueError,TypeError)):f.set_historical_session_dates(*bad)
            self.assertEqual(f.state,before)
    def damaged_legacy(self):
        # Reproduce old ledger: one tracked session, some energy only in unknown
        # lifetime/day, not the session. No private energy data are embedded.
        e=imported();e.tick(snap(1,tx='9',status='Charging',power=7))
        e.tick(snap(31,120.06,'9','Finishing',0,.06))
        e.tick(snap(32,120.06,None,'Available',0,.06))
        e.tick(snap(40,120.08,None,'Available',0,.08))
        self.assertAlmostEqual(tsum(e.view(0)['session']),.06)
        return e
    def repair(self,e,**kw):
        args=dict(expected_tx='9',register_kwh=120.08,session_kwh=.08,day=DAY,price=.4)
        args.update(kw)
        return e.reconcile_last_session_grid(0,e.prev.boxes[0],**args)
    def test_verified_repair_once_no_double_book(self):
        e=self.damaged_legacy()
        before=e.view(0);other=deepcopy(e.state['boxes']['unten']);seed=deepcopy(e.state['seed'])
        self.assertTrue(self.repair(e))
        after=e.view(0)
        for period in ('week','month','lifetime'):
            self.assertAlmostEqual(tsum(before[period]),tsum(after[period]))
            self.assertAlmostEqual(after[period]['grid']-before[period]['grid'],.02)
            self.assertAlmostEqual(after[period]['cost']-before[period]['cost'],.008)
        self.assertAlmostEqual(after['session']['grid'],.08)
        self.assertEqual(after['session']['unknown'],0)
        self.assertEqual(e.state['seed'],seed);self.assertEqual(e.state['boxes']['unten'],other)
        self.assertFalse(self.repair(e))
        f=Engine(stored=e.state);f.tick(snap(100,120.08,None,'Unavailable',0,.08))
        self.assertFalse(self.repair(f));self.assertEqual(f.view(0)['lifetime'],after['lifetime'])
    def test_repair_rejects_mismatch_and_preserves_everything(self):
        for bad in (dict(expected_tx='10'),dict(register_kwh=120.09),dict(session_kwh=.09),
                    dict(day='2020-12-28'),dict(price=float('nan')),dict(price=-.4)):
            e=self.damaged_legacy();before=deepcopy(e.state)
            with self.subTest(bad=bad), self.assertRaises(ValueError):self.repair(e,**bad)
            self.assertEqual(e.state,before)
        e=self.damaged_legacy();e.tick(snap(41,120.08,'10','Charging',7,0))
        before=deepcopy(e.state)
        with self.assertRaises(ValueError):self.repair(e)
        self.assertEqual(e.state,before)
    def test_repair_refuses_multiple_post_import_sessions(self):
        e=self.damaged_legacy();e.tick(snap(42,120.08,'10','Charging',7))
        e.tick(snap(72,120.14,'10','Finishing',0,.06))
        e.tick(snap(73,120.14,None,'Available',0,.06))
        e.tick(snap(74,120.16,None,'Available',0,.08))
        before=deepcopy(e.state)
        with self.assertRaises(ValueError):self.repair(e,expected_tx='10',register_kwh=120.16)
        self.assertEqual(e.state,before)
