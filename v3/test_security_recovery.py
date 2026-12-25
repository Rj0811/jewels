import base64
import http.client
import json
import os
import subprocess
import sys
from pathlib import Path
import tempfile
from threading import Thread
import time
import unittest
from unittest.mock import patch
from http.server import ThreadingHTTPServer

from api import handler
from automation import services,plan,Child
from automation_config import load
from automation_jobs import backup_one
from dashboard_security import credentials
from disaster_recovery import drill,restore,read_report,REPORT
from journal import Journal
from deployment import rollback_plan
from research_runner import write_json


class SecurityRecoveryTests(unittest.TestCase):
    def setUp(self):
        tmp=tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root=Path(tmp.name)
        self.db=self.root/"recording.sqlite"
        self.cfg=self.root/"automation.json"
        self.data=dict(symbol="X",work_dir="work",recording=dict(db=self.db.name,tick=1,target=10,stop=4,historical_bootstrap=False),
                       dashboard_port=8765,backup=dict(interval_seconds=86400,retain=3))
        self.cfg.write_text(json.dumps(self.data))
        self.c=load(self.cfg)
        self.work=self.c["work_dir"];self.work.mkdir()
        self.now=int(time.time())
        with Journal(self.db) as j:
            j.append("X","book",self.now-1,{},observed_ts=self.now-1)

    def backup(self):
        return backup_one(self.db,self.work/"backups"/"recording","X",3,now=self.now)

    def reload(self):
        self.cfg.write_text(json.dumps(self.data))
        return load(self.cfg)

    def test_auth_config_and_secret_validation(self):
        self.assertNotIn("--require-auth",services(self.c)["dashboard"])
        self.data["dashboard_auth"]="basic"
        self.assertIn("--require-auth",services(self.reload())["dashboard"])
        self.data["dashboard_auth"]={"password":"not allowed"}
        with self.assertRaises(ValueError):self.reload()
        for env in ({},{"JEWELS_DASHBOARD_USERNAME":"operator","JEWELS_DASHBOARD_PASSWORD":"short"}):
            with self.assertRaises(ValueError):credentials(env)

    def test_all_get_routes_and_methods_protected(self):
        secret="synthetic-test-password-12345"
        auth=credentials({"JEWELS_DASHBOARD_USERNAME":"operator","JEWELS_DASHBOARD_PASSWORD":secret})
        good="Basic "+base64.b64encode(("operator:"+secret).encode()).decode()
        server=ThreadingHTTPServer(("127.0.0.1",0),handler(self.db,"X",production_dir=self.work,auth_digest=auth))
        thread=Thread(target=server.serve_forever,daemon=True);thread.start()
        def req(method,path,headers=None):
            with self.subTest(method=method,path=path):
                conn=http.client.HTTPConnection("127.0.0.1",server.server_port,timeout=3)
                try:
                    conn.request(method,path,headers=headers or {})
                    res=conn.getresponse()
                    return res.status,dict(res.getheaders()),res.read()
                finally:conn.close()
        try:
            for route in ("/","/dashboard.js","/dashboard.css","/health","/events","/production","/security-status","/disaster-recovery","/not-found"):
                status,headers,body=req("GET",route)
                self.assertEqual(status,401)
                self.assertEqual(body,b"")
                self.assertIn("Basic",headers["WWW-Authenticate"])
                self.assertEqual(headers["Cache-Control"],"no-store")
            for value in ("Basic !!","Bearer "+good,"Basic "+base64.b64encode(b"operator:wrong").decode()):
                self.assertEqual(req("GET","/health",{"Authorization":value,"X-Forwarded-For":"127.0.0.1"})[0],401)
            self.assertEqual(req("GET","/health",{"Authorization":good})[0],200)
            status,headers,body=req("GET","/security-status",{"Authorization":good})
            self.assertEqual(json.loads(body)["authentication"],"basic_required")
            self.assertEqual(headers["X-Frame-Options"],"DENY")
            self.assertNotIn(secret.encode(),body)
            self.assertEqual(req("POST","/health")[0],401)
            self.assertEqual(req("POST","/health",{"Authorization":good})[0],405)
        finally:server.shutdown();server.server_close();thread.join()

    def test_drill_and_restore_immutable(self):
        b=self.backup();before=self.db.read_bytes()
        source=self.work/"backups"/"recording"/b["name"]/"journal.sqlite"
        original=source.read_bytes()
        r=drill(self.c,self.now+1)
        self.assertEqual(r["status"],"passed",r)
        self.assertEqual(r["roles"]["recording"]["last_seq"],b["last_seq"])
        self.assertFalse(r["production_mutated"])
        self.assertEqual(self.db.read_bytes(),before)
        out=self.root/"restored"
        result=restore(self.c,"recording",out,now=self.now+1)
        self.assertEqual(result["status"],"verified")
        self.assertEqual((out/"journal.sqlite").read_bytes(),original)
        self.assertEqual(source.read_bytes(),original)
        with self.assertRaises(ValueError):restore(self.c,"recording",out,now=self.now+1)
        with self.assertRaises(ValueError):restore(self.c,"recording",self.work/"unsafe",now=self.now+1)

    def test_tampered_and_missing_backups_block(self):
        self.assertEqual(drill(self.c,self.now)["status"],"blocked")
        b=self.backup()
        source=self.work/"backups"/"recording"/b["name"]/"journal.sqlite"
        source.write_bytes(source.read_bytes()+b"tamper")
        self.assertEqual(drill(self.c,self.now+1)["roles"]["recording"]["status"],"invalid_or_unavailable")
        target=self.root/"failed"
        with self.assertRaises(ValueError):restore(self.c,"recording",target,now=self.now+1)
        self.assertFalse(target.exists())

    def test_manifest_bounds_and_expiry(self):
        b=self.backup();folder=self.work/"backups"/"recording"/b["name"]
        r=drill(self.c,self.now+1)
        write_json(self.work/REPORT,r)
        self.assertEqual(read_report(self.work,"X",self.c["configuration_id"],now=self.now+1)["status"],"passed")
        self.assertEqual(read_report(self.work,"X",now=self.now+172801)["status"],"stale")
        self.assertEqual(read_report(self.work,"X","other",now=self.now+1)["status"],"configuration_mismatch")
        b["last_seq"]+=1;write_json(folder/"manifest.json",b)
        self.assertEqual(drill(self.c,self.now+1)["status"],"blocked")

    def test_recovery_schedule_optional(self):
        self.assertIsNone(plan(self.c)["jobs"]["recovery"])
        self.data["recovery"]={"interval_seconds":86400,"max_backup_age_seconds":172800}
        c=self.reload()
        self.assertEqual(plan(c)["jobs"]["recovery"],86400)
        self.assertFalse(plan(c)["paper_enabled"])
        self.data["backup"]=None
        with self.assertRaises(ValueError):self.reload()

    def test_credentials_not_in_other_child_environments(self):
        (self.work/"logs").mkdir()
        env={"JEWELS_DASHBOARD_USERNAME":"operator","JEWELS_DASHBOARD_PASSWORD":"synthetic-test-password-12345"}
        for name,cmd,expected in (("recording",["runtime.py"],False),("dashboard",["api.py"],False),("dashboard",["api.py","--require-auth"],True)):
            with patch.dict(os.environ,env),patch("automation.subprocess.Popen",side_effect=OSError("probe")) as popen:
                Child(name,cmd,0).launch(self.work,0)
                childenv=popen.call_args.kwargs["env"]
                self.assertEqual("JEWELS_DASHBOARD_PASSWORD" in childenv,expected)
                self.assertEqual("JEWELS_DASHBOARD_USERNAME" in childenv,expected)

    def test_protected_cli_refuses_missing_credentials(self):
        env={k:v for k,v in os.environ.items() if not k.startswith("JEWELS_DASHBOARD_")}
        result=subprocess.run([sys.executable,str(Path(__file__).with_name("api.py")),"--require-auth","--db",str(self.db)],
                              capture_output=True,text=True,env=env,timeout=10)
        self.assertEqual(result.returncode,2)
        self.assertIn("dashboard authentication requires",result.stderr)

    def test_rollback_plan_read_only_git_operations(self):
        sha="a"*40
        replies=[subprocess.CompletedProcess([],0,stdout="b"*40+"\n"),subprocess.CompletedProcess([],0,stdout=sha+"\n"),
                 subprocess.CompletedProcess([],0,stdout=""),subprocess.CompletedProcess([],0,stdout=" M v3/api.py\n")]
        with patch("deployment.subprocess.run",side_effect=replies) as run:
            r=rollback_plan(self.root,sha)
        self.assertEqual(r["status"],"blocked_dirty_tracked_files")
        self.assertFalse(r["rollback_performed"])
        self.assertEqual([x.args[0][4] for x in run.call_args_list],["rev-parse","rev-parse","cat-file","status"])
        with self.assertRaises(ValueError):rollback_plan(self.root,"HEAD")
