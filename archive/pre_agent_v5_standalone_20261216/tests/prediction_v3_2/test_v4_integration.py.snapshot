"""Agent V4 isolated preview integration tests for prediction_v3_2."""
import json
import os
from pathlib import Path
import subprocess
from shutil import which

from fastapi.testclient import TestClient
import httpx
import pandas as pd
import pytest

from pavement_knowledge.agent_v4 import EMPTY, ROAD, ROOT, llm_client
from pavement_knowledge.agent_v4.server import create_agent_v4_app

API = "/api/v4"
GUANGYUN = "G80_GUANGYUN_DOWN_B_83200_83300"
YUNLUO = "G2518_YUNLUO_DOWN_D_316300_316400"


@pytest.fixture
def offline_client(tmp_path, monkeypatch):
    from pavement_knowledge.agent_v4 import tools_prediction_v3_2
    if data := os.environ.get("ROADKG_V32_TEST_DATA"):
        monkeypatch.setattr(tools_prediction_v3_2, "DATA", Path(data))
    monkeypatch.setattr(llm_client, "load_llm_settings", lambda root: {})
    monkeypatch.setattr(httpx.HTTPTransport, "handle_request", lambda *a: pytest.fail("External HTTP forbidden"))
    with TestClient(create_agent_v4_app(
        db_dir=tmp_path / "db",
        projects_root=tmp_path / "projects",
        ledger_path=tmp_path / "usage.sqlite3",
        mode="offline",
    )) as client:
        yield client


def _ask(client, sid, message):
    resp = client.post(f"{API}/sessions/{sid}/chat", json={"message": message, "mode": "offline"})
    assert resp.status_code == 200, resp.text
    turn = resp.json()
    assert turn["verification"]["ok"], turn["verification"]
    assert not turn["llm_usage"]
    return turn


def test_v4_four_cases_single_source_and_non_fabrication(offline_client):
    sid = offline_client.post(f"{API}/sessions", json={"project_id": ROAD}).json()["session_id"]

    # 1. Natural 5-year forecast matches /forecast_v3_2 endpoint bit-for-bit
    c1 = _ask(offline_client, sid, f"{GUANGYUN} 如果未来五年不养护，PCI 怎么变化？")
    assert c1["tool_calls"][0]["tool"] == "query_archived_forecast"
    ep = offline_client.get(f"{API}/projects/{ROAD}/forecast_v3_2", params={"segment_id": GUANGYUN}).json()
    tool_v32 = c1["receipts"][0]["result"]["v3_2_preview"]
    assert tool_v32["natural_path"] == ep["natural_path"]
    assert abs(ep["y0"] - 88.96) < 1e-6 and abs(ep["x0_mean"] - 88.541015625) < 1e-6
    x_means = [r["x_mean"] for r in ep["natural_path"]]
    assert all(b <= a for a, b in zip([ep["x0_mean"], *x_means], x_means))
    assert "88.96" in c1["answer"] and "86.41" in c1["answer"] and "单次检测" in c1["answer"]

    # 2. Explicit 2027 Novachip scenario: no fabricated recovery point value
    c2 = _ask(offline_client, sid, "假设 2027 年做 Novachip，与不养护相比如何？")
    assert c2["tool_calls"][0]["tool"] == "predict_pavement_performance"
    iv = c2["receipts"][0]["result"]["v3_2_preview"]["intervention"]
    assert iv["evidence_tier"] == "insufficient_empirical_evidence"
    assert iv["point_estimate"] is None and iv["applied_rho"] is None
    assert iv["pre_inspection_path"][0]["x_mean"] == ep["natural_path"][0]["x_mean"]
    assert "不虚构" in c2["answer"] and "insufficient_empirical_evidence" in c2["answer"]

    # 3. Historical jumps 2020->2021 and 2024->2025
    c3 = _ask(offline_client, sid, "2020 到 2021 年为什么升到 100？2024 到 2025 年为什么只升了 0.43？")
    assert c3["tool_calls"][0]["tool"] == "query_engineering_facts"
    assert "MEVT_00404" in c3["answer"] and "74.17" in c3["answer"] and "0.43" in c3["answer"]

    # 4. Yunluo G2518 stake lookup & suspected_routine_patch
    sid_yl = offline_client.post(f"{API}/sessions", json={"project_id": ROAD}).json()["session_id"]
    c4 = _ask(offline_client, sid_yl, "请核查 G2518 云罗下行 D 车道 K316+300—K316+400 2022 到 2023 年为什么回升？")
    assert c4["constraints"]["segment_ids"] == [YUNLUO]
    assert "8.27" in c4["answer"] and "8.34" in c4["answer"] and "suspected_routine_patch" in c4["answer"]


def test_v4_boundary_cases_and_external_isolation(offline_client):
    # Missing history / no record found
    s_miss = offline_client.post(f"{API}/sessions", json={"project_id": ROAD}).json()["session_id"]
    c5 = _ask(offline_client, s_miss, "请核查 G2518_YUNLUO_DOWN_B_344400_344500 2020 到 2021 年为什么变化？")
    assert "no_record_found" in c5["answer"]

    # Conflict unit
    s_conf = offline_client.post(f"{API}/sessions", json={"project_id": ROAD}).json()["session_id"]
    c6 = _ask(offline_client, s_conf, "请核查 S14_XINYANG_EAST_UP_A_593000_593100 2021 到 2022 年为什么变化？")
    assert "conflict" in c6["answer"]

    # pci_fallback unit: PQI left blank
    s_fb = offline_client.post(f"{API}/sessions", json={"project_id": ROAD}).json()["session_id"]
    c7 = _ask(offline_client, s_fb, "G2518_YUNLUO_DOWN_D_307683_307800 如果未来五年不养护，PCI 怎么变化？")
    assert c7["receipts"][0]["result"]["v3_2_preview"]["input_mode"] == "pci_fallback"
    assert c7["receipts"][0]["result"]["v3_2_preview"]["pqi"] is None
    assert "PQI 留空" in c7["answer"]

    # External project must NOT borrow road_kg_default 5-year paths
    ext_df = pd.DataFrame([
        dict(route_id="EXT-1", segment_id=f"E{i}", direction_code="UP", lane_code="A",
             start_m=100 * i, end_m=100 * (i + 1), as_of_year=2025,
             highway_grade="expressway", pavement_type="asphalt",
             structure_category="subgrade", width_m=3.75,
             pci_standard_t=91.0 - 0.5 * i, rqi_t=90.0, rdi_t=92.0, sri_t=85.0, pbi_t=98.0,
             service_age_years=4 + i, natural_traffic_veh_per_day=8000.0)
        for i in range(6)
    ])
    up = offline_client.post(
        f"{API}/projects/upload",
        files={"file": ("ext.csv", ext_df.to_csv(index=False).encode("utf-8-sig"), "text/csv")},
    ).json()
    offline_client.post(
        f"{API}/projects/ext_demo/confirm_mapping",
        json={"staging_token": up["staging_token"], "mapping": up["proposal"]["mapping"]},
    )
    ext_v32 = offline_client.get(f"{API}/projects/ext_demo/forecast_v3_2", params={"segment_id": "E0"}).json()
    assert ext_v32["status"] == "unavailable" and ext_v32["v3_2_available"] is False


def test_v4_js_v32_renderer_contract(offline_client):
    node = which("node") or "/Applications/ChatGPT.app/Contents/Resources/cua_node/bin/node"
    if not Path(node).is_file():
        pytest.skip("Node required to verify JS renderer")
    nat = offline_client.get(f"{API}/projects/{ROAD}/forecast_v3_2", params={"segment_id": GUANGYUN}).json()
    nov = offline_client.get(
        f"{API}/projects/{ROAD}/forecast_v3_2",
        params={"segment_id": GUANGYUN, "treatment_id": "TRT_NOVACHIP", "treatment_year": 2027},
    ).json()
    sup = offline_client.get(
        f"{API}/projects/{ROAD}/forecast_v3_2",
        params={"segment_id": GUANGYUN, "treatment_id": "TRT_SUPER_MICRO_SURFACING", "treatment_year": 2027},
    ).json()
    source = (ROOT / "app/agent_v4/app.js").read_text().split('document.addEventListener("click"', 1)[0]
    subprocess.run([node, "-"], input=source + "\nconst [nat, nov, sup]=" + json.dumps([nat, nov, sup]) + r""";
const assert = require("node:assert/strict");
const hNat = forecastV32Panel(nat, {segment_id: nat.segment_id}, {v32ShowObs: true});
assert.match(hNat, /prediction_v3_2/);
assert.match(hNat, /88\.96/);
assert.match(hNat, /88\.54/);
assert.match(hNat, /不安排养护/);
const hNov = forecastV32Panel(nov, {segment_id: nov.segment_id}, {v32Treatment: "TRT_NOVACHIP", v32Year: "2027", v32ShowObs: true});
assert.match(hNov, /insufficient_empirical_evidence/);
assert.match(hNov, /不虚构恢复点值/);
const hSup = forecastV32Panel(sup, {segment_id: sup.segment_id}, {v32Treatment: "TRT_SUPER_MICRO_SURFACING", v32Year: "2027", v32ShowObs: true});
assert.match(hSup, /参考恢复率/);
assert.match(hSup, /97\.36/);
assert.match(hSup, /G2518_YUNLUO=354/);
assert.match(hSup, /指定养护预计检测 Y/);
""", text=True, check=True)


def test_v4_remediation_contracts(offline_client, tmp_path, monkeypatch):
    from pavement_knowledge.agent_v4 import tools_prediction_v3_2 as v32_mod
    from pavement_knowledge.agent_v4.tools_prediction import ForecastUnavailable, predict_pavement_performance
    from pavement_knowledge.agent_v4.verifier import verify_answer
    from pavement_knowledge.agent_v4.schemas import ToolReceiptV4

    # 1. Verifier rejects PQI numeric claims on full_5 v3_2_preview & sparse recovery fabrication
    sid_v = offline_client.post(f"{API}/sessions", json={"project_id": ROAD}).json()["session_id"]
    c_nov = _ask(offline_client, sid_v, f"{GUANGYUN} 假设 2027 年做 Novachip，与不养护相比如何？")
    receipts_nov = c_nov["receipts"]
    chk_pqi = verify_answer("PQI=90.0 [E1]", receipts_nov, [], project_id=ROAD)
    assert not chk_pqi.ok and "pci_fallback_pqi" in chk_pqi.errors
    chk_eff = verify_answer("Novachip 可提升 4.5 分 [E1]", receipts_nov, [], project_id=ROAD)
    assert not chk_eff.ok and any("ungrounded_sparse_intervention_effect" in e for e in chk_eff.errors)

    # 2. Historical as_of_year != 2025 rejected in v3_2_intervention
    with pytest.raises(ForecastUnavailable):
        predict_pavement_performance(
            ROAD, segment_id=GUANGYUN, as_of_year=2023,
            overrides={"v3_2_intervention": {"treatment_id": "TRT_NOVACHIP", "treatment_year": 2027}},
        )

    # 3. Cutoff-aware load_v3_2_unit_evidence masks future events & conflicts
    base_ev = pd.read_parquet(v32_mod.DATA / "annual_evidence.parquet", filters=[("segment_id", "=", GUANGYUN)]).iloc[:1].copy()
    base_ev["as_of_year"] = 2021
    base_ev["after_eval_year"] = 2022
    base_ev["conflict_year"] = 2025.0
    base_ev["first_lane_year"] = 2022.0
    base_ev["dated_events"] = "2022:MEVT_EARLY:MEVT_EARLY:TRT_OGFC_10:0|2025:MEVT_LATE:MEVT_LATE:TRT_NOVACHIP:1"
    base_ev.to_parquet(tmp_path / "annual_evidence.parquet", index=False)
    for fname in v32_mod.REQUIRED_FILES:
        if fname != "annual_evidence.parquet":
            (tmp_path / fname).symlink_to(v32_mod.DATA / fname)
    monkeypatch.setattr(v32_mod, "DATA", tmp_path)
    ev23 = v32_mod.load_v3_2_unit_evidence(GUANGYUN, as_of_year=2023)["transitions"][0]
    assert ev23["conflict"] is False and ev23["event_ids"] == "MEVT_EARLY"
    ev25 = v32_mod.load_v3_2_unit_evidence(GUANGYUN, as_of_year=2025)["transitions"][0]
    assert ev25["conflict"] is True and "MEVT_LATE" in ev25["event_ids"]
    monkeypatch.undo()

    # 4. Planner negations, ambiguous micro-surfacing, historical year, traffic scenario & target_year
    sid = offline_client.post(f"{API}/sessions", json={"project_id": ROAD}).json()["session_id"]
    c_neg = _ask(offline_client, sid, f"{GUANGYUN} 2027 年不做 Novachip，未来五年 PCI 怎么变化？")
    assert c_neg["tool_calls"][0]["tool"] == "query_archived_forecast"

    c_amb = _ask(offline_client, sid, f"{GUANGYUN} 假设 2027 年做微表处，与不养护相比如何？")
    assert not c_amb["tool_calls"] and "超级微表处" in c_amb["answer"]

    c_hist = _ask(offline_client, sid, f"{GUANGYUN} 2023 年基线假设 2027 年做 Novachip 会怎样？")
    assert not c_hist["tool_calls"] and "2025" in c_hist["answer"]

    c_high = _ask(offline_client, sid, f"{GUANGYUN} 高增长情景下未来三年不养护，PCI 怎么变化？")
    assert c_high["receipts"][0]["result"]["v3_2_preview"]["scenario"] == "high"
    assert "2028 年期望" in c_high["answer"]

    # 5. Out-of-support empirical intervention disclosure on low-PCI unit
    c_oos = _ask(offline_client, sid, "G0422_XINBO_DOWN_B_851700_851800 假设 2027 年做超级微表处，与不养护相比如何？")
    iv_oos = c_oos["receipts"][0]["result"]["v3_2_preview"]["intervention"]
    assert iv_oos["in_support"] is False and "域外外推" in c_oos["answer"] and iv_oos["routes"] in c_oos["answer"]
