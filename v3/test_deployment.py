import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import patch

from automation_config import load
from automation_jobs import backup_one
from deployment import install,interpreter,journal_storage,maintenance,main
from journal import Journal
from launcher_control import request,stop_requested
from research_runner import write_json


class DeploymentTests(unittest.TestCase):
    def setUp(self):
        t=tempfile.TemporaryDirectory();self.addCleanup(t.cleanup)
        self.root=Path(t.name);self.config=self.root/"config.json"
        self.db=self.root/"recording.sqlite";self.work=self.root/"ops"
        self.config.write_text(json.dumps(dict(symbol="X",work_dir="ops",
            recording=dict(db="recording.sqlite",tick=1,target=10,stop=4,historical_bootstrap=False,cost_points=.1))))
        self.c=load(self.config)

    def write(self):
        with Journal(self.db) as j:
            j.append("X","trade",100,dict(price=100,size=1,side="buy"),observed_ts=100)

    def state(self,**overrides):
        self.work.mkdir(exist_ok=True)
        now=time.time()
        data=dict(schema_version=1,mode="automation_status",symbol="X",state="running",
            started_at=now-10,checked_at=now-1,run_id="a"*32,configuration_id=self.c["configuration_id"],
            execution_enabled=False,live_probability=None,live_trading_ready=False,services={})
        data.update(overrides);write_json(self.work/"launcher.json",data)
        return data

    def test_stop_before_start_never_creates_work_directory(self):
        self.assertEqual(request(self.c,wait_seconds=0)["status"],"not_running")
        self.assertFalse(self.work.exists())

    def test_request_is_bound_to_exact_run_and_configuration(self):
        r=self.state()
        self.assertEqual(request(self.c,wait_seconds=0)["status"],"requested")
        self.assertTrue(stop_requested(self.c,r["run_id"],r["started_at"]))
        self.assertFalse(stop_requested(self.c,"b"*32,r["started_at"]))
        self.assertFalse(stop_requested(dict(self.c,configuration_id="other"),r["run_id"],r["started_at"]))
        self.assertFalse(stop_requested(self.c,r["run_id"],time.time()+1))
        self.state(run_id="b"*32)
        self.assertFalse(stop_requested(self.c,"b"*32,r["started_at"]))

    def test_stale_status_wrong_identity_and_legacy_status_rejected(self):
        for changes in (dict(checked_at=time.time()-100),dict(configuration_id="bad"),dict(run_id=None)):
            self.state(**changes)
            with self.assertRaises(ValueError):
                request(self.c,wait_seconds=0)
            self.assertFalse((self.work/"stop-request.json").exists())

    def test_stop_wait_confirmation_and_timeout(self):
        r=self.state()
        def complete(seconds):
            self.state(run_id=r["run_id"],state="stopped",shutdown_forced=False)
        outcome=request(self.c,wait_seconds=1,sleep=complete)
        self.assertEqual(outcome["status"],"stopped")
        self.assertFalse(outcome["shutdown_forced"])
        self.state()
        timer=iter([0,1])
        self.assertEqual(request(self.c,wait_seconds=1,monotonic=lambda:next(timer))["status"],"stop_not_confirmed")

    def test_maintenance_read_only_and_verified_backup(self):
        self.write();before=self.db.read_bytes()
        backup=backup_one(self.db,self.work/"backups"/"recording","X",1)
        p=self.work/"backups"/"recording"/backup["name"]/"journal.sqlite"
        saved=p.read_bytes()
        result=maintenance(self.c,True,True)
        row=result["journals"]["recording"]
        self.assertTrue(row["quick_check"])
        self.assertEqual(row["latest_named_backup"]["status"],"verified")
        self.assertEqual(self.db.read_bytes(),before)
        self.assertEqual(p.read_bytes(),saved)
        p.write_bytes(saved+b"tamper")
        self.assertEqual(maintenance(self.c,True,True)["journals"]["recording"]["latest_named_backup"]["status"],"unavailable_or_invalid")
        self.assertTrue(p.exists())

    def test_missing_or_invalid_journal_not_created_or_repaired(self):
        self.assertEqual(journal_storage(self.db,"X")["status"],"missing")
        self.assertFalse(self.db.exists())
        self.db.write_bytes(b"not sqlite")
        self.assertEqual(journal_storage(self.db,"X",True)["status"],"unavailable")
        self.assertEqual(self.db.read_bytes(),b"not sqlite")

    def test_install_only_new_or_owned_environment(self):
        path=self.root/"env";commands=[]
        def fake(cmd,check):
            commands.append(cmd)
            if "-m" in cmd and "venv" in cmd:
                (path/"pyvenv.cfg").touch()
                exe=interpreter(path);exe.parent.mkdir();exe.touch()
        installed=install(path,runner=fake)
        self.assertEqual(installed["status"],"installed")
        self.assertEqual(len(commands),3)
        self.assertIn("requirements.txt",commands[1][-1])
        install(path,runner=fake)
        self.assertEqual(len(commands),5)
        foreign=self.root/"foreign";foreign.mkdir()
        with self.assertRaises(ValueError):
            install(foreign,runner=fake)
        self.assertEqual(len(commands),5)

    def test_validation_rejects_symbol_before_using_database(self):
        p=self.root/"plan.json";p.write_text(json.dumps(dict(symbol="WRONG",tick=1)))
        with self.assertRaises(SystemExit) as result:
            main(["validate","--config",str(self.config),"--plan",str(p),"--out",str(self.root/"campaign")])
        self.assertEqual(result.exception.code,2)
        self.assertFalse(self.db.exists())
        self.assertFalse((self.root/"campaign").exists())

    @unittest.skipIf(os.name=="nt","Actual process-group shutdown requires Windows console validation")
    def test_actual_supervisor_process_cooperative_stop(self):
        # The real launcher owns the lease but starts only a local sleeping
        # child. No network, order, data feed or user process is touched.
        code="""import sys
from automation_config import load
from journal import writer_lease
import automation
c=load(sys.argv[1])
c['work_dir'].mkdir()
child='import signal,time,sys; signal.signal(signal.SIGINT,lambda a,b:sys.exit(0)); time.sleep(120)'
automation.services=lambda c:{'recording':[sys.executable,'-u','-c',child]}
with writer_lease(c['work_dir']/'launcher'):
    automation.supervise(c)
"""
        proc=subprocess.Popen([sys.executable,"-c",code,str(self.config)],cwd=Path(__file__).resolve().parent,
                              stdout=subprocess.PIPE,stderr=subprocess.PIPE)
        try:
            limit=time.monotonic()+10
            while time.monotonic()<limit:
                try:
                    r=json.loads((self.work/"launcher.json").read_text())
                    if r["state"]=="running" and r["services"]["recording"]["state"]=="running":break
                except (OSError,ValueError,KeyError):pass
                if proc.poll() is not None:self.fail(proc.communicate()[1].decode())
                time.sleep(.05)
            else:self.fail("launcher not ready")
            outcome=request(self.c,wait_seconds=20)
            self.assertEqual(outcome["status"],"stopped")
            self.assertFalse(outcome["shutdown_forced"])
            self.assertEqual(proc.wait(timeout=5),0)
        finally:
            if proc.poll() is None:
                proc.terminate()
                try:proc.wait(timeout=25)
                except subprocess.TimeoutExpired:proc.kill();proc.wait()
            proc.communicate()


if __name__=="__main__":
    unittest.main()
