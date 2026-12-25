"""Holdout-only first-rejection and isolated counterfactual opportunity diagnostics."""
from bisect import bisect_right
from collections import Counter
from research_policies import ABLATIONS
from walk_forward import evaluate_segments

METRICS = ("total","complete","censored","targets","stops","timeouts",
           "observed_target_rate","mean_net_points","mean_mfe","mean_mae","sample_minimum_met")


def evaluate(segments,full,settings,*,selection_settings=None):
    """Reuse the same quote replay, reset boundaries, fold purge and embargo.

    No retrospective filtering of candidates based on outcomes or later full
    acceptance. Each ablation is evaluated independently; never pool variants.
    """
    windows=[(f["holdout_start"],f["holdout_end"]) for f in full["folds"] if f["status"]=="evaluated"]
    starts=[a for a,_ in windows]
    def included(t):
        i=bisect_right(starts,t)-1
        return i>=0 and t<windows[i][1]

    reasons=Counter()
    recovered=Counter()
    rejected_recovered=Counter()
    snapshots=full_pass=checked=0
    for s in segments:
        for ob in s["rejection_observations"]:
            if not included(ob["ts"]):
                continue
            snapshots+=1
            checked+=int(ob["comparison_reached"])
            if ob["full_candidate"]:
                full_pass+=1
            else:
                reasons[ob["reason"]]+=1
                names=set(ob["recovered"])
                recovered.update(names)
                if names:
                    rejected_recovered[ob["reason"]]+=1

    policies={}
    for name,description in ABLATIONS.items():
        prepared=[dict(first_observed=s["first_observed"],last_observed=s["last_observed"],
                       candidates=s["missed_candidates"][name],quotes=s["quotes"]) for s in segments]
        evaluation=evaluate_segments(prepared,**settings)
        actual_windows=[(f["holdout_start"],f["holdout_end"]) for f in evaluation["folds"] if f["status"]=="evaluated"]
        if actual_windows!=windows:
            raise ValueError("diagnostic folds disagree with full policy")
        fold_rows=[dict(index=f["index"],candidate_count=f["holdout"]["candidate_count"],
                        purged_boundary=f["holdout"]["purged_boundary"],
                        skipped_overlap=f["holdout"]["skipped_overlap"],
                        **{k:f["holdout"]["overall"][k] for k in METRICS})
                   for f in evaluation["folds"] if f["status"]=="evaluated"]
        opportunity_reasons=Counter(c["rejection_reason"] for s in prepared for c in s["candidates"]
                                    if included(c["observed_ts"]))
        count=sum(r["candidate_count"] for r in fold_rows)
        purged=sum(r["purged_boundary"] for r in fold_rows)
        skipped=sum(r["skipped_overlap"] for r in fold_rows)
        overall={k:evaluation["out_of_sample"]["overall"][k] for k in METRICS}
        if count!=sum(opportunity_reasons.values()) or count!=purged+skipped+overall["total"]:
            raise ValueError("missed candidate counts do not reconcile")
        policies[name]=dict(description=description,recovered_snapshots=recovered[name],
                            candidate_count=count,purged_boundary=purged,skipped_overlap=skipped,
                            opportunity_reasons=dict(opportunity_reasons),overall=overall,folds=fold_rows)
    selection=selection_settings or dict(target=10.0,stop=5.0,cost_points=0.0,max_spread=1.0)
    return dict(schema_version=1,mode="holdout_rejection_diagnostics",
                evaluated_folds=len(windows),snapshots=snapshots,
                full_candidate_snapshots=full_pass,rejected_snapshots=snapshots-full_pass,
                comparison_reached_snapshots=checked,first_rejection_reasons=dict(reasons.most_common()),
                recovered_by_any_omission=dict(rejected_recovered),
                recovered_snapshot_count=sum(rejected_recovered.values()),
                policies=policies,
                candidate_policy="Replay selection settings: target "+str(selection["target"])+", stop "+str(selection["stop"])+
                    ", selection cost "+str(selection["cost_points"])+", max spread "+str(selection["max_spread"]),
                selection_settings=selection,
                outcome_cost_points=settings["cost_points"],horizon=settings["horizon"],
                max_gap=settings["max_gap"],min_samples=settings["min_samples"],
                completeness_verified=False,execution_enabled=False,live_probability=None,
                cross_policy_results_not_pooled=True)


def project(r):
    """Strict small projection for the saved research dashboard; old reports may omit it."""
    from production_status import count, finite
    if (r["schema_version"]!=1 or r["mode"]!="holdout_rejection_diagnostics" or
        r["completeness_verified"] is not False or r["execution_enabled"] is not False or
        r["live_probability"] is not None or r["cross_policy_results_not_pooled"] is not True):
        raise ValueError("invalid diagnostic contract")
    keys=("evaluated_folds","snapshots","full_candidate_snapshots","rejected_snapshots",
          "comparison_reached_snapshots","recovered_snapshot_count","min_samples")
    out={k:r[k] for k in keys}
    if any(not count(v) for v in out.values()) or not out["min_samples"]:
        raise ValueError("invalid diagnostic counts")
    if (out["snapshots"]!=out["full_candidate_snapshots"]+out["rejected_snapshots"] or
        out["comparison_reached_snapshots"]>out["snapshots"] or
        not out["recovered_snapshot_count"]<=min(out["comparison_reached_snapshots"],out["rejected_snapshots"])):
        raise ValueError("inconsistent diagnostic snapshots")
    reason_counts=r["first_rejection_reasons"]; recover=r["recovered_by_any_omission"]
    if (any(not count(v) for v in reason_counts.values()) or
        any(not count(v) or v>reason_counts.get(k,0) for k,v in recover.items()) or
        sum(reason_counts.values())!=out["rejected_snapshots"] or
        sum(recover.values())!=out["recovered_snapshot_count"]):
        raise ValueError("inconsistent rejection reason counts")
    out.update(first_rejection_reasons=reason_counts,recovered_by_any_omission=recover)
    for k in ("horizon","max_gap","outcome_cost_points"):
        if not finite(r[k]) or r[k]<0 or (k!="outcome_cost_points" and r[k]==0):
            raise ValueError("invalid settings")
        out[k]=r[k]
    if set(r["policies"])!=set(ABLATIONS):
        raise ValueError("unexpected diagnostic policies")
    selection=r["selection_settings"]
    if (set(selection)!={"target","stop","cost_points","max_spread"} or
        any(not finite(v) for v in selection.values()) or
        min(selection["target"],selection["stop"],selection["max_spread"])<=0 or selection["cost_points"]<0):
        raise ValueError("invalid diagnostic selection settings")
    out["candidate_policy"]=r["candidate_policy"]
    out["selection_settings"]=selection
    policies={}
    for name,p in r["policies"].items():
        v={k:p[k] for k in ("recovered_snapshots","candidate_count","purged_boundary","skipped_overlap")}
        if any(not count(n) for n in v.values()) or not v["candidate_count"]<=v["recovered_snapshots"]<=out["recovered_snapshot_count"]:
            raise ValueError("invalid policy counts")
        m={k:p["overall"][k] for k in METRICS}
        if (any(not count(m[k]) for k in ("total","complete","censored","targets","stops","timeouts")) or
            m["total"]!=m["complete"]+m["censored"] or m["complete"]!=m["targets"]+m["stops"]+m["timeouts"] or
            v["candidate_count"]!=v["purged_boundary"]+v["skipped_overlap"]+m["total"]):
            raise ValueError("inconsistent outcomes")
        n=m["complete"]
        if (m["observed_target_rate"]!=(m["targets"]/n if n else None) or
            m["sample_minimum_met"] is not (n>=out["min_samples"]) or
            any(not finite(m[k]) if n else m[k] is not None for k in ("mean_net_points","mean_mfe","mean_mae"))):
            raise ValueError("invalid outcome statistics")
        causes=p["opportunity_reasons"]
        if any(not count(i) or i>reason_counts.get(k,0) for k,i in causes.items()) or sum(causes.values())!=v["candidate_count"]:
            raise ValueError("inconsistent opportunity causes")
        policies[name]=dict(v,description=ABLATIONS[name],overall=m,opportunity_reasons=causes)
    return dict(out,policies=policies)
