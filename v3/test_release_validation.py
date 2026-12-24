import json
from pathlib import Path
import tempfile
import unittest
from release_validation import run
from journal import Journal

class ReleaseValidationTests(unittest.TestCase):
    def test_integrated_smoke_is_not_qualification(self):
        with tempfile.TemporaryDirectory() as tmp:
            out=Path(tmp)/"smoke"
            r=run(out,duration=180)
            self.assertTrue(r["synthetic_checks_passed"],r.get("error"))
            self.assertFalse(r["live_trading_ready"])
            self.assertFalse(r["execution_enabled"])
            self.assertTrue(r["fixture_only"])
            self.assertEqual(r["external_validation"]["real_feed"],"pending")
            self.assertEqual(r["stages"]["forward_probe"]["details"]["closed_probe_positions"],1)
            self.assertEqual(r["stages"]["crash_recovery"]["details"]["fabricated_exits"],0)
            self.assertFalse(r["stages"]["qualification_and_operations"]["details"]["qualification_passed"])
            self.assertEqual(r["stages"]["dashboard_http"]["details"]["/operations"]["status"],200)
            self.assertEqual(json.loads((out/"release-report.json").read_text()),r)
            with self.assertRaises(FileExistsError):
                run(out,duration=180)
    def test_recovery_filter_keeps_order_and_bounds(self):
        with Journal(":memory:") as j:
            j.append("X","book",100,{"test":1},observed_ts=100)
            a=j.append("X","candidate",101,{"model":"p"},observed_ts=101)
            j.append("Y","candidate",101,{"model":"different"},observed_ts=101)
            b=j.append("X","risk",102,{"allowed":False},observed_ts=102)
            j.append("X","candidate",103,{"model":"later"},observed_ts=103)
            r=list(j.replay("X",through_seq=b,kinds=("candidate","risk")))
            self.assertEqual([e["seq"] for e in r],[a,b])
            self.assertEqual(list(j.replay("X",kinds=[])),[])
            with self.assertRaises(ValueError):
                list(j.replay("X",kinds=("nonexistent",)))
    def test_failure_preserved_in_report(self):
        with tempfile.TemporaryDirectory() as tmp:
            out=Path(tmp)/"bad"
            r=run(out,duration=100)
            self.assertFalse(r["synthetic_checks_passed"])
            self.assertEqual(r["stages"]["accelerated_recording"]["status"],"fail")
            self.assertFalse(r["execution_enabled"])
            self.assertTrue((out/"release-report.json").exists())

if __name__=="__main__":
    unittest.main()
