import json
from pathlib import Path
import tempfile
import threading
import unittest
from http.server import ThreadingHTTPServer
from urllib.request import urlopen

from api import handler
from journal import Journal
from portfolio_risk import run, read_report, validate_plan, validate_settings, simulate, IST
from test_strategy_allocation import record, TREND, SWEEP
from test_signal_quality import signal, book


def plan():
    return dict(initial_equity=1000, point_value=1, quantity_step=1, min_quantity=1, max_quantity=100,
                rules=None,min_complete=2,scenarios={"fixed":dict(risk_fraction=.05,daily_loss_fraction=.1,
                    drawdown_fraction=.2,max_notional_fraction=1,max_trades_per_day=10,
                    max_consecutive_losses_per_day=2)})


def settings():
    return dict(start=7200,end=7300,horizon=6,max_gap=2,cost_points=.5)


def item(seq,t,side="BUY",model=TREND):
    return dict(seq=seq,observed_ts=t,label_available_ts=t+10,candidate=dict(model=model,side=side,
                entry_reference=100,stop_reference=96 if side=="BUY" else 104),quality=dict(status="unavailable"))


def label(c,n):
    return dict(seq=c["seq"],status="target" if n>0 else "stop",net_points=n,exit_ts=c["observed_ts"]+2)


def sim(cs, values, p=None, s=None):
    p=p or plan();s=s or settings()
    calls=[]
    def lookup(c):
        calls.append(c["seq"])
        v=values[c["seq"]]
        return dict(seq=c["seq"],status="censored",net_points=None,exit_ts=None) if v is None else label(c,v)
    return simulate(cs,s,p,p["scenarios"]["fixed"],lookup),calls


class PortfolioTests(unittest.TestCase):
    def test_causal_sizing_single_slot_and_compounding(self):
        cs=[item(1,7201),item(2,7204,"SELL",SWEEP),item(3,7206,model=SWEEP),item(4,7211),item(5,7222)]
        r,calls=sim(cs,{1:9.5,4:-4.5,5:9.5})
        self.assertEqual(calls,[1,4,5])
        rows=r["decisions"]
        self.assertEqual([x["state"] for x in rows],["target","blocked_opposite","blocked_same_side","stop","target"])
        self.assertEqual([x["quantity"] for x in rows],[10,None,None,10,10])
        self.assertEqual(rows[0]["settled_ts"],7211)
        self.assertEqual(rows[0]["risk_units"],45)
        self.assertEqual(rows[0]["reference_notional"],1000)
        self.assertEqual(r["metrics"]["final_equity"],1145)
        self.assertEqual(r["metrics"]["max_closed_drawdown_units"],45)
        self.assertEqual(r["metrics"]["complete"],3)
        self.assertEqual(sum(v["complete"] for v in r["models"].values()),3)
        self.assertEqual([x["equity"] for x in r["equity_curve"]],[1000,1095,1050,1145])

    def test_censor_halts_and_no_unknown_final_equity(self):
        r,calls=sim([item(1,7201),item(2,7212),item(3,7223),item(4,7225),item(5,7233)],
                    {1:9.5,2:None})
        self.assertEqual(calls,[1,2])
        m=r["metrics"]
        self.assertEqual(m["last_known_equity"],1095)
        self.assertIsNone(m["final_equity"]);self.assertIsNone(m["return_fraction"])
        self.assertEqual(m["halt_reason"],"unresolved_outcome")
        self.assertEqual(m["halt_ts"],7222)
        self.assertFalse(m["evidence_minimum_met"])
        self.assertEqual(m["decision_counts"]["portfolio_halted"],3)

    def test_daily_streak_reset_and_cross_day_purge(self):
        # IST midnight is 18:30 UTC = 66600 seconds after Unix epoch.
        cs=[item(1,66550),item(2,66561),item(3,66572),item(4,66595),item(5,66601)]
        r,calls=sim(cs,{1:-4.5,2:-4.5,5:9.5},s=dict(settings(),start=66500,end=66700))
        self.assertEqual(calls,[1,2,5])
        self.assertEqual([x["state"] for x in r["decisions"]],
            ["stop","stop","daily_loss_streak_limit","purged_day_boundary","target"])
        self.assertEqual(r["metrics"]["max_daily_loss_streak"],2)
        self.assertEqual(r["days"][1]["start_known_equity"],914.5)

    def test_stop_overshoot_drawdown_halts_and_counts_overruns(self):
        p=plan();p["scenarios"]["fixed"]["drawdown_fraction"]=.1
        r,calls=sim([item(1,7201),item(2,7212)],{1:-20},p)
        self.assertEqual(calls,[1])
        m=r["metrics"]
        self.assertEqual(m["final_equity"],800)
        self.assertEqual(m["halt_reason"],"drawdown_limit")
        self.assertEqual(m["max_closed_drawdown_fraction"],.2)
        self.assertEqual((m["risk_overruns"],m["daily_loss_overruns"],m["drawdown_overruns"]),(1,1,1))

    def test_day_loss_limit_and_qty_floor(self):
        p=plan();p["scenarios"]["fixed"].update(daily_loss_fraction=.05,max_consecutive_losses_per_day=10)
        r,calls=sim([item(1,7201),item(2,7212),item(3,7223)],{1:-4.5,2:-4.5,3:-4.5},p)
        self.assertEqual(calls,[1,2])
        self.assertEqual(r["decisions"][1]["quantity"],1)
        self.assertEqual(r["decisions"][2]["state"],"insufficient_size_budget")
        self.assertEqual(r["metrics"]["final_equity"],950.5)
        r,calls=sim([item(1,7201),item(2,7212)],{1:-5},p)
        self.assertEqual(r["decisions"][1]["state"],"daily_loss_limit")

    def test_invalid_plan_and_boundary(self):
        for change in (dict(quantity_step=3),dict(initial_equity=0),dict(min_complete=True),
                       dict(rules={TREND:["invalid"]})):
            with self.assertRaises(ValueError):validate_plan(dict(plan(),**change))
        with self.assertRaises(ValueError):validate_settings(dict(settings(),end=7205))
        r,calls=sim([item(1,7295)],{})
        self.assertEqual(calls,[])
        self.assertEqual(r["decisions"][0]["state"],"purged_boundary")
        self.assertIsNone(r["metrics"]["return_fraction"])

    def test_real_quote_replay_reset_report_and_endpoint(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp);db=root/"db.sqlite";path=root/"portfolio-risk.json"
            with Journal(db) as j:
                record(j,7201,TREND)
                signal(j,7212,model=SWEEP);book(j,7213,99,100)
                j.append("X","feed_reset",7214,{"reason":"feed_interrupted"},observed_ts=7214)
                book(j,7215,110,111);record(j,7223,TREND)
            before=db.read_bytes();r=run(db,"X",settings(),plan());self.assertEqual(before,db.read_bytes())
            m=r["evaluation"]["scenarios"]["fixed"]["metrics"]
            self.assertEqual((m["complete"],m["censored"]),(1,1))
            self.assertEqual(len(r["labels"]),2)
            self.assertFalse(r["execution_enabled"])
            path.write_text(json.dumps(r));self.assertEqual(read_report(path,"X")["status"],"ready")
            self.assertEqual(read_report(path,"Y")["status"],"unavailable")
            server=ThreadingHTTPServer(("127.0.0.1",0),handler(db,"X",production_dir=root))
            th=threading.Thread(target=server.serve_forever,daemon=True);th.start()
            try:
                url=f"http://127.0.0.1:{server.server_port}"
                with urlopen(url+"/portfolio-risk?file=ignored") as f:
                    response=json.load(f);self.assertEqual(response["status"],"ready")
                    self.assertNotIn("decisions",response["evaluation"]["scenarios"]["fixed"])
                with urlopen(url) as f:self.assertIn(b'id="portfolioCurve"',f.read())
            finally:server.shutdown();server.server_close();th.join()
            r["evaluation"]["scenarios"]["fixed"]["metrics"]["final_equity"]=2000
            path.write_text(json.dumps(r));self.assertEqual(read_report(path,"X")["status"],"unavailable")

    def test_scenarios_isolated_and_readonly(self):
        with tempfile.TemporaryDirectory() as tmp:
            db=Path(tmp)/"db.sqlite"
            with Journal(db) as j:
                record(j,7201,TREND,False);record(j,7212,SWEEP);record(j,7223,TREND)
            p=plan();p["scenarios"]["limited"]=dict(p["scenarios"]["fixed"],max_trades_per_day=1)
            r=run(db,"X",settings(),p)["evaluation"]["scenarios"]
            self.assertEqual(r["fixed"]["metrics"]["complete"],3)
            self.assertEqual(r["limited"]["metrics"]["complete"],1)
            self.assertEqual(r["limited"]["metrics"]["decision_counts"]["daily_trade_limit"],2)


if __name__=="__main__":unittest.main()
