"""Re-run regional Agent decisions on temporary project copies, without network access or plan publication."""
import argparse
from collections import Counter, defaultdict
from contextlib import closing
from hashlib import sha256
from io import StringIO
import csv
import json
import math
import os
from pathlib import Path
import shutil
from tempfile import TemporaryDirectory

if __name__ == "__main__":
    os.environ.setdefault("VECLIB_MAXIMUM_THREADS","1")

from pavement_knowledge.agent_v5.decision_loop_v1 import AUDIT, REVIEW, TRACE
from pavement_knowledge.agent_v5.decision_loop_v1.goal import Goal
from pavement_knowledge.agent_v5.decision_loop_v1.runtime import Run, active
from pavement_knowledge.agent_v5.library_store import Libraries, export
from pavement_knowledge.agent_v5.orchestrator_v5 import AgentV5
from pavement_knowledge.agent_v5.regional_library import build
from pavement_knowledge.agent_v5.workspace_manager import WorkspaceManager


def reconcile(summary, rows):
    """Use delivered unit rows to verify the schedule independently of the search state."""
    review = summary["decision_review"]
    by_year, by_section = defaultdict(list), defaultdict(list)
    assert len(rows)==summary["demand_count"]==len({r["segment_id"] for r in rows})
    assert Counter(r["status"] for r in rows)==summary["counts"]
    for r in rows:
        if r["status"] != "拟安排":
            assert r["allocated_yuan"] is None
            continue
        assert r["source_locator"] and r["price_source"] and r["life_source"] and r["recovery_source"]
        assert len({o["family"] for o in r["options"]})>=2 and {o["year"] for o in r["options"]}=={r["year"]}
        picked = next(o for o in r["options"] if o["id"]==r["method_id"])
        assert r["estimate_yuan"] == picked["estimate_yuan"] and r["price_source"]==picked["unit_price_source"]
        assert all(math.isclose(x,y,abs_tol=1e-8) for x,y in zip(r["plan_path"],picked["score_path"],strict=True))
        by_year[r["year"]].append(r)
        by_section[r["section"]].append(r)
    assert len(by_section)==summary["scheduled_sections"]
    for section in by_section.values():
        section.sort(key=lambda r:r["start_m"])
        first, last = section[0],section[-1]
        for key in ("year","route_id","direction_key","lane_code","method_id","highway_grade","structure_category","estimate_level"):
            assert len({r[key] for r in section})==1
        assert all(abs(a["end_m"]-b["start_m"])<=1e-6 for a,b in zip(section,section[1:]))
        spec = summary["method_evidence"][first["method_id"]]["scenario"]
        assert last["end_m"]-first["start_m"]>=spec["min_length_m"]-1e-6
        assert sum(round(r["setup_yuan"]*100) for r in section)==round(100*spec["setup_yuan"])
    total = 0
    for year in summary["years"]:
        items = by_year[year["year"]]
        cents = sum(round(100*r["allocated_yuan"]) for r in items)
        assert len(items)==year["funded_units"] and len({r["section"] for r in items})==year["sections"]
        assert cents==round(year["spend_yuan"]*100)
        assert year["cap_yuan"] is None or cents<=round(year["cap_yuan"]*100)
        total += cents
    assert total==round(summary["spend_yuan"]*100)
    assert summary["total_yuan"] is None or total<=round(summary["total_yuan"]*100)
    if not review["final"]:
        assert not by_section
        return
    scores = [x for x in summary["assessments"] if x["target_percent"] is not None and x["evaluated_m"]]
    gap = sum(max(0,x["target_percent"]*x["evaluated_m"]/100-x["passed_m"]) for x in scores)/1000
    mean = sum(max(0,(x["target_mean"] or 0)-x["mean"])*x["evaluated_m"] for x in scores)/1000
    if not review["envelope"]["unassessed"]:
        assert abs(gap-review["final"]["shortfall_km_year"])<1e-5
        assert abs(mean-review["final"]["mean_gap_score_km_year"])<1e-5
    assert gap+1e-6 >= (review["envelope"]["min_gap_km_year"] or 0.)
    assert review["changes"]["total"] == sum(
        r["decision_change"] in ("补入计划","转入储备","调整年度或工法") for r in rows)


def verify(agent, project):
    meta = agent.manager.get_project(project)
    sid = agent.create_session(project)
    libraries = Libraries(agent.manager)
    goal = Goal(metric=meta.parameters.planning.metric,strategy=meta.parameters.planning.strategy)
    saved_count = 0
    def compute(goal):
        run = Run()
        token = active.set(run)
        try:
            turn = agent.chat(goal.describe(),session_id=sid,review_goal=goal,expected_version=meta.parameter_version,
                              decision_mode="decision_loop_v1")
        finally:
            active.reset(token)
        assert turn.verification.ok and not turn.llm_usage and not turn.plan_events and not turn.execution_issues
        assert len(libraries.index(project)) == saved_count
        receipt = next(r for r in turn.receipts if r.tool_name==REVIEW)
        summary, rows = run.preview
        assert receipt.result["selection_digest"]==summary["selection_digest"]
        reconcile(summary, rows)
        return turn,summary,rows

    turn,summary,rows = compute(goal)
    a = next((r.result for r in turn.receipts if r.tool_name==AUDIT),{})
    traces = [r.result for r in turn.receipts if r.tool_name==TRACE]
    r = summary["decision_review"]
    assert len(traces)==len({tr["segment_id"] for tr in traces})
    sources, conditional, causes = set(), set(), set()
    by_unit = {x["segment_id"]:x for x in rows}
    for trace in traces:
        sample = by_unit[trace["segment_id"]]
        assert sample["status"]=="待核" and sample["source_locator"]==trace["source_locator"]
        assert trace["metric"]==summary["metric"] and trace["decay_model"]==summary["decay_model"]
        assert any(x["sample"]["segment_id"]==trace["segment_id"] and x["sample"]["source_locator"]==trace["source_locator"]
                   and x["sample"]["comparison_year"]==trace["year"]
                   and x.get("treatment_id")==trace["treatment_id"] for x in r["requests"])
        anchors = {reference["source"] for item in trace["methods"] for reference in item["rules"]}
        assert len(anchors)==trace["verified_rules"]
        sources.update(anchors)
        assert {row["id"] for row in trace["survey_options"]}==set(trace["investigation_ids"])
        assert {(x["name"],x["quantity"],x["unit"]) for x in sample["distress_quantities"]}=={
            (x["name"],x["quantity"],x["unit"]) for x in trace["recorded_distress"]}
        conditional.update(item["locator"] for item in trace["survey_options"])
        causes.update(item["locator"] for item in trace["possible_causes"])
    del by_unit
    if a:
        assert summary["decay_model"]==a["selected"]
    for prompt in ("先补什么？","为什么这样调整？","加钱有用吗？","为什么选这个模型？","本轮 Agent 做了什么？",
                   "达标里程增加了吗？","如果效果不及预期呢？"):
        answer = agent.chat(prompt,session_id=sid)
        assert answer.verification.ok and not answer.llm_usage and not answer.tool_calls, (prompt,answer.verification.errors)
    ordinary, original = build(agent.manager,meta,decay_model=summary["decay_model"])
    assert ordinary["demand_count"]==len(rows)
    annual = []
    if r["base"]:
        assert ordinary["spend_yuan"]==r["base"]["spend_yuan"]
        assert ordinary["scheduled_sections"]==r["base"]["sections"]
        for old, new in zip(ordinary["assessments"],summary["assessments"],strict=True):
            assert (old["group"],old["year"],old["evaluated_m"],old["passed_m"]) == (
                new["group"],new["year"],new["evaluated_m"],new["original_passed_m"])
        for i,(old,new) in enumerate(zip(ordinary["years"],summary["years"],strict=True)):
            assert old["year"]==new["year"] and old["spend_yuan"]==r["base"]["annual_spend_yuan"][i]
            groups = [a for a in summary["assessments"] if a["year"]==new["year"] and a["evaluated_m"]]
            annual.append(dict(year=new["year"],groups=len(groups),
                changed_groups=sum(not math.isclose(a["original_passed_m"],a["passed_m"],abs_tol=1e-5) for a in groups),
                ordinary_passed_m=sum(a["original_passed_m"] for a in groups) if groups else None,
                advised_passed_m=sum(a["passed_m"] for a in groups) if groups else None,
                ordinary_yuan=old["spend_yuan"],advised_yuan=new["spend_yuan"]))
        chosen = {x["segment_id"]:(x["method_id"],x["method"],x["year"]) for x in original if x["status"]=="拟安排"}
        assert all(chosen.get(x["segment_id"],(None,None,None))==(
            x["original_method_id"],x["original_method"],x["original_year"]) for x in rows)
        for change in r["changes"]["examples"]:
            sample = change["sample"]
            for key,source in (("original", original), ("proposed", rows)):
                row = next(x for x in source if x["segment_id"]==sample["segment_id"])
                assert sample["source_locator"]==row["source_locator"] and sample["pci_path"]==row["pci_path"]
                if row["status"]=="拟安排":
                    option = sample[key]
                    assert option["id"]==row["method_id"] and option["year"]==row["year"]
                    assert option["estimate_yuan"]==row["estimate_yuan"] and option["unit_price_source"]==row["price_source"]
                    assert all(option[k]==row[k] for k in ("unit_price","life_years","life_source","recovery_source"))
                    assert sample["area_m2"]==row["area_m2"] and sample["area_source"]==row["area_source"]
                    assert option["recovery_pci"]==summary["method_evidence"][option["id"]]["scenario"]["recovery"]["pci"]
                    assert option["pci_path"]==row["pci_plan_path"] and option["score_path"]==row["plan_path"]
                else:
                    assert sample[key] is None
    del original,ordinary
    libraries.remember_review(summary,rows)
    receipt = next(rec for rec in turn.receipts if rec.tool_name==REVIEW)
    page = libraries.open_review(project,receipt)
    assert page["count"]==len(rows) and not libraries.index(project)
    saved = libraries.save(project,page["summary"]["id"])
    fresh = Libraries(agent.manager)
    header,frame = fresh.read(project,saved["summary"]["id"])
    assert header["selection_digest"]==summary["selection_digest"] and len(frame)==len(rows)
    count = total = edits = 0
    for item in csv.DictReader(StringIO(export(header,frame).decode("utf-8-sig"))):
        count += 1
        total += round(100*float(item["拟安排金额（元）"] or 0.))
        edits += item["自主调整"] in ("补入计划","转入储备","调整年度或工法")
    assert count==len(rows) and total==round(summary["spend_yuan"]*100)
    assert edits==(r["changes"] or {}).get("total",0)
    del rows,frame,libraries
    cached = fresh.open_review(project,receipt)
    assert cached["summary"]["selection_digest"]==header["selection_digest"]
    del cached,fresh
    # Run a second mandate with a binding original-spend ceiling in a separate temporary session.
    sid = agent.create_session(project)
    libraries = Libraries(agent.manager)
    saved_count = 1
    if r["final"]:
        _,held,_ = compute(goal.model_copy(update={"hold_spending":True}))
        capped = held["decision_review"]
        assert capped["base"]==r["base"] and capped["final"]["spend_yuan"]<=r["base"]["spend_yuan"]
    else:
        capped = {}
    return dict(version=r["version"], horizon=summary["horizon"], units=summary["unit_count"],
        metric=summary["metric"], objective=summary["strategy"], forecast=summary["decay_model"],
        common_pairs=a.get("latest_count"), forecast_windows=[w["comparison"] for w in a.get("windows",[])],
        counts=summary["counts"], eligible_pairs=summary["comparison"]["paired_units"], limit_yuan=r["budget_yuan"],
        ordinary=r["base"], advised=r["final"], unchanged_ceiling=capped.get("final"), delta=r["delta"],
        annual_comparison=annual, recovery_test=r["recovery_test"],
        hold_diagnosis=(capped.get("diagnosis") or {}).get("code"),
        changes={k:v for k,v in (r["changes"] or {}).items() if k!="examples"},
        verified_curve_pairs=len((r["changes"] or {}).get("examples",[])),
        search=[{k:v for k,v in s.items() if k in ("action","accepted","moves","tested","reserve_units")} for s in r["steps"]],
        funding_test=r["funding_test"], gap_lower_bound_km_year=r["envelope"]["min_gap_km_year"],
        diagnosis=r["diagnosis"]["code"], verified_sources=len(sources), trace_count=len(traces),
        trace_sources=[tr["verified_rules"] for tr in traces], tool_rounds=turn.tool_rounds,
        investigation_rows=len(conditional), cause_references=len(causes),
        max_review_exposure_km_year=max((q["at_stake_km_year"] for q in r["requests"]
                                       if q["kind"]=="survey" and q["at_stake_km_year"] is not None),default=None),
        top_parameter_count=next((q["units"] for q in r["requests"] if q["kind"]=="parameters"),0),
        csv_rows=count, replay_identical=True, external_model_calls=0)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("project")
    parser.add_argument("--projects-root",type=Path)
    args = parser.parse_args()
    source = WorkspaceManager(args.projects_root).project_dir(args.project)
    files = [source/f for f in ("metadata.json","parameters.json","units.parquet","panel.parquet","interpolations.parquet")
             if (source/f).is_file() and not (source/f).is_symlink()]
    def fingerprints():
        return [sha256(p.read_bytes()).hexdigest() for p in files]
    before = fingerprints()
    with TemporaryDirectory(prefix="roadkg-review-") as tmp:
        root = Path(tmp)
        target = root/"projects"/args.project
        target.mkdir(parents=True)
        for f in files:
            shutil.copyfile(f,target/f.name)
        with closing(AgentV5(db_dir=root,mode="offline",enable_tracing=False)) as agent:
            report = verify(agent,args.project)
    assert before==fingerprints()
    print(json.dumps(report | dict(inputs_unchanged=True),ensure_ascii=False,allow_nan=False,indent=2))


if __name__=="__main__":
    main()
