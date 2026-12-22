import unittest
from engine import Trade
from evidence import evidence

class EvidenceTests(unittest.TestCase):
    def test_seller_absorption(self):
        t=[Trade(70+i,100,2,"buy") for i in range(20)]
        self.assertEqual(evidence(t,100,1)["absorption_candidate"],"seller")
    def test_buyer_absorption(self):
        t=[Trade(70+i,100,2,"sell") for i in range(20)]
        self.assertEqual(evidence(t,100,1)["absorption_candidate"],"buyer")
    def test_roundtrip_not_absorption(self):
        t=[Trade(70+i,110 if i==10 else 100,2,"buy") for i in range(20)]
        self.assertIsNone(evidence(t,100,1)["absorption_candidate"])
    def test_low_activity(self):
        self.assertFalse(evidence([Trade(90,100,100,"buy")],100,1)["ready"])
    def test_disagreement(self):
        t=[Trade(10+i,100,2,"buy") for i in range(20)]
        t += [Trade(70+i,100+i,2,"sell") for i in range(20)]
        self.assertEqual(evidence(t,100,1)["delta_disagreement"],"price_up_delta_down")
