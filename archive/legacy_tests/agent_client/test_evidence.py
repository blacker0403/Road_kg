"""Local measurements, comparison guards and revision-bound evidence."""

import json

import pytest

from pavement_knowledge.agent_client.context import summarize
from pavement_knowledge.agent_client.conversation import Turn, checked_answer
from pavement_knowledge.agent_client.model import Choice, Operation

from .test_sessions import QUERY, Offline, artifact, client, last, selection, submit


@pytest.mark.parametrize(
    "lhs,rhs,measure", [("G80_GUANGYUN", "G0422_XINBO", "数量"), ("G0422_XINBO", "G80_GUANGYUN", "占比")]
)
def test_c2_02_reversed_relation_must_not_escape(ws, lhs, rhs, measure):
    op = Operation(**QUERY)
    report = ws.query(op, "")
    fact = summarize(ws, op, Turn(plan=ws.folder.name), report)
    bad = ws.aliases[lhs] + "的交集" + measure + "比" + ws.aliases[rhs] + "多。[E1]"
    text, withheld = checked_answer(
        {"choice": Choice(answer=bad), "messages": [], "results": [{"result": report}], "facts": [fact]}
    )
    assert withheld and bad not in text


def test_c2_01_03_04_original_coverage_and_stable_members(ws, tmp_path, monkeypatch):
    with client(ws, tmp_path) as c:
        a = submit(c, action="query", query=QUERY)
        view = last(a, "result")["result"]
        table = artifact(c, view)
        meta = table["population"]
        assert (meta["groups"], meta["matched_groups"], meta["matched_units"]) == (7, 5, 95)
        assert meta["analyzable_units"] + meta["excluded"] == 14824
        assert (table["rows"][1]["metrics"]["examples"], table["rows"][1]["metrics"]["matched_units"]) == (
            40,
            62,
        )
        assert table["evidence"]["snapshot_sha256"] == ws.snapshot_sha
        b = submit(c, a, text="换成车道公里", selection=selection(view))
        length = last(b, "result")["result"]
        t = artifact(c, length)
        assert t["rows"][0]["cells"][1:3] == ["2.300", "75.808"]
        assert t["rows"][1]["cells"][1:3] == ["6.200", "215.560"]
        assert [r["metrics"]["matched_hash"] for r in t["rows"]] == [
            r["metrics"]["matched_hash"] for r in table["rows"]
        ]
        follow = submit(c, b, text="当前表第二行", selection=selection(length))
        assert "6.200 / 215.560 车道公里" in last(follow, "done")["answer"]
        monkeypatch.setattr(ws, "query", lambda *_: pytest.fail("sorting should reuse verified population"))
        resorted = submit(c, follow, text="改按数量排序", selection=selection(length))
        assert last(resorted, "result")["result"]["population"]["measure"] == "lane_km"
        assert table["rows"][0]["claim_id"] != t["rows"][0]["claim_id"]


def test_c2_04_05_intervals_missing_zero_and_empty():
    from pavement_knowledge.agent_client.evidence import (
        amount,
        display_ratio,
        metric_cell,
    )

    a = {
        "route_id": "one",
        "segment_id": "seg",
        "direction": "UP",
        "lane": "A",
        "start_m": 5,
        "end_m": 105,
        "scores": {"sri": 0},
        "status": "full_5",
    }
    b = {**a, "segment_id": "other", "start_m": 85, "end_m": 125}
    d = {**b, "segment_id": "next", "lane": "B", "scores": {"sri": None}, "status": "pci_fallback"}
    assert amount([a, b, d], "lane_km") == 160
    assert amount([a, b, d], "direction_km") == 120
    assert amount([a, {**d, "end_m": None}], "lane_km") is None
    op = Operation(tool="query", metric="sri", lt=1, denominator="measured_units")
    m = metric_cell([a, d], [a], op)
    assert m["denominator"] == 1 and m["missing"] == 1 and m["pci_only"] == 1
    assert display_ratio(m) == "100.00%"
    assert display_ratio(metric_cell([a], [], op)) == "0.00%"
    assert display_ratio(metric_cell([d], [], op)) == "不可计算"
    assert (
        display_ratio(metric_cell([a, d], [a], op.model_copy(update={"denominator": "all_analyzable_units"})))
        == "50.00%"
    )


def test_c2_06_exact_ties_and_truncation():
    from pavement_knowledge.agent_client.claims import extreme
    from pavement_knowledge.agent_client.evidence import display_ratio, rank_rows

    def row(k, n, d):
        return {
            "cells": [k],
            "metrics": {"measure": "units", "unit": "单元", "numerator": n, "denominator": d},
        }

    rows = [row("甲", 10000, 30000), row("乙", 10001, 30002), row("丙", 2, 6)]
    assert len({display_ratio(r["metrics"]) for r in rows}) == 1
    rank_rows(rows, "ratio")
    assert rows[0]["cells"] == ["乙"] and [r["rank"] for r in rows] == [1, 2, 2]
    assert [r["tied"] for r in rows] == [False, True, True]
    assert "仅有局部表" in extreme({"rows": rows, "population": {"groups": 4, "complete": True}}, True)
    assert "并列最高" in extreme({"rows": rows[1:], "population": {"groups": 2, "complete": True}}, True)


@pytest.mark.parametrize(
    "measure,relation,ok",
    [
        ("matched_units", "gt", False),
        ("matched_unit_share", "lt", False),
        ("matched_unit_share", "gt", True),
        ("matched_length", "gt", False),
    ],
)
def test_c2_02_structured_proposals_verify_or_correct(ws, tmp_path, measure, relation, ok):
    proposal = {"source": "E1", "left": "g1", "right": "g2", "measure": measure, "relation": relation}
    model = Offline({"actions": [QUERY]}, {"claims": [proposal]})
    with client(ws, tmp_path, model) as c:
        a = submit(c, text="核查交集", preview="核查交集")
        done = last(a, "done")
        check = done["checks"][0]
        assert check["verified"] is ok and done["withheld"] is not ok
        if measure == "matched_units":
            assert check["error"] == "reversed_relation" and "低于新博" in done["answer"]
        elif measure == "matched_unit_share":
            assert "高于新博" in done["answer"]
        else:
            assert check["error"] == "incompatible_measure"
        assert not any(
            token in json.dumps(model.cards, ensure_ascii=False)
            for token in ("新博", "广云", "G0422", "K55", "snapshot_sha256", "G80_")
        )


def test_c2_07_09_local_rewrite_binds_original_not_last_e1(ws, tmp_path):
    model = Offline()
    with client(ws, tmp_path, model) as c:
        a = submit(c, action="query", query=QUERY)
        v1 = last(a, "result")["result"]
        b = submit(c, a, action="daily")
        v2 = last(b, "result")["result"]
        d = submit(c, b, text="把第一份结果改写成两句话")
        done = last(d, "done")
        assert len(done["bindings"]) == 1 and done["bindings"][0]["view_id"] == v1["view_id"] != v2["view_id"]
        assert done["bindings"][0]["claim_id"] == v1["claim"]["id"] and done["answer"].count("。") == 2
        assert "新博" in done["answer"] and "广云" in done["answer"]
        assert not model.cards
        full = c.get(
            "/api/artifacts/" + v2["artifact_id"], params={"view_id": v2["view_id"], "full": True}
        ).json()
        assert len(full["rows"]) == 2856 and full["cutoff"] == ws.s["fact_cutoff"]


@pytest.mark.parametrize(
    "tool,text,kind",
    [
        ("standards", "规范明确规定必须采用该措施。", "reference_index"),
        ("rolling", "现场实测结果已经证实预测。", "model_prediction"),
        ("trial", "已核定工程预算。", "hypothesis"),
    ],
)
def test_c2_08_index_prediction_hypothesis_never_upgraded(ws, tmp_path, tool, text, kind):
    m = Offline({"actions": [{"tool": tool}]}, {"answer": text + "[E1]"})
    with client(ws, tmp_path, m) as c:
        q = "帮我用示例试算" if tool == "trial" else "请核对证据"
        a = submit(c, text=q, preview=q)
        done = last(a, "done")
        assert done["withheld"] and text not in done["answer"] and a["state"] == "partial"
        assert last(a, "result")["result"]["evidence"]["source_kind"] == kind


def test_c2_09_download_bytes_verify_original_refs(ws, tmp_path):
    import csv
    import io

    with client(ws, tmp_path) as c:
        a = submit(c, action="query", query=QUERY)
        v = last(a, "result")["result"]
        b = submit(c, a, action="daily")
        long = last(b, "result")["result"]
        d = submit(c, b, text="把第一份结果改写成两句话")
        assert "，[E1]" not in last(d, "done")["answer"]
        text = c.get(f"/api/tasks/{d['task_id']}/markdown", params={"revision": 3}).raise_for_status().text
        assert v["evidence"]["evidence_id"] in text and "2.88%" in text and long["title"] not in text
        data = (
            c.get(f"/api/artifacts/{long['artifact_id']}/csv", params={"view_id": long["view_id"]})
            .raise_for_status()
            .content
        )
        reader = csv.DictReader(io.StringIO(data.decode("utf-8-sig")))
        assert len(reader.fieldnames) == len(set(reader.fieldnames)) and "作业范围" in reader.fieldnames
        rows = list(reader)
        assert len(rows) == 2856
        assert rows[0]["作业范围"] == ws.run("daily", "", "", 0, None)["rows"][0]["cells"][-1]
        assert all(
            r["计划版本"] == c.plan and r["范围"] == "全路网" and r["表名"] == long["title"] for r in rows
        )
        assert len({r["行键"] for r in rows}) == 2856


def test_grounded_query_display_counts_and_ratios(ws):
    op = Operation(**QUERY)
    table = ws.query(op, "")
    fact = summarize(ws, op, Turn(plan=ws.folder.name), table)
    route, count, _, share, _ = fact["各组_符合_可分析_占比_缺测"][0]
    assert (count, share) == ("23", "3.03%")
    state = {"messages": [], "results": [{"result": table}], "facts": [fact]}

    def withheld(answer):
        return checked_answer({**state, "choice": Choice(answer=answer + "[E1]")})[1]

    assert not withheld(f"重叠的路段共有5个路段，共95个单元。{route}符合{count}个，占比为{share}。")
    assert withheld("重叠的路段共有6个路段。")
    assert withheld("占比为75.02%")
    assert withheld("共有96个单元。")
    assert withheld("占比为95%")
    assert withheld("重叠的路段共有95个路段。")


def test_numbers_derive_only_from_receipts_and_allowed_years(ws):
    from collections import Counter
    from decimal import Decimal

    from pavement_knowledge.agent_client.claims import unsupported

    fact = summarize(ws, Operation(tool="overview"), Turn(plan=ws.folder.name), ws.run("overview"))
    assert unsupported("7条路段共14,824个网格，14,090个可分析。", {"overview"}, [fact]) is None
    assert unsupported("7条路段", {"overview"}) == "unbound_quantity"
    assert unsupported("合计14,825个网格", {"overview"}, [fact]) == "unbound_quantity"
    facts = [
        {"tool": "rolling", "规划期": [2027], "cutoff": "2025-12-31"},
        {"tool": "standards", "定位索引": [["参考", "JTG 5210—2018"]]},
        {"tool": "rolling", "统计": [Counter({"样本": 17}), 21.5, Decimal("8.00")]},
    ]
    tools = {"rolling", "standards"}
    for text in (
        "2025年、2027年至2031年", "2018年版，另参照 JTG 5142-2019 年版",
        "3项回执，2个工具，17个样本，21.50米，8.0吨",
    ):
        assert unsupported(text, tools, facts) is None
    for text in ("2026年", "2032年", "18个", "8.1吨", "JTG 5142-2019 43处"):
        assert unsupported(text, tools, facts) == "unbound_quantity"


def test_query_only_allows_the_actual_strict_metric_filter():
    from pavement_knowledge.agent_client.claims import unsupported

    facts = [
        {"tool": "query", "查询": {"metric": name, "lt": value}}
        for name, value in (("rdi", 92.0), ("pci_standard", 80))
    ]
    for text in ("RDI 低于 92", "PCI < 80", "rdi 小于92.00分，PCI_standard < 80"):
        assert unsupported(text, {"query"}, facts) is None
    for text in (
        "RDI低于80", "RDI低于92.01", "PCI等于80", "PCI大于80", "PCI > 80", "高于92", "低于92",
        "RDI不低于92", "RDI < 92，路段B较高", "并列", "第一名", "第2名", "比路段A多", "优先实施",
    ):
        assert unsupported(text, {"query"}, facts) == "unbound_comparison"
    assert unsupported("RDI < 92", {"query"}) == "unbound_comparison"


@pytest.mark.parametrize(
    "tool,phrase,reason",
    [
        ("annual", "已签认", "unsupported_engineering_conclusion"),
        ("standards", "规范明确要求", "index_only"),
        ("rolling", "实测", "forecast_only"),
        ("trial", "核定", "hypothesis_only"),
        (None, "现场已确认有 43 处隐患", "missing_local_evidence"),
    ],
)
def test_negation_does_not_cross_clauses_or_mask_later_claims(tool, phrase, reason):
    from pavement_knowledge.agent_client.claims import unsupported

    tools = {tool} if tool else set()
    assert unsupported("不代表" + phrase, tools) is None
    assert unsupported("不代表" + phrase + "。" + phrase, tools) == reason
    assert unsupported("未" + "知" * 14 + phrase, tools) == reason


def test_negated_dispatch_and_general_boundaries():
    from pavement_knowledge.agent_client.claims import unsupported
    from pavement_knowledge.agent_client.model import Pause

    state = {"messages": [], "results": [{}], "facts": [{"tool": "annual"}]}
    answer = "候选登记不等于已批准实施或已派工。[E1]"
    assert checked_answer({**state, "choice": Choice(answer=answer)}) == (answer, False)
    for phrase in ("已派工", "已批准实施，已正式派工。[E1]", "尚未派工，但已正式发布。"):
        with pytest.raises(Pause, match="审批或派工"):
            checked_answer({**state, "choice": Choice(answer=phrase)})
    assert unsupported("以上为通用工程知识，不代表当前路段或本工作区的实测结果", set()) is None
    for phrase in ("路段A", "本工作区有3个单元", "规范原文规定如下", "本项目存在隐患"):
        assert unsupported(phrase, set()) == "missing_local_evidence"


@pytest.mark.parametrize(
    "text",
    [
        "未经审批但已派工。", "不合格项目已批准实施。", "未知状态仍已派工。", "未明原因却已派工。",
        "尚未签认然而已正式下发。", "不代表已批准实施，但是已派工。", "不符合要求的项目已派工。",
    ],
)
def test_review_distant_negation_does_not_authorize_dispatch(text):
    from pavement_knowledge.agent_client.model import Pause

    with pytest.raises(Pause, match="审批或派工"):
        checked_answer({"choice": Choice(answer=text + "[E1]"), "messages": [], "results": [{}],
                        "facts": [{"tool": "annual"}]})


def test_review_numbers_are_not_interchangeable_with_metadata():
    from pavement_knowledge.agent_client.claims import _grounded_numbers, unsupported

    facts = [{"tool": "annual", "候选": 388, "核验列入": 0}]
    assert 1 not in _grounded_numbers(facts, {"annual"})
    for text in ("核验列入1项。[E1]", "共9999单元", "命中数为9999", "核验列入1项，另有1项回执", "2项回执"):
        assert unsupported(text, {"annual"}, facts) == "unbound_quantity"
    assert unsupported("1. 共388个候选。核验列入0项。[E1]", {"annual"}, facts) is None
    assert unsupported("1项回执，1个工具。SMA-13、OGFC-10、JTG 5210—2018", {"annual"}, facts) is None


def test_review_route_and_row_attribution(ws):
    op = Operation(**QUERY)
    turn = Turn(plan=ws.folder.name)
    query = summarize(ws, op, turn, ws.query(op, ""))
    overview = summarize(ws, Operation(tool="overview"), turn, ws.run("overview"))

    def held(text, fact=query):
        return checked_answer({
            "choice": Choice(answer=text + "[E1]"), "facts": [fact], "messages": [], "results": [{}],
        }, ws=ws)[1]

    for text in (
        "路段B的命中数为9999。", "该路段共9999单元。", "路段A命中23个。", "路段A的占比为3.03%。",
        "路段A命中62个，占比3.03%。", "新博 G0422 命中23个。", "路段Z命中23个。", "路段Z有0个。",
        "[g2]命中23个。", "[g99]命中23个。", "路段A命中23个，路段C命中62个。",
    ):
        assert held(text), text
    for text in ("路段C命中23个，占比3.03%。", "新博 G0422 命中62个，占比2.88%。", "[g1]命中23个。",
                 "共95个单元，5个路段命中。", "路段A有62个，路段C有23个。"):
        assert not held(text), text
    assert held("路段A的网格数为1492。", overview)
    assert held("广云共2156个网格。", overview)
    assert not held("广云有1492个网格。", overview)
    length_op = op.model_copy(update={"measure": "lane_km"})
    length = summarize(ws, length_op, turn, ws.query(length_op, ""))
    assert not held("路段A为6.200 / 215.560 车道公里，占比2.88%。", length)


@pytest.mark.parametrize("word", ["领先", "居首", "占优", "位居", "位列", "名列", "排第", "第四名", "第9名", "最大", "最低", "≥", "≤"])
def test_review_unverified_ranking_language(word):
    from pavement_knowledge.agent_client.claims import unsupported

    assert unsupported(f"路段A占比{word}路段C。[E1]", {"query"}, []) == "unbound_comparison"


def test_review_source_kinds_and_missing_forecast_years():
    from pavement_knowledge.agent_client.claims import _grounded_numbers, unsupported

    facts = [{"tool": "rolling", "规划期": list(range(2027, 2032)), "缺预测年份": [2031]}]
    assert 2031 not in _grounded_numbers(facts, {"rolling"})
    for text in ("未来五年均为实测数据。", "2031年已有完整预测。", "2031年预测覆盖完整。", "已预测2031年。"):
        assert unsupported(text, {"rolling"}, facts) == "forecast_only"
    for text in ("预测结果不是实测数据。", "2031年缺少预测。", "2031年尚未预测。", "缺预测年份为2031年。"):
        assert unsupported(text, {"rolling"}, facts) is None
    for text in ("JTG 5210—2018 要求立即翻修。", "JTG/T 5142-01—2021 强制采用。", "条款要求立即实施。"):
        assert unsupported(text, {"standards"}, [{"tool": "standards"}]) == "index_only"
    for word in ("获批", "获准", "通过审批", "已生效", "已立项"):
        for tool in ("trial", "annual"):
            assert unsupported("试排方案已" + word.removeprefix("已") + "。", {tool}, [{"tool": tool}])
    for text in ("广云 G80 共999个网格。", "云罗有隐患。", "新博共32项。", "新阳东实测达标。", "河惠莞已检出病害。"):
        assert unsupported(text, set(), []) == "missing_local_evidence"


def test_review_rewrite_rechecks_quantities_and_percentages():
    previous = {"prior_refs": ["1"], "local": [{"tool": "annual", "核验列入": 0}]}
    state = {"results": [], "messages": [previous], "facts": []}
    for text in ("核验列入999项。", "核验列入1项。", "占比为80%。"):
        assert checked_answer({**state, "choice": Choice(answer=text + "[E1]")})[1]
    assert checked_answer({**state, "choice": Choice(answer="核验列入0项。[E1]")}) == ("核验列入0项。", False)


def test_s22_disclaimers_and_standard_titles_are_not_directives():
    from pavement_knowledge.agent_client.claims import unsupported

    for word in ("不含", "不包含", "不包括"):
        for term in ("实测", "现场实测"):
            assert unsupported(f"仅供预测参考，{word}{term}结论。", {"rolling"}) is None
        assert unsupported(f"{word}实测，但未来五年均为实测数据。", {"rolling"}) == "forecast_only"
    assert unsupported("规范索引：《公路沥青路面设计规范》。", {"standards"}) is None
    assert unsupported("JTG 5421—2018 交通组织设计", {"standards"}) is None
    assert unsupported("设计规范要求立即翻修。", {"standards"}) == "index_only"


def test_s22_descriptive_counts_do_not_authorize_comparisons():
    from pavement_knowledge.agent_client.claims import unsupported

    for word in ("存在", "仍有", "还有", "含有", "包含", "普遍"):
        assert unsupported(f"{word}较多缺测单元", {"query"}, []) is None
        assert unsupported(f"{word}较少缺测单元", {"query"}, []) is None
    for phrase in (
        "路段A占比领先路段C", "路段A的交集数量比路段C多", "下行多于上行", ">", "≥",
        "路段A存在较多于路段C的单元", "存在较多缺测，比路段C多", "显著存在较多", "相对仍有较少",
    ):
        assert unsupported(phrase, {"query"}, []) == "unbound_comparison"


def test_s22_metadata_is_not_a_measurement_or_a_free_number():
    from pavement_knowledge.agent_client.claims import unsupported

    facts = [{"tool": "inventory_check", "网格": 1492}]
    assert unsupported("截至2025-12-31，A1、A2、A3、A4核查full_5，见E1、E2和g1。", {"inventory_check"}, facts) is None
    for token in ("A5", "A19", "XE2", "E999", "g100", "full_50", "not_full_5", "2025-12-30", "999个"):
        assert unsupported(token, {"inventory_check"}, facts) == "unbound_quantity"
    assert unsupported("2025-12-31", {"annual"}, [{"tool": "annual"}]) == "unbound_quantity"


def test_s22_network_ranges_and_multirow_attribution(ws):
    from pavement_knowledge.agent_client.claims import unsupported

    op = Operation(**QUERY)
    turn = Turn(plan=ws.folder.name)
    query = summarize(ws, op, turn, ws.query(op, ""))
    overview = summarize(ws, Operation(tool="overview"), turn, ws.run("overview"))
    facts = [query, overview]
    tools = {"query", "overview"}
    for text in (
        "全路网共 7 条路段（路段A～G）", "路网底册共7条路段（路段A至路段G），合计14090个可分析单元。",
        "路段A-G共7条路段。", "路段D、路段E 无匹配单元（0/920、0/796）",
        "[g1]、[g2]分别命中23个和62个。", "路段A符合62个，全网合计95个。",
    ):
        assert unsupported(text, tools, facts, ws=ws) is None, text
    for text in ("路段A符合23个", "路段D、路段E 命中23个", "路段D、路段Z共0个", "[g1]、[g99]有23个",
                 "路段A～G共999个", "路段D、路段E共999个"):
        assert unsupported(text, tools, facts, ws=ws) == "unbound_quantity", text


def test_s22_previous_receipts_cannot_override_local_rows_or_current_restrictions():
    from pavement_knowledge.agent_client.claims import unsupported

    prior = [{"tool": "overview", "按路段": {"路段A": {"网格": 19}, "路段C": {"网格": 23}}},
             {"tool": "annual", "核验列入": 8}, {"tool": "materials", "份数": 4}]
    current = [{"tool": "overview", "按路段": {"路段A": {"网格": 62}}},
               {"tool": "annual", "核验列入": 0}, {"tool": "rolling", "缺预测年份": [2031]}]
    tools = {f["tool"] for f in current}

    def reason(text):
        return unsupported(text, tools, current, prior_facts=prior)

    assert reason("路段A上轮19个。路段A本轮62个。另有8条和4份材料。") is None
    for text in ("路段A符合23个", "路段A有19个和62个", "核验列入8项", "2031年", "合计999项"):
        assert reason(text) == "unbound_quantity", text
    assert reason("2031年已有完整预测。") == "forecast_only"


def test_s22_conditional_offers_do_not_mask_local_assertions():
    from pavement_knowledge.agent_client.claims import unsupported

    for prefix in ("如需", "若需", "如果需", "如要", "若要", "如针对", "若针对"):
        offer = f"{prefix}本工作区已有单元的检测资料，请指定范围。"
        assert unsupported(offer, set()) is None
        assert unsupported(offer + "现场已确认有 43 处隐患。", set()) == "missing_local_evidence"
    for text in ("不代表工作区实测；如需针对具体路段或单元，可再查询。", "不代表现场实测;有条件时复查。",
                 "本工作区的单元与条路段", "不含现场实测结论。"):
        assert unsupported(text, set()) is None
    for text in ("现场已确认有 43 处隐患。", "广云 G80 共999个网格。", "本项目处于施工期。", "本工作区包含未复核材料。"):
        assert unsupported(text, set()) == "missing_local_evidence"


def test_s22_checked_answer_uses_only_receipt_counts_from_history():
    messages = [
        {"local": [{"tool": "materials", "份数": 4}], "answer": "附注999项。"},
        {"local": [{"tool": "trace_source", "来源条目数": 8}], "answer": ""},
    ]
    state = {"facts": [{"tool": "annual", "核验列入": 0}], "messages": messages, "results": [{}]}
    valid = "前两轮有4份材料和8条来源，本轮核验列入0项。[E1]"
    assert checked_answer({**state, "choice": Choice(answer=valid)}) == (valid, False)
    for text in ("前轮有999项。[E1]", "本轮核验列入8项。[E1]", "前轮占比为8%。[E1]"):
        assert checked_answer({**state, "choice": Choice(answer=text)})[1]
    messages[-1]["prior_refs"] = ["1"]
    rewrite = dict(state, facts=[], results=[], choice=Choice(answer="有4份材料。[E1]"))
    assert checked_answer(rewrite)[1]


def test_s23_query_caveats_and_qualified_thresholds():
    from pavement_knowledge.agent_client.claims import unsupported

    facts = [{"tool": "query", "查询": {"metric": "pci_standard", "lt": 80},
              "各组_符合_可分析_占比_缺测": [["路段G", "0", "6076", "0.00%", "0"]]}]
    for text in (
        "重叠数量不等于维修或投资结论",
        "占比按可分析单元计算，缺测单元未纳入分母；缺测较多的路段（如路段G）占比可能变化",
        "全网按路段统计 PCI 标准分低于 80 的单元分布",
        "缺失较多，缺口较少，漏测较多。", "占比受高速公路长度影响", "比例随高程变化",
        "对比数据来自高速公路", "配比受高温影响", "按比率统计，注意高温", "比值与高程无关",
    ):
        assert unsupported(text, {"query"}, facts) is None, text
    for qualifier in ("标准分", "标准值", "标准", "指标", "指标值", "得分", "指数", "值"):
        for operator in ("低于", "小于", "<"):
            valid = f"PCI {qualifier}严格{operator} 80"
            assert unsupported(valid, {"query"}, facts) is None
            assert unsupported(valid, {"query"}, []) == "unbound_comparison"
            assert unsupported(valid.replace("PCI", "RDI"), {"query"}, facts) == "unbound_comparison"
    for text in (
        "路段A 等于 路段B", "路段A 比路段B 高", "路段A 相比路段B 高", "路段A 缺测较多于路段B",
        "路段B 高于路段G", "PCI 标准分低于 75", "PCI 标准分高于 80", "PCI 等于 80",
        "相对缺测较多", "明显缺失较少", "显著缺口较多", "漏测较少比路段B好",
        "占比最高", "占比最低", "并列", "排名", "不等于已复核，但路段A比路段B多",
    ):
        assert unsupported(text, {"query"}, facts) == "unbound_comparison", text


def test_s23_negated_attribution_stays_bound_to_approval():
    from pavement_knowledge.agent_client.claims import _has_affirmative, unsupported
    from pavement_knowledge.agent_client.model import Pause

    state = {"facts": [{"tool": "check_register"}], "messages": [], "results": [{}]}
    for text in (
        "也不能把候选或草案视为已批准实施", "候选清单不能视作已批准实施",
        "不得将本年度养护项目候选清单看作已批准实施",
        *(f"不能把清单{verb}已批准实施" for verb in ("当作", "认作", "算作", "作为")),
    ):
        assert not _has_affirmative(text, "已批准实施")
        assert checked_answer({**state, "choice": Choice(answer=text)}) == (text, False)
    for text in (
        "把候选视为已批准实施", "不能派工，但已批准实施", "不能把候选视为已批准实施，但已派工",
        "候选清单不能视作已批准实施。已批准实施", "不能将候选清单、视为已批准实施",
        "不能把候选视为已批准实施，然而已正式批准实施",
    ):
        with pytest.raises(Pause, match="审批或派工"):
            checked_answer({**state, "choice": Choice(answer=text)})
    assert unsupported("把候选视为已批准实施", {"annual"}) == "unsupported_engineering_conclusion"
