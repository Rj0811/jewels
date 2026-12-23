import json
from pathlib import Path
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

from dashboard_data import read_reports
from journal import Journal
import research_runner as runner


class ResearchRunnerTests(unittest.TestCase):
    def setUp(self):
        tmp=tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root=Path(tmp.name)
        self.db=self.root/"source.sqlite"
        self.out=self.root/"report"
        self.config=dict(equity=10000,point_value=1,quantity_step=1,min_quantity=1,
                         max_quantity=10,cost_per_unit=.1)
        self.options=dict(start=100,end=220,train_seconds=40,test_seconds=40,
                          cost_points=.5,target=10,stop=4,horizon=6,max_gap=2,
                          cadence=1,min_samples=1,min_closed=1,calibration_min_folds=1)

    def write(self,invalid=False,reset=False):
        with Journal(self.db) as j:
            for t in range(100,221):
                if t==100 or (reset and t==160):
                    j.append("X","feed_reset",t,{"reason":"session_start" if t==100 else "feed_interrupted"},observed_ts=t)
                j.append("X","trade",t,dict(price=100,size=1,side="buy"),observed_ts=t)
                j.append("X","book",t,dict(buy=[dict(price=99,size=10)],sell=[dict(price=98 if invalid and t==110 else 100,size=10)]),observed_ts=t)

    def run_bundle(self,**kwargs):
        return runner.run(self.db,self.out,"X",1,self.config,**dict(self.options,**kwargs))

    def test_real_engines_and_dashboard_bundle(self):
        self.write()
        before=self.db.read_bytes()
        r=self.run_bundle()
        self.assertTrue(r["pipeline_completed"])
        self.assertFalse(r["evidence_gates_met"])
        self.assertEqual(r["snapshot"]["event_count"],243)
        self.assertEqual(r["stages"]["walk_forward"]["evaluated_folds"],2)
        self.assertFalse(r["stages"]["walk_forward"]["gates"]["sample_minimum"])
        self.assertTrue(r["stages"]["paper"]["gates"]["validation_complete"])
        self.assertFalse(r["execution_enabled"])
        self.assertIsNone(r["live_probability"])
        self.assertEqual(before,self.db.read_bytes())
        self.assertEqual(set(p.name for p in self.out.iterdir()),
                         set(runner.REPORT_FILES.values())|{"manifest.json"})
        paths=runner.bundle_paths(self.out,"X")
        reports=read_reports(paths,"X")["reports"]
        self.assertTrue(all(v["status"]=="ready" for v in reports.values()))
        self.assertEqual(r,json.loads((self.out/"manifest.json").read_text()))
        with self.assertRaises(ValueError):
            runner.bundle_paths(self.out,"Y")
        paths["audit"].write_text("{}")
        with self.assertRaises(ValueError):
            runner.bundle_paths(self.out,"X")

    def test_source_wal_snapshot_stays_fixed_during_stages(self):
        self.write()
        with Journal(self.db) as writer:
            # Committed rows remain in live WAL while the writer is open.
            writer.append("X","trade",221,dict(price=100,size=1,side="buy"),observed_ts=221)
            def progress(message):
                if message=="Running walk_forward":
                    writer.append("X","trade",222,dict(price=101,size=1,side="buy"),observed_ts=222)
            r=runner.run(self.db,self.out,"X",1,self.config,progress=progress,**self.options)
            self.assertEqual(r["snapshot"]["event_count"],244)
            q=json.loads((self.out/"audit.json").read_text())
            self.assertEqual(q["last_observed"],221)
            for name in ("walk.json","ablation.json","paper.json"):
                self.assertEqual(json.loads((self.out/name).read_text())["audit"],q)
            self.assertEqual(len(list(writer.replay("X"))),245)

    def test_bad_audit_blocks_all_stages(self):
        self.write(invalid=True)
        r=self.run_bundle()
        self.assertTrue(r["pipeline_completed"])
        self.assertFalse(r["evidence_gates_met"])
        self.assertTrue(all(v["status"]=="blocked" for v in r["stages"].values()))

    def test_reset_not_reclassified_as_strict_pass(self):
        self.write(reset=True)
        r=self.run_bundle()
        self.assertEqual(r["stages"]["audit"]["status"],"blocked")
        self.assertTrue(r["stages"]["audit"]["reset_only_recoverable"])
        self.assertEqual(r["stages"]["walk_forward"]["status"],"evaluated")
        self.assertFalse(r["evidence_gates_met"])

    def test_failed_stage_preserves_independent_reports(self):
        self.write()
        with patch("research_runner.walk_forward.walk_forward",side_effect=RuntimeError("fixture failure")):
            r=self.run_bundle()
        self.assertFalse(r["pipeline_completed"])
        self.assertEqual(r["stages"]["walk_forward"]["status"],"error")
        self.assertEqual(r["stages"]["ablation"]["status"],"evaluated")
        self.assertEqual(r["stages"]["paper"]["status"],"evaluated")
        self.assertFalse(r["evidence_gates_met"])
        self.assertEqual(read_reports(runner.bundle_paths(self.out,"X"),"X")["reports"]["walk_forward"]["status"],"blocked")

    def test_refuse_overwrite_or_bad_configuration(self):
        self.write()
        with self.assertRaises(ValueError):
            self.run_bundle(target=1)
        self.assertFalse(self.out.exists())
        self.out.mkdir()
        marker=self.out/"keep"
        marker.write_text("original")
        with self.assertRaises(FileExistsError):
            self.run_bundle()
        self.assertEqual(marker.read_text(),"original")

    def test_nonexistent_source_not_created_and_no_finished_bundle(self):
        with self.assertRaises(sqlite3.Error):
            self.run_bundle()
        self.assertFalse(self.db.exists())
        self.assertFalse((self.out/"manifest.json").exists())
        self.assertEqual(list(self.out.iterdir()),[])

    def test_command_line_nonzero_for_insufficient_evidence(self):
        self.write()
        cfg=self.root/"paper-config.json"
        cfg.write_text(json.dumps(self.config))
        cmd=[sys.executable,str(Path(runner.__file__).resolve()),"--db",str(self.db),
             "--out",str(self.out),"--symbol","X","--tick","1","--config",str(cfg)]
        for k,v in self.options.items():
            cmd.extend(["--"+k.replace("_","-"),str(v)])
        r=subprocess.run(cmd,capture_output=True,text=True,timeout=30)
        self.assertEqual(r.returncode,1,r.stderr)
        self.assertIn("Pinning",r.stderr)
        self.assertFalse(json.loads(r.stdout)["evidence_gates_met"])
        self.assertTrue((self.out/"manifest.json").is_file())
