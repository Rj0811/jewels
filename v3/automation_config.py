"""Strict configuration for the local, simulation-only supervisor."""
import json
import hashlib
import math
from pathlib import Path
from paper_replay import parse_config
from forward_monitor import check_config
from qualification import check_thresholds,load_bundle
from walk_forward import _settings

def num(v):
    return type(v) in (int,float) and math.isfinite(v)

def obj(d,required,optional=()):
    if not isinstance(d,dict) or not set(required)<=set(d) or set(d)-set(required)-set(optional):
        raise ValueError("missing or unknown configuration fields")
    return dict(d)

def load(path):
    p=Path(path).resolve()
    def resolve(v,existing=False):
        if not isinstance(v,str) or not v.strip():
            raise ValueError("path required")
        candidate=(p.parent/v).resolve()
        if existing and not candidate.is_file():
            raise ValueError("missing configuration input: "+str(candidate))
        return candidate
    raw=p.read_bytes()
    data=obj(json.loads(raw),("symbol","work_dir","recording"),
             ("paper","dashboard_port","monitor","backup","research","daily_report","telegram","max_service_restarts","shadow","research_pipeline","system_qualification","paper_acceptance","observability","dashboard_auth","recovery","research_lifecycle"))
    symbol=data["symbol"]
    if not isinstance(symbol,str) or not symbol.isascii() or not symbol.isalnum() or not 1<=len(symbol)<=32:
        raise ValueError("invalid symbol")
    root=resolve(data["work_dir"])
    def feed(d,paper=False):
        r=obj(d,("db","tick","target","stop","historical_bootstrap"),("config","event_calendar","entry_latency","max_book_gap") if paper else ("cost_points",))
        r["db"]=resolve(r["db"])
        if not r["db"].parent.is_dir():
            raise ValueError("database parent directory must already exist")
        if not all(num(r[k]) and r[k]>0 for k in ("tick","target","stop")) or type(r["historical_bootstrap"])!=bool:
            raise ValueError("invalid feed configuration")
        if paper:
            r["config"]=resolve(r["config"],True)
            # Automation deliberately accepts static, explicitly modeled costs only.
            cfg=parse_config(json.loads(r["config"].read_text()))
            if cfg.get("linear_fee_rate") is not None:
                raise ValueError("automated paper launcher requires static cost configuration")
            r.setdefault("entry_latency",.25);r.setdefault("max_book_gap",5)
            if not num(r["entry_latency"]) or not 0<=r["entry_latency"]<5 or not num(r["max_book_gap"]) or not 0<r["max_book_gap"]<=5:
                raise ValueError("invalid simulated latency or book gap")
            if r.get("event_calendar"):
                from event_calendar import load_calendar
                r["event_calendar"]=resolve(r["event_calendar"],True)
                load_calendar(r["event_calendar"],symbol)
            cost=cfg["cost_per_unit"]/cfg["point_value"]
        else:
            cost=r.setdefault("cost_points",0)
            if not num(cost) or cost<0:
                raise ValueError("invalid recording cost")
        if (r["target"]-cost)/(r["stop"]+cost)<2:
            raise ValueError("initial net reward/risk below simulator threshold")
        return r
    recording=feed(data["recording"])
    paper=feed(data["paper"],True) if data.get("paper") is not None else None
    if paper and (paper["db"]==recording["db"] or (paper["db"].exists() and recording["db"].exists() and paper["db"].samefile(recording["db"]))):
        raise ValueError("forward paper and recording require distinct ledgers")
    monitor=None
    if data.get("monitor") is not None:
        monitor=obj(data["monitor"],("config","interval_seconds"),("bundle","criteria"))
        monitor["config"]=resolve(monitor["config"],True)
        check_config(json.loads(monitor["config"].read_text()))
        if type(monitor["interval_seconds"])!=int or monitor["interval_seconds"]<30:
            raise ValueError("monitor interval must be at least 30 seconds")
        if bool(monitor.get("bundle"))!=bool(monitor.get("criteria")):
            raise ValueError("bundle and qualification criteria must be paired")
        if monitor.get("bundle"):
            if not paper:
                raise ValueError("forward qualification requires separate paper ledger")
            monitor["bundle"]=resolve(monitor["bundle"])
            monitor["criteria"]=resolve(monitor["criteria"],True)
            load_bundle(monitor["bundle"],symbol)
            check_thresholds(json.loads(monitor["criteria"].read_text()))
    backup=None
    if data.get("backup") is not None:
        backup=obj(data["backup"],("interval_seconds","retain"))
        if type(backup["interval_seconds"])!=int or backup["interval_seconds"]<300 or type(backup["retain"])!=int or not 1<=backup["retain"]<=100:
            raise ValueError("invalid backup schedule/retention")
    research=None
    if data.get("research") is not None:
        research=obj(data["research"],("interval_seconds","lookback_seconds","lag_seconds","train_seconds","test_seconds","horizon","max_gap","cost_points","target","stop","config","min_samples","min_closed","calibration_min_folds"))
        research["config"]=resolve(research["config"],True)
        cfg=parse_config(json.loads(research["config"].read_text()))
        if any(type(research[k])!=int or research[k]<1 for k in ("interval_seconds","lookback_seconds","lag_seconds","train_seconds","test_seconds","min_samples","min_closed","calibration_min_folds")) or research["interval_seconds"]<3600 or research["lag_seconds"]<60 or research["lookback_seconds"]>31*86400:
            raise ValueError("invalid research schedule")
        _settings(1,1+research["lookback_seconds"],research["train_seconds"],research["test_seconds"],research["horizon"],research["max_gap"],research["cost_points"],research["min_samples"])
        if not all(num(research[k]) and research[k]>0 for k in ("target","stop")):
            raise ValueError("invalid research target/stop")
        if (research["target"]-cfg["cost_per_unit"]/cfg["point_value"])/(research["stop"]+cfg["cost_per_unit"]/cfg["point_value"])<2:
            raise ValueError("research target/stop violate native risk gate")
    research_pipeline=None
    if data.get("research_pipeline") is not None:
        from research_pipeline import validate_config
        research_pipeline=validate_config(data["research_pipeline"])
    research_lifecycle=None
    if data.get("research_lifecycle") is not None:
        from research_lifecycle import validate_config
        research_lifecycle=validate_config(data["research_lifecycle"])
    shadow=None
    if data.get("shadow") is not None:
        from forward_shadow import validate_config
        shadow=validate_config(data["shadow"])
    system_qualification=None
    if data.get("system_qualification") is not None:
        from system_qualification import validate_config
        system_qualification=validate_config(data["system_qualification"])
        if shadow is None:
            raise ValueError("system qualification requires prospective shadow configuration")
    paper_acceptance=None
    if data.get("paper_acceptance") is not None:
        paper_acceptance=obj(data["paper_acceptance"],("interval_seconds",))
        if type(paper_acceptance["interval_seconds"])!=int or not 3600<=paper_acceptance["interval_seconds"]<=86400*6:
            raise ValueError("paper acceptance interval must be 3600..518400 seconds")
    observability=data.get("observability",{"interval_seconds":30})
    if observability is not None:
        observability=obj(observability,("interval_seconds",))
        if type(observability["interval_seconds"])!=int or not 10<=observability["interval_seconds"]<=300:
            raise ValueError("observability interval must be 10..300 seconds")
    dashboard_auth=data.get("dashboard_auth","local_only")
    if dashboard_auth not in ("local_only","basic"):
        raise ValueError("dashboard_auth must be local_only or basic; credentials belong in environment")
    recovery=None
    if data.get("recovery") is not None:
        recovery=obj(data["recovery"],("interval_seconds","max_backup_age_seconds"))
        if (type(recovery["interval_seconds"])!=int or not 3600<=recovery["interval_seconds"]<=7*86400
                or type(recovery["max_backup_age_seconds"])!=int or not 300<=recovery["max_backup_age_seconds"]<=31*86400 or not backup):
            raise ValueError("recovery requires a backup schedule and valid interval/age")
    port=data.get("dashboard_port")
    if port is not None and (type(port)!=int or not 1024<=port<=65535):
        raise ValueError("invalid dashboard port")
    restarts=data.get("max_service_restarts",3)
    flags=[data.get("daily_report",False),data.get("telegram",False)]
    if type(restarts)!=int or not 0<=restarts<=10 or any(type(v)!=bool for v in flags):
        raise ValueError("invalid automation flags")
    if flags[1] and not monitor:
        raise ValueError("Telegram requires operations monitor")
    paths=[p,recording["db"]]+([paper["db"],paper["config"],paper.get("event_calendar")] if paper else [])
    paths += [monitor.get(k) for k in ("config","criteria","bundle")] if monitor else []
    paths += [research["config"]] if research else []
    # Managed outputs are isolated under a dedicated root, never alongside input files.
    if root.exists() and not root.is_dir():
        raise ValueError("work_dir must be a directory")
    if any(x and (x==root or x.is_relative_to(root) or (x.is_dir() and root.is_relative_to(x))) for x in paths):
        raise ValueError("work directory must be separate from input files and reference bundle")
    identity=hashlib.sha256(raw)
    for x in paths[1:]:
        if x and x not in (recording["db"],paper["db"] if paper else None):
            identity.update((x/"manifest.json" if x.is_dir() else x).read_bytes())
    return dict(configuration_id=identity.hexdigest(),symbol=symbol,work_dir=root,recording=recording,paper=paper,monitor=monitor,backup=backup,research=research,
                shadow=shadow,research_pipeline=research_pipeline,research_lifecycle=research_lifecycle,system_qualification=system_qualification,paper_acceptance=paper_acceptance,observability=observability,dashboard_auth=dashboard_auth,recovery=recovery,dashboard_port=port,max_service_restarts=restarts,daily_report=flags[0],telegram=flags[1],source=p)
