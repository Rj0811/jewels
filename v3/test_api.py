import json
import tempfile
import threading
import time
import unittest
from pathlib import Path
from urllib.request import urlopen
from http.server import ThreadingHTTPServer
from journal import Journal
from api import handler

class ApiTests(unittest.TestCase):
    def test_read_only_lifecycle(self):
        with tempfile.TemporaryDirectory() as tmp:
            path=Path(tmp)/"journal.sqlite"
            now=time.time()
            with Journal(path) as j:
                j.append("X","intelligence",now,{"decision":"WAIT"},observed_ts=now)
                server=ThreadingHTTPServer(("127.0.0.1",0),handler(path,"X"))
                thread=threading.Thread(target=server.serve_forever,daemon=True)
                thread.start()
                def get(route):
                    with urlopen("http://127.0.0.1:"+str(server.server_port)+route,timeout=3) as r:
                        return json.load(r)
                try:
                    self.assertTrue(get("/health")["database_readable"])
                    self.assertTrue(get("/intelligence")["fresh"])
                    self.assertEqual(get("/performance")["closed_trades"],0)
                    execution=get("/paper-execution-review?db=ignored")
                    self.assertEqual(execution["status"],"waiting_for_evidence")
                    self.assertFalse(execution["execution_enabled"])
                    self.assertFalse(get("/overlays?tick=1")["profile_complete"])
                    j.append("X","feed_reset",now,{},observed_ts=now)
                    self.assertFalse(get("/intelligence")["fresh"])
                finally:
                    server.shutdown()
                    server.server_close()
                    thread.join()
