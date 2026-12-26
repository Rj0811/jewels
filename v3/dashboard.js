"use strict";
const el=id=>document.getElementById(id);
const text=(id,value)=>{el(id).textContent=value??"—"};
const finite=v=>typeof v==="number"&&Number.isFinite(v);
const fmt=(v,d=2)=>finite(v)?v.toLocaleString("en-US",{maximumFractionDigits:d}):"—";
const pct=v=>finite(v)?fmt(v*100,1)+"%":"—";
const stamp=v=>finite(v)?new Date(v*1000).toISOString().replace("T"," ").slice(0,19)+" UTC":"—";
const label=v=>typeof v==="string"?v.replaceAll("_"," "):"—";
const status=(id,value,kind="")=>{text(id,value);el(id).className="pill"+(kind?" "+kind:"")};
const sample=v=>v===true?"Met":v===false?"Insufficient":"—";
const obj=v=>v&&typeof v==="object"&&!Array.isArray(v)?v:{};
const arr=v=>Array.isArray(v)?v:[];
async function get(path){const r=await fetch(path,{cache:"no-store"});if(!r.ok)throw Error("API unavailable");return r.json()}
function rows(id,data,empty="No recorded data"){
    const body=el(id);
    if(!data.length){
        const tr=document.createElement("tr"),td=document.createElement("td");
        td.colSpan=body.closest("table").querySelectorAll("thead th").length;
        td.className="empty";td.textContent=empty;tr.append(td);body.replaceChildren(tr);return;
    }
    body.replaceChildren(...data.map(row=>{
        const tr=document.createElement("tr");
        row.forEach((v,i)=>{const td=document.createElement("td");
            td.textContent=v??"—";
            if(i>0&& typeof v==="string" && /^-\d/.test(v))td.className="negative";
            tr.append(td);
        });return tr;
    }));
}
function facts(id,data){
    el(id).replaceChildren(...data.map(([k,v])=>{
        const block=document.createElement("div"),dt=document.createElement("dt"),dd=document.createElement("dd");
        dt.textContent=k;dd.textContent=v??"—";block.append(dt,dd);return block;
    }));
}
function emptyCanvas(id,message){
    const c=el(id),x=c.getContext("2d");x.clearRect(0,0,c.width,c.height);
    x.fillStyle="#9aabbe";x.font="14px system-ui";x.fillText(message,18,28);
}
const palette={grid:"#2a3849",muted:"#9aabbe",green:"#61d5ae",red:"#f48e91",gold:"#e3b76c"};
function axes(c,x,lo,hi){
    const left=12,right=c.width-68,top=14,bottom=c.height-28;
    const y=p=>bottom-(p-lo)/(hi-lo||1)*(bottom-top);
    x.font="12px system-ui";x.strokeStyle=palette.grid;x.fillStyle=palette.muted;
    for(let i=0;i<=4;i++){
        const p=lo+(hi-lo)*i/4,at=y(p);
        x.beginPath();x.moveTo(left,at);x.lineTo(right,at);x.stroke();x.fillText(fmt(p,3),right+6,at+4);
    }
    return {left,right,top,bottom,y};
}
function chart(events,overlay){
    const c=el("chart"),x=c.getContext("2d");
    const b=arr(events).filter(e=>e.payload?.interval===60).slice(-90).map(e=>({...e.payload,ts:e.exchange_ts}));
    if(!b.length){emptyCanvas("chart","Waiting for closed candles");text("price","No closed candles");return}
    x.clearRect(0,0,c.width,c.height);
    const min=Math.min(...b.map(v=>v.low)),max=Math.max(...b.map(v=>v.high)),pad=Math.max((max-min)*.06,.0001);
    const {left,right,bottom,y}=axes(c,x,min-pad,max+pad),w=(right-left)/b.length;
    b.forEach((v,i)=>{
        const a=left+i*w;
        x.strokeStyle=x.fillStyle=v.close>=v.open?palette.green:palette.red;
        x.beginPath();x.moveTo(a+w/2,y(v.high));x.lineTo(a+w/2,y(v.low));x.stroke();
        x.fillRect(a+w*.2,Math.min(y(v.open),y(v.close)),w*.6,Math.max(1,Math.abs(y(v.open)-y(v.close))));
    });
    for(const k of ["poc","vah","val","vwap"]){
        const p=overlay?.auction?.[k];if(!finite(p)||p<min||p>max)continue;
        x.strokeStyle=palette.gold;x.setLineDash([4,4]);x.beginPath();x.moveTo(left,y(p));x.lineTo(right,y(p));x.stroke();x.setLineDash([]);
        x.fillStyle=palette.gold;x.fillText(k.toUpperCase(),left+3,y(p)-3);
    }
    for(const e of arr(overlay?.structure?.events)){
        const i=b.findIndex(v=>v.ts+60===e.ts);if(i<0||!finite(e.level)||e.level<min||e.level>max)continue;
        x.fillStyle="#c4b5fd";x.fillText(e.kind==="sweep_candidate"?"Sweep?":e.kind==="MSS_candidate"?"MSS?":label(e.kind),left+i*w,y(e.level)-6);
    }
    x.fillStyle=palette.muted;x.fillText(stamp(b[0].ts).slice(11,16),left,bottom+18);
    x.fillText(stamp(b.at(-1).ts).slice(11,16)+" UTC",Math.max(left,right-68),bottom+18);
    text("price","Last closed price: "+fmt(b.at(-1).close,4));
}
function cvd(events){
    if(!arr(events).length){emptyCanvas("cvd","No recorded trades in current segment");return}
    const c=el("cvd"),x=c.getContext("2d");x.clearRect(0,0,c.width,c.height);
    let sum=0;const vals=[0,...events.map(e=>sum+=(e.payload.side==="buy"?1:-1)*Number(e.payload.size))];
    const lo=Math.min(...vals),hi=Math.max(...vals),pad=Math.max((hi-lo)*.05,.001);
    const {left,right,y}=axes(c,x,lo-pad,hi+pad);
    x.strokeStyle=palette.green;x.lineWidth=1.6;x.beginPath();
    vals.forEach((v,i)=>{const a=left+i*(right-left)/Math.max(1,vals.length-1);if(i)x.lineTo(a,y(v));else x.moveTo(a,y(v))});x.stroke();x.lineWidth=1;
}
function heat(events){
    const c=el("heat"),x=c.getContext("2d");x.clearRect(0,0,c.width,c.height);
    const cols=arr(events).map(e=>[...arr(e.payload?.buy).map(v=>({...v,side:"bid"})),...arr(e.payload?.sell).map(v=>({...v,side:"ask"}))].filter(v=>Number.isFinite(+v.price)&&+v.size>0));
    const all=cols.flat();if(!all.length){emptyCanvas("heat","No displayed depth snapshots");return}
    const lo=all.reduce((a,v)=>Math.min(a,+v.price),Infinity),hi=all.reduce((a,v)=>Math.max(a,+v.price),-Infinity);
    const max=all.reduce((a,v)=>Math.max(a,+v.size),0),{left,right,y}=axes(c,x,lo,hi===lo?lo+1:hi),w=(right-left)/cols.length;
    cols.forEach((col,i)=>col.forEach(v=>{
        const alpha=Math.sqrt(+v.size/max);x.fillStyle=v.side==="bid"?"rgba(50,210,170,"+alpha+")":"rgba(255,100,120,"+alpha+")";
        x.fillRect(left+i*w,y(+v.price),Math.max(1,w),3);
    }));
}
function reliability(bins){
    const points=arr(bins).filter(b=>b.count>0&&finite(b.mean_forecast)&&finite(b.observed_target_rate));
    if(!points.length){emptyCanvas("reliability","No scored holdout forecasts");return}
    const c=el("reliability"),x=c.getContext("2d");x.clearRect(0,0,c.width,c.height);
    const {left,right,top,bottom,y}=axes(c,x,0,1);
    x.setLineDash([5,4]);x.strokeStyle=palette.muted;x.beginPath();x.moveTo(left,bottom);x.lineTo(right,top);x.stroke();x.setLineDash([]);
    x.fillStyle=palette.gold;
    points.forEach(p=>{x.beginPath();x.arc(left+p.mean_forecast*(right-left),y(p.observed_target_rate),Math.min(10,4+Math.sqrt(p.count)/2),0,Math.PI*2);x.fill()});
    x.fillStyle=palette.muted;x.fillText("Forecast probability →",left,bottom+19);
}
function renderMarket(d){
    status("health",d.symbol+" · "+(d.book_fresh?"Recent book · unverified":"Recorded / stale · unverified"),d.book_fresh?"good":"warn");
    text("asOf","Market data as of "+stamp(d.as_of));
    const book=arr(d.books).at(-1)?.payload, bids=arr(book?.buy).filter(v=>v.size>0).sort((a,b)=>b.price-a.price),asks=arr(book?.sell).filter(v=>v.size>0).sort((a,b)=>a.price-b.price);
    text("quote",bids.length&&asks.length?fmt(bids[0].price,4)+" / "+fmt(asks[0].price,4):"—");
    text("quoteStatus",finite(d.book_age_seconds)?(d.book_fresh?"Recent snapshot":"Recorded snapshot")+" · age "+fmt(d.book_age_seconds,1)+"s":"No book");
    text("bookStatus",d.book_fresh?"Recent · unverified":"Recorded segment");
    rows("dom",Array.from({length:Math.min(15,Math.max(bids.length,asks.length))},(_,i)=>[fmt(bids[i]?.price,4),fmt(bids[i]?.size,3),fmt(asks[i]?.price,4),fmt(asks[i]?.size,3)]));
    const o=obj(d.overlays),ai=d.intelligence?.fresh?obj(d.intelligence.report):{},f=obj(ai.facts);
    const regime=f.regime??o.regime?.regime,vol=f.volatility??o.regime?.volatility;
    text("regime",label(regime));text("volatility",label(vol)+" · "+(d.intelligence?.fresh?"fresh intelligence":"recorded candles"));
    const ctx=obj(f.intelligence_context), conf=obj(ctx.confluence), calendar=obj(ctx.event_risk);
    const reasons=arr(ai.reasons);
    text("decisionReason",reasons[0]||"No fresh validated intelligence");
    text("ai",reasons.length?reasons.join(" · "):"WAIT — intelligence unavailable or stale.");
    facts("facts",[["Structure bias",label(f.structure_bias??o.structure?.bias)],["Regime",label(regime)],
        ["Volatility",label(vol)],
        ["Contiguous closed 1m candles",fmt(f.readiness?.bars_60_contiguous_suffix_count,0)],
        ["Contiguous closed 5m candles",fmt(f.readiness?.bars_300_contiguous_suffix_count,0)],
        ...Object.entries(obj(ctx.timeframes)).map(([k,v])=>[k+" structure",label(v.bias)]),
        ["Confluence (not probability)",conf.candidate_direction?arr(conf.support).length+"/4 supporting":"—"],
        ["Evidence conflicts",arr(ctx.conflicts).join(" · ")||"—"],
        ["Scheduled event risk",label(calendar.status)],["60s signed delta",fmt(f.delta_60s)],["Depth imbalance",fmt(f.depth_imbalance,3)],
        ["Absorption candidate",label(f.absorption_candidate)],["Auction POC (sample)",fmt(o.auction?.poc,4)],
        ["Value area (sample)",o.auction?.val!=null?fmt(o.auction.val,4)+" – "+fmt(o.auction.vah,4):"—"]]);
    el("readiness").replaceChildren(...Object.entries(obj(f.readiness)).filter(([,v])=>typeof v==="boolean").map(([k,v])=>{
        const s=document.createElement("span");s.className="pill "+(v?"good":"warn");s.textContent=label(k)+": "+(v?"ready":"wait");return s;
    }));
    const q=obj(ai.signal_quality),qw={regime_fit:15,timeframe_alignment:20,orderflow_delta:20,stacked_imbalance:10,depth_alignment:15,spread_to_stop:10,trigger_recency:10};
    text("qualityHeadline",q.status==="scored"?fmt(q.score,1)+" / 100 · evidence only, not probability":q.reason?label(q.reason):"No fresh scored candidate.");
    facts("qualityComponents",q.status==="scored"?Object.entries(qw).map(([k,w])=>[label(k),fmt(q.components?.[k],1)+" / "+w]):[]);
    const cand=d.candidate?.payload,risk=d.risk?.payload;
    facts("candidateFacts",cand?[["Last recorded candidate",label(cand.model)],["Side (research)",cand.side],
        ["Recorded UTC",stamp(d.candidate.observed_ts)],["Entry reference",fmt(cand.entry_reference,4)],
        ["Target / stop reference",fmt(cand.target_reference,4)+" / "+fmt(cand.stop_reference,4)]]:[["Last recorded candidate","None in current segment"]]);
    text("risk",risk?"Last recorded risk: "+(risk.reason??"—")+" · "+stamp(d.risk.observed_ts):"No risk record in current segment");
    chart(d.candles,o);cvd(d.trades);heat(d.books);
    text("overlayStatus",o.auction?"Auction sample incomplete · up to 1,000 trades":o.structure?"Structure available · enter tick for auction":"Overlays unavailable");
    const m=new Map();let delta=0;
    for(const e of arr(d.trades)){
        if(!finite(d.as_of)||e.exchange_ts<d.as_of-60||e.exchange_ts>d.as_of)continue;
        const v=e.payload,a=m.get(v.price)||[0,0],n=Number(v.size);
        a[v.side==="buy"?1:0]+=n;delta+=(v.side==="buy"?1:-1)*n;m.set(v.price,a);
    }
    rows("foot",[...m].sort((a,b)=>b[0]-a[0]).slice(0,30).map(([k,v])=>[fmt(k,4),...v.map(x=>fmt(x,3))]));
    text("delta",m.size?"Signed delta "+fmt(delta):"No trades in recorded minute");
    const p=obj(d.paper),pos=p.position,perf=obj(p.performance),sup=obj(p.supervisor);
    status("supervisorState",!p.available?"Ledger unavailable":label(sup.status??"not_supervised"),
        sup.status==="halted"?"bad":sup.status==="observing"?"good":sup.status==="heartbeat_stale"?"warn":"");
    text("supervisorReason",sup.halt_reason??(sup.heartbeat_at?"Supervisor heartbeat: "+stamp(sup.heartbeat_at):"No recent supervisor heartbeat"));
    text("positionHeadline",p.available?(pos?pos.side+" · open":"Flat"):"Unavailable");
    text("positionSub",pos?"Remaining "+(pos.remaining??pos.quantity??"—")+(pos.pending_exit?" · exit pending":""):"Persistent paper journal");
    facts("positionFacts",!p.available?[["Ledger","Unavailable"]]:pos?[["Status","Recorded open position"],["Side",pos.side],["Entry",fmt(pos.entry,4)],
        ["Remaining",pos.remaining??pos.quantity],["Stop / target",fmt(pos.stop,4)+" / "+fmt(pos.target,4)],["Pending exit",pos.pending_exit??"None"],
        ["Entry UTC",stamp(pos.ts)]]:[["Position","Flat (no open journal position)"]]);
    facts("ledgerStats",[["Closed trades",fmt(perf.closed_trades,0)],["Net points",fmt(perf.net_points)],["Net account units",fmt(perf.net_account_units)],["UTC days with exits",fmt(perf.days_with_exits,0)]]);
    rows("paperExits",arr(p.recent_exits).slice().reverse().map(v=>[stamp(v.exit_ts),v.side,label(v.reason),fmt(v.net_points),fmt(v.net)]));
    rows("ledgerDays",arr(perf.days).slice().reverse().map(v=>[v.day,fmt(v.trades,0),fmt(v.net_points)]));
}
let marketBusy=false;
async function refreshMarket(){
    if(marketBusy)return;marketBusy=true;
    try{
        const tick=Number(el("tick").value);
        renderMarket(await get("/dashboard"+(tick>0?"?tick="+encodeURIComponent(tick):"")));
    }catch{
        status("health","Journal unavailable","bad");text("asOf","No current data");
        renderMarket({symbol:"Journal",paper:{available:false}});
        status("health","Journal unavailable","bad");text("decisionReason","WAIT — journal unavailable");
    }finally{marketBusy=false}
}
let research={};
const stateText=v=>v?.status==="ready"?"Loaded":v?.status==="blocked"?"Blocked":v?.status==="unavailable"?"Unavailable":"Not configured";
function reportPill(id,v){status(id,stateText(v),v?.status==="ready"?"good":v?.status==="blocked"?"warn":"")}
function metricLine(k,m){return [label(k),fmt(m.complete,0),pct(m.observed_target_rate),fmt(m.mean_net_points),sample(m.sample_minimum_met)]}
function renderRegimes(){
    const choice=el("regimePolicy").value,dimension=el("regimeDimension").value;
    const group=choice==="walk"?research.walk_forward?.regimes:research.ablation?.policies?.[choice]?.regimes;
    rows("regimeRows",Object.entries(obj(group?.[dimension])).map(([k,m])=>[label(k),fmt(m.observed_snapshot_count,0),fmt(m.complete,0),fmt(m.censored,0),pct(m.observed_target_rate),fmt(m.mean_net_points),sample(m.sample_minimum_met)]),"No regime results for this policy");
}
function renderRejectionStudy(r){
    const d=obj(r),loaded=d.status==="ready",policies=obj(d.policies),reasons=obj(d.first_rejection_reasons),recovered=obj(d.recovered_by_any_omission);
    status("rejectStudyState",loaded?"Holdout diagnostics":d.status==="unavailable"?"Unavailable":"Not configured",loaded?"good":"");
    text("rejectStudyContext",loaded?d.candidate_policy+" · outcome cost "+fmt(d.outcome_cost_points)+" pts · horizon "+fmt(d.horizon,0)+"s":"Generate a new offline ablation report to view same-snapshot filter diagnostics.");
    facts("rejectStudyFacts",loaded?[["Evaluated holdout folds",fmt(d.evaluated_folds,0)],["Observed snapshots",fmt(d.snapshots,0)],["Full candidate snapshots",fmt(d.full_candidate_snapshots,0)],["Rejected snapshots",fmt(d.rejected_snapshots,0)],["Comparison path reached",fmt(d.comparison_reached_snapshots,0)],["Rejected snapshots recovered by at least one omission",fmt(d.recovered_snapshot_count,0)],["Minimum completed sample per omission",fmt(d.min_samples,0)]]:[]);
    rows("rejectStudyReasons",Object.entries(reasons).map(([k,n])=>[k,fmt(n,0),fmt(recovered[k]??0,0)]));
    rows("rejectStudyPolicies",Object.entries(policies).map(([k,p])=>{const m=obj(p.overall);return [label(k),fmt(p.recovered_snapshots,0),fmt(p.candidate_count,0),fmt(p.purged_boundary,0)+" / "+fmt(p.skipped_overlap,0),fmt(m.complete,0),fmt(m.censored,0),[m.targets,m.stops,m.timeouts].map(v=>fmt(v,0)).join(" / "),pct(m.observed_target_rate),fmt(m.mean_net_points),sample(m.sample_minimum_met)]}));
    rows("rejectStudyCauses",Object.entries(policies).flatMap(([k,p])=>Object.entries(obj(p.opportunity_reasons)).map(([why,n])=>[label(k),why,fmt(n,0)])));
}
function renderResearch(r){
    research=obj(r.reports);const a=research.audit,w=research.walk_forward,b=research.ablation,p=research.paper;
    const sources=[["Standalone",a],["Walk-forward",w],["Ablation",b],["Paper",p]];
    const auditSource=sources.find(([,v])=>v?.audit), audit=obj(auditSource?.[1].audit);
    status("auditState",audit.basic_quality_check===true?"Basic check passed":audit.basic_quality_check===false?"Basic check failed":stateText(a),audit.basic_quality_check===true?"good":audit.basic_quality_check===false?"warn":"");
    facts("auditFacts",[["Source",auditSource?.[0]],["SQLite",audit.sqlite_ok===true?"OK":audit.sqlite_ok===false?"Failed":"—"],["Observed seconds",fmt(audit.elapsed_seconds)],["Reset markers",fmt(audit.reset_markers,0)],["Max book gap (s)",fmt(audit.max_book_gap_seconds,3)],["Completeness",audit.completeness_verified===true?"Reported verified":"Not verified"]]);
    rows("auditCounts",[...Object.entries(obj(audit.counts)).map(([k,v])=>[label(k),fmt(v,0)]),...Object.entries(obj(audit.issues)).map(([k,v])=>["Issue: "+label(k),fmt(v,0)])]);
    reportPill("walkState",w);const wm=obj(w?.overall),ws=obj(w?.settings);
    facts("walkFacts",[["Window",finite(ws.start)?stamp(ws.start)+" – "+stamp(ws.end):"—"],["Evaluated folds",finite(ws.evaluated_folds)?fmt(ws.evaluated_folds,0)+" / "+fmt(ws.planned_folds,0):"—"],["Completed / censored",fmt(wm.complete,0)+" / "+fmt(wm.censored,0)],["Target rate",pct(wm.observed_target_rate)],["Mean net points",fmt(wm.mean_net_points)],["Drawdown (completed pts)",fmt(wm.completed_max_drawdown_points)],["Sample minimum",sample(wm.sample_minimum_met)],["Additional cost pts",fmt(ws.cost_points)]]);
    rows("walkModels",Object.entries(obj(w?.models)).map(([k,m])=>metricLine(k,m)),"No model outcomes");
    const cm=obj(w?.calibration?.overall);
    facts("calFacts",[["Method",label(w?.calibration?.method)],["Scored / forecasted",fmt(cm.scored,0)+" / "+fmt(cm.forecasted,0)],
        ["Abstained",fmt(cm.abstained,0)],["Brier score",fmt(cm.brier_score,4)],["Logarithmic loss",fmt(cm.log_loss,4)],
        ["Expected calibration error",fmt(cm.expected_calibration_error,4)],["Minimum evidence",sample(cm.minimum_evidence_met)]]);
    reliability(w?.calibration?.bins);
    reportPill("ablationState",b);
    renderRejectionStudy(b?.rejection_diagnostics);
    const policies=obj(b?.policies);
    rows("ablationRows",Object.entries(policies).map(([k,v])=>[label(k),fmt(v.overall?.complete,0),fmt(v.overall?.censored,0),pct(v.overall?.observed_target_rate),fmt(v.overall?.mean_net_points),fmt(v.versus_full?.mean_net_points_difference),sample(v.overall?.sample_minimum_met)]),"No comparison report loaded");
    const old=el("regimePolicy").value;
    el("regimePolicy").replaceChildren(...[["walk","Full walk-forward"],...Object.keys(policies).map(k=>[k,label(k)])].map(([v,n])=>{const option=document.createElement("option");option.value=v;option.textContent=n;return option}));
    if([...el("regimePolicy").options].some(o=>o.value===old))el("regimePolicy").value=old;
    renderRegimes();
    reportPill("paperState",p);
    if(p?.status==="ready"&&p.validation_complete!==true)status("paperState","Incomplete","warn");
    const pp=obj(p?.performance),pc=obj(p?.counts),ps=obj(p?.settings);
    facts("offlinePaperFacts",[["Window",finite(ps.start)?stamp(ps.start)+" – "+stamp(ps.end):"—"],["Closed trades",fmt(pp.closed_trades,0)],["Entry attempts",fmt(pc.risk_checks,0)],
        ["Partial exit events",fmt(pc.partial_exit_events,0)],["Net points",fmt(pp.net_points)],["Net account units",fmt(pp.net_account_units)],["Closed equity",fmt(pp.closed_equity)],["Closed-equity drawdown",fmt(pp.closed_equity_drawdown_account_units)],["Sample minimum",sample(p?.sample_minimum_met)]]);
    rows("offlineDays",arr(pp.daily_observations).slice().reverse().map(d=>[d.day,fmt(d.book_observations,0),fmt(d.closed_trades,0),fmt(d.net_points),fmt(d.closed_equity)]),"No observed-day results");
    text("paperWarning",p?.halt?.reason??(p?.status==="ready"?(p.validation_complete?"Simulation completed without unresolved position; market completeness unverified.":"Validation incomplete; unresolved exposure may remain."):p?.reason??"Offline paper report not configured."));
    facts("offlineRisk",Object.entries(obj(p?.risk_denials)).map(([k,v])=>[k,fmt(v,0)]));
    const pos=p?.open_position;
    facts("offlinePosition",pos?[["Unresolved position",pos.side],["Remaining quantity",pos.remaining??pos.quantity],["Entry",fmt(pos.entry)],["Pending exit",pos.pending_exit??"None"]]:[["Unresolved position",p?.status==="ready"?"None reported":"—"]]);
    text("reportStatus",sources.map(([name,v])=>name+": "+stateText(v)).join(" · "));
}
let monitorBusy=false;
function renderMonitor(r){
    const c=obj(r.coverage),q=obj(r.continuity),l=obj(r.latest_segment),a=obj(r.audit);
    const loaded=r.status==="coverage_ready"||r.status==="waiting"||r.status==="blocked";
    const stale=r.report_stale===true;
    status("monitorState",stale?"Outdated check":r.status==="coverage_ready"?"Coverage preflight passed":r.status==="waiting"?"Waiting for coverage":r.status==="blocked"?"Audit blocked":r.status==="error"?"Monitor error":r.status==="unavailable"?"Unavailable":"Not configured",stale?"warn":r.status==="coverage_ready"?"good":r.status==="waiting"?"warn":(r.status==="error"||r.status==="blocked")?"bad":"");
    text("monitorReason",arr(r.reasons).join(" · ")||(r.status==="not_configured"?"Configure a recording monitor report.":"No current readiness report."));
    el("monitorDetails").hidden=!loaded;
    facts("monitorFacts",loaded?[
        ["Checked UTC",stamp(r.checked_at)],["Report age (s)",fmt(r.report_age_seconds,0)],
        ["Covered / requested hours",fmt(c.observed_joint_seconds/3600,2)+" / "+fmt(c.requested_seconds/3600,2)],
        ["Folds covered",fmt(c.folds_covered,0)+" / "+fmt(c.folds_planned,0)],
        ["Strict audit",a.basic_quality_check===true?"Passed":"Blocked"],
        ["Whole paper interval",c.paper_interval_covered===true?"Covered":"Not continuous"],
        ["Book / trade breaks",fmt(q.book_breaks,0)+" / "+fmt(q.trade_breaks,0)],
        ["Market freshness at check",l.book_recent===true&&l.trade_recent===true?"Recent (unverified)":"Stale or missing"],
        ["1m / 5m contiguous bars",fmt(l.bars?.["60"]?.contiguous_tail,0)+" / "+fmt(l.bars?.["300"]?.contiguous_tail,0)],
        ["Unclosed / invalid bars",fmt(q.invalid_bars,0)]
    ]:[]);
    el("monitorProgress").value=finite(c.coverage_fraction)?Math.max(0,Math.min(1,c.coverage_fraction)):0;
    text("monitorPercent",pct(c.coverage_fraction));
    rows("monitorFolds",arr(c.folds).map(f=>[fmt(f.index,0),stamp(f.development_start),stamp(f.holdout_start),stamp(f.holdout_end),f.continuous_coverage===true?"Covered":"Waiting"]));
}
async function refreshMonitor(){
    if(monitorBusy)return;monitorBusy=true;
    try{renderMonitor(await get("/readiness"))}catch{renderMonitor({status:"unavailable"})}
    finally{monitorBusy=false}
}
let qualificationBusy=false;
const gateValue=v=>typeof v==="boolean"?(v?"Yes":"No"):finite(v)?fmt(v,4):"—";
function renderQualification(r){
    const loaded=r.status==="loaded",stages=obj(r.stages);
    status("qualState",!loaded?(r.status==="unavailable"?"Unavailable":"Not configured"):r.qualification_passed===true?"Criteria passed":"Criteria not met",loaded?(r.qualification_passed===true?"good":"warn"):"");
    text("qualContext",loaded?"Saved assessment · "+stamp(r.checked_at)+" · no live authorization":"Configure a saved qualification report for this symbol.");
    facts("qualFacts",loaded?[["Offline criteria",r.offline_criteria_passed===true?"Passed":"Not met"],["Forward criteria",r.forward_criteria_passed===true?"Passed":"Not met"],["Source manifest",typeof r.source_manifest_sha256==="string"?r.source_manifest_sha256.slice(0,12):"—"],["Live trading","Disabled"]]:[]);
    el("qualDetails").hidden=!loaded;
    rows("qualGates",Object.entries(stages).flatMap(([name,s])=>arr(s.gates).map(g=>[label(name),label(g.criterion),gateValue(g.actual),g.operator+" "+gateValue(g.threshold),label(g.status)])));
}
async function refreshQualification(){
    if(qualificationBusy)return;qualificationBusy=true;
    try{renderQualification(await get("/qualification"))}catch{renderQualification({status:"unavailable"})}
    finally{qualificationBusy=false}
}
let stressBusy=false;
function renderStress(r){
    const loaded=r.status==="loaded";
    status("stressState",!loaded?(r.status==="unavailable"?"Unavailable":"Not configured"):r.all_scenarios_evaluated&&r.all_bootstraps_evaluated?"Evaluations available":"Partial evidence",loaded?(r.all_scenarios_evaluated&&r.all_bootstraps_evaluated?"good":"warn"):"");
    text("stressContext",loaded?"Fixed interval · "+stamp(r.settings?.start)+" – "+stamp(r.settings?.end)+" · account settlement units":"Configure a saved stress report for this symbol.");
    el("stressDetails").hidden=!loaded;
    rows("stressRows",arr(r.scenarios).map(s=>[s.name,label(s.status),fmt(s.metrics?.closed_trades,0),fmt(s.metrics?.net_account_units),fmt(s.delta_vs_baseline?.net_account_units),fmt(s.metrics?.closed_equity_drawdown_account_units),fmt(s.bootstrap?.net_total_p05),fmt(s.bootstrap?.daily_close_drawdown_p95)]));
    facts("stressNotes",arr(r.scenarios).map(s=>[s.name,s.reason??s.halt?.reason??(s.bootstrap?.status==="insufficient"?s.bootstrap.reason:"")]).filter(([,v])=>v));
}
async function refreshStress(){
    if(stressBusy)return;stressBusy=true;
    try{renderStress(await get("/stress"))}catch{renderStress({status:"unavailable"})}
    finally{stressBusy=false}
}
let paperAcceptanceBusy=false;
async function refreshPaperAcceptance(){
    if(paperAcceptanceBusy)return;paperAcceptanceBusy=true;
    try{
        const r=await get("/paper-acceptance"), a=arr(r.results);
        status("paperAcceptanceState",label(r.status),r.status==="passed"?"good":r.status==="not_run"?"":"warn");
        facts("paperAcceptanceFacts",[["Checked",stamp(r.checked_at)],["Passed scenarios",fmt(a.filter(x=>x.passed===true).length,0)],
            ["Total scenarios",fmt(a.length,0)],["Production verified","No"]]);
        rows("paperAcceptanceRows",a.map(x=>[label(x.scenario),x.passed?"Passed":"Failed",
            x.error??Object.entries(obj(x.evidence)).map(([k,v])=>label(k)+": "+String(v)).join(" · ")]));
    }catch{status("paperAcceptanceState","Unavailable","warn");facts("paperAcceptanceFacts",[]);rows("paperAcceptanceRows",[])}
    finally{paperAcceptanceBusy=false}
}
let paperReviewBusy=false;
async function refreshPaperReview(){
    if(paperReviewBusy)return;paperReviewBusy=true;
    try{
        const r=await get("/paper-execution-review"), m=obj(r.metrics), c=obj(r.counts);
        status("paperReviewState",label(r.status),r.status==="manual_review_eligible"?"good":"warn");
        facts("paperReviewFacts",[["Supervisor",label(r.supervisor?.status??"not supervised")],["Simulated entries",fmt(c.paper_entry??0,0)],
            ["Closed simulations",fmt(c.paper_exit??0,0)],["Partial exit events",fmt(c.paper_partial_exit??0,0)],
            ["Open quantity",fmt(m.open_quantity,4)],["Reconciled net",fmt(m.realized_net_account_units,4)],
            ["Maximum quote age (s)",fmt(m.maximum_quote_age_seconds,3)],["Maximum entry wait (s)",fmt(m.max_simulated_entry_wait_seconds,3)],
            ["Maximum exit wait (s)",fmt(m.max_simulated_exit_wait_seconds,3)],["Maximum snapshot slippage",fmt(m.max_snapshot_slippage_points,4)]]);
        rows("paperReviewIssues",[...arr(r.issues).map(x=>[x,"Blocked"]),...Object.entries(obj(r.missing_evidence)).map(([k,v])=>[label(k),v])]);
    }catch{status("paperReviewState","Unavailable","warn");facts("paperReviewFacts",[]);rows("paperReviewIssues",[])}
    finally{paperReviewBusy=false}
}
let systemQualBusy=false,systemQualReport={};
function renderSystemQualGates(){
    const stage=obj(systemQualReport.stages?.[el("systemQualStage").value]);
    const val=v=>typeof v==="boolean"?(v?"Yes":"No"):fmt(v,4);
    rows("systemQualGates",arr(stage.gates).map(g=>[g.criterion,val(g.actual),g.operator,val(g.threshold),label(g.status)]));
}
function renderSystemQual(r){
    systemQualReport=r;const stages=obj(r.stages),names=Object.keys(stages),ref=obj(r.reference),f=obj(r.forward);
    status("systemQualState",label(r.status??"unavailable"),r.status==="manual_paper_review_eligible"?"good":r.status==="not_configured"?"":"warn");
    text("systemQualContext",finite(r.checked_at)?"Checked "+stamp(r.checked_at)+" · research only":"Configure system_qualification and a new shadow campaign.");
    facts("systemQualFacts",finite(r.checked_at)?[["Frozen reference",ref.run_id??"—"],["Reference end",stamp(ref.end)],["Reference threshold",fmt(ref.threshold,0)],["Prospective campaign",f.campaign??"—"],["Forward start",stamp(f.started_at)],["Forward threshold",fmt(f.threshold,0)],["Manual paper review eligible",r.paper_review_eligible?"Yes":"No"],["Paper/live trading authority","Disabled"]]:[]);
    rows("systemQualStages",Object.entries(stages).map(([k,v])=>[label(k),label(v.status),...["pass","fail","insufficient"].map(s=>fmt(arr(v.gates).filter(g=>g.status===s).length,0))]));
    const old=el("systemQualStage").value;el("systemQualStage").replaceChildren(...names.map(k=>{const opt=document.createElement("option");opt.value=k;opt.textContent=label(k);return opt}));
    if(names.includes(old))el("systemQualStage").value=old;
    renderSystemQualGates();
}
async function refreshSystemQual(){
    if(systemQualBusy)return;systemQualBusy=true;
    try{renderSystemQual(await get("/system-qualification"))}catch{renderSystemQual({status:"unavailable"})}
    finally{systemQualBusy=false}
}
let pipelineBusy=false;
function renderPipeline(r){
    const pre=obj(r.preflight),latest=obj(r.latest),reports=obj(latest.reports),valid=Object.keys(latest).length>0;
    const st=label(r.status??"unavailable"),fresh=label(r.freshness??"missing");
    status("pipelineState",st+(r.retry_exhausted?" · retry limit":"")+(valid?" · "+fresh:""),r.status==="complete"&&r.freshness==="current"?"good":r.status==="not_configured"?"":"warn");
    text("pipelineContext",finite(r.end)?stamp(r.start)+" – "+stamp(r.end)+" · "+label(r.stage)+" · latest "+fresh:"Configure research_pipeline in automation; no live changes.");
    facts("pipelineFacts",finite(r.end)?[["Last update",stamp(r.checked_at)],["Attempt / maximum",fmt(r.attempt,0)+" / "+fmt(r.max_attempts,0)],["Reason",label(r.reason)],["Books / observed span",fmt(pre.book_observations,0)+" / "+pct(pre.book_span_fraction)],["Valid / scored candidates",fmt(pre.valid_candidates,0)+" / "+fmt(pre.scored_candidates,0)],["Latest publication",valid?stamp(latest.completed_at):"—"],["Published source prefix",fmt(latest.snapshot?.through_seq,0)],["Freshness",fresh]]:[]);
    rows("pipelineStudies",Object.entries(reports).flatMap(([k,v])=>{
        const m=obj(v.summary);
        const children=Object.entries(obj(m.scenarios)).map(([n,a])=>["Portfolio · "+label(n),sample(a.evidence),fmt(a.complete,0),"Interval return",pct(a.return_fraction)]);
        return [[label(k),sample(m.evidence),fmt(m.complete,0),label(m.metric_name),fmt(m.metric)],...children];
    }));
    rows("pipelineHistory",arr(r.history).map(h=>{const m=obj(h.reports);return [stamp(h.end),stamp(h.completed_at),fmt(h.snapshot?.through_seq,0),fmt(m["quality-validation"]?.summary?.metric),fmt(m["shadow-filter"]?.summary?.metric),fmt(m["shadow-walk-forward"]?.summary?.metric),fmt(m["strategy-allocation"]?.summary?.metric),Object.values(m).filter(v=>v.summary?.evidence===true).length+" / "+Object.keys(m).length]}));
}
async function refreshPipeline(){
    if(pipelineBusy)return;pipelineBusy=true;
    try{renderPipeline(await get("/research-pipeline"))}catch{renderPipeline({status:"unavailable"})}
    finally{pipelineBusy=false}
}
let portfolioBusy=false,portfolioReport={};
function renderPortfolioDetails(){
    const name=el("portfolioScenario").value,v=obj(portfolioReport.evaluation?.scenarios?.[name]),m=obj(v.metrics),l=obj(portfolioReport.plan?.scenarios?.[name]);
    facts("portfolioFacts",Object.keys(m).length?[["Initial / last known equity",fmt(m.initial_equity)+" / "+fmt(m.last_known_equity)],["Risk / daily / drawdown budget",pct(l.risk_fraction)+" / "+pct(l.daily_loss_fraction)+" / "+pct(l.drawdown_fraction)],["Reference notional cap",pct(l.max_notional_fraction)],["Realized net units",fmt(m.realized_net_units)],["Closed drawdown units",fmt(m.max_closed_drawdown_units)],["Return / closed drawdown",fmt(m.return_to_closed_drawdown)],["Profit factor",fmt(m.profit_factor)],["Max daily losing streak",fmt(m.max_daily_loss_streak,0)],["Risk / daily / drawdown overruns",fmt(m.risk_overruns,0)+" / "+fmt(m.daily_loss_overruns,0)+" / "+fmt(m.drawdown_overruns,0)],["Outcome chain resolved",m.outcome_chain_resolved?"Yes":"No"],["Halted",m.halt_reason?label(m.halt_reason)+" · "+stamp(m.halt_ts):"No"]]:[]);
    rows("portfolioDays",arr(v.days).map(d=>[d.day,fmt(d.start_known_equity),fmt(d.admitted,0),fmt(d.complete,0),fmt(d.censored,0),fmt(d.net_units),fmt(d.last_known_equity)]));
    facts("portfolioDecisions",Object.entries(obj(m.decision_counts)).map(([k,n])=>[label(k),fmt(n,0)]));
    rows("portfolioModels",Object.entries(obj(v.models)).map(([k,n])=>[label(k),fmt(n.admitted,0),fmt(n.complete,0),fmt(n.censored,0),fmt(n.realized_net_units)]));
    const vals=arr(v.equity_curve).filter(a=>finite(a.equity)).map(a=>a.equity);
    if(vals.length<2){emptyCanvas("portfolioCurve","No completed simulated outcomes");return}
    const c=el("portfolioCurve"),x=c.getContext("2d");x.clearRect(0,0,c.width,c.height);
    const lo=Math.min(...vals),hi=Math.max(...vals),pad=Math.max((hi-lo)*.05,Math.abs(hi)*.0001,.001);
    const {left,right,bottom,y}=axes(c,x,lo-pad,hi+pad);x.strokeStyle=palette.green;x.lineWidth=2;x.beginPath();
    vals.forEach((v,i)=>{const a=left+i*(right-left)/(vals.length-1);if(i)x.lineTo(a,y(v));else x.moveTo(a,y(v))});x.stroke();x.lineWidth=1;
    x.fillStyle=palette.muted;x.fillText("Initial",left,bottom+18);x.fillText("Last known settlement",Math.max(left,right-145),bottom+18);
}
function renderPortfolio(r){
    portfolioReport=r;const loaded=r.status==="ready",s=obj(r.settings),scenarios=obj(r.evaluation?.scenarios),names=Object.keys(scenarios);
    status("portfolioState",loaded?"Saved simulation · research only":label(r.status??"unavailable"),loaded?"warn":"");
    text("portfolioContext",loaded?stamp(s.start)+" – "+stamp(s.end)+" · extra cost "+fmt(s.cost_points)+" pts · hypothetical account units":"Generate portfolio-risk.json; no live changes.");
    rows("portfolioScenarios",Object.entries(scenarios).map(([k,v])=>{const m=obj(v.metrics);return [label(k),fmt(m.complete,0)+" / "+fmt(m.censored,0),fmt(m.final_equity),pct(m.return_fraction),pct(m.max_closed_drawdown_fraction),fmt(m.mean_realized_r),sample(m.evidence_minimum_met),m.halt_reason?label(m.halt_reason):"No"]}));
    const old=el("portfolioScenario").value;
    el("portfolioScenario").replaceChildren(...names.map(k=>{const opt=document.createElement("option");opt.value=k;opt.textContent=label(k);return opt}));
    if(names.includes(old))el("portfolioScenario").value=old;
    renderPortfolioDetails();
}
async function refreshPortfolio(){
    if(portfolioBusy)return;portfolioBusy=true;
    try{renderPortfolio(await get("/portfolio-risk"))}catch{renderPortfolio({status:"unavailable"})}
    finally{portfolioBusy=false}
}
let allocationBusy=false,allocationReport={};
function renderAllocationFold(){
    const f=arr(allocationReport.evaluation?.folds).find(x=>String(x.index)===el("allocationFold").value);
    rows("allocationGrid",Object.entries(obj(f?.development)).map(([k,m])=>[label(k),fmt(m.complete,0),fmt(m.mean_net_points),fmt(m.total_net_points),fmt(m.blocked_opposite,0),fmt(m.blocked_same_model+m.blocked_cross_model,0),label(f?.development_diagnostics?.[k]?.reason??"baseline")+(k===f?.selected?" · selected":"")]));
    rows("allocationStandalone",Object.entries(obj(f?.development_standalone)).map(([k,m])=>[label(k),fmt(m.attempted,0),fmt(m.complete,0),fmt(m.censored,0),fmt(m.mean_net_points),fmt(m.total_net_points),sample(m.evidence_minimum_met)]));
    rows("allocationCorr",arr(f?.development_correlations).map(c=>[label(c.model_a),label(c.model_b),fmt(c.paired_buckets,0),fmt(c.pearson)]));
}
function renderAllocationGroups(){
    const groups=obj(allocationReport.evaluation?.summary?.holdout_groups?.[el("allocationGroup").value]);
    rows("allocationGroups",Object.entries(groups).map(([k,m])=>[label(k),fmt(m.baseline?.complete,0),fmt(m.selected?.complete,0),fmt(m.baseline?.total_net_points),fmt(m.selected?.total_net_points),fmt(m.selected?.blocked_opposite,0),fmt(m.selected?.blocked_same_model+m.selected?.blocked_cross_model,0)]));
}
function renderAllocation(r){
    allocationReport=r;
    const loaded=r.status==="ready",s=obj(r.settings),e=obj(r.evaluation),m=obj(e.summary),b=obj(m.pooled_holdout?.baseline),a=obj(m.pooled_holdout?.selected);
    status("allocationState",loaded?(m.minimum_allocation_evidence_folds_met?"Allocation evidence minimum met · research only":"Insufficient allocation evidence · research only"):label(r.status??"unavailable"),loaded?"warn":"");
    text("allocationContext",loaded?stamp(s.start)+" – "+stamp(s.end)+" · train "+fmt(s.train_seconds/3600)+" h · holdout "+fmt(s.test_seconds/3600)+" h · extra cost "+fmt(s.cost_points)+" pts":"Generate strategy-allocation.json; no live changes.");
    facts("allocationFacts",loaded?[["Evidence / planned folds",fmt(m.evidence_folds,0)+" / "+fmt(m.planned_folds,0)],["Allocation evidence / selected folds",fmt(m.allocation_evidence_folds,0)+" / "+fmt(m.selected_allocation_folds,0)],["Deterioration warnings",fmt(m.deterioration_folds,0)],["Selections",Object.entries(obj(m.selection_counts)).map(([k,n])=>label(k)+": "+n).join(" · ")],["Pooled baseline / selected completed net pts",fmt(b.total_net_points)+" / "+fmt(a.total_net_points)],["Baseline / selected opposite blocked",fmt(b.blocked_opposite,0)+" / "+fmt(a.blocked_opposite,0)],["Selected same-side cross-model blocked",fmt(a.blocked_cross_model,0)],["Unused tail candidates",fmt(m.unused_tail_candidates,0)]]:[]);
    rows("allocationFolds",arr(e.folds).map(f=>[fmt(f.index,0),stamp(f.holdout_start)+" – "+stamp(f.holdout_end),label(f.selected),fmt(f.holdout_baseline?.complete,0),fmt(f.holdout_selected?.complete,0),fmt(f.holdout_comparison?.mean_delta_points),fmt(f.holdout_comparison?.total_delta_points),sample(f.holdout_comparison?.evidence_minimum_met),f.holdout_comparison?.deterioration_warning?"Yes":"No"]));
    const old=el("allocationFold").value;
    el("allocationFold").replaceChildren(...arr(e.folds).map(f=>{const opt=document.createElement("option");opt.value=String(f.index);opt.textContent="Fold "+f.index;return opt}));
    if([...el("allocationFold").options].some(o=>o.value===old))el("allocationFold").value=old;
    renderAllocationFold();renderAllocationGroups();
}
async function refreshAllocation(){
    if(allocationBusy)return;allocationBusy=true;
    try{renderAllocation(await get("/strategy-allocation"))}catch{renderAllocation({status:"unavailable"})}
    finally{allocationBusy=false}
}
let shadowWalkBusy=false,shadowWalkReport={};
function renderShadowWalkDevelopment(){
    const f=arr(shadowWalkReport.evaluation?.folds).find(x=>String(x.index)===el("shadowWalkFold").value);
    rows("shadowWalkDevelopment",Object.entries(obj(f?.development)).map(([k,m])=>[label(k),fmt(m.attempted,0),fmt(m.complete,0),fmt(m.mean_net_points),fmt(m.total_net_points),label(f?.selection?.diagnostics?.[k]?.reason??"baseline")+(k===f?.selection?.selected?" · selected":"")]));
}
function renderShadowWalkGroups(){
    const groups=obj(shadowWalkReport.evaluation?.summary?.holdout_groups?.[el("shadowWalkGroup").value]);
    rows("shadowWalkGroups",Object.entries(groups).map(([k,m])=>[label(k),fmt(m.baseline?.complete,0),fmt(m.selected?.complete,0),pct(m.score_coverage),fmt(m.baseline?.mean_net_points),fmt(m.selected?.mean_net_points),fmt(m.mean_net_delta_points),fmt(m.total_net_delta_points)]));
}
function renderShadowWalk(r){
    shadowWalkReport=r;const loaded=r.status==="ready",s=obj(r.settings),e=obj(r.evaluation),m=obj(e.summary),pooled=obj(m.pooled_holdout);
    status("shadowWalkState",loaded?(m.all_folds_evidence_met?"All fold evidence minima met · research only":"Partial evidence · research only"):label(r.status??"unavailable"),loaded?"warn":"");
    text("shadowWalkContext",loaded?stamp(s.start)+" – "+stamp(s.end)+" · train "+fmt(s.train_seconds/3600)+" h · holdout "+fmt(s.test_seconds/3600)+" h · extra cost "+fmt(s.cost_points)+" pts":"Generate shadow-walk-forward.json; no live changes.");
    facts("shadowWalkFacts",loaded?[["Evidence / planned folds",fmt(m.evidence_folds,0)+" / "+fmt(m.planned_folds,0)],["Threshold evidence / selected folds",fmt(m.threshold_evidence_folds,0)+" / "+fmt(m.threshold_selected_folds,0)],["Threshold improvement / deterioration",fmt(m.threshold_improvement_folds,0)+" / "+fmt(m.threshold_deterioration_folds,0)],["Baseline fallbacks",fmt(m.baseline_fallback_folds,0)],["Selection changes",fmt(m.adjacent_selection_changes,0)],["Unchanged adjacent selections",pct(m.same_selection_fraction)],["Selections",Object.entries(obj(m.selection_counts)).map(([k,n])=>label(k)+": "+n).join(" · ")],["Pooled holdout mean Δ pts",fmt(pooled.mean_net_delta_points)],["Pooled holdout total Δ pts",fmt(pooled.total_net_delta_points)],["Mean fold Δ pts (all evidence folds)",fmt(m.mean_fold_delta_points)],["Unused tail candidates",fmt(m.unused_tail_candidates,0)]]:[]);
    rows("shadowWalkFolds",arr(e.folds).map(f=>{const c=obj(f.holdout_comparison),d=obj(c.delta);return [fmt(f.index,0),stamp(f.holdout_start)+" – "+stamp(f.holdout_end),label(f.selection?.selected),fmt(f.holdout_baseline?.complete,0),fmt(f.holdout_selected?.complete,0),fmt(d.mean_net_points),fmt(d.total_net_points),sample(c.evidence_minimum_met),c.deterioration_warning?"Yes":"No"]}));
    const old=el("shadowWalkFold").value;
    el("shadowWalkFold").replaceChildren(...arr(e.folds).map(f=>{const opt=document.createElement("option");opt.value=String(f.index);opt.textContent="Fold "+f.index;return opt}));
    if([...el("shadowWalkFold").options].some(o=>o.value===old))el("shadowWalkFold").value=old;
    renderShadowWalkDevelopment();renderShadowWalkGroups();
}
async function refreshShadowWalk(){
    if(shadowWalkBusy)return;shadowWalkBusy=true;
    try{renderShadowWalk(await get("/shadow-walk-forward"))}catch{renderShadowWalk({status:"unavailable"})}
    finally{shadowWalkBusy=false}
}
let forwardShadowBusy=false;
function renderForwardShadow(r){
    const loaded=r.status==="ready"||r.status==="stale",s=obj(r.settings),m=obj(r.cumulative),d=obj(m.baseline_only_rejected);
    status("forwardShadowState",loaded?(r.status==="stale"?"Stale saved report":r.backlog?"Catching up":r.source_book_recent?"Observing · research only":"Source book not recent"):label(r.status??"unavailable"),loaded?"warn":"");
    text("forwardShadowContext",loaded?"Campaign "+s.campaign+" · score ≥ "+fmt(s.threshold,0)+" · started "+stamp(r.started_at)+" · checked "+stamp(r.checked_at):"Configure the opt-in shadow monitor; no live or paper changes.");
    facts("forwardShadowFacts",loaded?[["Recorded candidates",fmt(m.baseline?.candidates,0)],["Scored candidates",fmt(m.scored,0)],["Source checkpoint",fmt(r.through_seq,0)+" / "+fmt(r.source_head_seq,0)],["Recent book age",fmt(r.book_age_seconds,1)+" s"],["Common attempts",fmt(m.common_attempts,0)],["Missed positive / avoided negative",fmt(d.positive,0)+" / "+fmt(d.negative,0)],["Newly admitted attempts",fmt(m.newly_admitted?.attempted,0)],["Recent 7d mean score",fmt(r.last_7_ist_days?.mean_score,1)],["Previous 7d mean score",fmt(r.previous_7_ist_days?.mean_score,1)],["Filtered vs baseline (7d)",label(r.comparison?.filtered_vs_baseline?.status)],["Filtered vs previous 7d",label(r.comparison?.filtered_vs_previous_week?.status)]]:[]);
    const windows=loaded?[["Campaign",m],["Last 7 IST days",obj(r.last_7_ist_days)],["Previous 7 IST days",obj(r.previous_7_ist_days)]]:[];
    rows("forwardShadowSummary",windows.flatMap(([name,w])=>["baseline","filtered"].map(k=>{const x=obj(w[k]);return [name+" · "+label(k),fmt(x.attempted,0),fmt(x.pending,0),fmt(x.complete,0),fmt(x.censored,0),fmt((x.rejected_unscored??0)+(x.rejected_below_threshold??0),0),pct(x.observed_target_rate),fmt(x.mean_net_points),fmt(x.total_net_points)]})));
    rows("forwardShadowDays",loaded?arr(r.days).map(day=>{const b=obj(day.summary?.baseline),f=obj(day.summary?.filtered),x=obj(day.summary?.baseline_only_rejected);return [day.day,fmt(b.complete,0)+" / "+fmt(b.pending,0),fmt(f.complete,0)+" / "+fmt(f.pending,0),fmt(b.total_net_points),fmt(f.total_net_points),fmt(x.positive,0)+" / "+fmt(x.negative,0)]}):[]);
    rows("forwardShadowRegimes",loaded?[...new Set([...Object.keys(obj(r.last_7_ist_days?.regime_counts)),...Object.keys(obj(r.previous_7_ist_days?.regime_counts))])].sort().map(k=>[label(k),fmt(r.last_7_ist_days?.regime_counts?.[k]??0,0),fmt(r.previous_7_ist_days?.regime_counts?.[k]??0,0)]):[]);
    rows("forwardShadowRecent",loaded?arr(r.recent).map(x=>[istStamp(x.observed_ts),label(x.model),x.side,fmt(x.score,1),label(x.baseline),label(x.filtered),label(x.outcome),fmt(x.net_points)]):[]);
}
async function refreshForwardShadow(){
    if(forwardShadowBusy)return;forwardShadowBusy=true;
    try{renderForwardShadow(await get("/forward-shadow"))}catch{renderForwardShadow({status:"unavailable"})}
    finally{forwardShadowBusy=false}
}
let shadowFilterBusy=false;
function renderShadowFilter(r){
    const loaded=r.status==="ready",e=obj(r.evaluation),sel=obj(e.selection),h=obj(e.holdout_comparison),s=obj(r.settings);
    status("shadowFilterState",loaded?(h.deterioration_warning?"Holdout deterioration / insufficient evidence":"Saved research · not qualified"):label(r.status??"unavailable"),loaded?"warn":"");
    text("shadowFilterContext",loaded?"Development "+stamp(s.start)+" – "+stamp(s.cutoff)+" · holdout through "+stamp(s.end)+" · extra cost "+fmt(s.cost_points)+" pts":"Generate shadow-filter.json; no live changes.");
    facts("shadowFilterFacts",loaded?[["Frozen selection",sel.threshold==null?"Baseline":"Score ≥ "+fmt(sel.threshold,0)],["Selection reason",label(sel.reason)],["Holdout scored coverage",pct(e.holdout_baseline?.score_coverage)],["Holdout retention",pct(h.retention_fraction)],["Mean net Δ pts",fmt(h.delta?.mean_net_points)],["Total net Δ pts",fmt(h.delta?.total_net_points)],["Holdout evidence minimum",sample(h.evidence_minimum_met)],["Shared attempted opportunities",fmt(h.common_attempts,0)]]:[]);
    rows("shadowFilterDevelopment",Object.entries(obj(e.development)).map(([k,m])=>{const d=obj(sel.diagnostics?.[k]);return [label(k),fmt(m.attempted,0),fmt(m.complete,0),fmt(m.censored,0),fmt(m.mean_net_points),fmt(m.total_net_points),k==="baseline"?"—":pct(d.retention_fraction),label(d.reason??"baseline")+(k===sel.selected?" · selected":"")]}));
    const hold=loaded?[["Baseline",obj(e.holdout_baseline)],["Frozen "+label(sel.selected),obj(e.holdout_selected)]]:[];
    rows("shadowFilterHoldout",hold.map(([k,m])=>[k,fmt(m.attempted,0),fmt(m.complete,0),fmt(m.censored,0),fmt(m.rejected_below_threshold,0),fmt(m.rejected_unscored,0),pct(m.observed_target_rate),fmt(m.mean_net_points),fmt(m.total_net_points)]));
    const groups=loaded?[["Baseline signals rejected by filter",h.baseline_only_filter_rejections],["Baseline signals displaced by overlap",h.baseline_only_overlap_displaced],["Newly admitted by filter",h.newly_admitted]]:[];
    rows("shadowFilterDifferences",groups.map(([k,m])=>[k,fmt(m.attempted,0),fmt(m.complete,0),fmt(m.censored,0),fmt(m.positive,0),fmt(m.negative,0),fmt(m.positive_points),fmt(m.negative_points)]));
}
async function refreshShadowFilter(){
    if(shadowFilterBusy)return;shadowFilterBusy=true;
    try{renderShadowFilter(await get("/shadow-filter"))}catch{renderShadowFilter({status:"unavailable"})}
    finally{shadowFilterBusy=false}
}
let qualityValidationBusy=false,qualityValidationReport={};
function renderQualityBuckets(){
    const part=obj(qualityValidationReport.summary?.[el("qualityPartition").value]);
    const model=el("qualityModel"),old=model.value;
    model.replaceChildren(...["",...Object.keys(obj(part.models))].map(k=>{const opt=document.createElement("option");opt.value=k;opt.textContent=k?label(k):"All models";return opt}));
    if([...model.options].some(o=>o.value===old))model.value=old;
    const buckets=model.value?obj(part.models?.[model.value]):obj(part.buckets);
    rows("qualityBuckets",Object.entries(buckets).map(([k,m])=>[k,fmt(m.candidates,0),fmt(m.attempted,0),fmt(m.complete,0),fmt(m.censored,0),fmt(m.purged_boundary,0)+" / "+fmt(m.skipped_overlap,0),pct(m.observed_target_rate),fmt(m.mean_net_points),sample(m.evidence_minimum_met)]));
}
function renderQualityValidation(r){
    qualityValidationReport=r;const loaded=r.status==="ready",d=obj(r.summary?.development),h=obj(r.summary?.holdout),s=obj(r.settings);
    status("qualityValidationState",loaded?"Saved research · not qualified":label(r.status??"unavailable"),loaded?"warn":"");
    text("qualityValidationContext",loaded?"Fixed "+r.score_version+" · development "+stamp(s.start)+" – "+stamp(s.cutoff)+" · holdout through "+stamp(s.end)+" · extra cost "+fmt(s.cost_points)+" pts":"Generate quality-validation.json; no live changes.");
    facts("qualityValidationFacts",loaded?[["Development scored / candidates",fmt(d.scored_candidates,0)+" / "+fmt(d.overall?.candidates,0)],["Holdout scored / candidates",fmt(h.scored_candidates,0)+" / "+fmt(h.overall?.candidates,0)],["Holdout complete",fmt(h.overall?.complete,0)],["Holdout censored",fmt(h.overall?.censored,0)],["Holdout mean net pts",fmt(h.overall?.mean_net_points)]]:[]);
    renderQualityBuckets();
}
async function refreshQualityValidation(){
    if(qualityValidationBusy)return;qualityValidationBusy=true;
    try{renderQualityValidation(await get("/quality-validation"))}catch{renderQualityValidation({status:"unavailable"})}
    finally{qualityValidationBusy=false}
}
let feasibilityBusy=false,feasibilityReport={};
function renderFeasibilityGroups(){
    const size=arr(feasibilityReport.summary).find(x=>String(x.quantity)===el("feasibilitySize").value);
    rows("feasibilityGroups",Object.entries(obj(size?.[el("feasibilityGroup").value])).map(([k,m])=>[label(k),fmt(m.complete,0)+" / "+fmt(m.total,0),sample(m.sample_minimum_met),fmt(m.mean_gross_fill_points),fmt(m.mean_taker_fee_points),fmt(m.mean_net_points),fmt(m.mean_maker_fee_only_net_points)]));
}
function renderFeasibility(r){
    feasibilityReport=r;const ready=r.status==="ready",p=obj(r.settings?.plan);
    status("feasibilityState",ready?(arr(r.summary).some(x=>x.overall?.sample_minimum_met)?"Sample minimum met":"Insufficient evidence"):label(r.status??"unavailable"),ready?"warn":"");
    text("feasibilityContext",ready?stamp(r.settings.start)+" – "+stamp(r.settings.end)+" · taker "+fmt(p.taker_rate*100,5)+"% · stress "+fmt(p.stress_taker_rate*100,5)+"%"+" · snapshot only":"Generate execution-feasibility.json; no live changes.");
    rows("feasibilityRows",arr(r.summary).map(x=>{const m=obj(x.overall),c=obj(m.statuses),pair=obj(x.paired_to_smallest);return [fmt(x.quantity),fmt(m.total,0),fmt(m.entry_filled,0),fmt(m.complete,0),fmt(c.entry_unfilled,0),fmt(c.exit_unfilled,0),fmt(m.mean_mid_gross_points),fmt(m.mean_spread_points),fmt(m.mean_depth_slippage_points),fmt(m.mean_taker_fee_points),fmt(m.mean_net_points),fmt(m.mean_stress_fee_net_points),fmt(pair.mean_net_delta_points)+" ("+fmt(pair.count,0)+")"]}));
    const old=el("feasibilitySize").value;
    el("feasibilitySize").replaceChildren(...arr(r.summary).map(x=>{const o=document.createElement("option");o.value=String(x.quantity);o.textContent=String(x.quantity);return o}));
    if([...el("feasibilitySize").options].some(o=>o.value===old))el("feasibilitySize").value=old;
    renderFeasibilityGroups();
}
async function refreshFeasibility(){
    if(feasibilityBusy)return;feasibilityBusy=true;
    try{renderFeasibility(await get("/execution-feasibility"))}catch{renderFeasibility({status:"unavailable"})}
    finally{feasibilityBusy=false}
}
let regimeOptBusy=false,regimeOptReport={};
function renderRegimeOptFold(){
    const f=arr(regimeOptReport.folds).find(x=>String(x.index)===el("regimeOptFold").value);
    rows("regimeOptGroups",Object.entries(obj(f?.selection_map)).map(([k,v])=>{
        const d=obj(f?.development?.[k]),m=obj(d[v.selected]?.metrics);
        return [label(k),label(v.selected),label(v.reason),fmt(d.baseline?.metrics?.complete,0),fmt(m.complete,0),fmt(m.mean_net_points)]
    }),"No frozen mapping");
}
function renderRegimeOpt(r){
    regimeOptReport=r;const loaded=r.status==="ready",s=obj(r.summary),p=obj(r.settings?.plan);
    status("regimeOptState",loaded?(s.all_paired_evaluated?"Paired holdouts available":"Partial evidence"):label(r.status??"unavailable"),loaded?(s.all_paired_evaluated?"good":"warn"):"");
    text("regimeOptContext",loaded?"Grouping: "+label(r.settings.dimension)+" · outcome cost "+fmt(p.outcome_cost_points)+" pts · selection cost "+fmt(p.selection_cost_points)+" pts":"Generate regime-optimization.json; no live changes.");
    facts("regimeOptFacts",loaded?[["Paired / planned folds",fmt(s.paired_folds,0)+" / "+fmt(s.planned_folds,0)],["Folds with variant routing",fmt(s.variant_mapping_folds,0)],["Variant group selections",fmt(s.variant_group_selections,0)],["Mean fold holdout Δ pts (all folds)",fmt(s.mean_fold_holdout_delta_points)],["Deterioration warnings",fmt(s.deterioration_warnings,0)]]:[]);
    rows("regimeOptFolds",arr(r.folds).map(f=>[fmt(f.index,0),stamp(f.holdout_start)+" – "+stamp(f.holdout_end),fmt(Object.values(obj(f.selection_map)).filter(v=>v.selected!=="baseline").length,0),fmt(f.holdout_routed?.metrics?.complete,0),fmt(f.holdout_baseline?.metrics?.complete,0),fmt(f.holdout_delta?.mean_net_points),f.deterioration_warning?"Yes":f.holdout_delta?"No":"Insufficient"]));
    const old=el("regimeOptFold").value;
    el("regimeOptFold").replaceChildren(...arr(r.folds).map(f=>{const o=document.createElement("option");o.value=String(f.index);o.textContent="Fold "+f.index;return o}));
    if([...el("regimeOptFold").options].some(o=>o.value===old))el("regimeOptFold").value=old;
    renderRegimeOptFold();
}
async function refreshRegimeOpt(){
    if(regimeOptBusy)return;regimeOptBusy=true;
    try{renderRegimeOpt(await get("/regime-optimization"))}catch{renderRegimeOpt({status:"unavailable"})}
    finally{regimeOptBusy=false}
}
let sensitivityBusy=false,sensitivityReport={};
function renderSensitivityFold(){
    const f=arr(sensitivityReport.folds).find(x=>String(x.index)===el("sensitivityFold").value),plan=obj(sensitivityReport.settings?.plan),variants={baseline:plan.baseline,...obj(plan.variants)};
    rows("sensitivityVariants",Object.entries(obj(f?.development)).map(([k,v])=>{const p=obj(variants[k]),m=obj(v.metrics);return [label(k),fmt(p.target)+" / "+fmt(p.stop),pct(p.min_delta_fraction),pct(p.min_depth_imbalance),fmt(p.min_stack_count,0),fmt(p.max_event_age,0),fmt(p.evidence_window??60,0),fmt(p.footprint_bucket_ticks??1,0),fmt(p.evidence_min_count??20,0)+" / "+fmt(p.evidence_min_volume??20),pct(p.absorption_delta_threshold??.6)+" / "+fmt(p.absorption_max_progress_ticks??2,0),fmt(p.footprint_imbalance_ratio??3)+" / "+fmt(p.footprint_min_volume??5),fmt(v.candidate_count,0),fmt(m.complete,0)+" / "+fmt(m.censored,0),fmt(m.mean_net_points),fmt(m.completed_max_drawdown_points),label(v.status)]}),"No development comparison");
}
function renderSensitivity(r){
    sensitivityReport=r;const loaded=r.status==="ready",s=obj(r.summary),p=obj(r.settings?.plan);
    status("sensitivityState",loaded?(s.all_paired_evaluated?"Paired holdouts available":"Partial evidence"):label(r.status??"unavailable"),loaded?(s.all_paired_evaluated?"good":"warn"):"");
    text("sensitivityContext",loaded?"Prespecified replay · outcome cost "+fmt(p.outcome_cost_points)+" pts · selection cost "+fmt(p.selection_cost_points)+" pts":"Generate a saved parameter-sensitivity.json report; no live changes.");
    facts("sensitivityFacts",loaded?[["Paired / planned folds",fmt(s.paired_folds,0)+" / "+fmt(s.planned_folds,0)],["Variant selections",fmt(s.variants_selected,0)],["Incomplete-training fallbacks",fmt(s.baseline_fallbacks,0)],["No selection",fmt(s.no_selection_folds,0)],["Mean fold holdout Δ points (all folds)",fmt(s.mean_fold_holdout_delta_points)],["Deterioration warnings",fmt(s.deterioration_warnings,0)]]:[]);
    rows("sensitivityFolds",arr(r.folds).map(f=>[fmt(f.index,0),stamp(f.holdout_start)+" – "+stamp(f.holdout_end),label(f.selection?.selected??"none"),arr(f.selection?.near_best).map(label).join(", ")||"—",fmt(f.holdout_selected?.metrics?.complete,0),fmt(f.holdout_baseline?.metrics?.complete,0),fmt(f.holdout_delta?.mean_net_points),fmt(f.holdout_selected?.metrics?.completed_max_drawdown_points)+" / "+fmt(f.holdout_baseline?.metrics?.completed_max_drawdown_points),f.deterioration_warning?"Yes":f.holdout_delta?"No":"Insufficient"]));
    const old=el("sensitivityFold").value;
    el("sensitivityFold").replaceChildren(...arr(r.folds).map(f=>{const o=document.createElement("option");o.value=String(f.index);o.textContent="Fold "+f.index;return o}));
    if([...el("sensitivityFold").options].some(o=>o.value===old))el("sensitivityFold").value=old;
    renderSensitivityFold();
}
async function refreshSensitivity(){
    if(sensitivityBusy)return;sensitivityBusy=true;
    try{renderSensitivity(await get("/parameter-sensitivity"))}catch{renderSensitivity({status:"unavailable"})}
    finally{sensitivityBusy=false}
}
let optimizationBusy=false;
function renderOptimization(r){
    const loaded=r.status==="ready",s=obj(r.summary);
    status("optimizationState",loaded?(s.all_paired_evaluated?"Holdouts available":"Partial evidence"):r.status==="unavailable"?"Unavailable":"Not configured",loaded?(s.all_paired_evaluated?"good":"warn"):"");
    text("optimizationContext",loaded?"Saved chronological simulation · no live authorization":"Configure a saved exit walk-forward report.");
    facts("optimizationFacts",loaded?[["Paired holdouts",fmt(s.paired_evaluated_folds,0)+" / "+fmt(s.planned_folds,0)],["Managed selections",fmt(s.managed_selections,0)],["Incomplete-training fallbacks",fmt(s.fallback_folds,0)],["Mean fold Δ points",fmt(s.mean_fold_holdout_delta_points)],["Deterioration warnings",fmt(s.overfit_warning_folds,0)]]:[]);
    el("optimizationDetails").hidden=!loaded;
    rows("optimizationRows",arr(r.folds).map(f=>[fmt(f.index,0),stamp(f.holdout_start)+" – "+stamp(f.holdout_end),f.selection?.selected??"No selection",arr(f.selection?.sensitivity?.near_best_policies).join(", ")||"—",fmt(f.holdout_delta?.mean_net_points),f.overfit_warning?"Yes":f.holdout_delta?"No":"Insufficient"]));
}
async function refreshOptimization(){
    if(optimizationBusy)return;optimizationBusy=true;
    try{renderOptimization(await get("/optimization"))}catch{renderOptimization({status:"unavailable"})}
    finally{optimizationBusy=false}
}
let operationsBusy=false;
function renderOperations(r){
    const loaded=r.status==="loaded",op=obj(r.operations),comp=obj(r.comparison),streams=obj(r.health?.streams);
    status("opsState",r.report_stale?"Outdated check":loaded?label(op.status):r.status==="error"?"Monitor error":r.status==="unavailable"?"Unavailable":"Not configured",r.report_stale?"warn":loaded?(op.status==="blocked"?"bad":op.status==="degraded"?"warn":""):"");
    text("opsContext",loaded?"Saved check · "+stamp(r.checked_at)+(r.snapshot_freshness_expired?" · sample freshness expired":""):r.status==="error"?arr(r.alerts).map(a=>a.detail).join(" · "):"Configure a saved operations monitor report.");
    facts("opsFacts",loaded?[["Supervisor",label(op.supervisor_state)],["Book age at check (s)",fmt(streams.book?.age_seconds)],["Trade age at check (s)",fmt(streams.trade?.age_seconds)],["Recent resets",fmt(r.health?.recent_resets,0)],["Clean session prefix",fmt(r.closed_session_count,0)+" / "+fmt(r.sessions_total,0)],["Comparison",label(comp.status)],["Provisional closed trades",fmt(op.provisional_metrics?.closed_trades,0)]]:[]);
    el("opsDetails").hidden=!loaded;
    rows("opsAlerts",arr(r.alerts).map(a=>[label(a.code),label(a.severity),a.detail]),"No alerts at saved check");
    rows("opsComparison",loaded?[["Closed positions",fmt(comp.offline?.closed_trades,0),fmt(comp.forward?.closed_trades,0),"—"],["Mean net points",fmt(comp.offline?.mean_net_points),fmt(comp.forward?.mean_net_points),fmt(comp.changes?.mean_net_points)],["Final target rate",pct(comp.offline?.target_rate),pct(comp.forward?.target_rate),finite(comp.changes?.target_rate)?fmt(comp.changes.target_rate*100)+" pp":"—"]]:[]);
    rows("opsChecklist",arr(r.checklist).map(c=>[c.item,label(c.status)]));
}
async function refreshOperations(){
    if(operationsBusy)return;operationsBusy=true;
    try{renderOperations(await get("/operations"))}catch{renderOperations({status:"unavailable"})}
    finally{operationsBusy=false}
}
let reportBusy=false;
async function refreshResearch(){
    if(reportBusy)return;reportBusy=true;el("reloadReports").disabled=true;
    try{renderResearch(await get("/research"))}catch{renderResearch({reports:{}});text("reportStatus","Research API unavailable. No offline results displayed.")}
    finally{reportBusy=false;el("reloadReports").disabled=false}
}
let productionBusy=false;
function renderProduction(r){
    const l=obj(r.launcher),loaded=r.status==="loaded",days=arr(r.days),t=obj(r.totals);
    status("productionState",loaded?"Saved reports":label(r.status??"unavailable"));
    status("launcherState",label(l.status??"unavailable"),l.status==="running"?"good":l.status==="stale"||l.status==="configuration_mismatch"?"warn":"");
    text("launcherContext",finite(l.checked_at)?"Saved "+stamp(l.checked_at)+" · age "+fmt(l.age_seconds,0)+"s":"No verified launcher status");
    rows("productionServices",arr(l.services).map(s=>[label(s.name),label(s.state),fmt(s.launches,0),fmt(s.returncode,0)]));
    rows("productionChecklist",arr(r.checklist).map(c=>[c.item,label(c.status)]));
    const cov=(d,role)=>d.status!=="loaded"?label(d.status):!d[role]?"—":d[role].status==="invalid_observations"?"Invalid observations":pct(d[role].coverage_fraction);
    rows("productionDays",days.map(d=>[d.day,cov(d,"recording"),cov(d,"paper"),fmt(d.recording?.resets,0),fmt(d.paper?.resets,0),d.paper?fmt(d.paper.unclean_starts,0)+" / "+fmt(d.paper.unclean_ends,0):"—",d.paper?(d.paper.durable_halt?"Yes":"No"):"—"]));
    facts("productionTotals",r.totals?[["Reported / observed days",fmt(t.reported_days,0)+" / "+fmt(t.observed_days,0)],["Closed positions",fmt(t.closed_trades,0)],["Net points",fmt(t.net_points)],["Net account units",fmt(t.net_account_units)]]:[]);
    rows("productionPerformance",days.map(d=>[d.day,fmt(d.performance?.book_observations,0),fmt(d.performance?.closed_trades,0),fmt(d.performance?.net_points),fmt(d.performance?.net_account_units),label(d.forward_status??d.status)]));
}
function renderObservability(r){
    const a=arr(r.incidents),j=obj(r.journals),v=obj(r.volumes),h=obj(r.host);
    const mb=n=>finite(n)?fmt(n/1048576,2):"—",gb=n=>finite(n)?fmt(n/1073741824,2):"—";
    status("incidentState",label(r.status??"unavailable"),r.status==="healthy"?"good":r.status==="not_run"?"":"warn");
    text("incidentContext",finite(r.checked_at)?"Sampled "+istStamp(r.checked_at)+" IST · "+label(r.status):"No current observer report.");
    facts("incidentFacts",[["Open incidents",fmt(a.filter(x=>x.state==="open").length,0)],
        ["Critical open",fmt(a.filter(x=>x.state==="open"&&x.severity==="critical").length,0)],
        ["Work volume free (GiB)",gb(v.work?.free_bytes)]]);
    rows("incidentRows",a.map(x=>[label(x.key),label(x.severity),label(x.state),istStamp(x.opened_at)+" / "+istStamp(x.last_seen_at),x.detail+" · "+x.recommendation]));
    rows("incidentResets",Object.entries(j).flatMap(([role,x])=>arr(x.recent_resets).map(e=>[label(role),istStamp(e.reset_at),label(e.reason),istStamp(e.first_valid_book_at),fmt(e.bracketed_gap_seconds,2)])));
    facts("incidentHost",[["Host load average (1 min)",fmt(h.load_average_1m,2)],["Available RAM (GiB)",gb(h.available_memory_bytes)],["Total RAM (GiB)",gb(h.total_memory_bytes)]]);
    rows("incidentStorage",Object.entries(j).map(([role,x])=>[label(role),mb(x.logical_bytes),mb(x.wal_bytes),mb(x.logical_bytes_change),fmt(x.growth_sample_seconds,0),gb(v[role]?.free_bytes)]));
    rows("incidentDays",arr(r.days).map(d=>[d.day,fmt(d.total_checks,0),fmt(d.health_score,1)+"%",fmt(d.unknown_checks,0),
        Object.entries(obj(d.services)).map(([k,s])=>label(k)+": "+s.running+"/"+(s.running+s.not_running+s.unknown)).join(" · ")]));
}
function renderRecovery(r,s){
    status("recoveryState",label(r.status??"unavailable"),r.status==="passed"?"good":r.status==="not_run"?"":"warn");
    facts("securityFacts",[["Dashboard authentication",label(s.authentication??"unavailable")],["Bind",label(s.bind??"unavailable")],["Remote transport verified","No"]]);
    facts("recoveryFacts",[["Last drill (IST)",istStamp(r.checked_at)],["Drill duration (s)",fmt(r.wall_seconds,2)],["Production journal changed","No"]]);
    rows("recoveryRows",Object.entries(obj(r.roles)).map(([k,x])=>[label(k),label(x.status),istStamp(x.backup_created_at),
        fmt(x.event_count,0),istStamp(x.last_observed),x.restored_copy_verified?"Yes":"No"]));
}
function renderReleaseReadiness(r){
    const c=obj(r.certificate);
    status("releaseState",label(r.status??"unavailable"),r.status==="local_recording_review_eligible"?"good":r.status==="not_configured"?"":"warn");
    facts("releaseFacts",[["Synthetic certificate",label(c.status??"not run")],
        ["Certified at (IST)",istStamp(c.checked_at)],["Fixture duration (s)",fmt(c.fixture_seconds,0)],
        ["Saved research assessment",label(r.saved_research?.status??"not evaluated")],
        ["Actual VM acceptance","Unverified"],["Paper/live authorization","Disabled"]]);
    const evidence=v=>Array.isArray(v)?(v.length?v.join(", "):"None"):v&&typeof v==="object"?Object.entries(v).map(([k,x])=>label(k)+": "+(x===null?"—":String(x))).join(" · "):String(v??"—");
    rows("releaseGates",arr(r.criteria).map(g=>[g.criterion,label(g.status),evidence(g.evidence),g.action]));
    rows("releaseStages",Object.entries(obj(c.stages)).map(([k,v])=>[label(k),label(v.status),fmt(v.elapsed_seconds,2)]));
}
async function refreshProduction(){
    if(productionBusy)return;productionBusy=true;el("reloadProduction").disabled=true;
    try{
        const [p,o,r,s,q]=await Promise.allSettled([get("/production"),get("/observability"),get("/disaster-recovery"),get("/security-status"),get("/release-readiness")]);
        renderProduction(p.status==="fulfilled"?p.value:{status:"unavailable"});
        renderObservability(o.status==="fulfilled"?o.value:{status:"unavailable"});
        renderRecovery(r.status==="fulfilled"?r.value:{status:"unavailable"},s.status==="fulfilled"?s.value:{});
        renderReleaseReadiness(q.status==="fulfilled"?q.value:{status:"unavailable"});
    }catch{renderProduction({status:"unavailable"});renderObservability({status:"unavailable"});renderRecovery({status:"unavailable"},{});renderReleaseReadiness({status:"unavailable"})}
    finally{productionBusy=false;el("reloadProduction").disabled=false}
}
const istDate=v=>new Date(v+19800000).toISOString().slice(0,10);
const istStamp=v=>finite(v)?new Date(v*1000+19800000).toISOString().replace("T"," ").slice(0,19):"—";
let signalsBusy=false;
function renderSignals(r){
    const s=obj(r.summary);
    text("signalStatus",r.date? r.date+" IST · evaluated "+stamp(r.as_of)+" · extra cost "+fmt(r.cost_points)+" pts · completeness unverified":"Signal analytics unavailable. No outcomes displayed.");
    facts("signalSummary",r.date?[["Recorded candidates",fmt(s.total,0)],["BUY / SELL",fmt(s.buys,0)+" / "+fmt(s.sells,0)],["Complete",fmt(s.complete,0)],["Target / stop / timeout",[s.targets,s.stops,s.timeouts].map(v=>fmt(v,0)).join(" / ")],["Censored / pending / invalid",[s.censored,s.pending,s.invalid].map(v=>fmt(v,0)).join(" / ")],["Observed target rate",pct(s.observed_target_rate)],["Mean gross pts",fmt(s.mean_gross_points)],["Mean net pts",fmt(s.mean_net_points)],["Mean net R",fmt(s.mean_realized_r)],["Mean MFE / MAE",fmt(s.mean_mfe)+" / "+fmt(s.mean_mae)]]:[]);
    rows("signalRows",arr(r.signals).map(a=>[istStamp(a.recorded_ts),label(a.model),a.side,label(a.context?.regime??"unknown"),a.signal_quality?.status==="scored"?fmt(a.signal_quality.score,1):"Unscored",fmt(a.entry_reference),fmt(a.stop_reference),fmt(a.target_reference),fmt(a.entry),label(a.status)+(a.reason?" · "+label(a.reason):""),fmt(a.net_points),fmt(a.mfe),fmt(a.mae),fmt(a.elapsed_seconds,1),istStamp(a.issue_ts),fmt(a.gap_seconds,2)]));
    const grouping=v=>Object.entries(obj(v)).map(([k,a])=>[label(k),fmt(a.total,0),fmt(a.complete,0),fmt(a.censored,0),pct(a.observed_target_rate),fmt(a.mean_net_points)]);
    rows("signalModels",grouping(r.models));rows("signalRegimes",grouping(r.regimes));
    facts("signalSnapshots",r.date?[["Decision snapshots",fmt(r.snapshots,0)],["With candidate",fmt(r.candidate_snapshots,0)],["Without candidate",fmt(r.rejected_snapshots,0)],["Duplicate candidate records",fmt(r.duplicate_records,0)]]:[]);
    rows("signalReasons",Object.entries(obj(r.rejection_reasons)).map(([k,n])=>[k,fmt(n,0)]));
    rows("signalReadiness",Object.entries(obj(r.readiness)).map(([k,a])=>[label(k),fmt(a.failed,0),fmt(a.checked,0)]));
}
function renderStructure(r){
    const s=obj(r.summary), outcomes=obj(s.outcomes), c=obj(r.latest_scan);
    text("structureStatus",r.date?(r.scans?"Research-only · "+r.date+" IST · "+r.version:"No discovery scans recorded for this day."):"Structure discovery unavailable.");
    facts("structureSummary",r.date?[["Closed-bar scans",fmt(r.scans,0)],["Candidates",fmt(s.total,0)],["Completed",fmt(s.complete,0)],["Target / stop / timeout",[outcomes.target??0,outcomes.stop??0,outcomes.timeout??0].map(v=>fmt(v,0)).join(" / ")],["Censored / pending / invalid",[outcomes.censored??0,outcomes.pending??0,outcomes.invalid_entry??0].map(v=>fmt(v,0)).join(" / ")],["Mean net pts",fmt(s.mean_net_points)]]:[]);
    facts("structureContext",c.trigger_ts?[["Latest closed bar",istStamp(c.trigger_ts)],["UTC session bucket",c.session_utc],["Biases",Object.entries(obj(c.biases)).map(([k,v])=>k+": "+label(v)).join(" · ")],["Active zone counts",Object.entries(obj(c.zone_counts)).map(([k,v])=>k+": "+v).join(" · ")],["Recent pool raids",fmt(arr(c.recent_raids).length,0)],["Market regime / volatility",label(c.market_context?.regime)+" / "+label(c.market_context?.volatility)],["Displayed depth",label(c.market_context?.liquidity)],["Spread ticks / class",fmt(c.market_context?.spread_ticks,2)+" / "+label(c.market_context?.spread)]]:[]);
    rows("structureRows",arr(r.signals).map(a=>[istStamp(a.recorded_ts),label(a.model),a.side,a.zone?.kind??"—",a.raid?a.raid.scope+" "+a.raid.kind:"—",fmt(a.entry_reference),fmt(a.stop_reference),fmt(a.target_reference),fmt(a.estimated_net_rr),label(a.status)+(a.reason?" · "+label(a.reason):""),fmt(a.net_points),fmt(a.mfe)+" / "+fmt(a.mae)]));
    rows("structureReasons",Object.entries(obj(r.rejection_reasons)).map(([k,n])=>[label(k),fmt(n,0)]));
}
let opportunityReport={},opportunityBusy=false;
function renderOpportunity(){
    const r=opportunityReport,p=obj(r.partitions?.[el("opportunityPartition").value]),cov=obj(r.coverage),a=obj(p.absent_at_decision);
    text("opportunityStatus",r.status==="evaluated"?r.start_date+" → "+r.end_date_exclusive+" (exclusive IST) · cutoff "+r.cutoff_date+" · "+fmt(r.cost_points)+" extra cost pts · "+fmt(p.displayed_rows,0)+" of "+fmt(p.interesting_rows,0)+" relevant rows":r.status==="no_recorded_decisions"?"No recorded decision snapshots in the review window.":"Saved opportunity review: "+label(r.status??"unavailable"));
    facts("opportunityFacts",r.status==="evaluated"?[["Decision snapshots",fmt(cov.intelligence_snapshots,0)],["Closed-bar scans",fmt(cov.closed_bar_scans,0)],["Feed resets",fmt(cov.resets??0,0)],["Original candidates",fmt(p.original?.total,0)],["Discovery candidates",fmt(p.discovery?.total,0)],["Absent at decision",fmt(a.total,0)],["Net-positive absent observations",fmt(a.profitable,0)],["Completed absent observations",fmt(a.complete,0)]]:[]);
    const grouped=o=>Object.entries(obj(o)).map(([k,m])=>[label(k),fmt(m.total,0),fmt(m.complete,0),fmt(m.profitable,0),fmt(m.losses,0),fmt(m.mean_net_points),sample(m.sample_minimum_met)]);
    rows("opportunityPolicies",grouped(p.policy_comparison));rows("opportunityComparisons",grouped(p.comparison));rows("opportunityLater",grouped(p.later_match_review));rows("opportunityReasons",grouped(p.original_rejection_reasons));
    rows("opportunityLosses",Object.entries(obj(p.loss_groups)).flatMap(([src,g])=>Object.entries(obj(g)).filter(([k])=>k!=="loss_paths").flatMap(([k,vs])=>Object.entries(obj(vs)).map(([v,m])=>[label(src),label(k),label(v),fmt(m.complete,0),fmt(m.losses,0),pct(m.loss_fraction),fmt(m.mean_net_points)]))));
    rows("opportunityRows",arr(p.rows).map(x=>[istStamp(x.recorded_ts),label(x.source),label(x.candidate?.model),x.candidate?.side,[label(x.comparison),label(x.later_match),label(x.loss_path)].filter(v=>v!=="—").join(" · "),label(x.status),fmt(x.net_points),fmt(x.mfe)+" / "+fmt(x.mae)]));
}
async function refreshOpportunity(){
    if(opportunityBusy)return;opportunityBusy=true;el("reloadOpportunity").disabled=true;
    try{opportunityReport=await get("/opportunity-review")}catch{opportunityReport={status:"unavailable"}}
    finally{renderOpportunity();opportunityBusy=false;el("reloadOpportunity").disabled=false}
}
let adaptiveBusy=false;
function renderAdaptive(r){
    const d=obj(r.development),h=obj(r.holdout),chosen=r.selected_policy,dev=obj(d[chosen]),counts=obj(r.sample_counts),plan=obj(r.plan);
    text("adaptiveStatus",r.start_date?r.start_date+" → "+r.end_date_exclusive+" (exclusive IST) · "+label(r.status)+" · retrospective research only":"Saved qualification: "+label(r.status??"unavailable"));
    facts("adaptiveFacts",r.start_date?[["Selected on development",label(chosen??"none")],["Holdout cutoff",r.cutoff_date],["Development candidates / overlap skipped",fmt(counts.development?.total_candidates,0)+" / "+fmt(counts.development?.skipped_overlap,0)],["Minimum complete / days",fmt(plan.min_complete,0)+" / "+fmt(plan.min_days,0)],["Additional stress",fmt(plan.stress_r)+"R"],["Source fingerprint",r.source_sha256?.slice(0,12)]]:[]);
    rows("adaptiveDevelopment",Object.entries(d).map(([k,m])=>[label(k),fmt(m.complete,0)+" / "+fmt(m.selected_complete,0),pct(m.retention),fmt(m.selected_mean_r,3),fmt(m.paired_mean_delta_r,3),fmt(m.paired_stressed_delta_r,3),Object.values(obj(m.gates)).filter(Boolean).length+" / "+Object.keys(obj(m.gates)).length]));
    facts("adaptiveHoldout",h.policy?[["Rule",label(h.policy)],["Completed / selected",fmt(h.complete,0)+" / "+fmt(h.selected_complete,0)],["Unresolved",pct(h.unresolved_fraction)],["Paired improvement",fmt(h.paired_mean_delta_r,3)+"R"],["Stressed improvement",fmt(h.paired_stressed_delta_r,3)+"R"],["Baseline / selected drawdown",fmt(h.baseline_drawdown_r,3)+" / "+fmt(h.selected_drawdown_r,3)+"R"],["Decision",h.passes?"Prospective shadow review only":"Rejected"]]:[["Decision","No holdout rule evaluated"]]);
    rows("adaptiveGates",Object.keys(obj(dev.gates)).map(k=>[label(k),sample(dev.gates[k]),h.policy?sample(h.gates?.[k]):"Not evaluated"]));
    rows("adaptiveDays",Object.entries(obj(h.daily)).map(([day,v])=>[day,fmt(v.complete,0),fmt(v.delta_r,3),fmt(v.stressed_delta_r,3)]));
}
async function refreshAdaptive(){
    if(adaptiveBusy)return;adaptiveBusy=true;el("reloadAdaptive").disabled=true;
    try{renderAdaptive(await get("/adaptive-qualification"))}catch{renderAdaptive({status:"unavailable"})}
    finally{adaptiveBusy=false;el("reloadAdaptive").disabled=false}
}
let improvementBusy=false;
function renderImprovement(r){
    const q=obj(r.proposal),f=obj(r.forward),folds=arr(f.folds);
    text("improvementStatus","Development: "+label(q.status??r.status??"missing")+" · forward: "+label(f.status??"not started"));
    facts("improvementFacts",q.start_date?[["Fixed development IST",q.start_date+" → "+q.end_date_exclusive],["Selected hypothesis",label(q.selected_policy??"none")],["Baseline observations",fmt(q.sample_count,0)],["Development scan coverage",arr(q.scan_fractions).map(pct).join(" / ")],["Forward hypothesis",label(f.selected_policy??"not started")],["Midpoint purges",fmt(f.midpoint_purged,0)],["Pending",fmt(f.pending,0)],["Authorization","Research only"]]:[]);
    rows("improvementHypotheses",Object.entries(obj(q.comparisons)).map(([k,m])=>[label(k),fmt(m.excluded_complete,0),fmt(m.excluded_mean_r,3),fmt(m.excluded_negative,0)+" / "+fmt(m.excluded_positive,0),fmt(m.selected_complete,0),fmt(m.paired_stressed_delta_r,3),pct(m.known_fraction),sample(m.passes)]));
    rows("improvementFolds",folds.map(x=>{const m=obj(x.metrics);return [istStamp(x.start)+" → "+istStamp(x.end),fmt(m.complete,0)+" / "+fmt(m.selected_complete,0)+" / "+fmt(m.excluded_complete,0),fmt(m.excluded_mean_r,3),fmt(m.paired_stressed_delta_r,3),pct(x.scan_fraction),sample(x.passes)+(f.finalized?"":" (provisional)")]}));
    const a=obj(folds[0]?.metrics?.gates),b=obj(folds[1]?.metrics?.gates);
    rows("improvementGates",[...new Set([...Object.keys(a),...Object.keys(b)])].map(k=>[label(k),k in a?sample(a[k]):"Not evaluated",k in b?sample(b[k]):"Not evaluated"]));
}
async function refreshImprovement(){
    if(improvementBusy)return;improvementBusy=true;el("reloadImprovementResearch").disabled=true;
    try{renderImprovement(await get("/improvement-research"))}catch{renderImprovement({status:"unavailable"})}
    finally{improvementBusy=false;el("reloadImprovementResearch").disabled=false}
}
let tradePostmortemBusy=false;
function renderTradePostmortem(r){
    const sources=obj(r.sources),entries=Object.entries(sources);
    text("tradePostmortemStatus",label(r.status??"unavailable")+(r.date?" · completed IST day "+r.date:"")+" · hypothetical / paper only");
    facts("tradePostmortemFacts",r.date?[["Seven-day window",istStamp(r.start)+" → "+istStamp(r.end)],["Paper configured",r.paper_configured?"Yes":"No"],["Ledger integrity",sources.paper?.ledger_integrity_verified===true?"Reconciled":sources.paper?"Not verified":"Not configured"],["Unlinked paper entries",fmt(sources.paper?.unlinked_paper_entries,0)],["Alerts",arr(r.alerts).map(label).join(" · ")||"None"]]:[]);
    rows("tradePostmortemSummary",entries.flatMap(([source,s])=>["daily","weekly"].filter(k=>s[k]).map(k=>{const m=s[k];return [label(source)+" / "+label(k),fmt(m.unique_candidates,0)+" / "+fmt(m.candidates,0),fmt(m.reference_complete,0)+" / "+fmt(m.reference_positive,0),source==="paper"?fmt(m.paper_closed,0)+" / "+fmt(m.paper_positive,0):"Not applicable",fmt(m.comparable_pairs,0),fmt(m.mean_paper_minus_reference_points,3),fmt(m.mean_adverse_entry_difference_points,3)+" / "+fmt(m.mean_adverse_exit_difference_points,3)]})));
    rows("tradePostmortemReasons",entries.flatMap(([source,s])=>[...Object.entries(obj(s.weekly?.observations)),...Object.entries(obj(s.weekly?.risk_denials)).map(([k,v])=>["Risk denied: "+k,v])].map(([k,v])=>[label(source),label(k),fmt(v,0)])));
    rows("tradePostmortemGroups",entries.flatMap(([source,s])=>Object.entries(obj(s.groups)).map(([k,v])=>[label(source)+" / "+label(k),fmt(v.reference_complete,0),fmt(v.paper_closed,0),fmt(v.comparable_pairs,0),fmt(v.mean_paper_minus_reference_points,3)])));
    rows("tradePostmortemTrades",entries.flatMap(([source,s])=>arr(s.details).map(d=>[istStamp(d.observed_ts),label(source)+" / "+label(d.model)+" / "+d.side,label(d.reference?.status)+" / "+fmt(d.reference?.net_points),d.paper?label(d.paper.status)+" / "+fmt(d.paper.net_points):"Not applicable",fmt(d.paper?.entry_delay_seconds,3)+" / "+fmt(d.paper?.exit_delay_seconds,3),fmt(d.paper?.excursion?.mfe_points,3)+" / "+fmt(d.paper?.excursion?.mae_points,3),[d.reference?.reason,d.paper?.risk_reason,...arr(d.observations)].filter(Boolean).map(label).join(" · ")])));
}
async function refreshTradePostmortem(){
    if(tradePostmortemBusy)return;tradePostmortemBusy=true;el("reloadTradePostmortem").disabled=true;
    try{renderTradePostmortem(await get("/trade-postmortem"))}catch{renderTradePostmortem({status:"unavailable"})}
    finally{tradePostmortemBusy=false;el("reloadTradePostmortem").disabled=false}
}
let executionReadinessBusy=false;
function renderExecutionReadiness(r){
    const market=obj(r.market),a=obj(market.previous),b=obj(market.current),p=obj(r.performance),m=obj(p.recent),ref=obj(p.reference);
    text("executionReadinessStatus",label(r.status??"unavailable")+(r.checked_at?" · "+istStamp(r.checked_at)+" IST":"")+" · research only");
    facts("executionReadinessFacts",r.performance?[["Forward campaign",label(r.forward_status)],["Recent window IST",istStamp(p.start)+" → "+istStamp(p.end)],["Complete pairs / total",fmt(m.complete_pairs,0)+" / "+fmt(m.total,0)],["Known recorded regime",pct(p.known_regime_fraction)],["Reference / recent stressed mean R",fmt(ref.managed_stressed_mean_r,3)+" / "+fmt(m.managed_stressed_mean_r,3)],["Reference / recent exit delay (s)",fmt(ref.mean_max_exit_delay_seconds,3)+" / "+fmt(m.mean_max_exit_delay_seconds,3)],["Alerts",arr(r.alerts).map(label).join(" · ")||"None"],["Execution authorization","None"]]:[["Alerts",arr(r.alerts).map(label).join(" · ")||"None"]]);
    const keys=[["Valid / recorded books",x=>fmt(x.valid_books,0)+" / "+fmt(x.books,0)],["Valid fraction",x=>pct(x.valid_fraction)],["Full two-sided displayed depth",x=>pct(x.two_sided_full_fraction)],["Maximum coverage gap (s)",x=>fmt(x.max_gap_seconds,3)],["Median spread (ticks)",x=>fmt(x.median_spread_ticks,2)],["P95 source age (s)",x=>fmt(x.p95_source_age_seconds,3)],["P95 snapshot slippage (ticks)",x=>fmt(x.p95_two_sided_slippage_ticks,2)],["Invalid events",x=>Object.entries(obj(x.invalid)).map(([k,v])=>label(k)+": "+v).join(" · ")||"None"]];
    rows("executionReadinessMarket",r.market?keys.map(([k,f])=>[k,f(a),f(b)]):[]);
    rows("executionReadinessRegimes",Object.entries(obj(p.regimes)).map(([k,x])=>[label(k),fmt(x.complete_pairs,0)+" / "+fmt(x.total,0),pct(x.full_entry_fraction),fmt(x.managed_stressed_mean_r,3),fmt(x.stressed_delta_r,3),fmt(x.unresolved_exposure,0)]));
    rows("executionReadinessGates",Object.entries(obj(r.gates)).map(([k,v])=>[label(k),v===null?"Not evaluated":sample(v)]));
    rows("executionReadinessTrades",arr(p.diagnostics).map(d=>[istStamp(d.observed_ts),label(d.model)+" / "+d.side,label(d.regime),label(d.quote_status)+" / "+label(d.managed_status),fmt(d.quote_r,3)+" / "+fmt(d.managed_r,3),fmt(d.entry_quantity)+" / "+fmt(d.requested_quantity),fmt(d.managed_remaining)+" / "+fmt(d.fixed_remaining),[d.reason,d.fixed_reason,...arr(d.observations)].filter(Boolean).map(label).join(" · ")]));
}
async function refreshExecutionReadiness(){
    if(executionReadinessBusy)return;executionReadinessBusy=true;el("reloadExecutionReadiness").disabled=true;
    try{renderExecutionReadiness(await get("/execution-readiness"))}catch{renderExecutionReadiness({status:"unavailable"})}
    finally{executionReadinessBusy=false;el("reloadExecutionReadiness").disabled=false}
}
let depthBusy=false;
function renderDepth(r){
    const q=obj(r.review),f=obj(r.forward),a=obj(q.metrics),b=obj(f.metrics),p=obj(q.execution_plan);
    text("depthStatus","Review: "+label(q.status??r.status??"missing")+" · forward: "+label(f.status??"not started"));
    facts("depthFacts",q.position_campaign_id?[["Locked rule",label(q.selected_policy)],["Modeled quantity / step",fmt(p.quantity)+" / "+fmt(p.quantity_step)],["Taker / stress rate",pct(p.taker_rate)+" / "+pct(p.stress_taker_rate)],["Entry / exit latency (s)",fmt(p.entry_latency_seconds)+" / "+fmt(p.exit_latency_seconds)],["Extra round-trip cost (pts)",fmt(p.additional_cost_points)]]:[]);
    const metrics=[["Complete pairs","complete_pairs"],["Full entry fraction","full_entry_fraction",pct],["Partial entries","partial_entries"],["Entry rejections","entry_rejections"],["Managed unresolved exposure","unresolved_exposure"],["Fixed unresolved exposure","fixed_unresolved_exposure"],["Partial exit fills","exit_partial_fills"],["Quote / depth comparable pairs","quote_depth_pairs"],["Mean quote net points","mean_quote_net_points"],["Mean depth net points / requested unit","mean_depth_net_points_requested"],["Quote positive / depth nonpositive","quote_positive_depth_nonpositive"],["Quote positive / depth unresolved","quote_positive_depth_unresolved"],["Mean entry slippage (pts)","mean_entry_slippage_points"],["Mean exit slippage / requested unit","mean_exit_slippage_points_requested"],["Mean maximum exit delay (s)","mean_max_exit_delay_seconds"],["Managed stressed mean R","managed_stressed_mean_r"],["Stressed improvement R","stressed_delta_r"]];
    rows("depthMetrics",q.metrics||f.metrics?metrics.map(([name,key,formatter])=>[name,formatter?formatter(a[key]):fmt(a[key],3),formatter?formatter(b[key]):fmt(b[key],3)]):[]);
    facts("depthForward",f.campaign_id?[["Window IST",istStamp(f.start)+" → "+istStamp(f.end)],["Pending",fmt(f.pending,0)],["Scanning coverage",pct(f.scan_fraction)],["Last check IST",istStamp(f.checked_at)]]:[]);
    const g=obj(a.gates),h=f.campaign_id?{...obj(b.gates),scan_coverage:f.scan_coverage_gate}:{};
    rows("depthGates",[...new Set([...Object.keys(g),...Object.keys(h)])].map(k=>[label(k),k in g?sample(g[k]):"Not evaluated",k in h?sample(h[k])+(f.finalized?"":" (provisional)"):"Not evaluated"]));
}
async function refreshDepth(){
    if(depthBusy)return;depthBusy=true;el("reloadDepthResearch").disabled=true;
    try{renderDepth(await get("/depth-research"))}catch{renderDepth({status:"unavailable"})}
    finally{depthBusy=false;el("reloadDepthResearch").disabled=false}
}
let positionResearchBusy=false;
function renderPositionResearch(r){
    const q=obj(r.qualification),f=obj(r.forward),h=obj(q.holdout),m=obj(f.metrics);
    text("positionResearchStatus","Historical: "+label(q.status??r.status??"missing")+" · forward: "+label(f.status??"not started"));
    facts("positionResearchFacts",q.start_date?[["Historical window",q.start_date+" → "+q.end_date_exclusive],["Holdout starts",q.cutoff_date],["Selected management rule",label(q.selected_policy)],["Holdout complete pairs",fmt(h.pairs,0)],["Holdout stressed delta R",fmt(h.stressed_delta_r,3)],["Holdout gates",h.passes===undefined?"Not evaluated":sample(h.passes)]]:[]);
    rows("positionResearchRules",Object.entries(obj(q.development)).map(([k,v])=>[label(k),fmt(v.pairs,0),fmt(v.baseline_mean_r,3)+" / "+fmt(v.managed_mean_r,3),fmt(v.stressed_delta_r,3),fmt(v.baseline_mean_giveback_r,3)+" / "+fmt(v.managed_mean_giveback_r,3),fmt(v.early_exit_outperformed,0)+" / "+fmt(v.early_exit_underperformed,0),sample(v.passes)]));
    facts("positionResearchForward",f.campaign_id?[["Frozen exit rule",label(f.selected_policy)],["Window IST",istStamp(f.start)+" → "+istStamp(f.end)],["Last check IST",istStamp(f.checked_at)],["Complete pairs / pending",fmt(m.pairs,0)+" / "+fmt(f.pending,0)],["Unresolved pairs",pct(m.unresolved_fraction)],["Fixed / managed mean R",fmt(m.baseline_mean_r,3)+" / "+fmt(m.managed_mean_r,3)],["Stressed delta R",fmt(m.stressed_delta_r,3)],["Partial exits",fmt(m.partial_count,0)],["Fixed / managed giveback R",fmt(m.baseline_mean_giveback_r,3)+" / "+fmt(m.managed_mean_giveback_r,3)],["Early exit better / worse",fmt(m.early_exit_outperformed,0)+" / "+fmt(m.early_exit_underperformed,0)],["Usable scans",pct(f.scan_fraction)]]:[]);
    rows("positionResearchGates",Object.entries(f.campaign_id?{...obj(m.gates),scan_coverage:f.scan_coverage_gate}:{}).map(([k,v])=>[label(k),sample(v)+(f.finalized?"":" (provisional)")]));
}
async function refreshPositionResearch(){
    if(positionResearchBusy)return;positionResearchBusy=true;el("reloadPositionResearch").disabled=true;
    try{renderPositionResearch(await get("/position-research"))}catch{renderPositionResearch({status:"unavailable"})}
    finally{positionResearchBusy=false;el("reloadPositionResearch").disabled=false}
}
let contextBusy=false, contextGroups={};
function renderContextGroups(){
    const values=obj(contextGroups[el("contextDimension").value]);
    rows("contextGroups",Object.entries(values).map(([k,v])=>[label(k),fmt(v.complete,0)+" / "+fmt(v.total,0),fmt(v.positive,0)+" / "+fmt(v.negative,0),fmt(v.mean_net_r,3),sample(v.sample_minimum_met)]));
}
function renderContext(r){
    const q=obj(r.qualification),f=obj(r.forward),h=obj(q.holdout),m=obj(f.metrics);
    text("contextStatus","Historical: "+label(q.status??r.status??"missing")+" · forward: "+label(f.status??"not started"));
    facts("contextFacts",q.start_date?[["Historical window",q.start_date+" → "+q.end_date_exclusive],["Holdout starts",q.cutoff_date],["Selected rule",label(q.selected_policy)],["Holdout complete / selected",fmt(h.complete,0)+" / "+fmt(h.selected_complete,0)],["Holdout paired delta R",fmt(h.paired_mean_delta_r,3)],["Holdout gate",h.passes===undefined?"Not evaluated":sample(h.passes)]]:[]);
    contextGroups=obj(q.development_context);
    const sel=el("contextDimension"),previous=sel.value;
    sel.replaceChildren();
    for(const k of Object.keys(contextGroups)){
        const option=document.createElement("option");option.value=k;option.textContent=label(k.replaceAll(":"," / "));sel.append(option);
    }
    if(Object.hasOwn(contextGroups,previous))sel.value=previous;
    renderContextGroups();
    rows("contextPolicies",Object.entries(obj(q.development)).map(([k,v])=>[label(k),pct(v.known_context_fraction),fmt(v.selected_complete,0)+" / "+fmt(v.complete,0),fmt(v.paired_mean_delta_r,3),sample(v.passes)]));
    facts("contextForward",f.campaign_id?[["Frozen filter",label(f.selected_policy)],["Window IST",istStamp(f.start)+" → "+istStamp(f.end)],["Last check IST",istStamp(f.checked_at)],["Complete / selected",fmt(m.complete,0)+" / "+fmt(m.selected_complete,0)],["Versioned / known context",pct(m.versioned_context_fraction)+" / "+pct(m.known_context_fraction)],["Paired improvement R",fmt(m.paired_mean_delta_r,3)],["Stressed paired improvement R",fmt(m.paired_stressed_delta_r,3)],["Usable scans",pct(f.scan_fraction)]]:[]);
    rows("contextGates",Object.entries(f.campaign_id?{...obj(m.gates),scan_coverage:f.scan_coverage_gate}:{}).map(([k,v])=>[label(k),sample(v)+(f.finalized?"":" (provisional)")]));
}
async function refreshContext(){
    if(contextBusy)return;contextBusy=true;el("reloadContext").disabled=true;
    try{renderContext(await get("/context-research"))}catch{renderContext({status:"unavailable"})}
    finally{contextBusy=false;el("reloadContext").disabled=false}
}
let lifecycleBusy=false;
function renderLifecycle(r){
    const d=obj(r.daily),q=obj(d.qualification_review),reg=obj(d.regimes),a=obj(reg.previous),b=obj(reg.current);
    text("lifecycleStatus",label(r.status??"unavailable")+" · "+label(r.action??"no current action")+(r.checked_at?" · checked "+istStamp(r.checked_at)+" IST":""));
    facts("lifecycleFacts",r.action?[["Governance",label(r.governance_status)],["Shadow",label(r.shadow_status)],["Qualification",label(r.qualification_status)],["Context forward",label(r.context_forward_status)],["Position forward",label(r.position_forward_status)],["Depth forward",label(r.depth_forward_status)],["Improvement forward",label(r.improvement_forward_status)],["Execution readiness",label(r.execution_readiness_status)],["Effective research rule",label(r.effective_research_policy)],["Alerts",(r.alerts??[]).map(label).join(", ")||"None"]]:[["Alerts",(r.alerts??[]).map(label).join(", ")||"None"]]);
    facts("lifecycleDaily",d.day?[["Day",d.day],["Review",label(q.status)],["Context review",label(d.context_review?.status)],["Position review",label(d.position_review?.status)],["Historical window",q.start_date?q.start_date+" → "+q.end_date_exclusive:"—"],["Dominant regime shift",reg.dominant_regime_changed===true?"Observed":reg.dominant_regime_changed===false?"Not detected":"Unavailable"],["Recorded minutes / known",fmt(b.observed_minutes,0)+" / "+fmt(b.known_minutes,0)],["Daily alerts",(d.alerts??[]).map(label).join(", ")||"None"]]:[]);
    rows("lifecycleRegimes",[...new Set([...Object.keys(obj(a.counts)),...Object.keys(obj(b.counts))])].sort().map(k=>[label(k),fmt(obj(a.counts)[k]??0,0),fmt(obj(b.counts)[k]??0,0)]));
}
async function refreshLifecycle(){
    if(lifecycleBusy)return;lifecycleBusy=true;el("reloadLifecycle").disabled=true;
    try{renderLifecycle(await get("/research-lifecycle"))}catch{renderLifecycle({status:"unavailable"})}
    finally{lifecycleBusy=false;el("reloadLifecycle").disabled=false}
}
let governanceBusy=false;
function renderGovernance(r){
    const w=obj(r.monitor),m=obj(w.metrics);
    text("governanceStatus",label(r.status??"unavailable")+" · effective research rule: "+label(r.effective_research_policy??"baseline")+(r.status==="active"?(r.monitor_fresh?" · watcher current":" · watcher stale; baseline fallback"):""));
    facts("governanceFacts",r.version_id?[["Version",r.version_id],["Approved rule",label(r.approved_policy)],["Passed monitoring windows",fmt(r.passed_windows,0)],["Suspension reasons",(r.suspension_reasons??[]).map(label).join(", ")||"None"]]:[]);
    facts("governanceMetrics",w.campaign_id?[["Window start / end IST",istStamp(w.start)+" / "+istStamp(w.end)],["Last monitor IST",istStamp(w.checked_at)],["Complete / selected",fmt(m.complete,0)+" / "+fmt(m.selected_complete,0)],["Paired improvement R",fmt(m.paired_mean_delta_r,3)],["Stressed expectancy R",fmt(m.selected_stressed_mean_r,3)],["Baseline / selected drawdown R",fmt(m.baseline_drawdown_r,3)+" / "+fmt(m.selected_drawdown_r,3)],["Usable scan coverage",pct(w.scan_fraction)]]:[]);
    rows("governanceHistory",(r.history??[]).slice().reverse().map(e=>[istStamp(e.ts),label(e.kind),(e.version_id??"").slice(0,12),e.reason||(e.reasons??[]).map(label).join(", ")||"—"]));
}
async function refreshGovernance(){
    if(governanceBusy)return;governanceBusy=true;el("reloadGovernance").disabled=true;
    try{renderGovernance(await get("/strategy-governance"))}catch{renderGovernance({status:"unavailable"})}
    finally{governanceBusy=false;el("reloadGovernance").disabled=false}
}
let adaptiveShadowBusy=false;
function renderAdaptiveShadow(r){
    const m=obj(r.metrics),n=obj(r.counts),o=obj(r.outcomes);
    text("adaptiveShadowStatus",r.campaign_id?label(r.status)+" · "+(r.finalized?"Final research result":"Provisional until campaign ends")+" · checked "+istStamp(r.checked_at)+" IST":"Saved shadow campaign: "+label(r.status??"unavailable"));
    el("adaptiveShadowProgress").value=finite(r.progress_fraction)?r.progress_fraction:0;
    facts("adaptiveShadowFacts",r.campaign_id?[["Frozen rule",label(r.policy)],["Start IST",istStamp(r.start)],["End IST",istStamp(r.end)],["Source checkpoint",fmt(r.start_seq,0)+" → "+fmt(r.cursor,0)],["Scans / expected minutes",fmt(r.scan_count,0)+" / "+fmt(r.expected_scan_minutes,0)],["Usable scans / fraction",fmt(r.eligible_scan_count,0)+" / "+pct(r.scan_fraction)],["Candidates / overlap / purged",[n.total_candidates,n.skipped_overlap,n.purged].map(v=>fmt(v,0)).join(" / ")],["Resets",fmt(n.resets,0)],["Campaign",r.campaign_id.slice(0,12)]]:[]);
    facts("adaptiveShadowMetrics",r.campaign_id?[["Completed / selected",fmt(m.complete,0)+" / "+fmt(m.selected_complete,0)],["Target / stop / timeout",[o.target??0,o.stop??0,o.timeout??0].map(v=>fmt(v,0)).join(" / ")],["Pending / censored / invalid",[o.pending??0,o.censored??0,o.invalid_entry??0].map(v=>fmt(v,0)).join(" / ")],["Retention",pct(m.retention)],["Paired improvement R",fmt(m.paired_mean_delta_r,3)],["Stressed improvement R",fmt(m.paired_stressed_delta_r,3)],["Baseline / selected drawdown R",fmt(m.baseline_drawdown_r,3)+" / "+fmt(m.selected_drawdown_r,3)]]:[]);
    const gates=r.campaign_id?{...obj(m.gates),usable_scan_fraction:r.scan_coverage_gate}:{};
    rows("adaptiveShadowGates",Object.entries(gates).map(([k,v])=>[label(k),sample(v)+(r.finalized?"":" (provisional)")]));
    rows("adaptiveShadowDays",Object.entries(obj(m.daily)).map(([day,v])=>[day,fmt(v.complete,0),fmt(v.delta_r,3),fmt(v.stressed_delta_r,3)]));
}
async function refreshAdaptiveShadow(){
    if(adaptiveShadowBusy)return;adaptiveShadowBusy=true;el("reloadAdaptiveShadow").disabled=true;
    try{renderAdaptiveShadow(await get("/adaptive-shadow"))}catch{renderAdaptiveShadow({status:"unavailable"})}
    finally{adaptiveShadowBusy=false;el("reloadAdaptiveShadow").disabled=false}
}
async function refreshSignals(){
    if(signalsBusy)return;
    const day=el("signalDate").value,cost=el("signalCost").valueAsNumber;
    if(!day||!finite(cost)||cost<0){renderSignals({});renderStructure({});text("signalStatus","Select a valid date and non-negative cost.");return}
    signalsBusy=true;el("reloadSignals").disabled=true;
    el("signalDate").disabled=true;el("signalCost").disabled=true;
    renderSignals({});text("signalStatus","Analysing recorded observations…");
    renderStructure({});text("structureStatus","Analysing structure observations…");
    const query="date="+encodeURIComponent(day)+"&cost_points="+encodeURIComponent(cost);
    try{await Promise.all([
        get("/signal-analytics?"+query).then(renderSignals).catch(()=>renderSignals({})),
        get("/structure-discovery?"+query).then(renderStructure).catch(()=>renderStructure({}))
    ])}
    finally{signalsBusy=false;el("reloadSignals").disabled=false;el("signalDate").disabled=false;el("signalCost").disabled=false}
}
let trendsBusy=false;
function renderTrends(r){
    const s=obj(r.summary),counts=obj(r.day_status_counts),days=arr(r.days);
    text("trendStatus",r.status==="loaded"||r.status==="no_observed_reports"?
        "Saved IST reports · configured extra cost "+fmt(r.cost_points)+" pts · "+fmt(counts.loaded??0,0)+" / "+fmt(r.requested_days,0)+" observed report days":
        r.status==="not_configured"?"Configure the automation work directory and daily reporting.":"Saved report API unavailable.");
    facts("trendSummary",r.summary?[["Candidate observations",fmt(s.total,0)],["BUY / SELL",fmt(s.buys,0)+" / "+fmt(s.sells,0)],["Completed",fmt(s.complete,0)],["Target / stop / timeout",[s.targets,s.stops,s.timeouts].map(v=>fmt(v,0)).join(" / ")],["Censored",fmt(s.censored,0)],["Invalid",fmt(s.invalid,0)],["Observed target rate",pct(s.observed_target_rate)],["Mean net pts",fmt(s.mean_net_points)],["Mean realized R",fmt(s.mean_realized_r)],["Mean MFE / MAE",fmt(s.mean_mfe)+" / "+fmt(s.mean_mae)],["Decision snapshots",fmt(r.snapshots,0)],["No-candidate snapshots",fmt(r.rejected_snapshots,0)]]:[]);
    rows("trendRows",days.map(d=>{const a=d.status==="loaded"?obj(d.summary):{};return [d.day,label(d.status)+(d.status==="cost_mismatch"?" ("+fmt(d.cost_points)+" pts)":""),fmt(d.status==="loaded"?d.snapshots:null,0),fmt(a.total,0),fmt(a.complete,0),fmt(a.targets,0),fmt(a.stops,0),fmt(a.timeouts,0),fmt(a.censored,0),pct(a.observed_target_rate),fmt(a.mean_net_points)]}));
    const group=v=>Object.entries(obj(v)).map(([k,a])=>[label(k),fmt(a.complete,0),fmt(a.censored,0),pct(a.observed_target_rate),fmt(a.mean_net_points)]);
    rows("trendModels",group(r.models));rows("trendRegimes",group(r.regimes));
    rows("trendReasons",Object.entries(obj(r.rejection_reasons)).map(([k,n])=>[k,fmt(n,0)]));
    rows("trendReadiness",Object.entries(obj(r.readiness)).map(([k,a])=>[label(k),fmt(a.failed,0),fmt(a.checked,0),pct(a.checked?a.failed/a.checked:null)]));
}
async function refreshTrends(){
    if(trendsBusy)return;
    trendsBusy=true;el("trendDays").disabled=true;el("reloadTrends").disabled=true;
    try{renderTrends(await get("/signal-trends?days="+encodeURIComponent(el("trendDays").value)))}
    catch{renderTrends({status:"unavailable"})}
    finally{trendsBusy=false;el("trendDays").disabled=false;el("reloadTrends").disabled=false}
}
function selectView(view){
    const researchView=view==="research";
    el("signalsView").hidden=view!=="signals";el("marketView").hidden=view!=="market";el("researchView").hidden=!researchView;el("productionView").hidden=view!=="production";
    for(const [id,on] of [["marketTab",view==="market"],["signalsTab",view==="signals"],["researchTab",researchView],["productionTab",view==="production"]]){
        el(id).classList.toggle("active",on);el(id).setAttribute("aria-selected",String(on));
    }
    if(researchView){refreshResearch();refreshMonitor();refreshQualification();refreshStress();refreshOptimization();refreshSensitivity();refreshRegimeOpt();refreshFeasibility();refreshQualityValidation();refreshShadowFilter();refreshShadowWalk();refreshAllocation();refreshPortfolio();refreshPipeline();refreshSystemQual();refreshPaperReview();refreshPaperAcceptance();refreshForwardShadow();refreshOperations()}
    if(view==="production")refreshProduction();
    if(view==="signals"){refreshSignals();refreshTrends();refreshOpportunity();refreshAdaptive();refreshAdaptiveShadow();refreshGovernance();refreshLifecycle();refreshContext();refreshPositionResearch();refreshDepth();refreshExecutionReadiness();refreshTradePostmortem();refreshImprovement()}
}
el("signalDate").value=istDate(Date.now());
el("signalsTab").addEventListener("click",()=>selectView("signals"));
el("reloadSignals").addEventListener("click",refreshSignals);
el("reloadOpportunity").addEventListener("click",refreshOpportunity);
el("reloadAdaptive").addEventListener("click",refreshAdaptive);
el("reloadAdaptiveShadow").addEventListener("click",refreshAdaptiveShadow);
el("reloadGovernance").addEventListener("click",refreshGovernance);
el("reloadLifecycle").addEventListener("click",refreshLifecycle);
el("reloadContext").addEventListener("click",refreshContext);
el("reloadImprovementResearch").addEventListener("click",refreshImprovement);
el("reloadTradePostmortem").addEventListener("click",refreshTradePostmortem);
el("reloadExecutionReadiness").addEventListener("click",refreshExecutionReadiness);
el("reloadDepthResearch").addEventListener("click",refreshDepth);
el("reloadPositionResearch").addEventListener("click",refreshPositionResearch);
el("contextDimension").addEventListener("change",renderContextGroups);
el("opportunityPartition").addEventListener("change",renderOpportunity);
el("reloadTrends").addEventListener("click",refreshTrends);
el("trendDays").addEventListener("change",refreshTrends);
el("marketTab").addEventListener("click",()=>selectView("market"));
el("researchTab").addEventListener("click",()=>selectView("research"));
el("productionTab").addEventListener("click",()=>selectView("production"));
el("reloadProduction").addEventListener("click",refreshProduction);
el("reloadReports").addEventListener("click",()=>{refreshResearch();refreshMonitor();refreshQualification();refreshStress();refreshOptimization();refreshSensitivity();refreshRegimeOpt();refreshFeasibility();refreshQualityValidation();refreshShadowFilter();refreshShadowWalk();refreshAllocation();refreshPortfolio();refreshPipeline();refreshSystemQual();refreshPaperReview();refreshPaperAcceptance();refreshForwardShadow();refreshOperations()});
el("systemQualStage").addEventListener("change",renderSystemQualGates);
el("portfolioScenario").addEventListener("change",renderPortfolioDetails);
el("allocationFold").addEventListener("change",renderAllocationFold);
el("allocationGroup").addEventListener("change",renderAllocationGroups);
el("shadowWalkFold").addEventListener("change",renderShadowWalkDevelopment);
el("shadowWalkGroup").addEventListener("change",renderShadowWalkGroups);
el("qualityPartition").addEventListener("change",renderQualityBuckets);
el("qualityModel").addEventListener("change",renderQualityBuckets);
el("feasibilitySize").addEventListener("change",renderFeasibilityGroups);
el("feasibilityGroup").addEventListener("change",renderFeasibilityGroups);
el("regimeOptFold").addEventListener("change",renderRegimeOptFold);
el("sensitivityFold").addEventListener("change",renderSensitivityFold);
el("regimePolicy").addEventListener("change",renderRegimes);
el("regimeDimension").addEventListener("change",renderRegimes);
el("tick").addEventListener("change",refreshMarket);
refreshMarket();setInterval(refreshMarket,3000);
setInterval(()=>{if(!el("researchView").hidden){refreshMonitor();refreshSystemQual();refreshPaperReview();refreshPaperAcceptance();refreshForwardShadow();refreshOperations()}},30000);

setInterval(()=>{if(!el("productionView").hidden)refreshProduction()},15000);
setInterval(()=>{if(!el("signalsView").hidden){refreshAdaptiveShadow();refreshGovernance();refreshLifecycle();refreshContext();refreshPositionResearch();refreshDepth();refreshExecutionReadiness();refreshTradePostmortem();refreshImprovement()}},60000);
