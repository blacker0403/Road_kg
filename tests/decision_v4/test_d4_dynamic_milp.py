import numpy as np
import pandas as pd
import pytest

from pavement_knowledge.decision_v4 import UNIT, load_config
from pavement_knowledge.decision_v4.dynamic_sectional_milp import (
    DynamicMILP, kpi, matched_constraints, matched_plan, read_network, verify_d1,
)


@pytest.fixture(scope="module")
def network():
    return read_network(load_config())


def synthetic(options, lanes=(1,), length=4, minimum=200):
    template = options.query("treatment_id == 'TRT_MICRO_SURFACING'").iloc[0].to_dict()
    rows = []
    for lane in lanes:
        for i in range(length):
            rows.append(dict(template, segment_id=f"{lane}-{i}", lane=str(lane), lane_position=lane,
                             route_id="R", direction="UP", corridor_id=lane, start_m=100*i, end_m=100*(i+1),
                             length_m=100, min_length_m=minimum, corridor_length_m=100*length,
                             physical_pocket=False, safety_recheck=False, is_transition=False, var_cost_yuan=1000.,
                             setup_yuan=500., predecessor_id=f"{lane}-{i-1}" if i else None,
                             successor_id=f"{lane}-{i+1}" if i+1 < length else None))
    return pd.DataFrame(rows)


def test_d1_pin_and_real_lane_support(network):
    doc, grid, o = network
    assert len(grid) == 14090 and grid.candidate.sum() == 388 and len(doc["outputs_sha256"]) == 10
    assert not set(o[UNIT]).intersection(grid.index[grid.is_special])
    cfg = load_config()
    on = DynamicMILP(o, 5, cfg)
    off = DynamicMILP(o, 5, cfg, lane_coordination=False)
    assert on.nw == off.nw == 0
    np.testing.assert_array_equal(on.metrics["spend"], off.metrics["spend"])
    assert (on.A != off.A).nnz == 0
    cfg["d2"]["d1_provenance_sha256"] = "0"*64
    with pytest.raises(ValueError, match="SHA-256"):
        verify_d1(cfg)


def test_five_year_once_exact_starts_and_gap(network):
    o = synthetic(network[2])
    m = DynamicMILP(o, 5, load_config())
    caps = [2500]*5
    p = m.solve(m.metrics["gain"], caps)
    x, z = m.xz(p.vector)
    assert p.status == "certified" and p.gap <= 1e-4
    assert x.sum() == 4 and z.sum() == 2 and (x.sum(axis=0) <= 1).all()
    np.testing.assert_array_equal(z, x*(1-np.column_stack([np.zeros(5), x[:, :-1]])))
    assert m.logs[-1]["lower_bound"] <= p.bound+1e-8
    with pytest.raises(ValueError, match="Infeasible"):
        m.check(m.vector([0, m.nr]), caps)
    with pytest.raises(ValueError, match="Infeasible"):
        m.check(m.vector([m.run_index[(0, 1)], m.run_index[(2, 3)]]), [5000]*5)


def test_connectors_must_be_anchored_and_pocket_is_physical(network):
    o = synthetic(network[2], length=3)
    o.loc[1, "is_transition"] = True
    m = DynamicMILP(o, 1, load_config())
    assert m.runs == [(0, 1, 2)]
    assert m.solve(m.metrics["gain"], [3400]).vector.sum() == 0
    o = synthetic(network[2], length=1)
    with pytest.raises(ValueError, match="No constructible"):
        DynamicMILP(o, 1, load_config())
    m = DynamicMILP(o.assign(physical_pocket=True), 1, load_config())
    assert m.runs == [(0,)] and m.topology.exempt[0]


def test_adjacent_lane_savings_and_ablation(network):
    cfg = load_config()
    o = synthetic(network[2], lanes=(1, 2), length=2)
    on, off = (DynamicMILP(o, 1, cfg, lane_coordination=flag) for flag in (True, False))
    a, b = on.solve(on.metrics["gain"], [5000]), off.solve(off.metrics["gain"], [5000])
    assert a.vector[-1] == 1 and on.nw == 1 and off.nw == 0
    assert off.totals(b.vector)["spend"] - on.totals(a.vector)["spend"] == 500*cfg["d2"]["shared_tc_share"]
    assert on.xz(on.solve(on.metrics["gain"], [4850]).vector)[0].sum() == 4
    assert off.xz(off.solve(off.metrics["gain"], [4850]).vector)[0].sum() == 2
    assert DynamicMILP(synthetic(network[2], lanes=(1, 3)), 1, cfg).nw == 0
    m = DynamicMILP(o, 5, cfg)
    assert m.totals(m.vector([0, m.nr+1]))["spend"] == 5000


@pytest.mark.parametrize("bridge,cap,bill", [(True, 500000, 477375), (False, 2000000, 1980250)])
def test_safety_rank_and_exact_matched_spend(network, bridge, cap, bill):
    options = network[2]
    m = DynamicMILP(options if bridge else options[~options.is_transition], 1, load_config())
    caps = [cap]
    fixed, reserved, records = m.safety(caps)
    assert fixed and any(r["safety_trigger"] for r in records)
    b = m.baseline("Statutory-MRI-Rank", caps, fixed, reserved)
    x, _ = m.xz(b.vector)
    assert all(x[t, i] == 1 for t, i in fixed)
    assert m.metrics["spend"] @ b.vector == bill <= caps[0]
    p = matched_plan(m, caps, fixed, b)
    assert m.metrics["spend"] @ p.vector == m.metrics["spend"] @ b.vector
    assert m.metrics["gain"] @ p.vector >= m.metrics["gain"] @ b.vector-1e-6
    log = m.logs[-1]
    assert p.status == "certified" and log["gap"] <= 1e-4
    assert log["gap"] == pytest.approx(log["highs_gap"], abs=1e-8)
    assert log["lower_bound"] == pytest.approx(log["interval_dp_bound"])
    assert log["lower_bound"] <= log["upper_bound"] <= log["lower_bound"]*(1+1e-4)
    assert log["seconds"] >= log["solver_seconds"] > 0
    if not bridge:
        raw = m.solve(m.metrics["gain"], caps, fixed, bounds=matched_constraints(m, bill))
        assert raw.status == "certified"
        assert m.metrics["gain"] @ raw.vector <= log["interval_dp_bound"]+1e-6 <= raw.bound+1e-5


def test_jtg5110_length_weights_manski_and_thresholds():
    target = load_config()["kpi_targets"]["高速公路"]
    a = kpi([90, 80, np.nan], [200, 100, 100], target)
    assert a["evaluated_units"] == 2 and a["units"] == 3 and a["unknown_m"] == 100
    assert a["excellent_pct_known"] == pytest.approx(200/3)
    assert [a["excellent_pct_lo"], a["excellent_pct_hi"]] == [50, 75]
    assert [a["mean_pqi_lo"], a["mean_pqi_hi"]] == [65, 90]
    assert a["excellent_pct_status"] == "fail" and a["mean_pqi_status"] == "undetermined"
    b = kpi([90, 89], [88, 12], target)
    assert b["excellent_pct_status"] == "pass" and b["mean_pqi_status"] == "fail"
    assert kpi([90], [1], target)["mean_pqi_status"] == "pass"
    missing = kpi([np.nan], [125], target)
    assert missing["mean_pqi_lo"] == 0 and missing["mean_pqi_hi"] == 100
    assert np.isnan(missing["excellent_pct_known"])
