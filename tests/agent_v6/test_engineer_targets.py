import itertools
from dataclasses import replace

import pytest

from pavement_knowledge.agent_v6.decision_template import planning_inputs
from pavement_knowledge.agent_v6.server_v6 import _route_workbench, _v41_request
from pavement_knowledge.agent_v5.schemas import ProjectParameters
from pavement_knowledge.decision_v4_1 import rolling_unified_planner as p
from tests.decision_v4_1.test_decision_v4_1 import unit, THIN


@pytest.mark.parametrize("question,years,rate,mean,cutoff", [
    ("2026至2030年，每年按可评里程加权，要求PQI达到80分及以上的优良路率不低于98%，平均PQI不低于95分。"
     "最低需要五年总资金多少？不要只列原来5000万元的花费。", 5, 98, 95, 80),
    ("只按养后平均PQI这个单目标倒推。2026至2030年每一年按可评里程加权的平均PQI都要达到95分，五年最少需要多少资金？", 5, None, 95, None),
    ("请倒算广东全网2026年度一年期养护最少要投多少钱，能让养后平均PQI按可评里程加权达到95.79分？", 1, None, 95.79, None),
    ("把五年考核目标改为98%和95分，反求最低资金", 5, 98, 95, None),
    ("反求2026年度优等率达到90%的最低投入", 1, 90, None, 90),
])
def test_engineering_commission(question, years, rate, mean, cutoff):
    assert _v41_request(question)
    args = _route_workbench(question, origin=2025)
    assert args["library_years"] == years and args["policy_mode"] == "target_inversion"
    assert (args.get("target_good_rate"), args.get("target_pqi"), args.get("rate_cutoff")) == (rate, mean, cutoff)
    assert args.get("funding_basis") == "minimum"
    params = ProjectParameters(budget_yuan=100, planning={"total_yuan": 400, "annual_yuan": [10]*5, "target_percent": 99.62})
    cfg, req = planning_inputs(args, {"budget_yuan": 50000000, "target_pqi": 95.79, "target_good_rate": 99.62},
                               2025, years, params)
    assert req.total_budget_yuan is None and req.annual_caps_yuan == [None]*years
    assert req.target_rate_pct == rate and req.target_mean_pqi == mean
    assert cfg["kpi_targets"]["高速公路"]["PQI"] is None or rate is not None


def test_joint_minimum_exact_against_all_assignments_and_coverage():
    cfg, request = planning_inputs(dict(target_pqi=83, target_good_rate=70, rate_cutoff=80,
                                       funding_basis="minimum"), {}, 2025, 2, None)
    request.enforce_min_length = False
    units = [unit(i, pci=score, natural_paths={"pci": [score, score-10], "rqi": [85, 84]})
             for i, score in enumerate([78., 85., 95.])]
    # One unknown record is assessed separately. It cannot change the denominators.
    missing = replace(unit(5), input_mode="pci_fallback", is_special=True)
    def exhaustive():
        for choices in itertools.product([None, 0, 1], repeat=len(units)):
            paths = [p.build_natural_paths(u, 2, request.decay_model, cfg) for u in units]
            cost = 0.
            for i, (u, year) in enumerate(zip(units, choices)):
                if year is None:
                    continue
                spec = cfg["treatments"][THIN]
                paths[i] = p.treated_component_series(paths[i], year, spec, 2, request.decay_model,
                                                      request.post_decay_mode, cfg)
                cost += p.unit_variable_cost(u, spec, cfg, request)
                if not i or choices[i-1] != year:
                    cost += spec["setup_yuan"]
            if all(sum(scores) >= 83*len(units) and sum(x>=80 for x in scores) >= .7*len(units)
                   for t in range(2) for scores in [[p._pqi_at(u,v,t,cfg) for u,v in zip(units, paths)]]):
                yield cost
    result = p.run_unified_rolling_plan([*units, missing], request, cfg)
    assert result.metadata["funding_status"] == "minimum_verified"
    assert result.metadata["minimum_required_yuan"] == result.total_spend_yuan == min(exhaustive())
    assert all(row["evaluated_target_met"] and row["unknown_m"] > 0 for row in result.yearly_panel)
    assert all(row["kpi_status"] != "pass" for row in result.yearly_panel)


def test_immutable_bad_section_returns_exact_attainable_ceiling_and_gap():
    cfg, req = planning_inputs(dict(target_pqi=99, funding_basis="minimum"), {}, 2025, 1, None)
    result = p.run_unified_rolling_plan([unit(0, pci=50, is_special=True)], req, cfg)
    assert result.metadata["minimum_required_yuan"] is None and result.metadata["funding_status"] == "infeasible"
    bound = result.metadata["funding_constraints"][0]
    assert bound["attainable"] == pytest.approx(62) and bound["gap"] == pytest.approx(37)
    assert bound["ceiling_exact"] and result.total_spend_yuan == 0


def test_no_identifiable_denominator_never_becomes_zero_minimum():
    cfg, req = planning_inputs(dict(target_pqi=95, funding_basis="minimum"), {}, 2025, 1, None)
    result = p.run_unified_rolling_plan([unit(0, input_mode="pci_fallback")], req, cfg)
    assert result.metadata["funding_status"] == "not_evaluable" and result.metadata["minimum_required_yuan"] is None


def test_one_binding_floor_matches_unreduced_milp_for_variable_length_lanes():
    import random
    from pavement_knowledge.decision_v4_1 import inverse_funding as inv, section_frontier as frontier
    rng = random.Random(31228)
    trials = 0
    for n in range(4, 16):
        cfg, req = planning_inputs(dict(target_pqi=84, funding_basis="minimum"), {}, 2025, 3, None)
        methods = ["TRT_MICRO_SURFACING", "TRT_REHAB_SINGLE_MILL_PATCH", "TRT_ULTRA_BOND_WEARING"]
        pos, us = 0, []
        for i in range(n):
            length = rng.choice([100, 117, 180, 260])
            pci = rng.uniform(76, 90)
            us.append(unit(i, pci=pci, rqi_t=90, start=pos, length=length, safety_recheck=rng.random() < .17,
                           eligible_methods=rng.sample(methods, rng.randint(2, 3)),
                           natural_paths={"pci": [pci, pci-1, pci-8], "rqi": [88, 87, 85]}))
            pos += length
        series = [p.build_natural_paths(u, 3, req.decay_model, cfg) for u in us]
        groups, scores, floors = inv._requirements(us, series, cfg, req)
        binding = [k for k, row in floors.items() if row["need"] > 1e-7]
        if len(binding) != 1:
            continue
        ids = list(range(n))
        standard = inv._joint_model(us, ids, series, cfg, req, groups, scores, floors, [None]*3)
        fast = frontier.optimize(us, ids, series, cfg, req, groups, scores, binding[0], floors[binding[0]], inv._ceiling)
        assert fast[1] == standard[1]
        if fast[1] == "minimum_verified":
            assert sum(c for _, _, c in fast[0].values()) == pytest.approx(sum(c for _, _, c in standard[0].values()))
        trials += 1
    assert trials >= 5


def test_pqi_stock_backlog_and_no_unassessed_reclassification():
    q = "按2026至2030年做梯度治差的资金测算，按PQI低于70的次差路，每年消化期初存量的五分之一，同时消化新增。"
    args = _route_workbench(q, origin=2025)
    assert args["gradient_pqi_cutoff"] == 70
    cfg, req = planning_inputs(args, {}, 2025, 5, None)
    us = [unit(i, pci=90., pqi_t=92., natural_paths={"pci": [90]*5, "rqi": [90]*5}) for i in range(5)]
    us += [unit(6, input_mode="pci_fallback")]
    r = p.run_unified_rolling_plan(us, req, cfg)
    assert all(y["poor_opening_m"] == y["poor_new_m"] == y["spend_yuan"] == 0 and y["unknown_m"] == 100
               for y in r.yearly_panel)
    req.enforce_min_length = False
    us = [unit(i, pci=60., pqi_t=65., natural_paths={"pci": [60]*5, "rqi": [75]*5}) for i in range(5)]
    r = p.run_unified_rolling_plan(us, req, cfg)
    assert r.yearly_panel[0]["poor_opening_m"] == 500
    assert all(y["treated_km"] == .1 and y["spend_yuan"] > 0 for y in r.yearly_panel)
