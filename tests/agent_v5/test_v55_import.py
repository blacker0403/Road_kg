"""Synthetic import contracts: logical labels, physical locators and raw metric aliases."""
from io import BytesIO

from openpyxl import Workbook
import pytest

from pavement_knowledge.agent_v5.orchestration_v5_5.sources import Sources


@pytest.fixture
def src(tmp_path):
    return Sources(tmp_path/"local")


def read(src, data, sheet=None):
    name = "example.xlsx" if isinstance(data, bytes) else "example.csv"
    payload = data if isinstance(data, bytes) else data.encode("utf-8-sig")
    meta = src.import_project(name,payload,f"合成检测{len(src.projects())}","m",sheet)
    return src.read_rows(src.metadata(meta["project_id"]))


def workbook(sheets):
    book=Workbook()
    book.remove(book.active)
    for name, rows in sheets.items():
        page=book.create_sheet(name)
        for row in rows:
            page.append(row)
    data=BytesIO()
    book.save(data)
    return data.getvalue()


HEADER="年份,路线,起点m,终点m,PCI"
BASE="2031,S78,1000,1100,81"


@pytest.mark.parametrize("label",["原表行号","source_row_number"])
def test_multiline_upstream_id_and_physical_start_are_separate(src,label):
    rows=read(src,f'{HEADER},行号,{label},文件物理行号,说明\n\n{BASE},甲,0009,888,"首行\n续行"\n'
                  '2031,S78,1100,1200,82,乙,0009,777,说明\n')
    assert [x["行号"] for x in rows]==["甲","乙"]
    assert [x["原表行号"] for x in rows]==["0009","0009"]
    assert [x["文件物理行号"] for x in rows]==[3,5]
    assert all("source_row_number" not in x for x in rows)


def test_blank_upstream_is_not_replaced_by_physical_row(src):
    row=read(src,f"{HEADER},原表行号\n{BASE},\n")[0]
    assert row["原表行号"] is None and row["文件物理行号"]==2


@pytest.mark.parametrize("fields,cells",[("PCI值","65"),("标准PCI","54"),("RQI,RQI值","83,0"),
                                        ("横缝原列,横缝密度","0,3.5")])
def test_alias_conflict_rejected_before_publishing(src,fields,cells):
    with pytest.raises(ValueError,match="冲突"):
        read(src,f"{HEADER},{fields}\n{BASE},{cells}\n")
    assert len(src.projects())==1


def test_consistent_equivalent_or_blank_aliases_do_not_erase_values(src):
    rows=read(src,f"{HEADER},PCI值,RQI值,RQI\n{BASE},81.0,,0\n2031,S78,1100,1200,84,,92,\n")
    assert [(r["PCI"],r["RQI"]) for r in rows]==[(81,0),(84,92)]
    assert all("PCI值" not in r and "RQI值" not in r for r in rows)


def test_uncached_alias_formula_is_never_treated_as_a_blank(src):
    payload=workbook({"实测":[HEADER.split(",")+["RQI值","原表行号"],
                           [2031,"S78",1000,1100,81,"=40+30","0017"]],
                      "备选":[HEADER.split(",")+["PCI值"],[2031,"S78",1000,1100,81,90]]})
    row=read(src,payload,"实测")[0]
    assert row["RQI"]=="公式结果不可用" and row["_formula_missing"]
    assert row["原表行号"]=="0017" and row["文件物理行号"]==2
    with pytest.raises(ValueError,match="冲突"):
        read(src,payload,"备选")


def test_file_scope_no_shared_row_or_formula_cache(src):
    header=HEADER.split(",")+["RQI","原表行号"]
    for value in ("=30+4",0,None):
        payload=workbook({"检测":[header,[2031,"S78",1000,1100,81,value,"073"]]})
        row=read(src,payload)[0]
        assert row["文件物理行号"]==2 and row["原表行号"]=="073"
        assert bool(row.get("_formula_missing"))==(value=="=30+4")
        assert row["RQI"]==("公式结果不可用" if value=="=30+4" else value)


def test_different_years_are_not_colliding_aliases(src):
    rows=read(src,"路线,起点m,终点m,2030年PCI,2031年PCI,原表行号\nS78,1000,1100,70,81,004\n")
    assert [(r["年份"],r["PCI"],r["文件物理行号"]) for r in rows]==[(2030,70,2),(2031,81,2)]


def test_alias_conflict_includes_csv_start_line_not_dataframe_index(src):
    data=f'{HEADER},PCI值,说明\n\n{BASE},81,"甲\n乙"\n2031,S78,1100,1200,82,65,核对\n'
    with pytest.raises(ValueError,match="第5行"):
        read(src,data)


def test_ragged_csv_cannot_shift_fields_into_an_implicit_index(src):
    with pytest.raises(ValueError,match="字段多于表头"):
        read(src,f"{HEADER}\n未知列,{BASE}\n")


def test_uncached_formula_cannot_be_replaced_by_an_alias(src):
    data=workbook({"检测":[HEADER.split(",")+["RQI","RQI值"],
                           [2031,"S78",1000,1100,81,"=90-2",88]]})
    with pytest.raises(ValueError,match="冲突"):
        read(src,data)


def test_explicit_unobserved_marker_is_not_a_blank_or_zero(src):
    with pytest.raises(ValueError,match="冲突"):
        read(src,f"{HEADER},RQI值,RQI\n{BASE},未检测,0\n")
    row=read(src,f"{HEADER},RQI值,RQI\n{BASE},未检测,\n")[0]
    assert row["RQI"]=="未检测"


def test_disjoint_alias_outlier_rejected_before_publishing(src):
    with pytest.raises(ValueError):
        read(src,f"{HEADER},RQI,RQI值\n{BASE},90,\n2031,S78,1100,1200,84,,105\n")
    assert len(src.projects())==1


def test_two_upstream_ids_with_different_leading_zeros_conflict(src):
    with pytest.raises(ValueError,match="冲突"):
        read(src,f"{HEADER},原表行号,source_row_number\n{BASE},001,1\n")


def test_dated_alias_and_undated_metric_are_not_copied_backwards(src):
    rows=read(src,"路线,起点m,终点m,2030年PCI值,2031年PCI值,RQI值\nS78,1000,1100,70,81,92\n")
    assert [(x["年份"],x["PCI"],x.get("RQI")) for x in rows]==[(2030,70,None),(2031,81,92)]


def test_uncached_raw_metric_is_marked_and_blank_retains_missing_state(src):
    sheet=workbook({"页":[HEADER.split(",")+["横缝密度","纵缝原列"],
                           [2031,"S78",1000,1100,81,"=22+3",None]]})
    x=read(src,sheet)[0]
    assert x["横缝原列"]=="公式结果不可用" and x["纵缝原列"] is None and x["_formula_missing"]

def test_raw_dashes_blank_zero_and_unobserved_survive_project_import(src):
    from pavement_knowledge.agent_v5.orchestration_v5_5.tabular import analyze_table
    data=read(src,f"{HEADER},RQI,RDI,PBI,SRI\n{BASE},-,0,,未检测\n")
    assert data[0]["RQI"]=="-" and data[0]["RDI"]==0
    output=analyze_table("逐条列出RQI、RDI、PBI、SRI原列及缺项",data)["rows"][0]
    assert output["RQI原始状态"]=="短横线" and output["PBI原始状态"]=="空白"
    assert output["SRI原始状态"]=="未检测" and output["RDI"]==0


def test_project_upload_limit_reaches_source_validation(src,monkeypatch):
    from pavement_knowledge.agent_v5.orchestration_v5_5 import sources
    monkeypatch.setattr(sources,"MIB",1024)
    data=f"{HEADER},备注\n{BASE},".encode()
    payload=data.ljust(100*1024,b"x")
    meta=src.import_project("检测.csv",payload,"上限","m")
    assert src.read_rows(src.metadata(meta["project_id"]))[0]["PCI"]==81
    with pytest.raises(ValueError, match="大小"):
        src.import_project("超限.csv",payload+b"x","超限","m")
    assert len(src.projects())==2


def test_xlsx_expansion_budget_does_not_change_document_budget(monkeypatch):
    from zipfile import ZipFile, ZIP_DEFLATED
    from pavement_knowledge.agent_v5.orchestration_v5_5 import sources
    monkeypatch.setattr(sources,"MIB",1024)
    def bundle(size):
        data=BytesIO()
        with ZipFile(data,"w",ZIP_DEFLATED) as archive:
            archive.writestr("part.xml",b"x"*size)
        return data.getvalue()
    sources._file("原表.xlsx",bundle(500*1024),{".xlsx"},100)
    for ext,mb,expanded in ((".xlsx",100,500),(".docx",10,100)):
        with pytest.raises(ValueError,match="展开"):
            sources._file("资料"+ext,bundle(expanded*1024+1),{ext},mb)
