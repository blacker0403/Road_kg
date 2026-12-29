from dataclasses import replace

import pytest

from pavement_knowledge.prediction_v3_6.profile import build_profile, build_vintage
from pavement_knowledge.prediction_v3_6.router import select_route


@pytest.mark.parametrize(
    "cycles,n,blocks,model",
    [
        (0, 100, 4, "B1_persistence"),
        (1, 99, 4, "Local_Markov"),
        (1, 100, 3, "Local_Markov"),
        (1, 100, 4, "B4-H"),
        (2, 100, 4, "B4-H"),
    ],
)
def test_t08_exact_local_boundaries(panel, cycles, n, blocks, model):
    p = build_profile(build_vintage(panel(n, cycles, blocks=blocks), 2020 + cycles))
    route = select_route(p)
    assert p.history_cycles == cycles and p.natural_pairs == n * cycles
    assert route.model == model and route == select_route(p)
    assert "insufficient_data" not in repr(route)
    if cycles == 1 and model == "B4-H":
        assert "single_cycle_spatial_calibration" in route.warnings
    if cycles == 2:
        assert route.calibration_mode == "prequential_cross_year"


def test_t08_default_routing_and_jump_thresholds(panel):
    p = build_profile(build_vintage(panel(routes=3), 2022))
    b = select_route(p)
    assert (b.scenario, b.model) == ("B1", "Ensemble(B3-H,B4-H)")
    assert set(b.comparators) >= {"B1_persistence", "B2_modified_s_guarded"}
    rich = replace(p, maintenance_events=1, distress_fraction=0.5, f1_available=True)
    assert select_route(rich).model == "B4-F1-H"
    assert select_route(replace(rich, distress_fraction=0.4999)).scenario == "B1"
    assert select_route(replace(rich, route_count=2)).scenario == "B2"
    assert select_route(replace(rich, history_cycles=1)).scenario == "C1"
    assert select_route(replace(rich, history_cycles=1, route_count=2)).scenario == "C2"
    for k, threshold in [
        ("non_c1a_rate", 0.25),
        ("positive_jump_rate", 0.40),
        ("large_jump_rate", 0.10),
        ("jump_rate_change", 0.15),
    ]:
        decision = select_route(replace(p, **{k: threshold}))
        assert "non_stationary_jump_warning" in decision.warnings
        assert (
            "B4-H" in decision.comparators and "B1_persistence" in decision.comparators
        )
        assert (
            "non_stationary_jump_warning"
            not in select_route(replace(p, **{k: threshold - 0.0001})).warnings
        )
    assert select_route(replace(rich, horizon=3)).model == "TwoStage(B4-H)"
    e = select_route(replace(p, horizon=2, missing_age_fraction=0.5))
    assert (
        e.scenario == "E2"
        and e.annual_model == "B4-H"
        and "missing_age_markov_tail" in e.warnings
    )


def test_t28_donor_overlap_open_boundary_and_route_isolation(panel):
    target = panel(1, 0).assign(route_id="G2518", evaluation_year=2022)
    others = panel(180, routes=4, offset=500)
    others.loc[others.segment_id.isin([500, 501]), "route_id"] = "G2518_YUNLUO"
    others.loc[others.segment_id.eq(500), "start_stake_m"] = 99.99
    others.loc[others.segment_id.eq(502), "route_id"] = "G2518"
    v = build_vintage(target, 2022, others)
    assert v.excluded_donor_rows == 6
    assert 501 in set(v.donors.segment_id) and not {500, 502} & set(v.donors.segment_id)
    p = build_profile(v)
    d = select_route(p)
    assert d.use_donors and d.model == "CrossRoute_B4-H"
    assert (
        d.calibration_mode == "donor_loro_cross_year"
        and "donor_overlap_excluded" in d.warnings
    )
    assert not select_route(replace(p, donor_routes=2)).use_donors
    assert not select_route(replace(p, donor_cycles=1)).use_donors
    assert select_route(replace(p, donor_routes=3)).use_donors


def test_t08_missing_components_do_not_cancel_other_predictions(panel):
    p = panel().drop(columns=["rdi", "pavement_age"])
    route = select_route(build_profile(build_vintage(p, 2022), horizon=4))
    assert route.model == "TwoStage(B4-H)"
    assert {
        "missing_age_markov_tail",
        "sparse_metric_support",
        "narrow_age_guard_triggered",
    } <= set(route.warnings)
