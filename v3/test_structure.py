import unittest
from regime import Bar
from structure import structure, alignment

def bars(values):
    return [Bar(i*60,p,p+1,p-1,p) for i,p in enumerate(values)]

class StructureTests(unittest.TestCase):
    def test_confirmation(self):
        b=bars([100,101,105,102,101,102])
        r=structure(b,360)
        s=next(x for x in r["swings"] if x["side"]=="high")
        self.assertEqual(s["pivot_ts"],120)
        self.assertEqual(s["confirmed_ts"],300)
    def test_break(self):
        b=bars([100,101,105,102,101,107])
        r=structure(b,360)
        self.assertEqual(r["bias"],"bullish")
        self.assertEqual(r["events"][-1]["kind"],"initial_break")
    def test_sweep(self):
        b=bars([100,101,105,102,101,104])
        b[-1]=Bar(300,104,107,103,104)
        r=structure(b,360)
        self.assertEqual(r["events"][-1]["kind"],"sweep_candidate")
        self.assertEqual(r["bias"],"unknown")
    def test_open_bar(self):
        self.assertFalse(structure(bars([100,101,105,102,101,107]),359)["ready"])
    def test_alignment(self):
        a={"ready":True,"bias":"bullish"}
        b={"ready":True,"bias":"bearish"}
        self.assertEqual(alignment(a,a),"bullish")
        self.assertEqual(alignment(a,b),"mixed")
        self.assertEqual(alignment(a,{"ready":False,"bias":"unknown"}),"unknown")
