import unittest
from unittest.mock import patch
from event_calendar import Calendar, event_risk
from market_intelligence import aggregate, assess, timeframe
from regime import Bar
from assistant import explain
from model_drift import diagnose
from journal import Journal
from runtime import Runtime
from test_paper import ledger,candidate
import test_paper_replay

def schedule(at=102,before=0,after=1,**kw):
    d=dict(symbol="X",source="synthetic fixture",published_at=90,coverage_start=80,coverage_end=200,
           before_seconds=before,after_seconds=after,events=[dict(id="e",title="fixture",scheduled_at=at,known_at=89,impact="high")])
    d.update(kw)
    return d

def bars(n):
    return [Bar(i*300,100+i,103+i,99+i,102+i) for i in range(n)]

class CalendarTests(unittest.TestCase):
    def test_boundaries_and_causality(self):
        c=Calendar(schedule(before=1,after=2),"X")
        for now,state in [(89,"unknown"),(100,"clear"),(101,"blackout"),(104,"blackout"),(105,"clear"),(200,"unknown")]:
            self.assertEqual(c.assess(now)["status"],state)
        self.assertTrue(event_risk(None,102)["entry_allowed"])
        self.assertEqual(c.assess(89)["active_events"],[])
    def test_invalid_and_immutable(self):
        d=schedule()
        c=Calendar(d,"X")
        d["events"].clear()
        self.assertEqual(c.assess(102)["status"],"blackout")
        for invalid in (schedule(published_at=88),schedule(before_seconds=float("nan")),schedule(symbol="Y"),schedule(events=[schedule()["events"][0]]*2)):
            with self.assertRaises(ValueError):
                Calendar(invalid,"X")
    def test_medium_not_blocked(self):
        d=schedule()
        d["events"][0]["impact"]="medium"
        self.assertTrue(Calendar(d,"X").assess(102)["entry_allowed"])

class IntelligenceTests(unittest.TestCase):
    def test_closed_exact_aggregation(self):
        b=bars(12)
        self.assertEqual(aggregate(b,3600,3599),[])
        self.assertEqual(aggregate(b,3600,3600),[Bar(0,100,114,99,113)])
        self.assertEqual(aggregate(b[:4]+b[5:],3600,3600),[])
        self.assertEqual(len(aggregate(b,900,3600)),4)
    def test_missing_or_stale_not_support(self):
        b=bars(30)
        out=assess({"candidate":{"side":"BUY"}},{60:[],300:b},9000)
        self.assertEqual(out["confluence"]["score"],0)
        self.assertIn("1h",out["missing_evidence"])
        self.assertFalse(timeframe(b,300,9300)["fresh"])
        self.assertEqual(timeframe(b[:20]+b[21:],300,9000)["contiguous_bars"],9)
    def test_conflicting_evidence_not_probability(self):
        with patch("market_intelligence.timeframe",side_effect=[
            dict(ready=True,bias="bullish"),dict(ready=True,bias="bearish"),
            dict(ready=False,bias="unknown"),dict(ready=True,bias="bearish")]):
            ctx=assess(dict(candidate={"side":"BUY"},market={"quote_fresh":True,"delta_60s":-2},readiness={"trade_coverage":True},
                            liquidity={"fresh":True,"imbalance":-.2}),{60:[],300:[]},120)
        self.assertEqual(ctx["confluence"]["score"],.25)
        self.assertEqual(len(ctx["conflicts"]),4)
        report=explain(dict(intelligence_context=ctx))
        self.assertEqual(report["decision"],"WAIT")
        self.assertIsNone(report["probability"])
        self.assertFalse(report["execution_authority"])

class EntryCalendarTests(unittest.TestCase):
    def book(self,r,ts,bid=99,ask=100):
        r.handle(dict(symbol="X",type="l2_orderbook",timestamp=ts,buy=[dict(price=bid,size=20)],
                      sell=[dict(price=ask,size=20)]),ts)
    def test_pending_cancelled_at_boundary(self):
        with Journal(":memory:") as j:
            p=ledger(j)
            r=Runtime(j,"X",1,paper=p,stop=4,event_calendar=Calendar(schedule(at=101),"X"))
            self.book(r,100)
            r.pending_entry=(candidate(),100.25)
            self.book(r,101)
            self.assertIsNone(r.pending_entry)
            self.assertIsNone(p.position)
    def test_open_position_managed_during_blackout(self):
        with Journal(":memory:") as j:
            p=ledger(j)
            r=Runtime(j,"X",1,paper=p,stop=4,event_calendar=Calendar(schedule(at=102,after=10),"X"))
            self.book(r,100)
            r.pending_entry=(candidate(),100.25)
            self.book(r,101)
            self.assertIsNotNone(p.position)
            self.book(r,102,112,113)
            self.book(r,103,112,113)
            self.assertIsNone(p.position)
    def test_offline_calendar(self):
        fixture=test_paper_replay.PaperReplayTests()
        fixture.setUp()
        try:
            fixture.write()
            blocked=fixture.simulate(event_calendar=Calendar(schedule(at=101),"X"))
            self.assertEqual(blocked["validation"]["counts"]["calendar_candidates_blocked"],1)
            cancelled=fixture.simulate(event_calendar=Calendar(schedule(at=102),"X"))
            self.assertEqual(cancelled["validation"]["counts"]["calendar_pending_cancelled"],1)
            self.assertEqual(cancelled["validation"]["counts"]["entries"],0)
            exits=fixture.simulate(event_calendar=Calendar(schedule(at=104,after=10),"X"))
            self.assertEqual(exits["validation"]["counts"]["closed_positions"],1)
        finally:
            fixture.doCleanups()

def outcome(targets,stops,censored,net):
    return dict(total=targets+stops+censored,complete=targets+stops,censored=censored,
                targets=targets,stops=stops,timeouts=0,completed_net_points=net)

def evaluation(a,b):
    return dict(eligible=True,evaluation=dict(mode="fixed_policy_walk_forward",policy_fitted=False,pooled_development=False,
        planned_folds=2,evaluated_folds=2,folds=[dict(index=i+1,holdout_start=10+i*10,holdout_end=20+i*10,status="evaluated",
            holdout=dict(overall=m,models={"M":m},uncovered_span_seconds=0)) for i,m in enumerate((a,b))]))

class DriftTests(unittest.TestCase):
    def check(self,r,**kw):
        return diagnose(r,**dict(dict(reference_folds=1,min_completed=5,max_target_drop=.15,
            max_expectancy_drop=1,max_censor_increase=.1),**kw))
    def test_decline_alert_and_no_trading(self):
        r=self.check(evaluation(outcome(8,2,0,50),outcome(2,8,5,-10)))
        self.assertEqual(r["status"],"alert")
        self.assertEqual(len(r["groups"]["M"]["alerts"]),3)
        self.assertFalse(r["execution_enabled"])
        self.assertIsNone(r["live_probability"])
    def test_insufficient_and_no_drift(self):
        a=outcome(8,2,0,50)
        self.assertEqual(self.check(evaluation(a,a))["status"],"stable_within_thresholds")
        self.assertEqual(self.check(evaluation(a,outcome(1,1,0,0)))["status"],"insufficient")
        r=evaluation(a,a)
        r["evaluation"]["folds"][1]["holdout"]["uncovered_span_seconds"]=1
        self.assertEqual(self.check(r)["status"],"insufficient")
    def test_overlapping_folds_rejected(self):
        r=evaluation(outcome(8,2,0,50),outcome(8,2,0,50))
        r["evaluation"]["folds"][1]["holdout_start"]=19
        with self.assertRaises(ValueError):
            self.check(r)

if __name__=="__main__":
    unittest.main()
