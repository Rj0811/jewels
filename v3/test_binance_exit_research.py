import unittest
from test_binance_replay import BASE,CFG,tape,candidate
from binance_replay import outcome
from historical_import import Candle
from binance_exit_research import (EXITS,alternative,post_stop,atr_before,swings_after,metrics,
                                  reschedule,pair_report)

END=BASE+86400000

def setup(prints,side="BUY",cfg=CFG,bad=None):
    c=candidate()
    c.update(side=side,structural_stop=98 if side=="BUY" else 102,structural_target=103 if side=="BUY" else 97)
    t=tape([(ts,p,1,True) for ts,p in prints])
    bad=bad or {}
    return t,c,outcome(t,c,bad,END,cfg)

class ExitTests(unittest.TestCase):
    def test_partial_then_stop_and_breakeven_no_double_cost(self):
        t,c,r=setup([(120250,100),(121000,102),(122000,100),(123000,97.8)])
        self.assertEqual(r["reason"],"stop")
        a=alternative(t,[],{},c,r,CFG,"partial_1r_2r")
        b=alternative(t,[],{},c,r,CFG,"partial_1r_be_2r")
        self.assertEqual(a["reason"],"partial_then_stop")
        self.assertAlmostEqual(a["net_points"],-.3)
        self.assertAlmostEqual(b["net_points"],.8)
        self.assertAlmostEqual(metrics([b],CFG)["stress"]["net_points"],.6)
        self.assertEqual(b["exit_ms"],BASE+122000)
        self.assertEqual(sum(l["fraction"] for l in b["legs"]),1)
    def test_sell_mirror_and_overshoot(self):
        t,c,r=setup([(120250,100),(121000,95)],"SELL")
        a=alternative(t,[],{},c,r,CFG,"partial_1r_be_2r")
        self.assertEqual(a["reason"],"partial_then_target")
        self.assertEqual([x["price"] for x in a["legs"]],[98,96])
        self.assertAlmostEqual(a["net_points"],2.8)
    def test_trail_ratchets_only_after_observed_print(self):
        t,c,r=setup([(120250,100),(121000,102),(122000,103.5),(123000,101.5),(124000,104)])
        a=alternative(t,[],{},c,r,CFG,"partial_1r_trail_2r")
        self.assertEqual(a["reason"],"partial_then_stop")
        self.assertAlmostEqual(a["final_stop"],101.5)
        self.assertEqual(a["exit_ms"],BASE+123000)
        self.assertAlmostEqual(a["net_points"],1.55)
    def test_censored_after_partial_is_not_scored(self):
        cfg=dict(CFG,max_trade_age_ms=1000)
        t,c,r=setup([(120250,100),(120500,102),(125000,104)],cfg=cfg)
        a=alternative(t,[],{},c,r,cfg,"partial_1r_be_2r")
        self.assertEqual(a["status"],"censored")
        self.assertIsNone(a["net_points"])
        self.assertEqual(a["remaining_fraction"],.5)
        self.assertEqual(metrics([a],cfg)["base"]["complete"],0)
    def test_liquidity_target_missing_and_behind_entry(self):
        t,c,r=setup([(120250,100),(121000,104)])
        for level,why in ((None,"liquidity_target_missing"),(99,"liquidity_target_invalid_at_entry")):
            c["structural_target"]=level
            self.assertEqual(alternative(t,[],{},c,r,CFG,"liquidity_target")["reason"],why)
        c["structural_target"]=103
        self.assertAlmostEqual(alternative(t,[],{},c,r,CFG,"liquidity_target")["net_points"],2.8)
    def test_atr_strict_closed_and_reconciled(self):
        bars=[Candle(BASE//1000+i*60,100,103,97,100,1) for i in range(16)]
        trigger=BASE+15*60000
        bars[-1]=Candle(bars[-1].ts,100,1000,1,100,1)
        self.assertEqual(atr_before(bars,{},trigger),6)
        self.assertIsNone(atr_before(bars,{BASE+60000:["volume"]},trigger))
        self.assertIsNone(atr_before(bars,{},BASE+14*60000))
    def test_swing_uses_confirmed_right_bar_and_no_pre_entry(self):
        bars=[Candle(BASE//1000+i*60,100,104,lo,103,1) for i,lo in enumerate([99,98,101,100,102,99])]
        self.assertIn((BASE+300000,99.99),[(t,round(p,2)) for t,p in swings_after(bars,{},BASE+60001,BASE+360000,1,.01)])
        self.assertFalse(swings_after(bars,{},BASE+60001,BASE+300000,1,.01))
        self.assertFalse(swings_after(bars,{BASE+180000:["bad"]},BASE+60001,BASE+360000,1,.01))
    def test_swing_stop_activates_strictly_after_confirmation(self):
        cfg=dict(CFG,horizon_minutes=6)
        t,c,r=setup([(120250,100),(121000,102),(180000,102),(240000,101),
                     (300000,102),(359999,102),(360000,100.5),(360001,100.5)],cfg=cfg)
        bars=[Candle(BASE//1000+i*60,102,103,lo,102,1)
              for i,lo in enumerate([99,99,99,102,101,102,100])]
        a=alternative(t,bars,{},c,r,cfg,"partial_1r_swing_2r")
        self.assertEqual(a["reason"],"partial_then_stop")
        self.assertEqual(a["exit_ms"],BASE+360001)
        self.assertAlmostEqual(a["final_stop"],100.99)
        self.assertEqual(a["stop_updates"][-1]["ts"],BASE+360000)
    def test_atr_floor_uses_wider_risk_and_adjusted_target(self):
        cfg=dict(CFG,horizon_minutes=1)
        c=candidate();c["trigger_ts"]=(BASE+900000)//1000
        bars=[Candle(BASE//1000+i*60,100,103,97,100,1) for i in range(16)]
        t=tape([(900250,100,1,True),(901000,98,1,True),(902000,112,1,True)])
        r=outcome(t,c,{},END,cfg)
        a=alternative(t,bars,{},c,r,cfg,"atr_floor_2r")
        self.assertEqual(r["reason"],"stop")
        self.assertEqual(a["reason"],"target")
        self.assertEqual(a["risk_points"],6)
        self.assertEqual(a["target"],112)
        self.assertAlmostEqual(a["net_points"],11.8)
    def test_post_stop_uses_same_timestamp_sequence_and_horizon(self):
        t,c,r=setup([(120250,100),(121000,99),(121000,98),(121000,104),(180000,110)])
        d=post_stop(t,{},c,r,CFG,include_frames=True)
        self.assertEqual(d["frames"][0]["open"],104)
        self.assertEqual(d["target_ts"],BASE+121000)
        self.assertEqual(d["post_stop_prints"],1)
        self.assertEqual(d["max_signed_points_from_entry"],4)
    def test_post_stop_gap_unknown_not_failure(self):
        cfg=dict(CFG,max_trade_age_ms=1000)
        t,c,r=setup([(120250,100),(121000,98),(125000,104)],cfg=cfg)
        d=post_stop(t,{},c,r,cfg)
        self.assertEqual(d["status"],"censored")
        self.assertIsNone(d["original_target_reached"])
    def test_original_skip_is_not_rescued_using_future(self):
        t,c,r=setup([(130000,100),(131000,102)])
        self.assertEqual(r["status"],"skipped")
        for m in EXITS:
            self.assertEqual(alternative(t,[],{},c,r,CFG,m),r)
    def test_reschedule_and_fixed_cohort_distinct(self):
        t,c,r=setup([(120250,100),(121000,104)])
        a=dict(r,exit_ms=BASE+120500,net_points=1)
        b=dict(r,entry_ms=BASE+120600,exit_ms=BASE+121500)
        def row(i,trig,ref,alt,disp):
            return dict(index=i,trigger_ms=trig,entry_gates={"delta":None},
                        entry_decisions={"delta":disp},outcomes={"fixed_2r":ref,"partial_1r_2r":alt})
        rows=[row(0,BASE+120000,r,a,"admitted"),row(1,BASE+120600,b,b,"overlap")]
        _,admitted,_=reschedule(rows,"delta","partial_1r_2r",CFG)
        self.assertEqual(len(admitted),2)
        p=pair_report(rows,"delta","partial_1r_2r",CFG)
        self.assertEqual(p["common_complete"],1)
        self.assertAlmostEqual(p["net_difference"],-2.8)

if __name__=="__main__":
    unittest.main()
