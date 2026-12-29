"""A physical project is not hundreds of independent intervention replications."""
from copy import deepcopy
import pytest

from pavement_knowledge.decision_v4_1 import load_config
from pavement_knowledge.decision_v4_1 import treatment_v1 as v1
from pavement_knowledge.decision_v4_1.rolling_unified_planner import treated_component_series

METHOD = "TRT_MICRO_SURFACING"


def case(event, pre=80., post=92., **kw):
    return dict(event_id=event, case_id="unit-"+event, treatment_id=METHOD, event_status="reported",
                can_compute_observational_delta=True, route_id="A", spatial_eval_block_id="A_KM2", length_m=100.,
                before_eval_year=2019, reported_year=2020, after_eval_year=2021, available_year=2021,
                available_time_status="documented", pre_pci_standard=pre, post_pci_standard=post,
                pre_pqi=pre, post_pqi=post, re_maintenance_year=2023,
                subsequent_trajectory_json=[
                    dict(year=2021,pci_standard=post),dict(year=2022,pci_standard=post-1,available_year=2022),
                    dict(year=2023,pci_standard=10,available_year=2023),dict(year=2025,pci_standard=0)]) | kw


def test_event_level_calibration_censors_rework_conflict_future_and_held_donors():
    rows = [case("a",case_id=str(j)) for j in range(30)]
    rows.extend([case("b",post=76.),case("x", event_status="conflict"),case("f",after_eval_year=2025),
                 case("c", route_id="C"),case("z", spatial_eval_block_id="C_KM3"),
                 case("same",before_eval_year=2020),case("unknown",available_year=None),
                 case("other",treatment_id="TRT_SUPER_MICRO_SURFACING"),case("late",available_year=2024)])
    estimates = v1.estimate(rows,load_config(),2023,exclude_route="C",exclude_block="C_KM3")
    item = estimates["methods"][METHOD]
    pci = item["components"]["pci"]
    assert pci["events"] == 2 and pci["pairs"] == 31
    assert pci["median_signed_change"] == pytest.approx(4)
    assert pci["loss_events"] == 2 and pci["median_annual_loss"] == pytest.approx(1)
    assert item["pqi_events"] == 2 and item["pqi_pairs"] == 31
    assert 0 <= pci["recovery_scenario"] <= 1 and pci["decreased_events"] == 1
    assert estimates["causal"] is False and "TRT_SUPER_MICRO_SURFACING" not in estimates["methods"]
    duplicate = v1.estimate(rows+[case("a",case_id="0")],load_config(),2023,exclude_route="C",exclude_block="C_KM3")
    assert duplicate == estimates


def test_retrospective_cases_are_diagnostic_only_and_never_in_the_main_scenario():
    cfg = load_config()
    records = [case("a",available_time_status="unknown_retrospective",available_year=None),
               case("b",available_time_status="unknown_retrospective",available_year=None)]
    primary = v1.estimate(records,cfg,2024)
    retrospective = v1.estimate(records,cfg,2024,retrospective=True)
    assert primary["methods"][METHOD]["pqi_events"] == 0
    assert retrospective["methods"][METHOD]["pqi_events"] == 2
    assert "post_loss" not in cfg["treatments"][METHOD]
    assert v1.scenario(cfg, primary)["treatments"][METHOD]["recovery"] == cfg["treatments"][METHOD]["recovery"]
    with pytest.raises(ValueError, match="回顾"):
        v1.scenario(cfg, retrospective)
    sensitivity = v1.scenario(cfg,retrospective,allow_retrospective=True)
    assert sensitivity["treatments"][METHOD]["post_loss"]["pci"] == pytest.approx(1.)
    assert "post_loss" not in cfg["treatments"][METHOD]


def test_post_treatment_forecast_uses_separate_method_slope_without_double_count():
    cfg = load_config()
    spec = deepcopy(cfg["treatments"][METHOD])
    spec.update(recovery={"pci":.5}, post_loss={"pci":2.},life_years=[3,4])
    original = {"pci":[80.,79.,78.,77.,76.],"rqi":[None]*5}
    result = treated_component_series(original,1,spec,5,"modified_s","nonlinear_retention",cfg)
    assert result["pci"] == pytest.approx([80,89.5,87.5,85.5,76.])
    assert result["rqi"] == [None]*5 and original["pci"][1] == 79
    spec.update(post_loss={"pci":100.})
    post = treated_component_series(original,1,spec,5,"modified_s","nonlinear_retention",cfg)
    assert post["pci"][2:] == original["pci"][2:]


def test_missing_and_proxy_prices_are_separate_and_not_silently_free():
    cfg = load_config()
    info = v1.catalog(cfg, "hi")
    assert info[METHOD]["price_basis"] == "proxy" and info[METHOD]["price_yuan_m2"] == 35
    assert info[METHOD]["source_ref"] == "CREF_012"
    assert info[METHOD]["life_basis"] == "proxy" and info[METHOD]["price_verified"] is False
    cfg["treatments"][METHOD]["price_hi"] = None
    assert not v1.catalog(cfg,"hi")[METHOD]["priced"]
    cfg["treatments"][METHOD]["price_hi"] = float("nan")
    assert not v1.catalog(cfg,"hi")[METHOD]["priced"]

