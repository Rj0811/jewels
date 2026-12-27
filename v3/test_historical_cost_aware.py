import unittest
from argparse import Namespace
from pathlib import Path
import tempfile
from unittest.mock import patch
from test_historical_backtest import BASE,bar,candidate
from historical_cost_aware import (envelope,simulate_envelope,closed_range,evaluate,cost_diagnostics,
    CATALOG,select,verify_frozen,PLAN,run)
from historical_refinement import stressed_trade
from historical_backtest import hash_object

CFG=dict(tick=.01,cost_points=.2,stress_cost_points=.4,fixed_stop_points=4,horizon_minutes=3,min_complete=30)
END=BASE+100*60
I=59
def rows():
    return [bar(i,o=100,h=106,l=94,c=100) for i in range(60)]+[bar(i) for i in range(60,65)]
def sig(side="BUY"):
    return dict(candidate(I,side),structural_stop=98 if side=="BUY" else 102)
def sim(bs,c=None,name="native_cost_envelope"):
    return simulate_envelope(bs,I,c or sig(),CATALOG[name],CFG,END)

class CostTests(unittest.TestCase):
    def test_net_2r_at_stressed_cost_both_sides(self):
        for side in ("BUY","SELL"):
            p,why=envelope(rows(),I,sig(side),CFG,END,CATALOG["native_cost_envelope"])
            self.assertIsNone(why);self.assertGreaterEqual(p["stressed_initial_rr"],2)
            self.assertAlmostEqual(p["risk"],2)
            self.assertAlmostEqual(abs(p["target"]-p["entry"]),5.21,places=2)

    def test_floor_uses_stress_not_normal(self):
        c=dict(sig(),structural_stop=98.5)
        self.assertEqual(sim(rows(),c)["reason"],"risk_below_stressed_cost_floor")

    def test_future_price_does_not_change_envelope(self):
        a=rows();b=rows();b[61]=bar(61,o=100,h=500,l=1,c=301)
        self.assertEqual(envelope(a,I,sig(),CFG,END,{}),envelope(b,I,sig(),CFG,END,{}))

    def test_range_gap_and_impossible_target(self):
        a=rows();a.pop(10)
        self.assertIsNone(closed_range(a,59))
        a=[bar(i) for i in range(65)]
        self.assertEqual(sim(a)["reason"],"target_exceeds_recent_range")

    def test_context_and_session(self):
        c=dict(sig(),biases={"5m":"bullish","15m":"bullish","1h":"bearish"})
        self.assertEqual(sim(rows(),c,"native_context")["reason"],"higher_context_mismatch")
        self.assertEqual(sim(rows(),dict(sig(),regime="choppy"),"native_context")["reason"],"unfavorable_regime")
        self.assertIsNone(envelope(rows(),I,sig(),CFG,END,CATALOG["native_context"])[1])

    def test_stop_first_ambiguity(self):
        a=rows();a[60]=bar(60,o=100,h=107,l=97,c=101)
        t=sim(a)
        self.assertEqual(t["reason"],"stop");self.assertEqual(t["ambiguous_candles"],1)
        self.assertAlmostEqual(t["net_points"],-2.2)

    def test_close_confirmed_protection_next_bar(self):
        a=rows();a[60]=bar(60,o=100,h=103,l=99,c=102.2)
        a[61]=bar(61,o=102.2,h=103,l=100,c=101)
        t=sim(a,name="native_cost_protection")
        self.assertEqual(t["reason"],"protected_stop");self.assertTrue(t["protection_armed"])
        self.assertAlmostEqual(t["exit_price"],100.41)
        self.assertGreaterEqual(stressed_trade(t,.2,.4)["net_points"],0)
        self.assertEqual(sim(a)["reason"],"timeout")

    def test_wick_only_no_protection(self):
        a=rows();a[60]=bar(60,o=100,h=103,l=99,c=101);a[61]=bar(61,o=101,h=102,l=97,c=98)
        t=sim(a,name="native_cost_protection")
        self.assertEqual(t["reason"],"stop");self.assertFalse(t["protection_armed"])

    def test_protection_gap_not_guaranteed_break_even(self):
        a=rows();a[60]=bar(60,o=100,h=103,l=99,c=102.2);a[61]=bar(61,o=99,h=100,l=98,c=99)
        t=sim(a,name="native_cost_protection")
        self.assertLess(t["net_points"],0);self.assertEqual(t["exit_price"],99)

    def test_sell_protection(self):
        a=rows();a[60]=bar(60,o=100,h=101,l=97,c=97.8);a[61]=bar(61,o=97.8,h=100,l=97,c=99)
        t=sim(a,sig("SELL"),"trend_cost_protection")
        self.assertEqual(t["reason"],"protected_stop")
        self.assertLessEqual(t["exit_price"],99.6)

    def test_missing_candle_and_boundary(self):
        a=rows();a.pop(61)
        self.assertEqual(sim(a)["status"],"censored")
        self.assertEqual(envelope(rows(),I,sig(),CFG,BASE+61*60,{})[1],"partition_boundary")

    def test_one_position_and_cost_diagnostics(self):
        a=rows();r=evaluate(a,[(I,sig()),(I,sig())],"native_cost_envelope",CFG,END)
        self.assertEqual(r["skips"],{"overlap":1})
        self.assertEqual(r["metrics"]["total"],1)
        self.assertAlmostEqual(r["diagnostics"]["break_even_round_trip_cost"],0.)
        self.assertAlmostEqual(r["stress_metrics"]["net_points"],-.4)

    def test_selection_blocks_empty_campaign(self):
        p=evaluate(rows(),[],"native_control",CFG,END)
        f=dict(period=[BASE,END],coverage=dict(native=0,novel={"trend_pullback_reclaim":0}),policies={k:p for k in CATALOG})
        folds=[f]*3;choice=select(folds,CFG)
        self.assertFalse(choice["eligible"])
        contract=dict(seen_blocks=[[BASE,END]]*3)
        old=dict(phase="explore",contract=contract,contract_sha256=hash_object(contract),execution_enabled=False,
            folds=folds,selection=choice)
        with self.assertRaisesRegex(ValueError,"no verified qualifying"):verify_frozen(old,contract,CFG)
        old["folds"][0]["policies"]["native_control"]=dict(p,signals=1)
        with self.assertRaisesRegex(ValueError,"result mismatch"):verify_frozen(old,contract,CFG)

class WorkflowTests(unittest.TestCase):
    def test_explore_seals_original_holdout_and_fails_closed(self):
        bs=[bar(i) for i in range(120)]
        source=dict(first_open=BASE,last_close=BASE+120*60,stamp="open",sha256="test")
        c=dict(source=source,settings=CFG,partitions=dict(development=[BASE,BASE+60*60],
            validation=[BASE+60*60,BASE+90*60],holdout=[BASE+90*60,BASE+120*60]))
        with tempfile.TemporaryDirectory() as tmp:
            args=Namespace(prior_dir=tmp+"/old",refinement_dir=tmp+"/ref",missed_dir=tmp+"/missed",
                out_dir=tmp+"/out",phase="explore",csv="original.csv",fresh_csv=None,confirm_unseen=False)
            scan_result=([],{"trend_pullback_reclaim":[]},dict(native=0,novel={"trend_pullback_reclaim":0}))
            with patch("historical_cost_aware.verify_predecessors",return_value=({"contract":c},{},{})), \
                 patch("historical_cost_aware.load_csv",return_value=(bs,source)), \
                 patch("historical_cost_aware.collect_discovery",return_value=scan_result) as scanner:
                result=run(args,lambda _:None)
                self.assertEqual(scanner.call_count,3)
                self.assertFalse(result["selection"]["eligible"])
                self.assertTrue(all(call.args[0][-1].ts<c["partitions"]["holdout"][0] for call in scanner.call_args_list))
                self.assertFalse(result["execution_enabled"])
                with self.assertRaisesRegex(ValueError,"already exists"):run(args,lambda _:None)
                args.phase="validate";args.csv=None;args.fresh_csv="fresh.csv";args.confirm_unseen=True
                with self.assertRaisesRegex(ValueError,"no verified qualifying"):run(args,lambda _:None)
                self.assertFalse((Path(args.out_dir)/"validate.json").exists())
                self.assertEqual(scanner.call_count,3)

if __name__=="__main__":unittest.main()
