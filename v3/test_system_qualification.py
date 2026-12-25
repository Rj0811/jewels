import json
from pathlib import Path
import tempfile
import threading
import unittest
from unittest.mock import patch
from http.server import ThreadingHTTPServer
from urllib.request import urlopen

from api import handler
from automation import services,plan
from automation_config import load
from forward_shadow import step,read_report,campaign_identity
from journal import Journal
from research_pipeline import run as pipeline_run
from research_runner import digest
from system_qualification import evaluate,run,validate_config,drift,load_reference
from test_research_pipeline import config as pipeline_config
from test_shadow_filter import signal
from test_signal_quality import book
from test_strategy_allocation import TREND


def criteria():
    return dict(portfolio_scenario="fixed",required_models=[TREND],min_historical_complete=1,
                min_forward_complete=1,min_model_complete=1,min_recent_complete=1,min_evidence_folds=2,
                min_forward_seconds=1,max_reference_age_seconds=10000000,max_censor_fraction=.5,
                min_target_rate_lower=0,min_mean_net_points=0,min_forward_delta_points=0,
                max_mean_drop_points=2,max_target_drop=.5,max_unresolved_increase=.5,
                min_portfolio_return_fraction=0,max_portfolio_drawdown_fraction=.5,
                max_portfolio_risk_overruns=0,max_deterioration_folds=0)


class QualificationTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.addCleanup(self.tmp.cleanup)
        self.root=Path(self.tmp.name);self.db=self.root/"recording.sqlite";self.cfg=self.root/"automation.json"
        self.data=dict(symbol="X",work_dir="work",recording=dict(db="recording.sqlite",tick=1,target=10,stop=4,
             cost_points=.1,historical_bootstrap=False),research_pipeline=pipeline_config())
        with Journal(self.db) as j:
            book(j,7201,99,100)
            for t,high,win in [(7212,False,False),(7230,True,True),(7265,True,True),
                               (7312,False,False),(7330,True,True),(7365,True,True),
                               (7412,False,False),(7430,True,True),(7465,True,True)]:
                signal(j,t,high=high,win=win)
            book(j,7499,99,100)
        c=self.load()
        r=pipeline_run(c,7600);self.assertEqual(r["status"],"complete",r)
        self.folder=c["work_dir"]/"candidate-research"/r["run_id"]
        self.data["system_qualification"]=dict(reference_run_id=r["run_id"],
            reference_manifest_sha256=digest(self.folder/"manifest.json"),interval_seconds=300,criteria=criteria())
        threshold=json.loads((self.folder/"shadow-filter.json").read_text())["evaluation"]["selection"]["threshold"]
        self.assertIsNotNone(threshold)
        self.data["shadow"]=dict(campaign="qual-test",threshold=threshold,interval_seconds=10,horizon=6,max_gap=2,cost_points=.5)
        self.c=self.load()

    def load(self):
        self.cfg.write_text(json.dumps(self.data));return load(self.cfg)

    def forward(self):
        step(self.c,7601)
        with Journal(self.db) as j:
            signal(j,7612);signal(j,7623)
        step(self.c,7625)

    def test_verified_reference_and_forward_no_permission(self):
        self.forward()
        entry,reports,groups=load_reference(self.c)
        self.assertIn(TREND,groups)
        r=evaluate(self.c,7625)
        self.assertEqual(r["stages"]["reference"]["status"],"pass")
        self.assertEqual(r["stages"]["forward_contract"]["status"],"pass")
        self.assertEqual(r["stages"]["historical_forward_drift"]["status"],"pass")
        self.assertIn("model_"+TREND,r["stages"])
        self.assertNotEqual(r["status"],"manual_paper_review_eligible") # no previous week or allocation evidence
        self.assertFalse(r["paper_review_eligible"])
        self.assertFalse(r["execution_enabled"]);self.assertFalse(r["paper_trading_ready"])
        self.assertFalse(r["live_trading_ready"])
        r=run(self.c,7625)
        self.assertEqual(json.loads((self.c["work_dir"]/"system-qualification.json").read_text()),r)
        self.assertEqual(evaluate(self.c,8000)["stages"]["forward_contract"]["status"],"fail")

    def test_reference_before_campaign_and_hash_mismatch(self):
        self.forward()
        original=read_report(self.c["work_dir"]/"forward-shadow.json","X",configuration_id=self.c["configuration_id"],now=7625)
        with patch("system_qualification.forward_shadow.read_report",return_value=dict(original,started_at=7599)):
            r=evaluate(self.c,7625)
            self.assertEqual(r["status"],"disqualified")
            self.assertTrue(any(g["criterion"]=="historical reference frozen before campaign" and g["status"]=="fail"
                                for g in r["stages"]["forward_contract"]["gates"]))
            self.assertEqual(r["stages"]["historical_forward_drift"]["status"],"insufficient")
        p=self.folder/"portfolio-risk.json";p.write_text("{}")
        r=evaluate(self.c,7625)
        self.assertNotEqual(r["stages"]["reference"]["status"],"pass")
        self.assertFalse(r["paper_review_eligible"])

    def test_criteria_are_bound_to_new_campaign(self):
        step(self.c,7601)
        original=campaign_identity(self.c)
        self.data["system_qualification"]["criteria"]["min_forward_complete"]=2
        changed=self.load()
        self.assertNotEqual(original,campaign_identity(changed))
        with self.assertRaisesRegex(ValueError,"campaign settings changed"):
            step(changed,7602)
        self.assertEqual(plan(changed)["jobs"]["system_qualification"],300)
        self.assertIn("--system-qualification-config",services(dict(changed,dashboard_port=8765))["dashboard"])

    def test_forward_model_group_validation(self):
        self.forward()
        p=self.c["work_dir"]/"forward-shadow.json"
        r=json.loads(p.read_text());self.assertIn(TREND,r["model_groups"])
        r["model_groups"]={}
        p.write_text(json.dumps(r))
        self.assertEqual(read_report(p,"X",now=7625)["status"],"unavailable")

    def test_drift_sample_floor_and_disqualification(self):
        a=dict(complete=3,mean_net_points=5,target_rate_lower=.7,unresolved_fraction=.05)
        b=dict(complete=3,mean_net_points=1,target_rate_lower=.2,unresolved_fraction=.3)
        self.assertEqual(drift(a,b,criteria(),4)["status"],"insufficient")
        self.assertEqual(drift(a,b,criteria(),3)["status"],"fail")
        self.assertEqual(drift(a,a,criteria(),3)["status"],"pass")

    def test_all_gates_pass_then_drift_disqualifies_without_authority(self):
        self.forward()
        entry,reports,groups=load_reference(self.c)
        f=read_report(self.c["work_dir"]/"forward-shadow.json","X",configuration_id=self.c["configuration_id"],now=7625)
        # Controlled projections exercise the final decision logic; original
        # report integrity and actual groups are covered by the preceding tests.
        f["previous_7_ist_days"]=f["last_7_ist_days"]
        from system_qualification import historical_stages,Gates,compact
        stages,h=historical_stages(reports,criteria())
        for name in stages:
            g=Gates();g.add("synthetic corroborating evidence",True,"is",True);stages[name]=g.result()
        forward=compact(f["cumulative"]["filtered"])
        with patch("system_qualification.load_reference",return_value=(entry,reports,{TREND:forward})),             patch("system_qualification.historical_stages",return_value=(stages,forward)),             patch("system_qualification.forward_shadow.read_report",return_value=f):
            result=evaluate(self.c,7625)
            self.assertEqual(result["status"],"manual_paper_review_eligible",result["stages"])
            self.assertTrue(result["paper_review_eligible"])
            self.assertFalse(result["paper_trading_ready"]);self.assertFalse(result["execution_enabled"])
            f["last_7_ist_days"]={"filtered":dict(f["last_7_ist_days"]["filtered"],mean_net_points=-10)}
            after=evaluate(self.c,7625)
            self.assertEqual(after["status"],"disqualified")
            self.assertFalse(after["paper_review_eligible"])

    def test_api_recomputes_current_status_and_no_override(self):
        self.forward()
        server=ThreadingHTTPServer(("127.0.0.1",0),handler(self.db,"X",production_dir=self.c["work_dir"],
                   configuration_id=self.c["configuration_id"],system_qualification_config=self.c))
        th=threading.Thread(target=server.serve_forever,daemon=True);th.start()
        try:
            url=f"http://127.0.0.1:{server.server_port}"
            with urlopen(url+"/system-qualification?file=ignored") as f:
                r=json.load(f);self.assertFalse(r["paper_review_eligible"]);self.assertFalse(r["execution_enabled"])
                self.assertTrue(r["stages"])
            with urlopen(url) as f:self.assertIn(b'id="systemQualStages"',f.read())
        finally:server.shutdown();server.server_close();th.join()
        bad=dict(self.data["system_qualification"],reference_manifest_sha256="invalid")
        with self.assertRaises(ValueError):validate_config(bad)


if __name__=="__main__":unittest.main()
