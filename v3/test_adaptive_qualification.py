import copy
from datetime import date, timedelta
import json
from pathlib import Path
import tempfile
import threading
import unittest
from http.server import ThreadingHTTPServer
from urllib.request import urlopen

from adaptive_qualification import (MODE, REPORT_FILE, HISTORY_DIR, PLAN, common_sample,
                                    qualify, publish, read_report, validate_report)
from api import handler
from opportunity_review import MODE as REVIEW_MODE, midnight, summarize, PURGE_SECONDS
from structure_discovery import VERSION


def fixture(start="2026-12-15", *, holdout_reversal=False, days=3):
    d=date.fromisoformat(start)
    dates=[(d+timedelta(days=i*days)).isoformat() for i in range(3)]
    bounds=list(map(midnight,dates))
    seq=0
    parts={}
    for i,name in enumerate(("development","holdout")):
        lo,hi=bounds[i:i+2]
        rows=[]
        for day in range(days):
            for j in range(20):
                seq+=1
                ts=lo+86400*day+60+j*3700
                raid=j<11
                win=raid if not (i==1 and holdout_reversal) else not raid
                target=110 if raid else 112
                c=dict(model="liquidity_raid_reversal" if raid else "structure_continuation",
                       side="BUY",trigger_ts=ts-1,observed_ts=ts,entry_reference=100,
                       stop_reference=96,target_reference=target,estimated_net_rr=(target-100)/4,
                       raid={"ts":ts-60} if raid else None,biases={"5m":"bearish","15m":"unknown"},
                       version=VERSION,executable=False,execution_enabled=False,live_probability=None)
                exit_price=target if win else 96
                rows.append(dict(source="discovery",seq=seq,recorded_ts=ts,context={},candidate=c,
                                 comparison="no_candidate_at_snapshot",original_reasons=["test rejection"],
                                 later_match="no_later_same_side_record_in_window",status="target" if win else "stop",
                                 net_points=exit_price-100,entry=100,exit_price=exit_price,
                                 entry_ts=ts+1,exit_ts=ts+2))
        parts[name]=dict(start=lo,end=hi,rows=rows,**summarize(rows))
    return dict(schema_version=1,mode=REVIEW_MODE,status="evaluated",symbol="X",discovery_version=VERSION,
                timezone="IST",start_date=dates[0],cutoff_date=dates[1],end_date_exclusive=dates[2],
                source_end_seq=seq,tick=.1,cost_points=0,purge_seconds=PURGE_SECONDS,
                partitions=parts,independent_overlapping_observations=True,completeness_verified=False,
                execution_enabled=False,live_probability=None)


def recalc(source,name):
    part=source["partitions"][name]
    part.update(summarize(part["rows"]))


class AdaptiveTests(unittest.TestCase):
    def test_development_selects_only_one_holdout_policy(self):
        source=fixture()
        r=qualify(source,"X")
        self.assertEqual(r["selected_policy"],"raid_reversal_only")
        self.assertEqual(r["status"],"eligible_for_prospective_shadow_review")
        self.assertTrue(r["holdout"]["passes"])
        self.assertEqual(r["holdout"]["selected_complete"],33)
        self.assertEqual(r["holdout"]["complete"],60)
        self.assertAlmostEqual(r["holdout"]["paired_mean_delta_r"],27/60)
        self.assertEqual(r["holdout"]["policy"],r["selected_policy"])
        self.assertFalse(r["execution_enabled"])
        self.assertFalse(r["automatic_promotion"])
        self.assertTrue(r["retrospective_holdout"])
        self.assertIsNone(r["live_probability"])
        self.assertEqual(validate_report(r,"X"),r)

    def test_holdout_failure_does_not_choose_alternate(self):
        r=qualify(fixture(holdout_reversal=True),"X")
        self.assertEqual(r["selected_policy"],"raid_reversal_only")
        self.assertEqual(r["status"],"holdout_rejected")
        self.assertFalse(r["holdout"]["gates"]["paired_improvement"])
        self.assertFalse(r["holdout"]["gates"]["positive_stressed_expectancy"])
        self.assertEqual(r["development"],qualify(fixture(),"X")["development"])

    def test_insufficient_days_and_samples_no_holdout(self):
        r=qualify(fixture(days=1),"X")
        self.assertEqual(r["status"],"no_development_proposal")
        self.assertIsNone(r["selected_policy"])
        self.assertIsNone(r["holdout"])
        self.assertIsNone(r["evidence"]["holdout"])
        self.assertFalse(r["development"]["raid_reversal_only"]["gates"]["selected_sample"])

    def test_common_schedule_includes_unresolved_and_uses_first_candidate(self):
        s=fixture()
        p=s["partitions"]["development"]
        first=p["rows"][0]
        first["status"]="censored"
        first["net_points"]=None
        second=copy.deepcopy(p["rows"][1])
        second["recorded_ts"]=first["recorded_ts"]+1
        second["seq"]=999
        second["candidate"]["trigger_ts"]=second["candidate"]["observed_ts"]=second["recorded_ts"]
        p["rows"].append(second)
        recalc(s,"development")
        sample=common_sample(p,0)
        self.assertEqual(sample["skipped_overlap"],1)
        self.assertEqual(sample["rows"][0]["status"],"censored")
        self.assertFalse(any(r["seq"]==999 for r in sample["rows"]))
        self.assertIsNone(sample["rows"][0]["net_r"])

    def test_censor_gate_blocks_development(self):
        s=fixture()
        for r in s["partitions"]["development"]["rows"][:8]:
            r.update(status="censored",net_points=None)
        recalc(s,"development")
        r=qualify(s,"X")
        self.assertFalse(r["development"]["raid_reversal_only"]["gates"]["baseline_unresolved"])
        self.assertIsNone(r["holdout"])

    def test_purge_integrity_and_result_integrity(self):
        s=fixture()
        p=s["partitions"]["development"]
        last=copy.deepcopy(p["rows"][-1])
        last["recorded_ts"]=p["end"]-1
        last["candidate"]["observed_ts"]=last["candidate"]["trigger_ts"]=last["recorded_ts"]
        p["rows"].append(last)
        recalc(s,"development")
        with self.assertRaisesRegex(ValueError,"unpurged"):
            qualify(s,"X")
        s=fixture()
        s["partitions"]["development"]["rows"][0]["net_points"]=1000
        recalc(s,"development")
        with self.assertRaisesRegex(ValueError,"inconsistent completed"):
            qualify(s,"X")

    def test_daily_concentration_rejected(self):
        s=fixture()
        # Only one day produces an improvement: on the other two days
        # skipped candidates break even (not marked as a complete win).
        p=s["partitions"]["development"]
        for r in p["rows"][20:]:
            if not r["candidate"]["raid"]:
                r.update(status="timeout",net_points=0,exit_price=100,exit_ts=r["entry_ts"]+3600)
        recalc(s,"development")
        r=qualify(s,"X")
        gates=r["development"]["raid_reversal_only"]["gates"]
        self.assertFalse(gates["daily_stability"])
        self.assertFalse(gates["leave_one_day_out"])
        self.assertIsNone(r["holdout"])

    def test_stress_blocks_small_positive_expectancy(self):
        s=fixture()
        for r in s["partitions"]["development"]["rows"]:
            if r["candidate"]["raid"]:
                r.update(status="timeout",net_points=.2,exit_price=100.2,exit_ts=r["entry_ts"]+3600)
        recalc(s,"development")
        view=qualify(s,"X")["development"]["raid_reversal_only"]
        self.assertGreater(view["selected_mean_r"],0)
        self.assertLess(view["selected_stressed_mean_r"],0)
        self.assertFalse(view["gates"]["positive_stressed_expectancy"])

    def test_saved_history_overlap_idempotency_and_fresh_window(self):
        with tempfile.TemporaryDirectory() as td:
            root=Path(td)
            source=fixture()
            first=publish(source,"X",root)
            self.assertEqual(publish(source,"X",root),first)
            self.assertEqual(len(list((root/HISTORY_DIR).glob("*.json"))),1)
            changed=copy.deepcopy(source)
            changed["source_end_seq"]+=1
            with self.assertRaisesRegex(ValueError,"overlaps"):
                publish(changed,"X",root)
            self.assertEqual(json.loads((root/REPORT_FILE).read_text()),first)
            fresh=publish(fixture("2026-12-18"),"X",root)
            self.assertEqual(fresh["cutoff_date"],"2026-12-21")
            self.assertEqual(len(list((root/HISTORY_DIR).glob("*.json"))),2)

    def test_no_selection_does_not_reserve_holdout(self):
        with tempfile.TemporaryDirectory() as td:
            blocked=fixture()
            for r in blocked["partitions"]["development"]["rows"]:
                r.update(status="censored",net_points=None)
            recalc(blocked,"development")
            self.assertIsNone(publish(blocked,"X",td)["holdout"])
            self.assertTrue(publish(fixture(),"X",td)["holdout"]["passes"])

    def test_api_and_modified_summary_rejected(self):
        with tempfile.TemporaryDirectory() as td:
            root=Path(td)
            r=publish(fixture(),"X",root)
            with ThreadingHTTPServer(("127.0.0.1",0),handler(root/"not-used.sqlite","X",production_dir=root)) as server:
                t=threading.Thread(target=server.serve_forever,daemon=True);t.start()
                try:
                    with urlopen(f"http://127.0.0.1:{server.server_port}/adaptive-qualification") as response:
                        data=json.load(response)
                    self.assertEqual(data["mode"],MODE)
                    self.assertNotIn("evidence",data)
                    self.assertEqual(data["selected_policy"],"raid_reversal_only")
                    with urlopen(f"http://127.0.0.1:{server.server_port}/dashboard.js") as response:
                        self.assertIn(b"/adaptive-qualification",response.read())
                finally:
                    server.shutdown();t.join()
            r["holdout"]["passes"]=False
            (root/REPORT_FILE).write_text(json.dumps(r))
            self.assertEqual(read_report(root,"X")["status"],"unavailable")

    def test_source_and_saved_flags_fail_closed(self):
        source=fixture()
        source["execution_enabled"]=True
        with self.assertRaises(ValueError):
            qualify(source,"X")
        r=qualify(fixture(),"X")
        r["automatic_promotion"]=True
        with self.assertRaises(ValueError):
            validate_report(r,"X")
