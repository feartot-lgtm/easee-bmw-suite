"""Migration verification: copy, idempotency, invalid seed, no legacy mutation."""
import sys,types,unittest,json
from pathlib import Path
from copy import deepcopy
from datetime import datetime
root=Path(__file__).resolve().parents[1]
pkg=types.ModuleType("easee_bmw_suite");pkg.__path__=[str(root/"custom_components"/"easee_bmw_suite")];sys.modules["easee_bmw_suite"]=pkg
from easee_bmw_suite.migration import import_ledger
from easee_bmw_suite.energy_engine import Engine,Snapshot,Box,tsum
class Store:
    def __init__(self,data=None):self.data=deepcopy(data);self.writes=0
    async def async_load(self):return deepcopy(self.data)
    async def async_save(self,data):self.data=deepcopy(data);self.writes+=1
def legacy():
    from synthetic_seed import make_seed
    seed=make_seed()
    t=datetime.fromisoformat('2020-12-29T22:00:00+01:00').timestamp()
    e=Engine("Europe/Berlin",None,seed,t)
    e.tick(Snapshot(t,(Box("Available",0,120.00,None),Box("Available",0,40.00,None)),.4,0,0,"shelly",(.3663,.3663)))
    return e.state
class Migration(unittest.IsolatedAsyncioTestCase):
    async def test_copy_and_repeat(self):
        a,b=Store(legacy()),Store()
        self.assertTrue(await import_ledger(a,b,"Europe/Berlin"))
        self.assertEqual(a.data,b.data);self.assertEqual(a.writes,0);self.assertEqual(b.writes,1)
        t=datetime.fromisoformat('2020-12-29T22:00:00+01:00').timestamp()
        engine=Engine("Europe/Berlin",b.data,None,t)
        engine.tick(Snapshot(t,(Box("Available",0,120.00,None),Box("Available",0,40.00,None)),.4,0,0,"shelly",(.3663,.3663)))
        self.assertAlmostEqual(tsum(engine.view(0)["lifetime"]),120.00)
        self.assertAlmostEqual(tsum(engine.view(1)["lifetime"]),40.00)
        self.assertEqual(engine.view(0)["lifetime"]["unknown"],0)
        self.assertEqual(engine.view(1)["lifetime"]["unknown"],0)
        self.assertFalse(await import_ledger(a,b,"Europe/Berlin"))
        self.assertEqual(b.writes,1)
    async def test_missing_and_corrupt(self):
        for data in (None,{},{"seed":{},"boxes":{"oben":{},"unten":{}}}):
            a,b=Store(data),Store()
            with self.assertRaises((ValueError,KeyError)):await import_ledger(a,b,"Europe/Berlin")
            self.assertIsNone(b.data);self.assertEqual(b.writes,0)
    async def test_new_corrupt_not_overwritten(self):
        a,b=Store(legacy()),Store({"broken":True})
        with self.assertRaises(ValueError):await import_ledger(a,b,"Europe/Berlin")
        self.assertEqual(b.data,{"broken":True});self.assertEqual(b.writes,0)
