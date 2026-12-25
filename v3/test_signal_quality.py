import json
from pathlib import Path
import tempfile
import threading
import unittest
from http.server import ThreadingHTTPServer
from urllib.request import urlopen

from api import handler
from assistant import explain
from journal import Journal
from signal_quality import capture, verified, recorded, WEIGHTS, FRAMES
from quality_validation import run, read_report, summarize


def snapshot(t=7210,side="BUY",model="trend_pullback_candidate"):
    sign=1 if side=="BUY" else -1;direction="bullish" if sign==1 else "bearish"
    candidate=dict(model=model,side=side,observed_ts=t,trigger_ts=t-30,
                   entry_reference=100,target_reference=100+sign*10,stop_reference=100-sign*4,executable=False)
    return dict(observed_ts=t,candidate=candidate,market=dict(bid=99.8,ask=100,quote_fresh=True),
        regime=dict(regime=direction+"_trend",volatility="normal"),
        evidence=dict(ready=True,current=dict(delta_fraction=.6*sign,buy_stacks=[[1,2,3]]*3 if sign==1 else [],
                                            sell_stacks=[[1,2,3]]*3 if sign==-1 else [])),
        liquidity=dict(fresh=True,imbalance=.4*sign),
        readiness={k:True for k in ("profile_warmup","quote_fresh","trade_coverage","regime_ready",
                   "structure_ready","higher_structure_ready","evidence_ready","liquidity_fresh")},
        intelligence_context=dict(timeframes={k:dict(bias=direction,ready=True,fresh=True,last_close_ts=t//v*v) for k,v in FRAMES.items()}))


def settings():
    return dict(start=7200,cutoff=7240,end=7280,horizon=6,max_gap=2,cost_points=.5,min_complete=1,max_censor_rate=.2)


def signal(j,t,*,score=True,side="BUY",model="trend_pullback_candidate"):
    s=snapshot(t,side,model);c=s["candidate"]
    seq=j.append("X","candidate",c["trigger_ts"],c,observed_ts=t)
    if score:j.append("X","intelligence",t,explain(s),observed_ts=t)
    return seq,c


def book(j,t,bid,ask):
    j.append("X","book",t,dict(buy=[dict(price=bid,size=5)],sell=[dict(price=ask,size=5)]),observed_ts=t)


class QualityTests(unittest.TestCase):
    def test_weighted_symmetry_and_no_authority(self):
        b=capture(snapshot());s=capture(snapshot(side="SELL"))
        self.assertEqual(sum(WEIGHTS.values()),100)
        self.assertEqual(b["score"],s["score"])
        self.assertAlmostEqual(b["score"],81.5)
        self.assertEqual(b["score"],sum(b["components"].values()))
        self.assertFalse(b["execution_enabled"])
        self.assertIsNone(b["live_probability"])
        r=explain(snapshot());self.assertEqual(r["decision"],"WAIT");self.assertFalse(r["execution_authority"])
        self.assertEqual(r["signal_quality"],b)

    def test_model_specific_context_and_missing(self):
        s=snapshot(model="sweep_reversal");s["regime"]["regime"]="balanced"
        self.assertEqual(capture(s)["components"]["regime_fit"],15)
        s["regime"]["regime"]="bullish_trend"
        self.assertEqual(capture(s)["components"]["regime_fit"],0)
        s=snapshot(model="breakout_expansion_candidate");s["regime"]["volatility"]="expansion"
        self.assertEqual(capture(s)["components"]["regime_fit"],15)
        s=snapshot();s["intelligence_context"]["timeframes"]["1h"]["last_close_ts"]=10800
        self.assertEqual(capture(s)["components"]["timeframe_alignment"],15)
        s["intelligence_context"]["timeframes"]["1m"]["last_close_ts"]=7140
        self.assertEqual(capture(s)["status"],"unavailable")
        s=snapshot();s["readiness"]["trade_coverage"]=False
        self.assertIsNone(capture(s)["score"])
        self.assertIsNone(capture({})["score"])

    def test_directional_conflict_and_tamper(self):
        s=snapshot();s["evidence"]["current"]["delta_fraction"]=-.6;s["liquidity"]["imbalance"]=-.5
        q=capture(s);self.assertEqual(q["components"]["orderflow_delta"],0);self.assertEqual(q["components"]["depth_alignment"],0)
        self.assertEqual(verified(q,s["candidate"]),q)
        q["score"]+=1
        self.assertEqual(verified(q,s["candidate"])["status"],"unavailable")
        q=capture(s);q["inputs"]["frame_close_ts"]["1h"]=10800
        self.assertEqual(verified(q,s["candidate"])["status"],"unavailable")
        q=capture(s);s["candidate"]["trigger_ts"]-=1
        self.assertEqual(verified(q,s["candidate"])["reason"],"candidate_identity_mismatch")

    def test_exact_same_receipt_context(self):
        with Journal(":memory:") as j:
            seq,c=signal(j,7210)
            self.assertEqual(recorded(j.db,"X",seq,7210,c)["status"],"scored")
            seq,c=signal(j,7220,score=False)
            j.append("X","intelligence",7221,explain(snapshot(7220)),observed_ts=7221)
            self.assertEqual(recorded(j.db,"X",seq,7220,c)["status"],"unavailable")

    def test_historical_split_overlap_unknown_and_report(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp);db=root/"recording.sqlite";report=root/"quality-validation.json"
            with Journal(db) as j:
                signal(j,7202);book(j,7203,99,100);book(j,7204,110,111)
                signal(j,7205);signal(j,7235)
                signal(j,7241,score=False);book(j,7242,99,100);book(j,7243,110,111)
                signal(j,7245)
                signal(j,7255);book(j,7256,99,100)
                j.append("X","feed_reset",7257,dict(reason="feed_interrupted"),observed_ts=7257)
                book(j,7258,110,111)
                signal(j,7268);book(j,7269,99,100);book(j,7270,110,111)
            before=db.read_bytes();r=run(db,"X",settings())
            self.assertEqual(before,db.read_bytes())
            self.assertEqual([x["status"] for x in r["rows"]],["target","skipped_overlap","purged_boundary","target","skipped_overlap","censored","target"])
            self.assertEqual(r["summary"]["holdout"]["buckets"]["unscored"]["targets"],1)
            self.assertEqual(r["summary"]["holdout"]["buckets"]["80-100"]["censored"],1)
            self.assertEqual(r["summary"]["development"]["overall"]["mean_net_points"],9.5)
            self.assertFalse(r["policy_fitted"])
            report.write_text(json.dumps(r))
            self.assertEqual(read_report(report,"X")["status"],"ready")
            self.assertEqual(read_report(report,"Y")["status"],"unavailable")
            server=ThreadingHTTPServer(("127.0.0.1",0),handler(db,"X",production_dir=root))
            th=threading.Thread(target=server.serve_forever,daemon=True);th.start()
            try:
                with urlopen(f"http://127.0.0.1:{server.server_port}/quality-validation?file=ignored") as response:
                    self.assertEqual(json.load(response)["status"],"ready")
                with urlopen(f"http://127.0.0.1:{server.server_port}/") as response:
                    self.assertIn(b'id="qualityBuckets"',response.read())
            finally:server.shutdown();server.server_close();th.join()
            r["rows"][0]["quality"]["score"]=99;r["summary"]=summarize(r["rows"],settings())
            report.write_text(json.dumps(r));self.assertEqual(read_report(report,"X")["status"],"unavailable")

    def test_daily_score_recorded_without_paper(self):
        from signal_analytics import analyze
        with tempfile.TemporaryDirectory() as tmp:
            db=Path(tmp)/"recording.sqlite"
            with Journal(db) as j:
                signal(j,7210);book(j,7211,99,100);book(j,7212,110,111)
                signal(j,7230,score=False);book(j,7231,99,100);book(j,7232,110,111)
            r=analyze(db,"X","1970-01-01",cost_points=.5,now=8000)
            self.assertEqual(r["signals"][0]["signal_quality"]["score"],81.5)
            self.assertIsNone(r["signals"][1]["signal_quality"]["score"])
            self.assertFalse(r["execution_enabled"])

    def test_stale_and_delayed_market_quotes_censor(self):
        with tempfile.TemporaryDirectory() as tmp:
            db=Path(tmp)/"recording.sqlite"
            with Journal(db) as j:
                signal(j,7202)
                j.append("X","book",7201,dict(buy=[dict(price=99,size=5)],sell=[dict(price=100,size=5)]),observed_ts=7203)
                book(j,7204,110,111)
            r=run(db,"X",settings())
            self.assertEqual(r["rows"][0]["status"],"censored")


if __name__=="__main__":unittest.main()
