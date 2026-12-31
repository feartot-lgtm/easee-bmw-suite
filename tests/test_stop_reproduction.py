import unittest
from test_controller import Sim
class Reproduction(unittest.IsolatedAsyncioTestCase):
    async def test_late_start_after_completed_stop(self):
        for b in ("oben","unten"):
            s=Sim();await s.start();s.physical[b]=True
            await s.request(b,"start");await s.advance(3)
            await s.request(b,"stop");await s.advance(120)
            self.assertEqual(s.states(s.cfg["wallboxes"][b]["status"]),"Unavailable")
            self.assertEqual(s.c.view()["stop_bits"],0)
            s.box(b,status="Charging",availability="on",control="on");await s.wait();await s.advance(10)
            status=s.states(s.cfg["wallboxes"][b]["status"])
            await s.c.stop()
            self.assertEqual(status,"Unavailable")
