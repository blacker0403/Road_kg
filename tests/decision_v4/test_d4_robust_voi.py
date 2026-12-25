from itertools import product

import numpy as np
import pandas as pd
import pytest

from pavement_knowledge.decision_v4 import OUT, load_config
from pavement_knowledge.decision_v4.dynamic_sectional_milp import DynamicMILP, read_network
from pavement_knowledge.decision_v4.robust_and_voi import RegretMILP, cvar, scenario_set, scenario_values


def test_joint_schema_and_provenance():
    cfg = load_config()
    scenarios = scenario_set(cfg)
    assert cfg["d2"]["scenario_prior"]["knowledge_kind"] == "research_prior_or_scenario"
    keys = ("cqr", "traffic", "cost_basis", "recovery_ci", "life_case")
    assert {tuple(row[k] for k in keys) for row in scenarios} == set(product(
        ["lo", "q50", "hi"], ["baseline", "high"], ["lo", "hi"], ["lo", "hi"], ["lo", "hi"]))
    assert len({r["scenario_id"] for r in scenarios}) == 48
    assert sum(r["weight"] for r in scenarios) == pytest.approx(1)
    assert all(r["weight"] == (1/32 if r["cqr"] == "q50" else 1/64) for r in scenarios)


def test_cvar_convexity_atoms_and_tail():
    p = np.array([.85, .10, .05])
    x, y = np.array([0., 20., 100.]), np.array([80., 0., 40.])
    assert cvar(x, p, .90) == pytest.approx(60.)
    assert cvar(x, p, 0) == pytest.approx(p @ x)
    assert cvar(x, p, .99) == pytest.approx(100.)
    assert cvar(.3*x+.7*y, p, .9) <= .3*cvar(x, p, .9)+.7*cvar(y, p, .9)
    with pytest.raises(ValueError):
        cvar(x, p, 1.)


def test_synthetic_information_and_regret():
    # Two mutually exclusive treatments on a single physical pocket.
    src = pd.read_parquet(OUT/"lcca_v4_options.parquet", filters=[
        ("model", "=", "appendix_c_modified_s_age"), ("retention_mode", "=", "nonlinear")])
    frame = src[src.segment_id.eq(src.segment_id.iloc[0])].head(2).assign(
        lane_position=1, physical_pocket=True, corridor_length_m=100, min_length_m=500,
        pocket_exempt_allowed=True, var_cost_yuan=1000., setup_yuan=500., is_transition=False)
    m = DynamicMILP(frame, 1, load_config())
    values = np.array([[10000., 0.], [0., 16000.]])
    problem = RegretMILP(m, [1500], [], values, [.75, .25])
    assert problem.evpi == pytest.approx(4000)
    assert problem.sample_value([.5, .5]) == 0
    assert problem.sample_value([1, 0]) == pytest.approx(problem.evpi)
    assert 0 < problem.sample_value([.8, .2]) < problem.evpi
    nominal = problem.oracle-values @ problem.nominal.vector
    # At alpha=0.5 the tail mixes a bad state and part of the zero-regret atom.
    mixed = problem.robust(.5)
    assert -mixed.bound*10000 == pytest.approx(8000)
    assert cvar(problem.oracle-values @ mixed.vector, problem.weights, .5) == pytest.approx(8000)
    for alpha in (None, .9):
        p = problem.robust(alpha)
        loss = problem.oracle-values @ p.vector
        assert loss.max() == 10000 < nominal.max()
        assert problem.base - problem.mean @ p.vector >= 0
        assert p.gap <= 1e-4
        assert -p.bound*10000 == pytest.approx(loss.max() if alpha is None else cvar(loss, problem.weights, alpha))


def test_real_subnetwork_evpi_evsi_and_robust_bounds():
    cfg = load_config()
    _, _, options = read_network(cfg)
    subset = options[options.route_id.eq("G0422_XINBO") & options.direction.eq("UP")]
    model = DynamicMILP(subset, 5, cfg)
    caps = [300000]*5
    fixed, _, _ = model.safety(caps)
    states = scenario_set(cfg)
    chosen = [states[k] for k in (0, 7, 18, 29, 35, 47)]
    payoff, gain = scenario_values(model, chosen)
    assert payoff.shape == gain.shape == (6, model.n) and np.isfinite(payoff).all()
    assert np.ptp(gain, axis=0).max() > 0
    p = RegretMILP(model, caps, fixed, payoff, np.full(6, 1/6))
    signal = [.8 if r["recovery_ci"] == "hi" else .2 for r in chosen]
    assert p.evpi+1e-6 >= p.sample_value(signal) >= 0
    nominal = p.oracle-payoff @ p.nominal.vector
    for alpha in (None, .9):
        plan = p.robust(alpha)
        regret = p.oracle-payoff @ plan.vector
        assert p.base-p.mean @ plan.vector >= -1e-5
        assert regret.max() <= nominal.max()+1e-4
        assert plan.gap <= 1e-4
        assert cvar(regret, p.weights, .9) == pytest.approx(regret.max())
