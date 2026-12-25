from collections import Counter
from itertools import product
import json
from math import log

import duckdb
import pytest

from pavement_knowledge.knowledge_v4_2 import KNOWLEDGE_KIND
from pavement_knowledge.knowledge_v4_2.empirical_voi import (
    EmpiricalBayesPssiPrior, EmpiricalPackagePlanner, inverse_rdi, physical_rut_pass_prior, run_exp_k2_plus,
)
from pavement_knowledge.knowledge_v4_2.holistic_view import load_holistic_view
from pavement_knowledge.knowledge_v4_2.mechanism_screening import MechanismScreening


@pytest.fixture(scope="module")
def pssi_model():
    return EmpiricalBayesPssiPrior().fit()


def test_pssi_history_is_frozen_and_cannot_verify_l2(pssi_model):
    assert pssi_model.train_rows == 11260
    assert max(pssi_model.train_years) == 2024
    assert all(r.year <= 2024 for r in pssi_model.history.values())
    r = next(iter(pssi_model.history.values()))
    assert pssi_model.cfg["probability_bounds"] == [.05, .995]
    assert max(pssi_model.predict(u, 80).probability for u in pssi_model.history.values()) == .995
    for threshold in (80, 85, 90):
        prior = pssi_model.predict(r, threshold)
        for label in (0., 100.):
            assert pssi_model.predict(r._replace(year=2025, pssi=label), threshold) == prior
        assert prior.hist_pssi_year == r.year
        assert prior.beta_interval[0] < prior.beta_mean < prior.beta_interval[1]
        assert prior.knowledge_kind == KNOWLEDGE_KIND and not prior.l2_verified
        assert .05 <= prior.probability <= .995
        beta_only = pssi_model.predict(r, threshold, method="beta_only")
        assert beta_only.probability == max(.05, min(.995, prior.beta_mean))
        cold = pssi_model.predict(r._replace(segment_id="unseen"), threshold)
        assert cold.hist_pssi_year is None and cold.probability == beta_only.probability


def test_holdout_exactly_matches_operational_h2_sources(pssi_model):
    with (pssi_model.h2 / "assessments.jsonl").open(encoding="utf-8") as stream:
        statuses = {r["source_record_id"]: r["status"] for r in map(json.loads, stream)}
    with duckdb.connect(str(pssi_model.db_path), read_only=True) as db:
        measured = dict(db.execute("""
            SELECT i.source_record_id, i.route_id FROM inspections i
            JOIN segment_inspection_mapping m USING (inspection_id)
            WHERE i.evaluation_year = 2025 AND i.pssi IS NOT NULL AND i.pavement_type = 'asphalt'
              AND i.source_table_type = 'PQI' AND m.match_method = 'exact_lane_interval'
        """).fetchall())
    held = pssi_model._read(holdout=True)
    retained = {r.source_record_id for r in held}
    assert len(measured) == 1273 and len(held) == len(retained) == 1203
    assert retained == {k for k in measured if statuses[k] in {"full_5", "pci_fallback"}}
    assert Counter((measured[k], statuses[k]) for k in measured.keys() - retained) == {
        ("G80_GUANGYUN", "quality_blocked"): 70}


def test_out_of_time_calibration(pssi_model):
    report = pssi_model.evaluate_2025()
    assert report["heldout_rows"] == 1203 and report["knowledge_kind"] == KNOWLEDGE_KIND
    assert set(report["thresholds"]) == {80, 85, 90}
    for cutoff, held_pass, train_pass in ((80, 1197, 11090), (85, 1178, 10863), (90, 1103, 10249)):
        scores = report["thresholds"][cutoff]
        assert scores["passes"] == held_pass
        assert scores["global_rate"] == pytest.approx(train_pass / report["train_rows"])
        assert scores["naive_p05"] == pytest.approx(
            dict(brier=.25, log_loss=log(2), ece=held_pass / report["heldout_rows"] - .5))
        assert scores["constant_global_rate"]["ece"] == pytest.approx(
            abs(held_pass / report["heldout_rows"] - scores["global_rate"]))
        for method in ("constant_global_rate", "beta_only", "empirical_bayes"):
            assert set(scores[method]) == {"brier", "log_loss", "ece"}
            for metric in scores[method]:
                assert 0 < scores[method][metric] < scores["naive_p05"][metric]
        assert scores["beta_only"] != scores["empirical_bayes"]
        assert scores["empirical_bayes"]["brier"] == pytest.approx(
            {80: .005263, 85: .020897, 90: .077840}[cutoff], abs=1e-6)
        assert scores["constant_global_rate"]["log_loss"] < scores["empirical_bayes"]["log_loss"]


@pytest.mark.parametrize("rdi,rd", [(100, 0), (90, 10), (80, 10 + 10/3), (30, 30), (0, 40)])
def test_rdi_inverse_censoring_and_provenance(rdi, rd):
    estimate = physical_rut_pass_prior(rdi)
    assert inverse_rdi(rdi) == estimate.mean_rd_lower_mm == pytest.approx(rd)
    assert estimate.right_censored == (rdi == 0)
    assert estimate.knowledge_kind == KNOWLEDGE_KIND and not hasattr(estimate, "rut_depth_mm")


def test_physical_peak_sensitivity_and_missing_rdi():
    assert physical_rut_pass_prior(None).probability == .5
    assert physical_rut_pass_prior(0).probability == 0
    assert physical_rut_pass_prior(100).probability == 1
    lo, mid, hi = (physical_rut_pass_prior(60, rho).probability for rho in (1.3, 1.5, 2.0))
    assert 1 > lo > mid > hi > 0
    for invalid in (-1, 101, True):
        with pytest.raises(ValueError):
            physical_rut_pass_prior(invalid)


@pytest.fixture(scope="module")
def candidates():
    return [u for u in load_holistic_view() if u.candidate]


def test_unit_priors_and_exact_bundle_lift(candidates, pssi_model):
    engine = MechanismScreening()
    # Same route, different priors, one fixed start shared between two units.
    first = candidates[0]
    other = next(u for u in candidates if u.route_id == first.route_id
                 and pssi_model.predict(u).probability != pssi_model.predict(first).probability)
    units = [first, other]
    matrix = [engine.screen_unit(u) for u in units]
    planner = EmpiricalPackagePlanner(units, matrix, prior=pssi_model)
    pooled = EmpiricalPackagePlanner(units, matrix, prior=pssi_model, pssi_method="constant_global_rate")
    assert planner.packages == pooled.packages
    assert set(planner.fields) == set(engine.base.config["test_packages"])
    assert {"base_intact", "dual_point_coring_completed"} <= planner.fields["PKG_CORING"]
    for u in units:
        probs = planner.unit_priors[u.segment_id]
        assert probs["structural_strength_adequate"] == pssi_model.predict(u, 85).probability
        assert probs["pssi"] == pssi_model.predict(u, 80).probability
        assert probs["rut_depth_mm"] == physical_rut_pass_prior(u.facts.get("rdi")).probability
        assert pooled.unit_priors[u.segment_id] == pytest.approx(
            dict(pssi=11090/11260, structural_strength_adequate=10863/11260, rut_depth_mm=probs["rut_depth_mm"]))
        assert not {"pssi", "structural_strength_adequate", "rut_depth_mm"} & u.facts.keys()
    budget = 16000
    # Enumerate all pairs of raw package subsets, including dominated choices.
    packages = sorted(planner.fields)
    bundles = [set(g for g, take in zip(packages, bits) if take) for bits in product([0, 1], repeat=len(packages))]
    optimum = 0.
    for a, b in product(bundles, repeat=2):
        cost = sum(planner.mobile[g] for g in a | b) + sum(planner.price[g] for g in [*a, *b])
        if cost <= budget:
            value = sum(planner.value(planner.profiles[u.segment_id], planner.revealed(s)).objective
                        for u, s in zip(units, (a, b)))
            optimum = max(optimum, value)
    row, orders = planner.solve(budget)
    assert row["objective"] == pytest.approx(optimum) and row["mip_gap"] <= 1e-12
    assert len({o["package_id"] for o in orders}) == sum(o["first_on_route"] for o in orders)
    assert row["tested_units"] == 2 and row["spent_yuan"] <= budget


def test_exp_k2_full_frontier_and_scenarios(candidates, pssi_model):
    results = run_exp_k2_plus(candidates, prior=pssi_model)
    budgets = (50000, 100000, 150000, 200000, 300000, 500000)
    assert results["candidates"] == 388 and len(results["frontier"]) == 5*len(budgets)
    assert len(results["budget_shift"]) == 4*len(budgets)
    assert all(o["knowledge_kind"] == KNOWLEDGE_KIND for o in results["orders"])
    totals, starts = Counter(), Counter()
    for o in results["orders"]:
        key = o["budget_yuan"], o["method"], o["rho"], o["package_count"]
        totals[key] += o["unit_cost_yuan"] + o["mobilisation_cost_yuan"]
        starts[key, o["route_id"], o["package_id"]] += int(o["first_on_route"])
        if o["package_count"] == 4:
            assert o["package_id"] not in {"PKG_BRIDGE_LOAD", "PKG_TUNNEL_CLEARANCE"}
    assert set(starts.values()) == {1}
    for row in results["frontier"] + results["rho_sensitivity"] + results["optional_packages"]:
        key = row["budget_yuan"], row["method"], row["rho"], row["package_count"]
        assert totals[key] == row["spent_yuan"] <= row["budget_yuan"]
        assert row["knowledge_kind"] == KNOWLEDGE_KIND
    for budget in budgets:
        old, pooled, best, cost, field = [r for r in results["frontier"] if r["budget_yuan"] == budget]
        assert [r["method"] for r in (old, pooled, best, cost, field)] == [
            "v4.1_uniform_p05", "constant_global_rate", "v4.2_empirical_bayes_physical",
            "cost_aware_greedy", "single_field_greedy"]
        assert best["objective"] + 1e-6 >= max(r["primary_objective"] for r in (pooled, cost, field, old))
        assert best["rho"] == pooled["rho"] == 1.5
        assert max(best["mip_gap"], old["mip_gap"], pooled["mip_gap"]) <= 1e-12
        assert best["strata"]["bridge_or_tunnel"]["eligible"] == sum(
            u.has_bridge_overlap or u.has_tunnel_overlap for u in candidates)
        sensitivity = [r for r in results["rho_sensitivity"] if r["budget_yuan"] == budget]
        assert [r["rho"] for r in sensitivity] == [1.3, 1.5, 2.]
        expected = [r["expected_rut_above_30_on_laser"] for r in sensitivity]
        assert expected[0] < expected[1] < expected[2]
        expanded, = [r for r in results["optional_packages"] if r["budget_yuan"] == budget]
        assert expanded["package_count"] == 6 and expanded["objective"] + 1e-6 >= best["objective"]
        assert {s["stratum"] for s in results["budget_shift"] if s["budget_yuan"] == budget} == {
            "alligator", "no_or_low_pssi", "bridge_or_tunnel", "older"}
    assert {"PKG_BRIDGE_LOAD", "PKG_TUNNEL_CLEARANCE"} <= expanded["package_counts"].keys()
