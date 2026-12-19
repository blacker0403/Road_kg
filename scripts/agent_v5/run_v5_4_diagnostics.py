"""Synthetic V5.4 acceptance. Only the model transport is simulated. All tools run locally."""
import argparse
from collections import deque
from contextlib import closing
import json
import os
from pathlib import Path
from tempfile import mkdtemp
from unittest.mock import patch

if __name__ == "__main__":
    for key in ("OPENBLAS_NUM_THREADS","OMP_NUM_THREADS","VECLIB_MAXIMUM_THREADS","MKL_NUM_THREADS","NUMEXPR_NUM_THREADS"):
        os.environ.setdefault(key,"1")

import httpx
import pandas as pd

from pavement_knowledge.agent_v5.agentic_v5_3.verifier import WARNING
from pavement_knowledge.agent_v5.data_onboarding import propose_schema_mapping
from pavement_knowledge.agent_v5.library_store import Libraries
from pavement_knowledge.agent_v5.orchestration_v5_4 import AgentV5_4
from pavement_knowledge.agent_v5.orchestration_v5_4.eval_utils import (
    decision_prefixes, evaluate_prefixes, judge_gate, judge_protocol,
)
from pavement_knowledge.agent_v5.orchestration_v5_4.runtime import _intent
from pavement_knowledge.agent_v5.orchestration_v5_4.preflight import isolated, preflight
from pavement_knowledge.agent_v5.orchestration_v5_4.sql_artifact import ingest_attached
from pavement_knowledge.agent_v5.orchestration_v5_4.task_ledger import VersionConflict, classify_edit
from pavement_knowledge.agent_v5.orchestration_v5_4.tracing import propagation_probe
from pavement_knowledge.agent_v5.project_parameters import ParameterChange, save_parameters

METHOD = "TRT_MICRO_SURFACING"
CAPS = [60000.,44000.,33000.,37000.,40000.]


def require(condition, name):
    if not condition:
        raise AssertionError(f"V5.4 诊断失败 · {name}")


class SyntheticModel:
    """A strict scripted peer. It acknowledges tools, never supplies solver results or prices."""
    def __init__(self):
        self.queue = deque()
        self.count = self.tool_count = 0

    def plan(self,branch=False):
        self.queue.extend([
            ("load_skill",{"skill_id":"marginal_and_sensitivity"}),
            ("benchmark_decay_models",{}),("generate_baseline_program",{}),
            ("optimize_program_exchange",{"base_candidate_id":"C1"}),
            ("compute_gap_lower_bound",{"candidate_id":"C1"}),
            ("run_sensitivity_probe",{"candidate_id":"C1","treatment_id":METHOD}),
            ("trace_unit_samples",{"candidate_id":"C2","focus":"changed_unit"}),
            ("request_human_checkpoint",{}) if branch else ("submit_recommendation",{"candidate_id":"C1"}),
        ])

    def __call__(self,request):
        body = json.loads(request.content)
        self.count += 1
        name = body["response_format"]["json_schema"]["name"]
        messages = body["messages"]
        require(all(m["role"]!="system" for m in messages[1:]),"mid-stream system")
        require("原始合成线" not in json.dumps(body,ensure_ascii=False),"alias")
        for i,msg in enumerate(messages):
            if msg["role"]=="tool":
                require(messages[i-1]["tool_calls"][0]["id"]==msg["tool_call_id"],"unpaired observation")
        answer, calls = None,None
        if name == "IntentEnvelope":
            text = next(m["content"] for m in reversed(messages) if m["role"]=="user")
            kinds = (["constraint_delta"] if "下调" in text else
                     ["lookup_table","data_gaps","planning_loop"] if "里程" in text else ["planning_loop"])
            answer = dict(kind="deliver",deliverables=kinds)
        elif name == "ConstraintDeltaPayload":
            answer = dict(field="total_yuan",operation="reduce",expression="下调一成")
        elif name == "SynthesisPayload":
            answer = dict(explanation="请按已核验范围复核本次结果 [E1]。", citations=["E1"])
        else:
            require(name=="PlanningStep" and self.queue,"unexpected step")
            op,args = self.queue.popleft()
            if op in ("request_human_checkpoint","submit_recommendation"):
                answer = dict(action=op,**args)
            else:
                names = [x["function"]["name"] for x in body["tools"]]
                require(op in names and names == sorted(names) and body["parallel_tool_calls"] is False,"catalog")
                self.tool_count += 1
                calls = [dict(id=f"synthetic-{self.count}",type="function",
                         function=dict(name=op,arguments=json.dumps(args)))]
        message = dict(role="assistant",content=json.dumps(answer,ensure_ascii=False) if answer else None,
                       reasoning_content="synthetic-marker")
        if calls:
            message["tool_calls"] = calls
        return httpx.Response(200,json=dict(choices=[dict(message=message,finish_reason="tool_calls" if calls else "stop")],
                 usage=dict(prompt_tokens=100,completion_tokens=10,prompt_tokens_details=dict(cached_tokens=50))))


def _make_project(agent,name,*,gap=False):
    rows = []
    for n in range(4 if gap else 3):
        for y in range(2026,2031):
            rows.append(dict(路线编码="原始合成线甲" if n<2 or not gap else "原始合成线乙",单元编号=f"example-{n}",
                方向="下行" if n<3 else "上行",车道="行车道",起点桩号=n*1000,终点桩号=(n+1)*1000,
                技术等级="二级公路",路面类型="沥青",结构类别="路基",检测年份=y,
                PCI=None if n==3 and y==2030 else 88,RQI=100,RDI=100,SRI=100,PBI=100,PQI=79,MQI=78))
    file = agent.root/f"{name}.csv"
    pd.DataFrame(rows).to_csv(file,index=False)
    params = dict(planning=dict(strategy="performance"),
                  rates={METHOD:dict(price_lo=1.,price_mid=1.,price_hi=1.,setup_yuan=0.,source="合成试验单价")})
    return ingest_attached(agent.manager,agent.artifacts,name,file,propose_schema_mapping(file),parameters=params)


def _scenario_a(a):
    meta = _make_project(a,"demo-a",gap=True)
    t = a.chat("逐条列出本年各路线和方向检测里程、缺项及五年规划",project_id=meta.project_id)
    by = {d.kind:d for d in t.deliverables}
    require(t.hitl_status=="HITL-1" and t.delivery_status=="partial" and t.verify_status=="passed","A 分支隔离")
    require(t.checkpoint.completed==["lookup_table","data_gaps"],"A 已交付项")
    table = a.artifacts.read(by["lookup_table"].artifact_id)
    require(len(table["rows"])==3 and sum(r["record_count"] for r in table["rows"])==4,"A 全组对账")
    require(by["data_gaps"].details["pci_missing_count"]==1,"A 缺测")
    return dict(passed=True,groups=3,records=4,missing_pci=1,delivered=t.checkpoint.completed,pause=t.hitl_status)


def _scenario_b(a,model):
    meta = _make_project(a,"demo-b")
    p = meta.parameters.model_dump()
    p["planning"].update(total_yuan=60000.,annual_yuan=CAPS)
    # Two funded units fit the initial ceiling. A 10% cut forces a real selection change.
    p["rates"][METHOD].update(price_lo=5.,price_mid=5.,price_hi=5.)
    meta = save_parameters(a.manager,meta,ParameterChange(expected_version=meta.parameter_version,parameters=p))
    if model:
        model.plan()
    t = a.chat("全网五年试排",project_id=meta.project_id,expected_version=meta.parameter_version)
    require(t.hitl_status=="HITL-3","B 初始预览")
    change = a.chat("五年总预算下调一成，年度上限保持不变，比较影响",session_id=t.session_id)
    d = change.deliverables[0]
    require(d.delivery_status=="delivered" and d.kind=="constraint_delta","B 已交付差量")
    after = d.details["after"]
    require(after["annual_yuan"]==CAPS and after["total_yuan"]==54000,"B 总额和年度上限")
    require("solve_constrained_variant" in change.steps and d.details["classifier"]=="Recompute","B 重算")
    require(a.manager.get_project(meta.project_id).parameter_version==meta.parameter_version,"B 只做情景")
    table = a.artifacts.read(d.artifact_id)
    require(table["metadata"]["after"]==after and len(table["rows"])==d.details["comparison"]["changed_units"]==1,
            "B 差量产物及实际受影响单元")
    return dict(passed=True,before_yuan=60000,after_yuan=after["total_yuan"],annual_caps_unchanged=True,
                classifier=d.details["classifier"],changed_units=d.details["comparison"]["changed_units"])


def _scenario_c(a,model):
    meta = _make_project(a,"demo-c")
    first = a.chat("年度自主规划",project_id=meta.project_id)
    require(first.hitl_status=="HITL-1","C 先确认")
    if model:
        model.plan()
    request = dict(expected_version=meta.parameter_version,checkpoint_id=first.checkpoint.checkpoint_id,
                   dedupe_key="synthetic-confirm",choice="confirm_parameters",parameters={"budget_yuan":60000.})
    full = a.resume_hitl(first.session_id,request)
    require(full.hitl_status=="HITL-3" and full.verify_status=="passed","C 本轮核验")
    require(a.resume_hitl(first.session_id,request)==full,"C 重复确认")
    require(WARNING in full.warnings and "run_sensitivity_probe" in full.steps,"C 真正执行下限检验")
    current = a.manager.get_project(meta.project_id)
    require(current.parameter_version!=meta.parameter_version,"C 复读人工保存")
    if model:
        model.plan(branch=True)
    branch = a.chat("年度自主规划，检查敏感性后暂停确认分支",project_id=meta.project_id,expected_version=current.parameter_version)
    require(branch.hitl_status=="HITL-2" and WARNING in branch.warnings,"C 分支卡")
    resume = dict(expected_version=current.parameter_version,checkpoint_id=branch.checkpoint.checkpoint_id,
                  dedupe_key="exclude",choice="exclude_treatment",excluded_treatments=[METHOD])
    try:
        a.resume_hitl(branch.session_id, resume | {"expected_version":"obsolete"})
    except VersionConflict:
        pass
    else:
        raise AssertionError("C 过期版本未被拒绝")
    if model:
        model.queue.extend([("compare_candidate_plans",{"candidate_ids":["C1","C2","C3"]}),
                            ("compute_gap_lower_bound",{"candidate_id":"C3"}),
                            ("submit_recommendation",{"candidate_id":"C3"})])
    final = a.resume_hitl(branch.session_id,resume)
    require(final.hitl_status=="HITL-3" and final.verify_status=="passed","C 分支推荐")
    cid = final.recommendation["recommended_candidate_id"]
    preview = a.candidate_preview(branch.session_id,cid)
    require(METHOD in preview["summary"]["candidate_constraints"]["excluded_treatments"],"C 排除生效")
    require(not any(row["is_counterfactual"] for row in final.deliverables[-1].details["candidates"]),"C 反事实隔离")
    require(not Libraries(a.manager).index(meta.project_id),"C 无隐式另存")
    return dict(passed=True,branch=branch.hitl_status,final=final.hitl_status,high_sensitivity=True,
                excluded=True,stale_rejected=True,steps=full.steps,counterfactual_candidates=0)


def _decision(prefix):
    state = prefix["state"]
    if "edit" in state:
        return classify_edit(state["edit"], pruned=state["pruned"])
    return _intent(prefix["message"])[0]


def run(output_dir,*,mode="mock"):
    if mode not in ("mock","offline"):
        raise ValueError("只允许 mock 或 offline")
    output = isolated(output_dir)
    output.mkdir(mode=0o700,parents=True,exist_ok=True)
    root = Path(mkdtemp(prefix="v54-",dir=output))
    gate = preflight()
    gate_count = judge_gate([dict(score=i%2,reason_ref=f"[E{i+1}] 合成格式检查") for i in range(20)])
    judge_templates = judge_protocol(["test-a", "test-b"], families={"test-a": "family-a", "test-b": "family-b"})
    prefixes = evaluate_prefixes(decision_prefixes(), _decision)
    require(all(row["passed"] for row in prefixes), "本地决策前缀")
    model = SyntheticModel() if mode=="mock" else None
    options = dict(mode="native_tools",transport=httpx.MockTransport(model)) if model else {}
    attempted = []
    def denied(*args,**kwargs):
        attempted.append(True)
        raise AssertionError("禁止诊断调用外部网络")
    with patch.object(httpx.HTTPTransport,"handle_request",denied), closing(
            AgentV5_4(db_dir=root,usage_scope="diagnostic",**options)) as a:
        checks = {"A":_scenario_a(a),"B":_scenario_b(a,model),"C":_scenario_c(a,model)}
        probe = propagation_probe(' \t样例甲/单位·Ｑ e\u0301 \\\\ "〈〉" \r\n',diagnostic=True,
                                  ledger_path=root/"probe_usage_v5_4.sqlite3" if model else None)
        require(probe["passed"] and len(probe["stages"])==8,"八段传递")
        if model:
            require(not model.queue and a.client.ledger.calls==model.count,"模拟调用完整入账")
        report = dict(passed=True,mode=mode,external_calls=len(attempted),mock_calls=model.count+probe["mock_calls"] if model else 0,
            native_tool_calls=model.tool_count+probe["mock_calls"] if model else 0,
            scenario_mock_calls=model.count if model else 0,preflight=gate,scenarios=checks,probe=probe,
            judge_format_cases=gate_count, synthetic_judge_templates=len(judge_templates), judge_calls=0,
            judge_calibrated=False, local_prefixes=prefixes, metrics=a.recorder.summary(),output_dir=str(root))
    (root/"report.json").write_text(json.dumps(report,ensure_ascii=False,indent=2,allow_nan=False)+"\n")
    return report


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--mode",choices=["mock","offline"],default="mock")
    parser.add_argument("--output-dir",type=Path,required=True)
    parser.add_argument("--preflight-only",action="store_true")
    args = parser.parse_args(argv)
    result = preflight() if args.preflight_only else run(args.output_dir,mode=args.mode)
    print(json.dumps(result,ensure_ascii=False,indent=2))


if __name__ == "__main__":
    main()

