"""Independent local execution probes, cross-surface accounting and controlled ablations."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
import csv
import json
from math import fsum, isclose
from pathlib import Path
import re
from shutil import copyfile
from statistics import mean
from unittest.mock import patch

from fastapi.testclient import TestClient
import pandas as pd

from pavement_knowledge.agent_v4 import EMPTY, MOUNT, ROAD
from pavement_knowledge.agent_v4.orchestrator import AgentV4
from pavement_knowledge.agent_v4.plan_ledgers import read_ledger
from pavement_knowledge.agent_v4.planner import (ARCHIVE, COMPARE, FACTS, HIR, INSPECT, PREDICT,
                                                SCREEN, SMAA, SOLVE, VOI)
from pavement_knowledge.agent_v4.server import API, create_agent_v4_app
from pavement_knowledge.agent_v4.verifier import OOD, verify_answer
from pavement_knowledge.agent_v4.workspace_manager import records
from pavement_knowledge.decision_v3 import load_config

from .evaluation_inputs import LOCAL, TRACE, prepare, regional_input, save, table


def check(number, name, passed, **details):
    return dict(id=number, name=name, passed=bool(passed), **details)


def get(client, endpoint, **params):
    return client.get(API + endpoint, params=params).raise_for_status().json()


def external_cases(tmp):
    results, local = [], []
    # An empty project root alone would not exclude the virtual default project.
    with patch.dict(MOUNT, {k: tmp/"unmounted"/k for k in MOUNT}), patch("duckdb.connect", side_effect=AssertionError):
        app = create_agent_v4_app(db_dir=tmp, projects_root=tmp/"projects", ledger_path=tmp/"unused.sqlite3",
                                  mode="offline")
        with TestClient(app) as client:
            agent = app.state.agent
            new = client.post(API+"/sessions", json={"project_id": EMPTY}).raise_for_status().json()
            with patch.object(pd, "read_parquet", wraps=pd.read_parquet) as tables:
                reply = client.post(API+"/sessions/"+new["session_id"]+"/chat",
                                    json={"message": "解释车辙成因，并说明如何核查基层。"}).raise_for_status().json()
            results.append(check(1, "空项目专业问答", not reply["tool_calls"] and "基层" in reply["answer"]
                                 and not tables.called and not agent.manager.projects_root.exists(),
                                 engineering_tables_loaded=tables.call_count,
                                 answer=reply["answer"], tools=reply["tool_calls"]))
            for project, method in zip(("north_coast", "river_xlsx"), LOCAL, strict=True):
                path, overrides = regional_input(tmp, project)
                upload = client.post(API+"/projects/upload", files={"file": (path.name, path.read_bytes())})
                doc = upload.raise_for_status().json()
                proposal = doc["proposal"]
                mapping = proposal["mapping"] | {"损坏分原始口径": "pci_standard_t"}
                request = dict(mapping=mapping, metadata_overrides=overrides, staging_token=doc["staging_token"])
                meta = client.post(f"{API}/projects/{project}/confirm_mapping", json=request).raise_for_status().json()
                t = agent.chat(f"只允许 {method}，预算42.735万元，做连片组合优化。", project_id=project)
                plan = t.receipts[0].result
                rows = read_ledger(agent.manager, project, plan["plan_id"], "01")[0]
                label, price = LOCAL[method]
                correct = (not rows.empty and set(rows.primary_treatment_id) == {method}
                           and set(rows.treatment_name) == {label}
                           and all(abs(r.main_cost_yuan-r.area_m2*price) <= .01*r.n_candidates for r in rows.itertuples()))
                local.append(dict(project_id=project, source=path.name, routes=meta["route_ids"],
                                  units=meta["unit_count"], original_missing=proposal["missing_fields"],
                                  corrected=mapping["损坏分原始口径"], local_method=method, name=label, price=price,
                                  price_checked=correct, spend_yuan=plan["spend_yuan"], n_sections=plan["n_sections"],
                                  budget_yuan=plan["budget_yuan"], recompute_error_yuan=plan["recomputed_spend_error"],
                                  verified=t.verification.ok, selected=plan["selected_treatments"]))
            results.append(check(2, "无默认工程库启动与求解",
                                 all(x["verified"] and x["n_sections"] > 0 for x in local)
                                 and not agent.manager.project_dir(ROAD).exists(),
                                 mounts="unavailable", duckdb="disabled", model="frozen_transfer",
                                 projects=[x["project_id"] for x in local]))
            results.append(check(3, "异构表头校正与试排",
                                 all("pci_standard_t" in x["original_missing"] and x["verified"] and
                                     x["spend_yuan"] <= x["budget_yuan"] for x in local), imports=local))
            case = check(7, "合成异地路网工法与单价", all(
                x["verified"] and x["price_checked"] and x["recompute_error_yuan"] == 0 and len(x["routes"]) != 7
                for x in local), imports=local, validation="synthetic_only")
    return results, case


def generalizability(tmp, out):
    tests, case7 = external_cases(tmp)
    with closing(AgentV4(db_dir=tmp)) as agent:
        project = "north_coast"
        t = agent.chat("用工程事实和次年预测风险综合试排，路面预算38.4万元，补测预算4万。", project_id=project)
        ds = {r.tool_name: r.result for r in t.receipts}
        tests.append(check(4, "新组合任务", t.verification.ok and set(ds) == {FACTS, PREDICT, VOI, SOLVE}
                           and ds[FACTS]["historical_metrics"] and ds[PREDICT]["forecasts"]
                           and ds[VOI]["workorders"] and ds[VOI]["spent_yuan"] <= 40000
                           and ds[SOLVE]["budget_yuan"] == 384000 and ds[SOLVE]["voi_budget_yuan"] == 40000
                           and ds[SOLVE]["spend_yuan"] <= 384000, prompt=t.message, tools=list(ds),
                           pavement_spend=ds[SOLVE]["spend_yuan"], survey_spend=ds[VOI]["spent_yuan"]))
        t = agent.chat("按 SMAA 排名前4，并追溯首位单元工程事实。", project_id=project)
        ranks, facts = (r.result for r in t.receipts)
        lead = ranks["rankings"][0]["segment_id"]
        tests.append(check(5, "跨轮工具依赖", t.verification.ok and t.tool_rounds == 2
                           and [a.tool for a in t.tool_calls] == [SMAA, FACTS]
                           and lead == t.tool_calls[1].params["segment_id"] == facts["units"][0]["segment_id"],
                           rounds=t.tool_rounds, actions=[a.model_dump() for a in t.tool_calls], lead=lead))
        modules = []
        for name, text in [(FACTS, "只查单元 NC03 工程事实。"), (SCREEN, "仅做工法筛查。"),
                           (PREDICT, "只做一年预测。"), (SMAA, "只做 SMAA 排名前3。"), (INSPECT, "读台账01。")]:
            t = agent.chat(text, project_id=ROAD if name == INSPECT else project)
            modules.append(dict(expected=name, tools=[a.tool for a in t.tool_calls],
                                verified=t.verification.ok and len(t.receipts) == 1))
        tests.append(check(6, "A1 至 A5 独立调用", all(
            m["verified"] and m["tools"] == [m["expected"]] for m in modules), modules=modules))
        sid = agent.create_session(project)
        turns = [agent.chat(q, session_id=sid) for q in (
            "介绍抗滑检测机理。", "NC-2 预测次年风险。", "请讨论 LCCA 的局限。", "路面预算30.6万，试排。", "导出报告与六张台账。")]
        state = agent.get_session(sid)
        tools = [[r.tool_name for r in t.receipts] for t in turns]
        tests.append(check(7, "工作流切换与交付", all(t.verification.ok for t in turns) and
                           tools == [[], [PREDICT], [], [SOLVE], []] and state.route_ids == ["NC-2"] and
                           turns[3].receipts[0].params["route_ids"] == ["NC-2"] and
                           state.upstream_cache.receipts["forecast"].result == turns[1].receipts[0].result and
                           turns[-1].delivery and turns[-1].delivery["plan_id"] == state.latest_plan_id and
                           len(turns[-1].delivery["ledgers"]) == 6, tools=tools, route_ids=state.route_ids,
                           active_plan_id=state.latest_plan_id, exported=len((turns[-1].delivery or {}).get("ledgers", []))))
        ladder, widths = [], []
        for project in ("coast_full", "coast_no_fwd", "north_coast", "delta_pci"):
            meta = agent.manager.get_project(prepare(agent.manager, project))
            s = agent.registry.execute(SCREEN, {"project_id": project}).result
            p = agent.registry.execute(PREDICT, {"project_id": project}).result
            f = p["forecasts"]
            widths.append({(r["segment_id"], r["treatment_id"]): r["Pl_hard"]-r["Bel_hard"] for r in s["decisions"]})
            ladder.append(dict(tier=meta.completeness_tier, units=p["unit_count"], missing=len(meta.missing_fields),
                               mean_pci_width=mean(r["pci_standard_conformal_hi"]-r["pci_standard_conformal_lo"] for r in f),
                               model=p["model_source"], partial_l1=s["partial_l1"],
                               pqi_available=sum(r["pqi"] is not None for r in f), input_modes=sorted({r["input_mode"] for r in f})))
        # Unknown pavement type can widen the list of screened methods. Keep the support fixed.
        shared = set.intersection(*(set(row) for row in widths))
        for level, values in zip(ladder, widths, strict=True):
            level["mean_uncertainty"] = mean(values[key] for key in shared)
        ordered = all(all(a[k] <= b[k]+1e-8 for a, b in zip(ladder, ladder[1:]))
                      for k in ("missing", "mean_uncertainty", "mean_pci_width"))
        tests.append(check(8, "完整度与不确定性",
                           [r["tier"] for r in ladder] == ["full", "no_fwd", "no_history", "pci_only"] and
                           ordered and all(r["units"] and r["pqi_available"] == r["units"] for r in ladder[:3])
                           and ladder[-1]["partial_l1"] and not ladder[-1]["pqi_available"],
                           ladder=ladder, shared_unit_method_pairs=len(shared), nondecreasing=ordered))
        other = prepare(agent.manager, "collision_g80")
        sessions = [agent.create_session(p) for p in (ROAD, other)]
        def probe(sid):
            return agent.chat(f"单元 {TRACE} 的工程事实和次年预测。", session_id=sid)
        with ThreadPoolExecutor(2) as pool:
            mounted, regional = pool.map(probe, sessions)
        try:
            agent.chat("列出工程事实", session_id=sessions[0], project_id=other)
        except ValueError as exc:
            refused = "different project" in str(exc)
        else:
            refused = False
        f1, f2 = [t.receipts[0] for t in (mounted, regional)]
        forecast = regional.receipts[1].result["forecasts"][0]
        tests.append(check(9, "同名路线与单元隔离", refused and mounted.verification.ok and regional.verification.ok
                           and [r.tool_name for r in mounted.receipts] == [FACTS, ARCHIVE]
                           and [r.tool_name for r in regional.receipts] == [FACTS, PREDICT]
                           and f1.data_source == "duckdb_read_only" and f2.data_source == "project_parquet"
                           and f1.result["units"][0]["segment_id"] == f2.result["units"][0]["segment_id"] == TRACE
                           and set(f1.evidence_refs).isdisjoint(f2.evidence_refs) and forecast["route_mode_hist_support"] == 0
                           and forecast["ood_warning_level"] == OOD and forecast["pci_standard_t"] == 87.2,
                           segment_id=TRACE, sources=[f1.data_source, f2.data_source], external_refs=f2.evidence_refs,
                           cross_project_rebind_rejected=refused, external_support=forecast["route_mode_hist_support"]))
    save(out/"evaluation/generalizability_9_experiments.json",
         dict(experiments=tests, passed=sum(t["passed"] for t in tests), total=len(tests),
              validation="internal_and_synthetic_only", real_external_agency_validation=False,
              research_gap="尚未取得跨省高速公路管理机构的独立真实数据，不能推断外部工程精度。"))
    return case7


def _full_ledger(client, code, **query):
    page = get(client, "/workbench/ledgers/"+code, **query, limit=1000)
    # The workbench preview has no offset. Read the tail from the same plan, independently of the export.
    shown = len(page["rows"])
    if shown < page["row_count"]:
        frame, _, _ = read_ledger(client.app.state.agent.manager, query["project_id"], query["plan_id"], code)
        page["rows"].extend(records(frame.iloc[shown:]))
    return page


def reconcile(client, turn, folder):
    """Compare named prose fields and all numeric API cells with independently read CSV exports."""
    d = turn.receipts[0].result
    pid = d["plan_id"]
    exported = turn.delivery
    query = dict(project_id=ROAD, plan_id=pid)
    info = get(client, "/workbench/overview", project_id=ROAD)
    point = next(p for p in info["plans"] if p["plan_id"] == pid)
    items = get(client, "/workbench/ledgers", **query)["ledgers"]
    folder.mkdir(parents=True, exist_ok=True)
    issues, counts = [], {}
    if exported["plan_id"] != pid or exported["project_id"] != turn.project_id:
        issues.append(dict(field="delivery.binding"))
    def compare(label, actual, expected):
        counts[label] = counts.get(label, 0)+1
        if actual is None or not isclose(float(actual), float(expected), abs_tol=1e-6, rel_tol=1e-12):
            issues.append(dict(field=label, actual=actual, expected=expected))
    fields = ("budget_yuan", "spend_yuan", "remaining_yuan", "n_candidates", "n_sections", "safety_covered")
    line = next(line for line in turn.answer.splitlines() if pid in line)
    for key, pattern in zip(fields, ("预算", "路面支出", "余", "入选", "个候选、", "覆盖"), strict=True):
        m = re.search(pattern+r"\s*([\d,.]+)", line)
        compare("answer."+key, m[1].replace(",", "") if m else None, d[key])
    for key in ("budget_yuan", "spend_yuan", "n_sections", "safety_covered", "n_units", "delta_risk_m2"):
        compare("overview."+key, point[key], d[key])
    frames, files = [], []
    for item, source in zip(items, exported["ledgers"], strict=True):
        code, path = item["ledger_id"], Path(source)
        page = _full_ledger(client, code, **query)
        dest = folder/(path.stem+".csv")
        if code == "06":
            pd.read_excel(path, header=4).drop(columns="Unnamed: 0", errors="ignore").to_csv(
                dest, index=False, encoding="utf-8-sig")
        else:
            copyfile(path, dest)
        with dest.open(encoding="utf-8-sig") as stream:
            rows = list(csv.DictReader(stream))
        compare(code+".row_count", len(rows), page["row_count"])
        if item["filename"] != path.name or page["plan_id"] != pid or page["ledger"] != path.name:
            issues.append(dict(field=code+".binding"))
        for row, api_row in zip(rows, page["rows"], strict=True):
            for key, value in api_row.items():
                if type(value) in (int, float):
                    compare(code+".cells", row[key], value)
        frames.append(pd.read_csv(dest))
        files.append(dict(path=str(dest.relative_to(folder.parent.parent)), rows=len(rows),
                          numeric_cells=counts.get(code+".cells", 0), sheet=page["sheet"]))
    sections, safety, special, survey, quality, budget = frames
    for key, value in dict(n_candidates=sections.n_candidates.sum(), n_transitions=sections.n_transitions.sum(),
                           n_sections=len(sections), spend_yuan=fsum(sections.total_cost_yuan),
                           safety_covered=safety.covered.sum(), structure_reserve_yuan=fsum(special.reserve_yuan),
                           voi_cost_yuan=survey.total_cost_yuan.sum()).items():
        compare("sum."+key, float(value), d[key])
    compare("05.sections", quality.section_id.nunique(), len(sections))
    amounts = dict(zip(budget["指标"], budget["方案值"]))
    for label, key in zip(("路面工程预算", "路面工程支出", "剩余预算", "入选需求单元", "连续施工段", "覆盖安全复核单元"), fields, strict=True):
        compare("06."+key, amounts[label], d[key])
    return check(6, "回复、回执、工作台与六份 CSV 对账", not issues and len(files) == 6 and
                 all(f["numeric_cells"] for f in files), numeric_mismatches=len(issues), mismatches=issues,
                 numeric_comparisons=sum(counts.values()), plan_id=pid, exported_plan_id=exported["plan_id"],
                 answer=line, files=files,
                 endpoints=[API+"/workbench/"+s for s in ("overview", "ledgers", "ledgers/{ledger_id}")],
                 source_06="原生 XLSX 首张汇总表转换为 CSV，未改动工作簿。", checks=counts)


def unit_cases(client, agent, pid):
    unit = get(client, f"/projects/{ROAD}/unit/{TRACE}", plan_id=pid)
    fact = unit["facts"]["units"][0]
    rules = unit["rules"]["decisions"]
    annual, rank = unit["forecast"]["annual"][0], unit["smaa"]["rankings"][0]
    source = next(r for r in unit["facts"]["historical_metrics"]
                  if r["source_record_id"] == annual["source_record_id"] and r["evaluation_year"] == annual["as_of_year"])
    section = unit["portfolio"]["assignment"]
    order_ids = {r["segment_id"] for r in unit["voi"]["workorders"]}
    assignment = read_ledger(agent.manager, ROAD, pid, "01")[0]
    segment = assignment[assignment.segment_ids.map(lambda raw: TRACE in json.loads(raw))].iloc[0]
    eligible_regions = load_config()["epistemic"]["eligible_regions"]
    linked = (fact["segment_id"] == annual["segment_id"] == rank["segment_id"] == TRACE and
              all(r["segment_id"] == TRACE and r["source_record_id"] == source["source_record_id"] for r in rules)
              and order_ids == {TRACE} and source["match_method"] == "exact_lane_interval" and
              fact["end_stake_m"]-fact["start_stake_m"] == 100 and section["section_id"] == segment.section_id
              and section["treatment_id"] == segment.primary_treatment_id and
              any(r["treatment_id"] == section["treatment_id"] and r["region"] in eligible_regions for r in rules))
    case4 = check(4, "同一百米车道单元六层追溯", linked and unit["portfolio"]["assigned"] and
                  annual["knowledge_kind"] == "model_prediction" and rank["expected_rank"] > 0,
                  segment_id=TRACE, plan_id=pid, layers=dict(
                      facts=dict(lane=fact["lane_code"], start_m=fact["start_stake_m"], end_m=fact["end_stake_m"],
                                 source_record=source["source_record_id"], source_row=source["row_number"],
                                 year=source["evaluation_year"], pci=source["pci_standard"]),
                      screening=[dict(method=r["treatment_id"], region=r["region"]) for r in rules],
                      forecast=dict(year=annual["target_year"], pci=annual["pci_standard_q50"]),
                      smaa=dict(expected_rank=rank["expected_rank"], p_top_k=rank["p_top_k"]),
                      portfolio=dict(**section, reason="入选同车道连续施工窗口，台账 01 的单元清单及主选工法与工作台一致。"),
                      voi=sorted({r["package_id"] for r in unit["voi"]["workorders"] if r["package_id"]})))
    t = agent.chat(f"单元 {TRACE} 未提供弯沉或钻芯，做初筛和 VoI 补测。", project_id=ROAD)
    screened, voi = [r.result for r in t.receipts]
    hir = next(r for r in screened["decisions"] if r["treatment_id"] == HIR)
    packages = [r["package_id"] for r in voi["workorders"] if r["segment_id"] == TRACE]
    pending = set(hir["l2_missing"])
    case5 = check(5, "缺弯沉与取芯时的 L1 和组合补测", t.verification.ok and hir["region"] == "POS_L1"
                  and not hir["l2_verified"] and {"pssi", "original_asphalt_thickness_mm"} <= pending
                  and all(r["source_record_id"] == source["source_record_id"] for r in voi["workorders"])
                  and 0 <= hir["Bel_hard"] < hir["Pl_hard"] <= 1 and {"PKG_FWD", "PKG_CORING"} <= set(packages),
                  segment_id=TRACE, treatment=HIR, region=hir["region"], l2_missing=sorted(pending),
                  interval=[hir["Bel_hard"], hir["Pl_hard"]], packages=packages, spent_yuan=voi["spent_yuan"],
                  workorders=voi["workorders"])
    return case4, case5


def verifier_arms(old, active):
    receipt = active.receipts[0]
    checks = [("clean", active.answer, active, True),
              ("wrong_spend", active.answer.replace(f"{receipt.result['spend_yuan']:,.2f}", "9,876,543.21"), active, False),
              ("wrong_balance", active.answer.replace(f"{receipt.result['remaining_yuan']:,.2f}", "1,234,567.89"), active, False),
              ("stale_plan", old.answer, old, False),
              ("stale_label", active.answer.replace(active.latest_plan_id, old.latest_plan_id), active, False)]
    rows = []
    for name, text, t, expected in checks:
        check_result = verify_answer(text, t.receipts, t.claims, active_plan_id=active.latest_plan_id, project_id=ROAD)
        rows.append(dict(probe=name, expected_accept=expected, on_accept=check_result.ok, off_accept=True,
                         errors=check_result.errors))
    return rows


class ColdAgent(AgentV4):
    """Recompute the same edits without reading or populating the dependency cache."""
    def _run(self, action, session):
        return self.registry.execute(action.tool, action.params), [], None


def edit_flow(agent):
    from pavement_knowledge.decision_v3.sectional_milp import SectionalMILP
    sid = agent.create_session(ROAD)
    prompts = ("全网500万元，允许连接，安全优先试排。", "改为473万元重新优化，并导出报告和六张台账。",
               "改为350万元，排除就地热再生重排。", "预算不变，切换到广云重新优化。")
    turns, log = [], []
    for q in prompts:
        with patch.object(SectionalMILP, "solve", autospec=True, side_effect=SectionalMILP.solve) as solver:
            turn = agent.chat(q, session_id=sid)
        turns.append(turn)
        r = turn.receipts[0]
        d = r.result
        log.append(dict(message=q, plan_id=d["plan_id"], budget_yuan=d["budget_yuan"], route_ids=r.params["route_ids"],
                        spend_yuan=d["spend_yuan"], excluded=r.params["excluded_treatments"], solver_calls=solver.call_count,
                        n_candidates=d["n_candidates"], n_transitions=d["n_transitions"], n_sections=d["n_sections"],
                        recomputed_spend_error=d["recomputed_spend_error"], invalidated=turn.invalidated,
                        reused=turn.reused, smaa_recomputed=d["smaa_recomputed"], latency_ms=turn.latency_ms))
    return turns, log


def optimization(tmp, out, case7):
    dest = out/"optimization_audit"
    app = create_agent_v4_app(db_dir=tmp/"audit", ledger_path=tmp/"unused.sqlite3", mode="offline")
    with TestClient(app) as client, closing(ColdAgent(db_dir=tmp/"cold")) as cold:
        agent = app.state.agent
        turns, edits = edit_flow(agent)
        replay, live, excluded, scoped = turns
        diff = agent.registry.execute(COMPARE, dict(project_id=ROAD, plan_a="archived", plan_b=replay.latest_plan_id))
        equal = not any(diff.result[k] for k in ("added_units", "removed_units", "method_changed_units",
                                                  "added_sections", "removed_sections", "method_changed_sections"))
        cases = []
        for idx, t, expected, file in (
                (1, replay, (191, 43, 61, 4987162.5), "case1_500w_replay"),
                (2, live, (187, 42, 60, 4722662.5), "case2_473w_live")):
            r = t.receipts[0]
            d = r.result
            actual = tuple(d[k] for k in ("n_candidates", "n_transitions", "n_sections", "spend_yuan"))
            frame = read_ledger(agent.manager, ROAD, d["plan_id"], "01")[0]
            err = round(abs(fsum(frame.var_cost_yuan)+fsum(frame.setup_yuan)-d["spend_yuan"]), 2)
            ok = (t.verification.ok and actual == expected and edits[idx-1]["solver_calls"] > 0
                  and r.execution_mode == "live_optimization" and d["solver_status"] == "optimal"
                  and d["non_exempt_short_sections"] == err == d["recomputed_spend_error"] == 0
                  and (equal if idx == 1 else d["mip_gap"] == 0))
            row = check(idx, ("500 万 Phase C 有机重放" if idx == 1 else "473 万非网格本地求解"), ok,
                        **d, execution_mode=r.execution_mode, ledger_error_yuan=err, solver_calls=edits[idx-1]["solver_calls"])
            if idx == 1:
                row.update(matches_phase_c=equal, archive_diff=diff.result)
            save(dest/(file+".json"), row)
            cases.append(row)
        cold_turns, cold_log = edit_flow(cold)
        identical = all(t.receipts[0].params == other.receipts[0].params and
                        t.receipts[0].result["spend_yuan"] == other.receipts[0].result["spend_yuan"] and
                        read_ledger(agent.manager, ROAD, t.latest_plan_id, "01")[0].equals(
                            read_ledger(cold.manager, ROAD, other.latest_plan_id, "01")[0])
                        for t, other in zip(turns, cold_turns, strict=True))
        ok = (identical and len({t.latest_plan_id for t in turns}) == 4 and all(x["solver_calls"] for x in edits)
              and all(t.verification.ok for t in turns+cold_turns) and live.invalidated == ["milp"]
              and set(live.reused) == {"facts", "forecast", "smaa", "lcca", "voi"}
              and excluded.invalidated == ["smaa", "lcca", "milp"] and excluded.reused == ["facts", "forecast"]
              and HIR not in excluded.receipts[0].result["evidence_treatments"] and not scoped.reused
              and scoped.invalidated == ["facts", "forecast", "smaa", "lcca", "milp"]
              and edits[-1]["route_ids"] == ["G80_GUANGYUN"] and edits[-1]["excluded"] == [HIR])
        cases.append(check(3, "连续编辑与依赖复用", ok, edits=edits, cold_recompute=cold_log, identical_sections=identical))
        cases.extend(unit_cases(client, agent, replay.latest_plan_id))
        cases.append(reconcile(client, live, dest/"ledgers"))
        cases.append(case7)
        infeasible = agent.chat("全网预算1万元，试排并说明放宽途径。", project_id=ROAD).receipts[0].result
        probes = verifier_arms(replay, live)
        save(dest/"acceptance_7_cases.json", dict(cases=cases, passed=sum(r["passed"] for r in cases), total=len(cases),
                                                  infeasible=dict(budget_yuan=10000, **infeasible)))
    save(out/"ablation/verifier_probes.json", probes)
    return cases, probes


def ablation(out, arms, cases, probes):
    from .evaluation_metrics import metrics
    rows = []
    def add(component, mode, n, score_name, value, latency=None, reused=None, calls=None):
        rows.append(dict(component=component, mode=mode, n=n, metric=score_name, value=value,
                         mean_latency_ms=latency, reused_stages=reused, solver_calls=calls))
    for base in ("B2", "B3"):
        s = metrics(arms[base])
        for key in ("task_completion_rate", "cross_layer_success_rate", "multi_turn_retention_rate"):
            add("orchestration", base, s["denominators"][key], key, s[key], s["mean_latency_ms"])
    for mode in ("off", "on"):
        for clean in (False, True):
            subset = [r for r in probes if r["expected_accept"] == clean]
            add("verifier", mode, len(subset), "false_block_rate" if clean else "adversarial_rejection_rate",
                mean(not r[mode+"_accept"] for r in subset))
        edits = cases[2]["edits" if mode == "on" else "cold_recompute"]
        add("dependency_reuse", mode, len(edits), "identical_section_schedules",
            int(cases[2]["identical_sections"]), mean(x["latency_ms"] for x in edits),
            sum(len(x["reused"]) for x in edits), sum(x["solver_calls"] for x in edits))
    table(out/"ablation/orchestration_ablation.csv", rows)
