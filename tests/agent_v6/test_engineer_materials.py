"""A related construction method is a search clue, never a price override."""
import json
from pathlib import Path

import pytest

from pavement_knowledge.agent_v6 import material_prices as prices
from tests.agent_v6.test_knowledge_index import material, sparse


def add(project, key, text, *, route="G1", year=2025):
    folder = material(project, key, route=route, available=year)
    (folder/"text.json").write_text(json.dumps([dict(text=text, locator="第 4 页")]))
    return folder


TABLE = "措施 | 超级微表 | 其他工法 | HET-P\n厚度 | 5 | 8 | 12\n价格 | 35元/m2 | 25元/m² | 70～75元/㎡"


@pytest.mark.parametrize("query,body,term", [
    ("微表处", TABLE, "超级微表"), ("稀浆封层", "示例 微表处 35元/平方米", "微表处"),
    ("薄层罩面", "超薄磨耗层参考", "超薄磨耗层"), ("铣刨重铺", "单层挖补试验段", "单层挖补"),
    ("超级微表", "微表处试验", "微表处")])
def test_related_recall_preserves_quote_cutoff_and_scope(tmp_path, query, body, term):
    folder = add(tmp_path, "valid", body)
    add(tmp_path, "future", query, year=2026)
    add(tmp_path, "elsewhere", query, route="G2")
    result = sparse().search_project_documents(tmp_path, query=query, route="G1", as_of_year=2025)
    assert [r["doc_id"] for r in result.rows] == [folder.name]
    assert term in result.rows[0]["text"] and term in result.rows[0]["related_methods"]
    assert result.rows[0]["locator"] == "第 4 页"
    (folder/"withdrawn").touch()
    assert not sparse().search_project_documents(tmp_path, query=query, route="G1", as_of_year=2025).rows


def test_linking_requires_a_unit_and_unambiguous_column_and_does_not_change_chosen_price(tmp_path):
    a = dict(method_id="a", method="微表处", applied_yuan_m2=41., basis="项目报价", units=3)
    b = dict(method_id="b", method="HET-P", applied_yuan_m2=75., basis="参考上限价", units=1)
    rows = [dict(scheduled_method_id=k, route_id="G1", segment_id="u") for k in ("a","b")]
    texts = {"wrong_route": (TABLE, "G2", 2025), "future":(TABLE, "G1", 2027),
             "ambiguous": ("微表处 40元/㎡，超级微表 60元/㎡", "G1", 2025),
             "unknown": ("超级微表 42元/㎡", "G1", None), "bad": ("微表处 30元/m1", "G1", 2025),
             "skew": ("措施 | 超级微表 | HET-P\n价格 | 100元/㎡", "G1", 2025)}
    for key, (body, route, y) in texts.items():
        add(tmp_path, key, body, route=route, year=y)
    source = add(tmp_path, "usable", TABLE, year=2026)
    result = prices.compare_prices(tmp_path, [a,b], rows, 2026)
    assert len(result) == 2
    micro, het = result
    assert (micro["applied_yuan_m2"], micro["document_method"]) == (41, "超级微表")
    assert micro["related"] and micro["doc_id"] == source.name and micro["low"] == micro["high"] == 35
    assert (het["low"], het["high"], het["related"]) == (70, 75, False)
    assert "doc_id" not in a and "doc_id" not in b
    (source/"withdrawn").touch()
    assert not prices.compare_prices(tmp_path, [a,b], rows, 2026)


def test_method_evidence_uses_applied_parameters_and_no_private_price_comment(tmp_path):
    from pavement_knowledge.agent_v6.decision_template import planning_inputs
    from pavement_knowledge.agent_v5.schemas import ProjectParameters
    args = dict(library_years=1)
    key = "TRT_MICRO_SURFACING"
    parameters = ProjectParameters(rates={key:dict(price_lo=38,price_mid=39,price_hi=41,setup_yuan=6400,source="私有报价编号")})
    cfg, req = planning_inputs(args,{},2025,1,parameters)
    row = dict(scheduled_method_id=key,base_price_yuan_m2=41)
    applied = prices.applied_prices([row], cfg, req, parameters)
    assert applied[0]["applied_yuan_m2"] == 41 and "项目" in applied[0]["basis"]
    assert "私有报价编号" not in str(applied)
    cfg, req = planning_inputs(args,{},2025,1,None)
    applied = prices.applied_prices([dict(row,base_price_yuan_m2=35)],cfg,req,None)
    assert "代用" in applied[0]["basis"] and "CREF_012" in applied[0]["basis"]


def test_catalog_recall_does_not_replace_better_original_hits(tmp_path):
    f=add(tmp_path,"catalog", TABLE)
    item=dict(id=f.name, active=True,hits=[],filename="档案.docx")
    assert not prices.catalog_hits(tmp_path,[item],"无关工法")
    [match]=prices.catalog_hits(tmp_path,[item],"微表处")
    assert match["hits"][0]["related_method"] == "超级微表"
    assert "35元/m2" in match["hits"][0]["excerpt"]
    assert prices.catalog_hits(tmp_path,[item],"档案.docx")[0]["id"]==f.name
    assert not prices.catalog_hits(tmp_path,[item],"不存在的内容")



def test_document_quote_with_an_adopted_price_reference_does_not_commission_another_plan():
    import json
    from pavement_knowledge.agent_v6.server_v6 import _v41_request, _workbench_demo

    text = ("打开《养护措施费用》的表格，请按原表列超级微表、超粘磨耗层、就地热再生、Novachip 的价格、"
            "单位和适用条件，区分资料价和方案实际采用价。")
    assert not _v41_request(text)
    message = {"role": "user", "content": "<user_request>" + text + "</user_request>"}
    response = _workbench_demo([message], [], decision_version="v4_1", forecast_version="v3_4")
    tool, = response["tool_calls"]
    assert tool["function"]["name"] == "search_project_documents"
    query = json.loads(tool["function"]["arguments"])["query"]
    assert set(query.split()) == {"超级微表", "超粘磨耗层", "就地热再生", "Novachip"}
    assert _v41_request("用项目资料《养护措施费用》核对超级微表的参考价，预算500万，编制年度养护方案。")
