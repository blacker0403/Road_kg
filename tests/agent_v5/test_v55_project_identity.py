"""Project identity must be checked before a source can contribute observations."""
from io import BytesIO

import pytest
from openpyxl import Workbook

from pavement_knowledge.agent_v5.orchestration_v5_5 import sources


def _csv(header, first, second):
    return (f"年份,路线,方向,车道,起点m,终点m,PCI,{header}\n"
            f"2024,G1,上行,1,0,100,90,{first}\n"
            f"2025,G1,上行,1,0,100,80,{second}\n").encode()


@pytest.mark.parametrize("header,first,second", [
    ("project_id", "001", "1"),
    ("项目ID", "A", "B"),
    (" 项目 ＩＤ ", "A", ""),
    ("Project ID", "0", " "),
    ("项目标识", "A", "a"),
    ("项目ID,project_id", "A,B", "A,B"),
    ("项目ID,project_id", "A,A", "A,"),
])
def test_project_identity_rejected_before_publication(tmp_path, header, first, second):
    owner = sources.Sources(tmp_path)
    before = owner.projects()
    with pytest.raises(ValueError, match="项目标识") as error:
        owner.import_project("test.csv", _csv(header, first, second), "合成", "m")
    for key in (first + "," + second).split(","):
        if key.strip():
            assert key.strip() not in str(error.value)
    assert owner.projects() == before


@pytest.mark.parametrize("header,first,second", [
    ("工程名称,子项名称,项目编号", "甲,桥梁,1", "乙,路面,2"),
    ("项目ID", "", " "),
    ("项目ID,project_id", "0,0", " 0 ,0"),
])
def test_ordinary_and_single_project_tables_remain_usable(tmp_path, header, first, second):
    owner = sources.Sources(tmp_path)
    project = owner.import_project("test.csv", _csv(header, first, second), "合成", "m")
    rows = owner.read_rows(owner.metadata(project["project_id"]))
    assert [row["PCI"] for row in rows] == [90, 80]


def test_preexisting_mixed_source_cannot_be_read(tmp_path, monkeypatch):
    owner = sources.Sources(tmp_path)
    with monkeypatch.context() as patch:
        # Simulate a project imported before the new boundary check.
        patch.setattr(sources, "check_project_identity", lambda *args: None, raising=False)
        project = owner.import_project("test.csv", _csv("项目ID", "A", "B"), "旧项目", "m")
    with pytest.raises(ValueError, match="项目标识"):
        owner.read_rows(owner.metadata(project["project_id"]))


def test_formula_without_cached_project_id_is_not_an_absent_column(tmp_path):
    book = Workbook()
    for row in _csv("项目ID", "=1", "=2").decode().splitlines():
        book.active.append(row.split(","))
    buf = BytesIO()
    book.save(buf)
    with pytest.raises(ValueError, match="项目标识"):
        sources.Sources(tmp_path).import_project("test.xlsx", buf.getvalue(), "合成", "m")
