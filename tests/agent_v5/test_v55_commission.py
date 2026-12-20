"""Exercise local task binding with synthetic tables and a non-network model."""
import json
from copy import deepcopy

from pavement_knowledge.agent_v5.orchestration_v5_5.dossiers import TITLE
from pavement_knowledge.agent_v5.orchestration_v5_5.private_qwen import Decision
from pavement_knowledge.agent_v5.orchestration_v5_5.runtime import Assistant


class Stub:
    def __init__(self):
        self.seen=[]

    def decide(self, context, sid, turn):
        self.seen.append(deepcopy(context))
        return Decision(outcome="answer",explanation="核对依据见表。",question="")


def run(tmp_path, requests, material=None):
    data = """行号,年份,路线,方向,车道,起点m,终点m,长度m,路面,构造物,PCI,RQI,申请路面类型,申请构造物类型,登记编号
摘1,2023,S801,上行,A,8100,8200,100,沥青,桥梁,86,88,沥青,桥梁,私有登记001
摘2,2023,S801,上行,A,8200,8300,100,沥青,路基,88,87,水泥,路基,
"""
    agent=Assistant(tmp_path/"db",client=Stub())
    pid=agent.import_project("原件.csv",data.encode(),"示例","m")["project_id"]
    if material:
        agent.add_material(pid,"原文.md",material.encode())
    sid=agent.create_session(pid)
    for q in requests:
        turn=agent.chat(q,session_id=sid)
    tables={a['title']:agent.artifact(a['artifact_id'],sid)['rows'] for a in turn['artifacts']}
    return turn,tables,json.dumps(agent.client.seen,ensure_ascii=False)


def test_dossiers_use_local_fields_and_survive_across_turns(tmp_path):
    turn,tables,wire=run(tmp_path,["核对变更申请表与台账的路面类型和构造物是否一致。"])
    assert [r["核对状态"] for r in tables[TITLE]]==["一致","不一致"]
    assert "不一致1条" in turn["answer"] and "私有登记001" not in wire


def test_receipt_has_no_authority_or_real_transfer(tmp_path):
    turn,tables,wire=run(tmp_path,["请核对登记单的PCI及长度，出具登记回执并转交档案。"])
    assert tables[TITLE][0]["登记编号"]=="私有登记001"
    assert "未签发" in turn["answer"] and "私有登记001" not in wire
    assert turn["delivery_status"]=="partial"


def test_no_counterfeit_unit_cost_competes_with_an_explicit_ceiling(tmp_path):
    text="比较预防性养护（如封层、罩面）和修复性养护（如铣刨）的费用效益。预算每公里32万元。"
    turn,tables,_=run(tmp_path,[text])
    rows=tables["分段费用与方案对照"]
    assert all(r.get("费用元") is None for r in rows)
    assert all(r.get("核查项")!="假设范围合计" for t in tables.values() for r in t)
    assert "全范围预算上限" in turn["answer"]


def test_supplementary_extract_is_local_verbatim_and_never_a_rule(tmp_path):
    quote="泛油指路面表面可见的薄油层，按实际面积记录。"
    turn,tables,wire=run(tmp_path,["核对所附节选与原表沥青路面及泛油字段的关系，只摘节选。"],
                          "随附文本《JTG 7777-2022 合成文本》第 2.1.3 条节选\n"+quote)
    anchor=tables["规范与随件核对"][0]
    assert anchor["类型"]=="仅附件文字" and anchor["随件原文"]==quote
    assert anchor["随件标称条款"]=="2.1.3" and "位置" not in anchor
    assert "面积" in turn["answer"] and "未核准" in turn["answer"]
    assert quote not in wire and "合成文本" not in wire


def test_gate_is_checked_per_unit_and_does_not_license_design(tmp_path):
    literal="养护类型确定为修复养护的设计单元，应开展技术设计，包括结构组合设计和厚度验算。"
    turn,tables,wire=run(tmp_path,["核对PCI与RQI完整性和条文所述修复养护设计单元要求的适用性。"],
                          "条文节选\n"+literal)
    checks=[r for r in tables["规范与随件核对"] if r.get("行号")]
    assert len(checks)==2 and all(r["指标缺项"]=="无" and "待核" in r["设计单元前提"] for r in checks)
    assert literal not in wire and turn["delivery_status"]=="partial"


def test_a_closed_assumption_has_an_independent_deliverable(tmp_path):
    agent=Assistant(tmp_path/"case",client=Stub())
    sid=agent.create_session()
    prompt=("假设沥青路面汇总养护里程为4公里，明细共2条，分别为1.25、2.50公里。"
            "绝对值不超过0.25公里，逐类复核。")
    turn=agent.chat(prompt,session_id=sid)
    assert "委托假设核验" in {a["title"] for a in turn["artifacts"]}
    assert "0.25" in turn["answer"] and "当前未取得" not in turn["answer"]


def test_interpretation_cannot_make_invalid_score_an_observation():
    from pavement_knowledge.agent_v5.orchestration_v5_5.interpretation import source_profile
    p=source_profile([{"PCI":101},{"PCI":"--"},{"PCI":.9,"PCI单位":"比例"},{"PCI":0}])
    assert p["分项有效数"]["PCI"]==1


def test_model_can_choose_a_published_primary_source_but_no_new_fact(tmp_path,monkeypatch):
    from pavement_knowledge.agent_v5.orchestration_v5_5 import private_qwen as q
    headings=["指标与原表核查","分段判断与复核依据"]
    client=q.PrivateQwen(tmp_path/"case.db",q.Endpoint("mock.lan",443,"192.168.0.5","mock-key-value"))
    context={"委托":"请写分段优先级意见和均值。","可选意见":{"check":"核实。"},"可作主项的成果":headings}
    def mock(ep,body):
        schema=json.loads(body)["response_format"]["json_schema"]["schema"]
        assert schema["properties"]["primary"]["enum"]==headings
        reply={"question":"","explanation":"check","outcome":"partial","primary":headings[1]}
        return 200,json.dumps(dict(model=q.MODEL,choices=[dict(finish_reason="stop",message={"content":json.dumps(reply)})])).encode()
    monkeypatch.setattr(q,"_exchange",mock)
    result=client.decide(context,"s",1)
    assert result.primary==headings[1]


def test_score_based_primary_delivery_keeps_table_and_audit_metadata(tmp_path):
    class Lead(Stub):
        def decide(self,context,sid,turn):
            assert "分段判断与复核依据" in context["可作主项的成果"]
            return Decision(outcome="partial",explanation="核对依据见表。",question="",primary="分段判断与复核依据")
    agent=Assistant(tmp_path/"project",client=Lead())
    data="行号,年份,路线,方向,起点m,终点m,长度m,PCI,RQI\n样1,2021,G1,上行,100,200,100,83,77\n样2,2021,G1,上行,200,300,100,91,82\n"
    pid=agent.import_project("案例.csv",data.encode(),"示例","m")["project_id"]
    reply=agent.chat("比较PCI和RQI，给出分期优先级排序和PCI均值。",session_id=agent.create_session(pid))
    assert reply["answer"].index("首批")<reply["answer"].index("均值")
    assert {a["title"] for a in reply["artifacts"]}>={"分段判断与复核依据","指标与原表核查"}
    assert reply["artifacts"][0]["title"]=="分段判断与复核依据"


def test_supplements_are_never_a_second_side_when_original_only():
    from pavement_knowledge.agent_v5.orchestration_v5_5.runtime import _calculate
    rows=[dict(行号="样甲",路面="沥青",构造物="路基")]
    docs="行号|申请路面类型|申请构造物类型\n样甲|沥青|路基"
    item=dict(_calculate("只看原表，核对变更申请与评定的路面类型及构造物。",[],rows,docs))[TITLE]
    assert not item["complete"] and item["rows"][0]["核对状态"]=="待核"
    assert "随件字段" not in item["rows"][0]


def test_selected_attachment_is_shared_across_evidence_consumers():
    from pavement_knowledge.agent_v5.orchestration_v5_5.runtime import _calculate
    from pavement_knowledge.agent_v5.orchestration_v5_5.routing import label_references
    docs="行号|申请路面类型|申请构造物类型\n样甲|沥青|路基"
    materials=docs+"\n\n〔独立随件分隔〕\n\n"+docs.replace("沥青","水泥")
    rows=[dict(行号="样甲",路面="沥青",构造物="路基")]
    links=[dict(filename=x) for x in ("一版.txt","二版.txt")]
    first,second=label_references(["仅使用一版.txt核对变更申请与评定台账。","更正为二版.txt。"],links)
    one=dict(_calculate(first,[],rows,materials,links))[TITLE]["rows"][0]
    two=dict(_calculate(first,[second],rows,materials,links))[TITLE]["rows"][0]
    assert one["核对状态"]=="一致" and two["核对状态"]=="不一致"
