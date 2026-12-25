import json
import random
import tempfile
import threading
import unittest
from datetime import datetime
from http.server import ThreadingHTTPServer
from pathlib import Path
from urllib.request import urlopen
from unittest.mock import patch

from api import handler
from journal import Journal
from regime import Bar
from runtime import Runtime
from signal_analytics import IST
from structure_discovery import (VERSION, aggregate, candidate_for, closed_suffix, consolidation,
                                 pools, raids, scan, zone_history)
from structure_analytics import analyze

BASE=1800000000


def bar(i,o,h,l,c):
    return Bar(BASE+i*60,o,h,l,c)


def base_bars(n=12):
    return [bar(i,100,101,99,100.5) for i in range(n)]


class DiscoveryTests(unittest.TestCase):
    def test_aggregation_drops_partial_and_gapped_buckets(self):
        bars=base_bars(15)
        a=aggregate(bars,60,300,BASE+13*60)
        self.assertEqual([b.ts for b in a],[BASE,BASE+300])
        self.assertEqual((a[0].open,a[0].high,a[0].low,a[0].close),(100,101,99,100.5))
        a=aggregate(bars[:7]+bars[8:],60,300,BASE+900)
        self.assertEqual([b.ts for b in a],[BASE+600])
        self.assertEqual(len(closed_suffix(bars[:7]+bars[8:],60,BASE+900)),7)

    def test_fvg_retest_then_inverse_only_on_later_bar(self):
        bars=base_bars()+[bar(12,100,105,99.5,104),bar(13,104,106,103,105)]
        zones=zone_history(bars,[])
        z=next(z for z in zones if z["kind"]=="FVG")
        self.assertEqual((z["low"],z["high"],z["formed_ts"],z["retest_ts"]),(101,103,BASE+14*60,None))
        bars.append(bar(14,103,104,102,103.5))
        z=next(z for z in zone_history(bars,[]) if z["kind"]=="FVG")
        self.assertEqual(z["retest_ts"],BASE+15*60)
        bars.append(bar(15,103,103.5,99,100))
        inverse=next(z for z in zone_history(bars,[]) if z["kind"]=="IFVG")
        self.assertEqual(inverse["direction"],"bearish")
        self.assertIsNone(inverse["retest_ts"])
        bars.append(bar(16,102,103,100,101))
        inverse=next(z for z in zone_history(bars,[]) if z["kind"]=="IFVG")
        self.assertEqual(inverse["retest_ts"],BASE+17*60)

    def test_ob_breaker_and_bpr(self):
        bars=base_bars()+[bar(12,101,102,99,100),bar(13,100,107,99,106),bar(14,106,108,104,107)]
        event=dict(kind="BOS",direction="bullish",ts=BASE+14*60,displacement=True)
        ob=next(z for z in zone_history(bars,[event]) if z["kind"]=="OB")
        self.assertEqual((ob["low"],ob["high"]),(99,102))
        self.assertIsNone(ob["retest_ts"])
        bars.append(bar(15,107,107.5,97,98))
        zones=zone_history(bars,[event])
        self.assertTrue(any(z["kind"]=="breaker" and z["retest_ts"] is None for z in zones))
        # Opposing gap overlapping the original FVG, even as it flips.
        bars=base_bars()+[bar(12,100,105,99.5,104),bar(13,104,106,103,105),
                          bar(14,105,105.5,99,100),bar(15,100,102,99,100)]
        z=next(z for z in zone_history(bars,[]) if z["kind"]=="BPR")
        self.assertEqual((z["low"],z["high"],z["direction"]),(102,103,"bearish"))

    def test_causal_pool_raid_first_touch_and_confirmation(self):
        levels=pools({"5m":{"swings":[dict(side="high",price=103,confirmed_ts=BASE+60),
                                            dict(side="high",price=103.02,confirmed_ts=BASE+120)]}},BASE,.01)
        bars=[bar(0,100,104,99,100),bar(1,100,102,99,101),bar(2,101,104,100,102)]
        r=raids(bars,levels)
        self.assertTrue(any(x["kind"]=="equal_levels" and x["ts"]==BASE+180 for x in r))
        # A prior exact touch consumes the pool; no retrospective second sweep.
        self.assertEqual(raids([bar(1,100,103,99,101),bar(2,101,104,100,102)],levels[:1]),[])
        self.assertTrue(consolidation(base_bars(13),BASE+13*60))

    def test_structural_risk_and_nearest_target(self):
        zone=dict(kind="FVG",low=101,high=102,retest_ts=BASE+60)
        pool=dict(side="low",price=90,confirmed_ts=BASE,scope="5m",kind="swing")
        raid=dict(extreme=103)
        c,reason=candidate_for("bearish",zone,[pool],[],raid,100,100.1,.1,.1,BASE+61,"liquidity_raid_reversal")
        self.assertIsNone(reason)
        self.assertEqual(c["side"],"SELL")
        self.assertAlmostEqual(c["stop_reference"],103.1)
        self.assertEqual(c["target_reference"],90)
        self.assertFalse(c["executable"])
        self.assertIsNone(c["live_probability"])
        near=dict(pool,price=99)
        self.assertEqual(candidate_for("bearish",zone,[pool,near],[],raid,100,100.1,.1,0,BASE+61,"x")[1],"insufficient_structural_reward_risk")
        self.assertEqual(candidate_for("bearish",zone,[pool],[bar(0,100,101,89,100)],raid,100,100.1,.1,0,BASE+61,"x")[1],"no_untouched_target")

    def test_scan_warmup_stale_and_future_excluded(self):
        bars=base_bars(25)
        settings=dict(bid=100,ask=100.1,tick=.01,quote_ts=BASE+25*60)
        now=BASE+25*60
        self.assertEqual(scan(bars[:5],[],now,**settings)["reasons"],["warming_up_or_stale_candles"])
        self.assertEqual(scan(bars,[],now,**dict(settings,quote_ts=now-6))["reasons"],["stale_or_wide_quote"])
        a=scan(bars,[],now,**settings)
        b=scan(bars+[bar(25,100,120,80,110)],[],now,**settings)
        self.assertEqual(a,b)
        self.assertEqual(a["biases"]["1h"],"unknown")
        self.assertFalse(a["execution_enabled"])

    def test_end_to_end_bearish_raid_shift_and_retest(self):
        # Deterministic synthetic fixture, not fitted to market returns.
        rng=random.Random(3)
        bars=[];price=100
        for i in range(232):
            move=rng.choice([-2,-1,-.5,-.2,.2,.5,1,2])
            if i%53 in range(35,43):
                move*=3
            close=round(max(20,price+move),1)
            bars.append(bar(i,price,round(max(price,close)+rng.choice([.1,.2,.5]),1),
                            round(min(price,close)-rng.choice([.1,.2,.5]),1),close))
            price=close
        now=bars[-1].ts+60
        five=aggregate(bars,60,300,now)
        settings=dict(bid=price-.02,ask=price+.02,quote_ts=now,tick=.1)
        report=scan(bars,five,now,**settings)
        c=next(c for c in report["candidates"] if c["model"]=="consolidation_raid_reversal")
        self.assertEqual(c["side"],"SELL")
        self.assertEqual(c["structure_event"]["kind"],"MSS_candidate")
        self.assertLess(c["raid"]["ts"],c["structure_event"]["ts"])
        self.assertLessEqual(c["structure_event"]["ts"],c["zone"]["formed_ts"])
        self.assertLess(c["zone"]["formed_ts"],c["trigger_ts"])
        self.assertGreater(c["stop_reference"],c["raid"]["extreme"])
        self.assertGreaterEqual(c["estimated_net_rr"],2)
        self.assertFalse(c["executable"])
        with Journal(":memory:") as j:
            r=Runtime(j,"X",.1)
            r.pipeline.bars[60].extend(bars)
            r.pipeline.bars[300].extend(five)
            r.pipeline.engine.quote(now,settings["bid"],settings["ask"])
            r.record_structure(now)
            events=list(j.replay("X"))
            self.assertEqual([e["kind"] for e in events],["structure_candidate","structure_scan"])
            self.assertEqual(events[0]["payload"],c)
            self.assertIsNone(r.pending_entry)

    def test_runtime_persists_separate_deduplicated_scan(self):
        with Journal(":memory:") as j:
            r=Runtime(j,"X",.01)
            r.pipeline.bars[60].extend(base_bars(25))
            now=BASE+25*60
            r.pipeline.engine.quote(now,100,100.1)
            r.record_structure(now)
            r.record_structure(now+.1)
            r.last_structure_scan=None
            r.record_structure(now+.2)
            self.assertEqual([e["kind"] for e in j.replay("X")],["structure_scan"])
            self.assertIsNone(r.pending_entry)
            # An independently recorded candidate must never be emitted as a legacy candidate.
            r.pipeline.bars[60].append(bar(25,100,101,99,100.5))
            next_now=now+60
            r.pipeline.engine.quote(next_now,100,100.1)
            fake=dict(version=VERSION,trigger_ts=next_now,reasons=[],candidates=[dict(model="test",side="BUY",executable=False)])
            with patch("structure_discovery.scan",return_value=fake):
                r.record_structure(next_now)
            self.assertEqual([e["kind"] for e in j.replay("X")],["structure_scan","structure_candidate","structure_scan"])
            self.assertIsNone(r.pending_entry)

    def test_paper_runtime_never_scans(self):
        with Journal(":memory:") as j:
            r=Runtime(j,"X",.01)
            r.paper=object()
            r.pipeline.bars[60].extend(base_bars(25))
            r.record_structure(BASE+25*60)
            self.assertEqual(list(j.replay("X")),[])


class StructureAnalyticsTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.path=Path(self.tmp.name)/"recording.sqlite"
        self.j=Journal(self.path)
        self.addCleanup(self.j.close)
        self.start=datetime(2026,12,24,tzinfo=IST).timestamp()

    def add(self,kind,t,p):
        self.j.append("X",kind,self.start+t,p,observed_ts=self.start+t)

    def candidate(self,t,side="BUY"):
        sign=1 if side=="BUY" else -1
        self.add("structure_candidate",t,dict(version=VERSION,model="raid",side=side,entry_reference=100,
                     stop_reference=100-4*sign,target_reference=100+12*sign,executable=False))

    def quote(self,t,bid,ask):
        self.add("quote",t,dict(bid=bid,ask=ask))

    def report(self,now=5000,cost=0):
        return analyze(self.path,"X","2026-12-24",now=self.start+now,cost_points=cost)

    def test_absolute_target_stop_and_reasons(self):
        self.candidate(10)
        self.quote(11,100,101)
        self.quote(12,111,112)
        self.quote(13,112,113)
        self.candidate(20,"SELL")
        self.quote(21,100,101)
        self.quote(22,104,105)
        self.add("structure_scan",23,dict(version=VERSION,reasons=["no_zone"],zone_counts={"FVG":2}))
        r=self.report(cost=.25)
        self.assertEqual(r["summary"]["outcomes"],{"target":1,"stop":1})
        self.assertEqual(r["signals"][0]["exit_price"],112)
        self.assertEqual(r["signals"][0]["net_points"],10.75)
        self.assertEqual(r["signals"][1]["net_points"],-5.25)
        self.assertEqual(r["rejection_reasons"],{"no_zone":1})
        self.assertFalse(r["execution_enabled"])

    def test_gap_reset_invalid_entry_pending(self):
        self.candidate(10);self.quote(11,99,100);self.quote(17,112,113)
        self.candidate(20);self.quote(21,99,100);self.add("feed_reset",22,{})
        self.candidate(30);self.quote(31,110,111)
        self.candidate(40);self.quote(41,99,100)
        r=self.report(now=42)
        self.assertEqual([x["status"] for x in r["signals"]],["censored","censored","invalid_entry","pending"])
        self.assertEqual([x["reason"] for x in r["signals"]],["quote_gap","feed_reset","structural_levels_or_reward_risk_changed","awaiting_forward_quotes"])

    def test_api_uses_recording_db(self):
        self.add("structure_scan",23,dict(version=VERSION,reasons=["no_zone"]))
        with ThreadingHTTPServer(("127.0.0.1",0),handler(self.path,"X",recording_db=self.path)) as server:
            worker=threading.Thread(target=server.serve_forever,daemon=True);worker.start()
            try:
                with urlopen(f"http://127.0.0.1:{server.server_port}/structure-discovery?date=2026-12-24") as response:
                    r=json.load(response)
                self.assertEqual(r["scans"],1)
            finally:
                server.shutdown();worker.join()
