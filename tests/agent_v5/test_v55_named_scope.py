"""One source-row scope is shared by local tools, handoffs and exported evidence."""
import pytest

from pavement_knowledge.agent_v5.orchestration_v5_5.runtime import Assistant
from pavement_knowledge.agent_v5.orchestration_v5_5.scope import select


def data():
    return [dict(行号=f"摘{n}", 路线="S9", 方向=d, 年份=2024,
                 起点m=n*200, 终点m=(n+1)*200, 构造物=k, PCI=60+n)
            for n,d,k in [(2,"上行","涵洞"),(7,"上行","路基"),(4,"上行","涵洞"),(8,"下行","桥梁")]]


@pytest.mark.parametrize("q", [
    "四条记录中摘2和摘4是涵洞，长各200米。请逐条核对这两段的PCI及等级。",
    "摘4、摘2对应过水构造物。请检查上述2条记录的PCI。",
    "请仅统计摘2与摘4的PCI均值。",
    "范围限定为摘4、摘2，检查桩号。",
])
def test_a_unique_enumerated_subject_binds_the_actual_source_labels(q):
    scope=select([q],data())
    assert [r["行号"] for r in scope.rows]==["摘2","摘4"]
    assert "摘2" in scope.description and "摘4" in scope.description


@pytest.mark.parametrize("q", [
    "其中摘2和摘4是涵洞，核查全表各段等级。",
    "摘2和摘4是涵洞。请核对这两段与其余路段的分差。",
    "摘2和摘4两段有裂缝。请核对这四条记录的PCI。",
    "摘2和摘4有值，摘7与摘8缺测。核对这两段。",
    "以摘2为基期，比较各期PCI。",
    "假设只看摘2的PCI会如何？请仍列全表。",
    "摘2和摘4是涵洞，检查这两段以外的各段。",
    "不要只统计摘2，请核全表。",
])
def test_mentions_hypotheses_or_other_comparison_group_do_not_restrict_scope(q):
    assert select([q],data()).rows==data()


def test_explicit_row_selection_respects_direction_add_replace_clear_and_undo():
    q=["只看上行，行号限定为摘7。","再加入摘4和摘8。"]
    s=select(q,data())
    assert [r["行号"] for r in s.rows]==["摘7","摘4"]
    assert ("行号","摘8") in s.missing_dimensions
    assert select([*q,"改查摘2。"],data()).rows==data()[:1]
    assert select([*q,"撤销上次调整"],data()).rows==data()[1:2]
    assert select([*q,"取消行号限制"],data()).rows==data()[:3]


def test_absent_ambiguous_or_malformed_explicit_labels_never_borrow_other_rows():
    dup=[*data(),data()[0]]
    assert not select(["只查摘20的PCI"],dup).rows
    s=select(["只查摘2和摘4的PCI"],dup)
    assert s.rows==data()[2:3] and "重号" in str(s.missing_dimensions)
    assert not select(["只查摘4至摘2的PCI"],data()).rows
    assert not select(["只查摘2至摘99999999的PCI"],data()).rows
    assert not select(["只查摘2或摘4的PCI"],data()).rows
    assert not select(["只查摘2和摘X的PCI"],data()).rows


def test_inclusive_range_preserves_holes_not_table_positions():
    s=select(["只取摘2到摘4，列出PCI"],data())
    assert s.rows==[data()[0],data()[2]] and ("行号","摘3") in s.missing_dimensions


def test_published_rows_and_summary_are_scoped_before_other_tools(tmp_path):
    assistant=Assistant(tmp_path/"work")
    csv="行号,路线,年份,方向,构造物,起点m,终点m,长度m,PCI,原表PCI等级\n"
    csv+="摘8,S9,2024,上行,桥梁,500,600,100,43,差\n"
    csv+="摘5,S9,2024,上行,隧道,600,700,100,91,优\n"
    csv+="摘6,S9,2024,上行,隧道,700,800,100,93,优\n"
    project=assistant.import_project("s.csv",csv.encode(),"样例","m")
    sid=assistant.create_session(project["project_id"])
    q="三条评定记录中摘5与摘6为隧道。请逐段核对这两段的PCI及原表PCI等级是否完整。"
    r=assistant.chat(q,session_id=sid)
    assert "范围内 2 条" in r["answer"] and "范围内 3 条" not in r["answer"]
    assert r["artifacts"]
    rows=[row for a in r["artifacts"] for row in assistant.artifact(a["artifact_id"],sid)["rows"]]
    assert {row["行号"] for row in rows if row.get("行号")}=={"摘5","摘6"}
    assert "摘8" not in str(rows)
