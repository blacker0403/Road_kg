"""Single-year interpolation is a derived series, never an observed engineering fact."""
from io import StringIO

from fastapi.testclient import TestClient
import numpy as np
import pandas as pd
import pytest

from pavement_knowledge.agent_v5.data_onboarding import confirm_and_ingest, propose_schema_mapping
from pavement_knowledge.agent_v5.history_interpolation import interpolate, report, scope
from pavement_knowledge.agent_v5.regional_assessment import assessment
from pavement_knowledge.agent_v5.regional_forecast import (
    _lowest_band, _within_band, observations, regional_projection,
)
from pavement_knowledge.agent_v5.server_v5 import API, create_agent_v5_app
from pavement_knowledge.agent_v5.workspace_manager import WorkspaceManager


def panel():
    return pd.DataFrame({"路线编码": "R01", "单元编号": ["A"]*3 + ["B"]*2, "检测年份": [2021,2022,2023,2021,2023],
                         "方向": "上行", "技术等级": "二级公路", "路面类型": "沥青路面", "检测车道": "1",
                         "起点桩号（米）": [0]*3+[1000]*2, "终点桩号（米）": [1000]*3+[2000]*2,
                         "PCI": [74, "-", 70, 78, 72], "PQI": [85, None, 83, 80, 78],
                         "RQI": [82, 0, 81, 85, 87], "MQI": [80, None, 84, 78, 80],
                         "交通量年份": [2021, None, 2023, 2021, 2023]})


def ingest(tmp, data, name="gap", ext="csv", **kwargs):
    file = tmp/f"{name}.{ext}"
    if ext == "xlsx":
        data.to_excel(file, index=False)
    elif ext == "parquet":
        data.to_parquet(file, index=False)
    else:
        data.to_csv(file, index=False)
    return confirm_and_ingest(name, file, propose_schema_mapping(file), projects_root=tmp/"projects", **kwargs)


def test_interpolate_missing_row_and_indicators_with_provenance_and_cutoff(tmp_path):
    meta = ingest(tmp_path, panel())
    m = WorkspaceManager(tmp_path/"projects")
    raw = m.units("gap", history=True)
    assert len(raw) == 5 and raw.pci_standard_t.isna().sum() == 1
    summary = meta.history_coverage["interpolation"]
    assert meta.history_coverage["consecutive_pairs"] == 0
    assert meta.history_coverage["current_history"] == {"2": 2}
    assert summary["cells"] == 7 and summary["missing_rows"] == 1
    assert len(scope(m, meta, through=2022)) == 0
    assert len(scope(m, meta, through=2023, segment_id="A")) == 3
    filled = observations(m, meta, 2023, fill_gaps=True)
    mid = filled[filled.as_of_year.eq(2022)].set_index("segment_id")
    assert mid.pci_standard_t.to_dict() == {"A": 72, "B": 75}
    assert mid.pqi_t.to_dict() == {"A": 84, "B": 79}
    assert mid.rqi_t.to_dict() == {"A": 0, "B": 86}
    assert mid.mqi_t.to_dict() == {"A": 82, "B": 79}
    assert mid.interpolated_pci.all() and mid.traffic_year.isna().all()
    assert len(observations(m, meta, 2023)) == 4  # No estimated supervised labels.
    assert set(observations(m, meta, 2022, fill_gaps=True).as_of_year) == {2021}
    with pytest.raises(ValueError, match="实测 PCI"):
        regional_projection(m, meta, 2022)
    annual = assessment(m,meta,as_of_year=2022)
    assert annual["indicators"]["PCI"]["count"] == 0 and annual["indicators"]["RQI"]["mean"] == 0
    view = regional_projection(m, meta, 2023)
    assert view["annual_interpolations"] == [dict(year=2022, pci_mean=73.5, unit_count=2)]
    assert view["history_support"]["measured_pairs"] == 0 and view["history_support"]["interpolated_pairs"] == 4
    assert view["history_support"]["lowest_band"]["annual_loss"] > 0
    assert [r["year"] for r in view["annual_observations"]] == [2021,2023]
    item = next(x for x in report(m,meta)["examples"] if x["field"] == "pci_standard_t" and x["segment_id"] == "A")
    assert (item["left_source"], item["source_locator"], item["right_source"]) == ("gap.csv!R2","gap.csv!R3","gap.csv!R4")
    assert [item[k] for k in ("left_value","value","right_value")] == [74,72,70]


def test_merge_confirms_after_matching_all_sheets_and_handles_missing_pci_column(tmp_path):
    dataset = panel()
    path = tmp_path/"合并.xlsx"
    with pd.ExcelWriter(path) as book:
        for year in (2023,2021,2022):
            frame = dataset[dataset.检测年份.eq(year)].drop(columns="检测年份")
            if year == 2022:
                frame = frame.drop(columns="PCI")
            frame.to_excel(book, sheet_name=f"{year}年检测", index=False)
    names = [f"{year}年检测" for year in (2023,2021,2022)]
    sheets = [dict(sheet_name=n, mapping=propose_schema_mapping(path,n).mapping) for n in names]
    meta = confirm_and_ingest("merged",path,{},sheets=sheets,projects_root=tmp_path/"projects")
    assert meta.history_coverage["interpolation"]["fields"]["pci_standard_t"] == 2
    audit = scope(WorkspaceManager(tmp_path/"projects"), meta)
    row = audit[audit.field.eq("pci_standard_t") & audit.segment_id.eq("A")].iloc[0]
    assert pd.isna(row.source_column) and row.left_column == row.right_column == "PCI"
    original = path.read_bytes()
    with pytest.raises(ValueError, match="2022年检测.*!R2"):
        confirm_and_ingest("bad",path,{},sheets=sheets[1:],projects_root=tmp_path/"projects")
    assert path.read_bytes() == original and not (tmp_path/"projects/bad").exists()


def test_wide_scores_and_audit_download_are_distinct_from_original(tmp_path):
    data = pd.DataFrame({"路线编码":["R01"],"单元编号":["=SUM(1)"],"2021年PCI":[80],"2022年PCI":[None],"2023年PCI":[70]})
    meta = ingest(tmp_path,data)
    assert meta.history_coverage["interpolation"]["fields"] == {"pci_standard_t": 1}
    with TestClient(create_agent_v5_app(db_dir=tmp_path,mode="offline",enable_tracing=False)) as client:
        url = API+"/projects/gap/interpolations"
        assert client.get(url, params={"through":2022}).json()["cells"] == 0
        assert client.get(url).json()["examples"][0]["value"] == 75
        res = client.get(url,params=dict(download=True)).raise_for_status()
        frame = pd.read_csv(StringIO(res.content.decode("utf-8-sig")))
        assert frame.单元编号.tolist() == ["'=SUM(1)"] and frame.线性插值.tolist() == [75]
        assert frame.loc[0, ["前一年列", "原空值列", "后一年列"]].tolist() == ["2021年PCI", "2022年PCI", "2023年PCI"]
        assert client.get(url.replace("gap","nonexistent")).status_code == 404


@pytest.mark.parametrize("year, value", [(2021,"-"),(2023,"—"),(2022,"坏值"),(2022,101),(2022,-.1)])
@pytest.mark.parametrize("ext", ["csv", "xlsx", "parquet"])
def test_rejects_unfillable_or_invalid_mandatory_values_atomically(tmp_path,year,value,ext):
    df = panel().iloc[:3].copy()
    df.loc[df.检测年份.eq(year),"PCI"] = value
    df.PCI = df.PCI.astype(str)
    with pytest.raises(ValueError,match="标准 PCI.*!R.*补全"):
        ingest(tmp_path,df,ext=ext)
    assert not (tmp_path/"projects/gap").exists()


@pytest.mark.parametrize("col, value", [("检测车道", "2"), ("方向","下行"), ("路面类型", "水泥路面"),
                                       ("终点桩号（米）", 800)])
def test_no_interpolation_across_a_spatial_or_material_change(tmp_path,col,value):
    frame = panel().iloc[:3].copy()
    frame.loc[2,col] = value
    with pytest.raises(ValueError,match="位置不一致|标准 PCI"):
        ingest(tmp_path,frame)


def test_no_extrapolation_chaining_or_replacement_of_zero_and_bad_tokens(tmp_path):
    data = panel().iloc[:3].copy()
    data["PCI"] = [0,0,70]
    data["PQI"] = [80,456,81]
    meta = ingest(tmp_path,data)
    m = WorkspaceManager(tmp_path/"projects")
    assert "pqi_t" not in report(m,meta)["fields"]
    assert m.units("gap",history=True).pci_standard_t.tolist() == [0,0,70]
    values = m.units("gap",history=True)
    values.loc[1,"as_of_year"] = 2024
    values.loc[2,"as_of_year"] = 2025
    filled,audit = interpolate(values)
    assert audit.empty and len(filled) == 3
    values.loc[1,"as_of_year"] = 2022
    values.loc[1,"pci_standard_t"] = np.nan
    assert interpolate(values)[0].pci_standard_t.isna().sum() == 1


def test_lowest_band_training_excludes_calibration_future_missing_and_nonpositive():
    roster = pd.DataFrame(dict(partition=["fit","interval","prob","fit","fit","fit"],
                               retained=[True,True,True,False,True,True], highway_grade="class_2",
                               pavement_type="asphalt", as_of_year=2023,
                               pci_standard_t=[70.,60.,79.,79.,0.,80.],
                               target_pci_standard_t1=[63.,65.,0.,np.nan,0.,0.]))
    fit = _lowest_band(roster,80)
    assert fit["training_pairs"] == 2 and fit["declining_pairs"] == 1
    assert fit["annual_loss"] == pytest.approx(7/130)
    paths = pd.DataFrame(dict(pci_standard_t=[70.,70.,0.,80.],horizon=[1,5,5,1],pci_stabilized_ipcw=[70.,70.,0.,79.],
                              pci_min=[70.,70.,0.,77.],pci_max=[70.,70.,0.,80.]))
    after = _within_band(paths.copy(),fit)
    assert after.pci_stabilized_ipcw.tolist() == pytest.approx([70*(1-7/130),70*(1-7/130)**5,0,79])
    assert after.loc[3,"pci_min"] == 77
    assert _within_band(paths.copy(),_lowest_band(roster.iloc[2:],80)).pci_standard_t.tolist() == [0,80]
    stable = _lowest_band(roster.iloc[1:2],80)
    assert stable["annual_loss"] == 0 and _within_band(paths.copy(),stable).equals(paths)
