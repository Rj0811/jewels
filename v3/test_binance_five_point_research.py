import unittest
import random
from datetime import date,datetime,timezone
from unittest.mock import patch
from historical_import import Candle
from test_binance_replay import BASE,CFG,tape
from gold_session_calendar import GoldCalendar,utc_days
from binance_replay import outcome
from binance_five_point_research import (SessionFrames,TickPaths,observe_prior_range,opportunities,
                                         schedule,delta_gate,metrics,session_research)

CONF=dict(CFG,target_points=5.,stop_points=5.,probe_minutes=1)
START=BASE
END=BASE+86400000

def candle(t,p=100):
    return Candle(t,p,p+1,p-1,p,1)

class CalendarTests(unittest.TestCase):
    def test_winter_summer_and_weekend(self):
        c=GoldCalendar()
        for d,h in ((date(2026,11,2),23),(date(2026,7,6),22)):
            a,b=c.bounds(d)
            self.assertEqual(datetime.fromtimestamp(a/1000,timezone.utc).hour,h)
            self.assertEqual(b-a,23*3600000)
            self.assertEqual(len(list(utc_days(a,b))),2)
        self.assertIsNone(c.bounds(date(2026,11,1)))
    def test_early_close_and_holiday(self):
        c=GoldCalendar({"2026-11-26":"14:30","2026-11-27":None})
        a,b=c.bounds(date(2026,11,26))
        self.assertEqual(b-a,20.5*3600000)
        self.assertIsNone(c.bounds(date(2026,11,27)))
    def test_coverage_blocks_unknown_dates(self):
        c=GoldCalendar({},(date(2026,11,1),date(2026,11,30)))
        with self.assertRaises(ValueError):c.bounds(date(2026,12,1))


class ContextTests(unittest.TestCase):
    def test_htf_retained_but_intraday_reset(self):
        f=SessionFrames();base=BASE//1000
        for i in range(60*8):f.advance(candle(base+i*60,100+(i//60)%3))
        self.assertEqual(len(f.series[3600]),8)
        f.start_session()
        self.assertEqual(len(f.series[60]),0)
        self.assertEqual(len(f.series[300]),0)
        self.assertEqual(len(f.series[3600]),8)
        f.advance(candle(base+86400))
        self.assertEqual(len(f.series[3600]),8)
        self.assertTrue(f.result(3600,base+86460)["ready"])
        f.advance(candle(base+86400+120))
        self.assertEqual(len(f.series[3600]),0)
    def test_no_partial_higher_bucket(self):
        f=SessionFrames();base=BASE//1000
        for i in range(1,60):f.advance(candle(base+i*60))
        self.assertEqual(len(f.series[3600]),0)
    def test_previous_session_first_touch(self):
        prev=dict(low=98,high=102)
        observe_prior_range(prev,Candle(BASE//1000,100,101,97,99,1))
        self.assertEqual(prev["raid_low"]["extreme"],97)
        observe_prior_range(prev,Candle(BASE//1000+60,100,101,96,99,1))
        self.assertEqual(prev["raid_low"]["extreme"],97)
        observe_prior_range(prev,Candle(BASE//1000+120,100,103,99,103,1))
        observe_prior_range(prev,Candle(BASE//1000+180,100,104,99,101,1))
        self.assertNotIn("raid_high",prev)
    def test_ordinal_mapping_actual_timestamps(self):
        f=SessionFrames();base=BASE//1000
        for k in range(8):f.series[3600].append(candle(base+k*3600 if k<4 else base+86400+(k-4)*3600))
        dummy=dict(ready=True,bias="bullish",events=[dict(ts=5*3600)],swings=[dict(pivot_ts=4*3600,confirmed_ts=6*3600)])
        with patch("binance_five_point_research.structure",return_value=dummy):
            r=f.result(3600,base+86400+4*3600)
        self.assertEqual(r["events"][0]["ts"],base+86400+3600)
        self.assertEqual(r["swings"][0]["pivot_ts"],base+86400)
        self.assertEqual(r["swings"][0]["confirmed_ts"],base+86400+2*3600)

class PathTests(unittest.TestCase):
    def test_both_directions_and_same_ms_order(self):
        t=tape([(120250,100,1,True),(121000,105,1,True),(121000,95,1,False)])
        p=TickPaths(t,{},CONF,START,END)
        buy=p.run(BASE+120000,"BUY","probe");sell=p.run(BASE+120000,"SELL","probe")
        self.assertEqual(buy["reason"],"target");self.assertAlmostEqual(buy["net_points"],4.8)
        self.assertEqual(sell["reason"],"stop")
    def test_cross_midnight_no_calendar_boundary(self):
        t=tape([(86399250,100,1,True),(86401000,105,1,True)])
        p=TickPaths(t,{},CONF,BASE,BASE+2*86400000)
        self.assertEqual(p.run(BASE+86399000,"BUY","test")["reason"],"target")
    def test_near_close_skipped_before_future_outcome(self):
        t=tape([(120250,100,1,True),(121000,105,1,True)])
        p=TickPaths(t,{},CONF,START,BASE+150000)
        self.assertEqual(p.run(BASE+120000,"BUY","test")["reason"],"session_boundary")
    def test_gap_censors_before_target(self):
        t=tape([(120250,100,1,True),(125000,105,1,True)])
        p=TickPaths(t,{},dict(CONF,max_trade_age_ms=1000),START,END)
        self.assertEqual(p.run(BASE+120000,"BUY","test")["status"],"censored")
    def test_bad_minute_censors(self):
        t=tape([(120250,100,1,True),(121000,105,1,True)])
        p=TickPaths(t,{BASE+120000:["bad"]},CONF,START,END)
        self.assertEqual(p.run(BASE+120000,"BUY","test")["status"],"censored")
    def test_minute_jump_and_target_first_passage(self):
        cfg=dict(CONF,horizon_minutes=3)
        t=tape([(120250,100,1,True),(180000,101,1,True),(190000,99,1,False),
                (239999,103,1,True),(240000,106,1,True),(240001,94,1,False)])
        p=TickPaths(t,{},cfg,START,END)
        r=p.run(BASE+120000,"BUY","test")
        self.assertEqual(r["reason"],"target");self.assertEqual(r["exit_price"],105)
        self.assertEqual(r["mfe_points"],3);self.assertEqual(r["mae_points"],1)
    def test_optimized_path_matches_original_tick_loop(self):
        rng=random.Random(12)
        cfg=dict(CONF,stop_points=2.5,horizon_minutes=3)
        for side in ("BUY","SELL"):
            for case in range(20):
                rows=[(120250,100,1,True)]
                price=100
                for i in range(1,155):
                    price=round(price+rng.choice([-.4,-.2,0,.2,.4]),2)
                    rows.append((120250+i*1000,price,1,True))
                t=tape(rows)
                c=dict(trigger_ts=(BASE+120000)//1000,side=side,
                       structural_stop=97.5 if side=="BUY" else 102.5,model="test")
                a=TickPaths(t,{},cfg,BASE,END).run(BASE+120000,side,"test")
                b=outcome(t,c,{},END,cfg)
                self.assertEqual(a,b)
    def test_delta_excludes_trigger_print(self):
        t=tape([(60000,100,3,True),(119999,100,1,False),(120000,100,500,False)])
        frac,why=delta_gate(t,{},BASE+120000,BASE,CONF,"BUY")
        self.assertAlmostEqual(frac,.5);self.assertIsNone(why)
    def test_opportunity_nonoverlap_distinction(self):
        t=tape([(120250,100,1,True),(121000,105,1,True)])
        p=TickPaths(t,{},CONF,START,END);buy=p.run(BASE+120000,"BUY","test");sell=p.run(BASE+120000,"SELL","test")
        row=dict(trigger_ms=BASE+120000,outcomes=dict(clock_long=buy,clock_short=sell,two_setup_fixed=buy),reasons={},admissions={"two_setup_fixed":"overlap"})
        d=opportunities([row],"two_setup_fixed")
        self.assertEqual(d["population"]["target"],1)
        self.assertEqual(d["matching_targets"],1);self.assertEqual(d["scheduled_matching_targets"],0)
    def test_schedules_block_overlap(self):
        t=tape([(120250,100,1,True),(121000,105,1,True)])
        p=TickPaths(t,{},CONF,START,END);buy=p.run(BASE+120000,"BUY","test")
        rows=[dict(trigger_ms=BASE+120000,outcomes={"clock_long":buy},reasons={}),
              dict(trigger_ms=BASE+120500,outcomes={"clock_long":buy},reasons={})]
        ts,skips,dec=schedule(rows,"clock_long")
        self.assertEqual(len(ts),1);self.assertEqual(skips["overlap"],1)

if __name__=="__main__":unittest.main()
