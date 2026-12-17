"""Independent reconciliation of the figures and the evidence links shown in the decision report."""
from math import isclose

from pavement_knowledge.decision_v3 import load_catalog

from ..library_allocation import allowances
from ..portfolio_v2.knowledge import condition_sets, distress_index
from ..schemas import ProjectParameters
from . import AUDIT, REVIEW, TRACE
from .exchange import objective
from .models import choose


def close(a,b):
    return isclose(a,b,abs_tol=1e-5,rel_tol=1e-12)


def _funding(data, review):
    probe = review["funding_test"]
    if not probe or probe["status"]!="tested":
        return not probe or not probe["identified"]
    annual, final = probe["annual_spend_yuan"], review["final"]
    out = [y["year"] for cost,y in zip(annual,data["years"],strict=True) if cost>y["cap_yuan"]+.001]
    total = data["total_yuan"]
    over = total is not None and probe["spend_yuan"]>total+.001
    hold = review["hold_spending"] and probe["spend_yuan"]>review["base"]["spend_yuan"]+.001
    gap = final["shortfall_km_year"]-probe["shortfall_km_year"]
    mean = final["mean_gap_score_km_year"]-probe["mean_gap_score_km_year"]
    improved = gap>1e-7 or abs(gap)<=1e-7 and mean>1e-7
    return (close(sum(annual),probe["spend_yuan"]) and probe["exceeded_years"]==out
            and probe["exceeded_total"]==over and close(gap,probe["gap_reduction_km_year"])
            and close(mean,probe["mean_reduction_score_km_year"])
            and probe["exceeded_hold"]==hold and probe["identified"]==bool(improved and (out or over or hold)))


def _recovery(receipt, policy, review, caps):
    probe = review.get("recovery_test")
    if not probe:
        return True
    tid = probe["treatment_id"]
    local = policy.effects.get(tid)
    reference = load_catalog()["treatments"].get(tid,{})
    fixed, proposed = probe["fixed_original"], probe["fixed_proposed"]
    if (tid in policy.scenarios or local and "pci" in local.recovery
            or not reference.get("recovery_ci") or probe["source"] != reference["recovery_source"]
            or probe["configured"] != reference["recovery"]["pci"] or probe["lower"] != reference["recovery_ci"][0]
            or probe["source"] not in receipt.evidence_refs or not 0<=probe["lower"]<probe["configured"]<=1
            or not 0<=probe["original_count"]<=review["base"]["funded_units"]
            or not 0<probe["proposed_count"]<=review["final"]["funded_units"]
            or not 0<probe["extra"]==probe["proposed_count"]-probe["original_count"]<=review["changes"]["total"]
            or not close(proposed["score_km_year"]-fixed["score_km_year"],probe["fixed_gain"])):
        return False
    for low, current in ((fixed,review["base"]),(proposed,review["final"])):
        if (not 0<=low["score_km_year"]<=current["score_km_year"]+1e-5
                or low["shortfall_km_year"]+1e-5<current["shortfall_km_year"]
                or low["mean_gap_score_km_year"]+1e-5<current["mean_gap_score_km_year"]):
            return False
    trial = probe["reselection"]
    if not trial:
        return bool(probe.get("issue"))
    limit = review["base"]["spend_yuan"] if review["hold_spending"] else review["budget_yuan"]
    return (0<=trial["count"]<=trial["funded_units"] and 0<=trial["spend_yuan"]<=limit
            and close(sum(trial["annual_spend_yuan"]),trial["spend_yuan"])
            and all(0<=cost<=cap+.001 for cost,cap in zip(trial["annual_spend_yuan"],caps,strict=True))
            and (policy.carbon_cap_t is None or trial["carbon_t"]<=policy.carbon_cap_t+1e-7))


def valid(receipt, prior):
    d, args = receipt.result, receipt.params
    if receipt.tool_name == AUDIT:
        model, reason = choose(d["windows"],d["configured"],args["decay_model"])
        latest = d["windows"][-1]["comparison"] if d["windows"] else []
        origins = [w["origin"] for w in d["windows"]]
        return (model == d["selected"] and reason == d["reason"] and d["route_id"] == args["route_id"]
                and d["configured"]==receipt.uncertainty["project_parameters"]["planning"]["decay_model"]
                and d["pinned"] == args["decay_model"] and origins==sorted(set(origins))
                and d["lowest_mae"]==min(latest,key=lambda x:x["mae"],default=None)
                and d["lowest_rmse"]==min(latest,key=lambda x:x["rmse"],default=None)
                and d["latest_count"]==(latest[0]["count"] if latest else 0)
                and all(w["origin"]+1==w["target_year"] and len({r["count"] for r in w["comparison"]}) <= 1
                        for w in d["windows"]))
    if receipt.tool_name == TRACE:
        review = next((r.result for r in prior if r.tool_name == REVIEW), None)
        sources = {rule["source"] for item in d["methods"] for rule in item["rules"]}
        conditions = [row for row in condition_sets() if row["id"] in d["investigation_ids"]]
        if conditions!=d["survey_options"] or any(x["locator"] not in receipt.evidence_refs for x in conditions):
            return False
        symptoms = {x["name"]:x["distress_id"] for x in d["recorded_distress"]}
        for row in d["possible_causes"]:
            cause = {k:v for k,v in row.items() if k!="symptoms"}
            if row["locator"] not in receipt.evidence_refs or not row["symptoms"] or any(
                    cause not in distress_index().get(symptoms[s],{}).get("causes",[]) for s in row["symptoms"]):
                return False
        return (d["segment_id"] == args["segment_id"] and d["year"] == args["evaluation_year"]
                and d["treatment_id"] == args["treatment_id"]
                and len(sources)==d["verified_rules"] and sources.issubset(receipt.evidence_refs)
                and (not d["treatment_id"] or any(m["id"]==d["treatment_id"] and m["state"]=="待补参数" for m in d["methods"]))
                and review is not None and review["horizon"] == args["library_years"]
                and all(d[k]==review[k]==args[k] for k in ("metric","decay_model"))
                and any(r["sample"]["segment_id"] == d["segment_id"]
                        and r["sample"]["source_locator"] == d["source_locator"]
                        and r["sample"]["comparison_year"] == d["year"]
                        and {(x["name"],x["quantity"],x["unit"]) for x in r["sample"]["distress_quantities"]}
                            == {(x["name"],x["quantity"],x["unit"]) for x in d["recorded_distress"]}
                        and r.get("treatment_id") == d["treatment_id"]
                        for r in review["decision_review"]["requests"]))
    audit = next((r.result for r in prior if r.tool_name == AUDIT), None)
    review = d["decision_review"]
    params = ProjectParameters.model_validate(receipt.uncertainty["project_parameters"])
    if args["investment_yuan"] is not None:
        if args["library_years"]==1:
            params.budget_yuan = args["investment_yuan"]
        else:
            params.planning.total_yuan = args["investment_yuan"]
    total, caps = allowances(params,d["horizon"])
    if (d["project_id"] != receipt.project_id or d["data_version"] != receipt.input_data_version
            or d["parameter_version"] != receipt.applicable_scope["parameter_version"]
            or d["horizon"] != args["library_years"] or d["route_id"] != args["route_id"]
            or total != d["total_yuan"] or caps != [y["cap_yuan"] for y in d["years"]]
            or any(d[k]!=getattr(params.planning,k) for k in ("retention_percent","enforce_targets","carbon_cap_t"))
            or any(d[k]!=(args[k] or getattr(params.planning,k)) for k in ("strategy","metric","decay_model"))
            or any(args[k] is not None and d[k] != args[k] for k in ("decay_model","strategy","metric","investment_yuan"))
            or review["priority"] != args["priority"] or review["hold_spending"] != args["hold_spending"]
            or audit and (audit["selected"] != d["decay_model"] or audit["route_id"] != d["route_id"])
            or d["demand_count"] != sum(d["counts"].values()) or d["pending_count"] != d["counts"].get("待核",0)):
        return False
    for task in review["requests"]:
        bound = task["at_stake_km_year"]
        if (not 0<task["units"]<=d["pending_count"] or not 0<task["route_units"]<=task["units"]
                or bound is not None and (bound<0 or bound>task["length_m"]*d["horizon"]/1000+1e-6)):
            return False
    if not d["selected_available"]:
        return review["final"] is None and d["scheduled_sections"] == 0 and not review["steps"]
    final, base = review["final"], review["base"]
    accepted = [s for s in review["steps"] if s["accepted"]]
    if len(accepted) != review["accepted"] or not review["steps"]:
        return False
    if not _funding(d,review) or not _recovery(receipt,params.planning,review,caps):
        return False
    for metrics in (base,final):
        if metrics["pv_yuan"] and not close(metrics["score_km_year"]*10000/metrics["pv_yuan"],metrics["improvement_per_wan"]):
            return False
    changes = review["changes"]
    if (changes["total"]!=sum(changes[k] for k in ("added","removed","revised"))
            or base["funded_units"]+changes["added"]-changes["removed"]!=final["funded_units"]):
        return False
    for change in changes["examples"]:
        example = change["sample"]
        for key,year in (("original","original_year"),("proposed","year")):
            option = example[key]
            if option is None:
                if change[year] is not None:
                    return False
                continue
            rate = option["unit_price"] + option["ancillary"] + option["preparation"]
            if (option["year"]!=change[year] or option["cost_basis"]!=params.planning.cost_basis
                    or round(rate*example["area_m2"],2) != option["estimate_yuan"]
                    or any(option[k] not in receipt.evidence_refs for k in ("unit_price_source","life_source","recovery_source"))):
                return False
            t = option["year"]-d["origin"]-1
            for path,ref in (("pci_path","pci_path"),("score_path","baseline_path")):
                if (not 0<=t<d["horizon"] or len(option[path])!=d["horizon"]
                        or any(not close(v,b) if i<t else v+1e-6<b or v>100+1e-6
                               for i,(v,b) in enumerate(zip(option[path],example[ref],strict=True)))):
                    return False
            pci = example["pci_path"]
            lift = (100.-pci[t])*option["recovery_pci"]
            if any(not close(value,min(100.,pci[i]+lift*max(0.,1.-(i-t)/option["life_years"])))
                   for i,value in enumerate(option["pci_path"][t:],t)):
                return False
    if review["priority"]=="network":
        incumbent = base
        for step in accepted:
            if objective(d["strategy"],step) >= objective(d["strategy"],incumbent):
                return False
            incumbent = step
    last = accepted[-1] if accepted else review["steps"][0]
    for k in ("spend_yuan","pv_yuan","shortfall_km_year","mean_gap_score_km_year","score_km_year"):
        if (not close(review["steps"][0][k],base[k]) or not close(last[k],final[k])
                or not close(final[k]-base[k], review["delta"][k])):
            return False
    if (d["scheduled_sections"] != final["sections"] or d["counts"].get("拟安排",0) != final["funded_units"]
            or d["spend_yuan"] != final["spend_yuan"] or review["budget_yuan"] is None
            or not close(review["remaining_yuan"],review["budget_yuan"]-d["spend_yuan"])
            or review["remaining_yuan"] < 0 or review["hold_spending"] and final["spend_yuan"] > base["spend_yuan"]
            or d["carbon_cap_t"] is not None and (final["carbon_t"] is None or final["carbon_t"] > d["carbon_cap_t"]+1e-7)):
        return False
    years = d["years"]
    if (len(years) != d["horizon"] or any(y["spend_yuan"] > y["cap_yuan"]+.001 for y in years)
            or not close(review["budget_yuan"],min(total,sum(caps)) if total is not None else sum(caps))
            or len(base["annual_spend_yuan"]) != len(years)
            or any(c<0 or c>y["cap_yuan"]+.001 for c,y in zip(base["annual_spend_yuan"],years))
            or not close(sum(base["annual_spend_yuan"]),base["spend_yuan"])
            or final["annual_spend_yuan"] != [y["spend_yuan"] for y in years]
            or not close(sum(final["annual_spend_yuan"]),d["spend_yuan"])
            or sum(y["sections"] for y in years) != final["sections"]):
        return False
    bound = review["envelope"]
    for metrics, field in ((base,"original_passed_m"), (final,"passed_m")):
        if (any(not 0 <= row[field] <= row["evaluated_m"]+1e-6 for row in d["targets"])
                or not close(sum(row[field] for row in d["targets"])/1000,metrics["passed_km_year"])):
            return False
        gap = sum(max(0., row["evaluated_m"]*row["target_percent"]/100-row[field])
                  for row in d["targets"] if row["target_percent"] is not None)/1000
        if not close(gap,metrics["shortfall_km_year"]):
            return False
    if not close(final["passed_km_year"]-base["passed_km_year"],review["delta"]["passed_km_year"]):
        return False
    if bound["groups"]:
        minimum = sum(max(0., r["baseline_gap_km"]-r["potential_km"]) for r in bound["groups"])
        if not close(minimum,bound["min_gap_km_year"]) or minimum > final["shortfall_km_year"]+1e-6:
            return False
    if not bound["unassessed"]:
        mean = sum(max(0.,(r["target_mean"] or 0)-r["mean"])*r["evaluated_m"] for r in d["targets"])/1000
        if not close(mean,final["mean_gap_score_km_year"]):
            return False
    return True
