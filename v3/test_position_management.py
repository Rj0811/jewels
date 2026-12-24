import unittest
from unittest.mock import patch
from journal import Journal
from paper import Paper, recover_paper_state
from position_management import ExitPolicy, ManagedPaper, parse_policy
from position_comparison import run, parse_plan
import test_paper_replay
from test_paper import candidate,quote

def ledger(j,policy=ExitPolicy(),**kw):
    return ManagedPaper(j,"X",policy=policy,tick=1,equity=10000,point_value=1,
        quantity_step=1,min_quantity=1,max_quantity=100,cost_per_unit=.1,**kw)

def book(bid,ask,bqty=100,aqty=100):
    return dict(buy=[dict(price=bid,size=bqty)],sell=[dict(price=ask,size=aqty)])

def enter(p,side="BUY"):
    c=candidate()
    if side=="SELL":
        c.update(side="SELL",stop_reference=105,target_reference=88)
    bid,ask=(99,100) if side=="BUY" else (100,101)
    return p.consider(c,quote(100,bid,ask),100,book=book(bid,ask))

def observe(p,ts,bid,ask,bqty=100,aqty=100):
    return p.quote(quote(ts,bid,ask),ts,book=book(bid,ask,bqty,aqty))

POLICY=ExitPolicy(partial_at_r=1,partial_fraction=.5,break_even_at_r=1,trail_at_r=1,trail_distance_r=1)

class ManagedTests(unittest.TestCase):
    def test_scale_out_then_final_target(self):
        with Journal(":memory:") as j:
            p=ledger(j,POLICY)
            self.assertTrue(enter(p)["allowed"])
            self.assertEqual(p.position["quantity"],9)
            observe(p,101,105,106)
            self.assertEqual(p.position["management"]["partial_status"],"pending")
            self.assertEqual(p.position["stop"],100)
            observe(p,102,105,106)
            self.assertEqual(p.position["remaining"],"5.0")
            self.assertEqual(p.position["management"]["partial_status"],"filled")
            self.assertEqual(len(p.position["exit_legs"]),1)
            observe(p,103,112,113)
            result=observe(p,104,112,113)
            self.assertEqual(result["reason"],"target")
            self.assertEqual(len(result["exit_legs"]),2)
            self.assertAlmostEqual(result["net"],79.1)
            self.assertEqual(result["management"]["mfe_points"],12)
            self.assertEqual(ledger(j,POLICY).closed,[result])
    def test_short_and_trail_never_widen(self):
        with Journal(":memory:") as j:
            p=ledger(j,POLICY)
            self.assertTrue(enter(p,"SELL")["allowed"])
            observe(p,101,94,95)
            self.assertEqual(p.position["stop"],100)
            observe(p,102,91,92)
            self.assertEqual(p.position["stop"],97)
            observe(p,103,92,93)
            self.assertEqual(p.position["stop"],97)
            observe(p,104,97,98)
            r=observe(p,105,98,99)
            self.assertEqual(r["reason"],"stop")
            self.assertEqual(r["management"]["mfe_points"],8)
    def test_terminal_priority_and_recovery(self):
        with Journal(":memory:") as j:
            p=ledger(j,POLICY)
            enter(p)
            observe(p,101,105,106)
            observe(p,102,99,100)
            self.assertEqual(p.position["pending_exit"],"stop")
            self.assertEqual(p.position["management"]["partial_status"],"cancelled_by_terminal")
            p=ledger(j,POLICY)
            r=observe(p,103,106,107)
            self.assertEqual(r["reason"],"stop")
            self.assertEqual(len(r["exit_legs"]),1)
            self.assertEqual(r["management"]["mae_points"],1)
            with self.assertRaises(ValueError):
                test_plain=Paper(j,"X",equity=10000,point_value=1,quantity_step=1,min_quantity=1,max_quantity=100,cost_per_unit=.1)
    def test_partial_depth_and_duplicate_book_recovery(self):
        with Journal(":memory:") as j:
            p=ledger(j,POLICY)
            enter(p)
            observe(p,101,105,106)
            observe(p,102,105,106,bqty=1)
            self.assertEqual(p.position["management"]["partial_remaining"],"3")
            p=ledger(j,POLICY)
            observe(p,102,105,106,bqty=100)
            self.assertEqual(len(p.position["exit_legs"]),1)
            observe(p,103,106,107,bqty=20)
            self.assertEqual(p.position["management"]["partial_status"],"filled")
            self.assertEqual(len(p.position["exit_legs"]),2)
            with self.assertRaises(ValueError):
                ledger(j,ExitPolicy())
    def test_terminal_partial_depth_recovery_conserves_quantity(self):
        with Journal(":memory:") as j:
            p=ledger(j,POLICY)
            enter(p)
            observe(p,101,105,106)
            observe(p,102,105,106)
            observe(p,103,112,113)
            observe(p,104,112,113,bqty=2)
            self.assertEqual(float(p.position["remaining"]),3)
            p=ledger(j,POLICY)
            r=observe(p,105,110,111)
            self.assertEqual(r["reason"],"target")
            self.assertEqual(sum(float(l["quantity"]) for l in r["exit_legs"]),9)
            self.assertEqual(len(r["exit_legs"]),3)
    def test_interrupted_terminal_commit_is_latched(self):
        with Journal(":memory:") as j:
            p=ledger(j,POLICY)
            enter(p)
            with patch("paper.Paper.quote",side_effect=RuntimeError("simulated interruption")):
                with self.assertRaises(RuntimeError):
                    observe(p,101,94,95)
            p=ledger(j,POLICY)
            self.assertEqual(p.position["pending_exit"],"stop")
            r=observe(p,102,100,101)
            self.assertEqual(r["reason"],"stop")
    def test_volatility_and_swing_never_widen(self):
        policy=ExitPolicy(trail_at_r=1,trail_distance_r=.5,volatility_window=2,volatility_multiple=2,swing_window=3)
        with Journal(":memory:") as j:
            p=ledger(j,policy)
            enter(p)
            stops=[p.position["stop"]]
            for ts,bid in [(101,102),(102,105),(103,108),(104,107)]:
                observe(p,ts,bid,bid+1)
                stops.append(p.position["stop"])
            self.assertEqual(stops,sorted(stops))
            self.assertEqual(p.position["management"]["observations"],4)
    def test_cannot_use_stale_or_no_depth(self):
        with Journal(":memory:") as j:
            p=ledger(j,POLICY)
            self.assertFalse(p.consider(candidate(),quote(),100)["allowed"])
            enter(p)
            p.quote(quote(101,105,106),110,book=book(105,106))
            self.assertEqual(p.position["management"]["observations"],0)
            p.quote(quote(101,105,106),101)
            self.assertEqual(p.position["management"]["observations"],0)
    def test_stop_gap_not_filled_at_stop_reference(self):
        with Journal(":memory:") as j:
            p=ledger(j,POLICY)
            enter(p)
            observe(p,101,90,91)
            r=observe(p,102,89,90)
            self.assertEqual(r["exit"],89)
            self.assertLess(r["net_points"],-5)
    def test_policy_validation(self):
        for kw in (dict(partial_fraction=1),dict(partial_at_r=1),dict(trail_at_r=1),dict(volatility_window=3),dict(swing_window=1),dict(break_even_at_r=float("nan"))):
            with self.assertRaises(ValueError):
                parse_policy(kw)
        with self.assertRaises(ValueError):
            parse_plan({"policies":[{"name":"empty","policy":{}}]})

class ComparisonTests(unittest.TestCase):
    def test_baseline_matches_existing_and_comparison_is_read_only(self):
        fixture=test_paper_replay.PaperReplayTests()
        fixture.setUp()
        try:
            fixture.write()
            before=fixture.path.read_bytes()
            baseline=fixture.simulate()["validation"]
            plan=dict(policies=[dict(name="partial",policy=dict(partial_at_r=1,partial_fraction=.5,break_even_at_r=1))])
            with patch("paper_replay.Pipeline",test_paper_replay.FakePipeline):
                report=run(fixture.path,"X",1,test_paper_replay.config(),plan,start=100,end=120,target=10,stop=4,cadence=1,min_closed=1)
            self.assertEqual(report["policies"][0]["metrics"]["net_account_units"],baseline["performance"]["net_account_units"])
            self.assertTrue(report["all_policies_evaluated"])
            self.assertIsNotNone(report["policies"][1]["delta_vs_baseline"])
            self.assertEqual(fixture.path.read_bytes(),before)
            self.assertFalse(report["execution_enabled"])
        finally:
            fixture.doCleanups()
    def test_insufficient_no_comparison_delta(self):
        fixture=test_paper_replay.PaperReplayTests()
        fixture.setUp()
        try:
            fixture.write()
            with patch("paper_replay.Pipeline",test_paper_replay.FakePipeline):
                report=run(fixture.path,"X",1,test_paper_replay.config(),dict(policies=[dict(name="be",policy=dict(break_even_at_r=1))]),start=100,end=120,target=10,stop=4,cadence=1,min_closed=10)
            self.assertFalse(report["all_policies_evaluated"])
            self.assertIsNone(report["policies"][1]["delta_vs_baseline"])
        finally:
            fixture.doCleanups()

if __name__=="__main__":
    unittest.main()
