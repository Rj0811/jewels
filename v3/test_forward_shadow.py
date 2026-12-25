import json
from pathlib import Path
import sqlite3
import tempfile
import threading
import unittest
from contextlib import closing
from http.server import ThreadingHTTPServer
from urllib.request import urlopen
from unittest.mock import patch

from api import handler
from assistant import explain
from automation import services,plan
from automation_config import load
from forward_shadow import step,read_report,paths,validate_config,comparison
from journal import Journal
from test_signal_quality import snapshot,book


def signal(j,t,*,high=True,scored=True):
    s=snapshot(t)
    if not high:
        s["evidence"]["current"]["delta_fraction"]=0
        s["liquidity"]["imbalance"]=0
    c=s["candidate"]
    seq=j.append("X","candidate",c["trigger_ts"],c,observed_ts=t)
    if scored:j.append("X","intelligence",t,explain(s),observed_ts=t)
    return seq,s


class ForwardShadowTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.addCleanup(self.tmp.cleanup)
        self.root=Path(self.tmp.name);self.db=self.root/"recording.sqlite";self.cfg=self.root/"automation.json"
        self.data=dict(symbol="X",work_dir="operations",recording=dict(db="recording.sqlite",tick=1,target=10,stop=4,cost_points=.1,historical_bootstrap=False),
                       shadow=dict(campaign="test-1",threshold=80,interval_seconds=10,horizon=6,max_gap=2,cost_points=.5))
        with Journal(self.db) as j:
            signal(j,7180);book(j,7181,99,100);book(j,7182,110,111)
        self.c=self.load();self.c["work_dir"].mkdir()
    def load(self):
        self.cfg.write_text(json.dumps(self.data));return load(self.cfg)
    def start(self):
        before=self.db.read_bytes();r=step(self.c,7200)
        self.assertEqual(self.db.read_bytes(),before)
        self.assertEqual(r["cumulative"]["baseline"]["candidates"],0)
        self.assertEqual(r["start_seq"],r["through_seq"])
        return r

    def test_incremental_independent_decisions_restart_and_outcomes(self):
        self.start()
        with Journal(self.db) as j:
            low,s=signal(j,7202,high=False)
        r=step(self.c,7202.5)
        self.assertEqual(r["cumulative"]["baseline"]["pending"],1)
        self.assertEqual(r["cumulative"]["filtered"]["rejected_below_threshold"],1)
        self.assertIsNone(r["cumulative"]["baseline"]["total_net_points"])
        with Journal(self.db) as j:
            book(j,7203,99,100);book(j,7204,96,97)
            high,_=signal(j,7205)
            j.append("X","candidate",s["candidate"]["trigger_ts"],s["candidate"],observed_ts=7206)
            book(j,7206,99,100);book(j,7207,110,111)
        r=step(self.c,7207.5)
        m=r["cumulative"]
        self.assertEqual(m["baseline"]["complete"],1)
        self.assertEqual(m["baseline"]["total_net_points"],-4.5)
        self.assertEqual(m["baseline"]["skipped_overlap"],1)
        self.assertEqual(m["filtered"]["complete"],1)
        self.assertEqual(m["filtered"]["total_net_points"],9.5)
        self.assertEqual(m["newly_admitted"]["positive"],1)
        self.assertEqual(m["baseline_only_rejected"]["negative"],1)
        self.assertEqual(r["duplicate_records"],1)
        self.assertEqual(r["last_7_ist_days"],m)
        self.assertEqual(r["recent"][0]["seq"],high)
        ledger,report=paths(self.c)
        check=read_report(report,"X",configuration_id=self.c["configuration_id"],now=7208)
        self.assertEqual(check["status"],"ready")
        again=step(self.c,7208)
        self.assertEqual(again["cumulative"],m)
        with closing(sqlite3.connect(ledger)) as db:self.assertEqual(db.execute("SELECT COUNT(*) FROM shadow_observations").fetchone()[0],2)

    def test_tail_candidate_waits_for_intelligence_or_grace(self):
        self.start()
        with Journal(self.db) as j:seq,s=signal(j,7202,scored=False)
        r=step(self.c,7203)
        self.assertTrue(r["backlog"])
        self.assertEqual(r["cumulative"]["baseline"]["candidates"],0)
        with Journal(self.db) as j:j.append("X","intelligence",7202,explain(s),observed_ts=7202)
        r=step(self.c,7204)
        self.assertFalse(r["backlog"])
        self.assertEqual(r["recent"][0]["score"],81.5)
        with Journal(self.db) as j:signal(j,7215,scored=False)
        r=step(self.c,7220)
        self.assertEqual(r["recent"][0]["filtered"],"rejected_unscored")
        self.assertEqual(r["cumulative"]["baseline"]["censored"],1)
        self.assertEqual(r["cumulative"]["baseline"]["pending"],1)

    def test_reset_and_no_early_censor_no_cross_reset(self):
        self.start()
        with Journal(self.db) as j:
            signal(j,7202);book(j,7203,99,100)
            j.append("X","feed_reset",7204,{"reason":"feed_interrupted"},observed_ts=7204)
            book(j,7205,110,111)
        a=step(self.c,7206)
        self.assertEqual(a["cumulative"]["baseline"]["pending"],1)
        b=step(self.c,7212)
        self.assertEqual(b["cumulative"]["baseline"]["censored"],1)
        self.assertEqual(b["cumulative"]["filtered"]["censored"],1)
        self.assertIsNone(b["cumulative"]["filtered"]["total_net_points"])

    def test_campaign_pin_config_change_and_source_checkpoint(self):
        r=self.start()
        self.data["shadow"]["threshold"]=90
        changed=self.load()
        with self.assertRaisesRegex(ValueError,"campaign settings changed"):step(changed,7201)
        self.data["shadow"]["threshold"]=80;self.c=self.load()
        with closing(sqlite3.connect(self.db)) as db:
            db.execute("UPDATE events SET payload='{}' WHERE seq=?",(r["start_seq"],));db.commit()
        with self.assertRaisesRegex(ValueError,"checkpoint changed"):step(self.c,7202)
        self.data["shadow"]["campaign"]="test-2";changed=self.load()
        self.assertEqual(step(changed,7203)["cumulative"]["baseline"]["candidates"],0)

    def test_config_opt_in_status_report_and_corruption(self):
        self.assertIn("shadow",services(self.c));self.assertTrue(plan(self.c)["shadow_enabled"])
        self.assertFalse(plan(self.c)["execution_enabled"])
        self.data["shadow"]=None;off=self.load()
        self.assertNotIn("shadow",services(off))
        self.assertFalse(plan(off)["shadow_enabled"])
        self.data["shadow"]=self.c["shadow"];self.c=self.load()
        self.start()
        _,path=paths(self.c)
        self.assertEqual(read_report(path,"X",now=7400)["status"],"stale")
        self.assertEqual(read_report(path,"X",now=7201,configuration_id="different")["status"],"configuration_mismatch")
        server=ThreadingHTTPServer(("127.0.0.1",0),handler(self.db,"X",production_dir=self.c["work_dir"]))
        th=threading.Thread(target=server.serve_forever,daemon=True);th.start()
        try:
            url=f"http://127.0.0.1:{server.server_port}"
            with urlopen(url+"/forward-shadow?file=ignored") as response:self.assertEqual(json.load(response)["status"],"stale")
            with urlopen(url) as response:self.assertIn(b'id="forwardShadowRecent"',response.read())
        finally:server.shutdown();server.server_close();th.join()
        r=json.loads(path.read_text());r["cumulative"]["baseline"]["complete"]=1;path.write_text(json.dumps(r))
        self.assertEqual(read_report(path,"X",now=7201)["status"],"unavailable")

    def test_batch_checkpoint_progress_and_lease(self):
        self.start()
        with Journal(self.db) as j:
            for t in (7202,7215,7228):signal(j,t)
        with patch("forward_shadow.BATCH",1):
            a=step(self.c,7230);b=step(self.c,7231);r=step(self.c,7232)
        self.assertTrue(a["backlog"]);self.assertTrue(b["backlog"]);self.assertFalse(r["backlog"])
        self.assertEqual(r["cumulative"]["baseline"]["candidates"],3)
        from journal import writer_lease
        ledger,_=paths(self.c)
        with writer_lease(ledger),self.assertRaises(ValueError):step(self.c,7233)

    def test_descriptive_weekly_comparison_requires_evidence(self):
        def m(mean,complete=20,pending=0,censored=0):
            return dict(mean_net_points=mean,complete=complete,pending=pending,censored=censored,
                        attempted=complete+pending+censored)
        recent=dict(baseline=m(3),filtered=m(1))
        previous=dict(filtered=m(2))
        r=comparison(recent,previous)
        self.assertEqual(r["filtered_vs_baseline"],dict(status="lower_mean",mean_delta_points=-2))
        self.assertEqual(r["filtered_vs_previous_week"],dict(status="lower_mean",mean_delta_points=-1))
        recent["filtered"]=m(1,complete=19)
        self.assertEqual(comparison(recent,previous)["filtered_vs_baseline"]["status"],"insufficient")
        recent["filtered"]=m(1,pending=5)
        self.assertEqual(comparison(recent,previous)["filtered_vs_previous_week"]["status"],"insufficient")

    def test_settings_require_reviewed_fields(self):
        for key,value in (("campaign","../bad"),("threshold",0),("interval_seconds",1),("horizon",3601),("max_gap",6),("cost_points",-1)):
            with self.subTest(key=key),self.assertRaises(ValueError):validate_config(dict(self.c["shadow"],**{key:value}))


if __name__=="__main__":unittest.main()
