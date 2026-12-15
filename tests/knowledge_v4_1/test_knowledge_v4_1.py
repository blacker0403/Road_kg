"""Phase A. Regression numbers belong in acceptance tests, never in the algorithms."""
from collections import Counter, defaultdict
from copy import deepcopy
import csv
from functools import lru_cache
from itertools import product
import json
from math import fsum

import duckdb
import pandas as pd
from pydantic import ValidationError
import pytest
import yaml

from pavement_knowledge.core.hashing import sha256
from pavement_knowledge.core.manifests import published_path, release_path, verify_archived_manifests
from pavement_knowledge.knowledge_v4_1 import OUT, ROOT, RULES, load_config
from pavement_knowledge.knowledge_v4_1.combinatorial_voi import PackagePlanner, expected_gain
from pavement_knowledge.knowledge_v4_1.deontic_screening import Screening
from pavement_knowledge.knowledge_v4_1.network_adapter import NetworkAdapter, load_operational_benchmark
from pavement_knowledge.knowledge_v4_1.pcst_packer import pack_pcst, pack_result
from pavement_knowledge.knowledge_v4_1.verbatim_audit_v4_1 import LEVELS, audit, check_span

MICRO = "TRT_MICRO_SURFACING"
FOG = "TRT_CAP_FOG_SEAL"
HOT = "TRT_HOT_IN_PLACE_RECYCLING"
OVERLAY = "TRT_NOVACHIP"
BASE = dict(highway_grade="expressway", pavement_type="asphalt", pci=96., rqi=96., rdi=96., sri=88.)
CORE = dict(pssi=80, original_asphalt_thickness_mm=70, recycling_depth_mm=40, distress_within_recycling_depth=True)
RAP = dict(aged_asphalt_content_pct=3.8, aged_asphalt_penetration_01mm=20, rap_max_particle_size_ok=True)


@pytest.fixture(scope="module")
def engine():
    return Screening()


@pytest.fixture(scope="module")
def network():
    return load_operational_benchmark(ROOT)


def json_output(name):
    return json.loads((OUT / name).read_text())


def csv_output(name):
    with (OUT / name).open(newline="", encoding="utf-8") as stream:
        return list(csv.DictReader(stream))


def test_exact_edition_lines_and_complete_inventory():
    checked = audit()
    assert checked["passed"] and not checked["failed"] and checked["mismatches"] == 0 and checked["spans"] == 127
    assert checked == json_output("normative_audit_v4_1.json")
    doc = yaml.safe_load(RULES.read_text())
    old = yaml.safe_load((ROOT / "ontology/rules/verified_standard_rules_v4.yaml").read_text())
    assert {r["id"] for r in old["rules"]} <= {r["id"] for r in doc["rules"]}
    assert {r["transform_version"] for r in doc["rules"]} == {"knowledge_v4_1"}
    assert {c["deontic_level"] for r in doc["rules"] for c in r["conditions_ast"]["conditions"]} == LEVELS
    path = "data/standard/JTG_T 5521-2019 公路沥青路面再生技术规范_节选核验.md"
    line = (ROOT / path).read_text().splitlines()[182]
    assert "≤设计级配允许的最大粒径" in line
    assert check_span(path + "#L183", line)
    assert not check_span(path + "#L182-L183", line)
    assert not check_span(path + "#L183", line.replace("≤", "<"))
    assert not check_span(path + "#L183", line.replace(" ", ""))
    assert not check_span(path + "#L183", line[:12])
    assert not check_span(path + "#L183-L9999", line)


@pytest.mark.parametrize("mutation", ["line", "clause", "review", "missing", "level", "rule_id", "empty"])
def test_reject_bad_bindings_and_unsigned_rules(mutation, tmp_path):
    doc = yaml.safe_load(RULES.read_text())
    rule = doc["rules"][0]
    if mutation == "line":
        rule["source_spans"][0]["raw_source_excerpt"] += " "
    elif mutation == "clause":
        rule["source_clause_id"] = doc["rules"][1]["source_clause_id"]
    elif mutation == "review":
        rule["review_status"] = "pending_review"
    elif mutation == "missing":
        doc["rules"].pop(0)
        doc["rule_count"] -= 1
    elif mutation == "rule_id":
        rule.pop("rule_id")
    elif mutation == "empty":
        rule["conditions_ast"]["conditions"] = []
    else:
        rule["conditions_ast"]["conditions"][0]["deontic_level"] = "unreviewed"
    path = tmp_path / "bad.yaml"
    path.write_text(yaml.safe_dump(doc, allow_unicode=True))
    assert not audit(path)["passed"]
    with pytest.raises(ValueError):
        Screening(load_config() | {"rules_path": str(path)})


@pytest.mark.parametrize("grade,tid,floor,window", [
    ("expressway", MICRO, 85, 90), ("class_1", MICRO, 80, 85), ("class_2", MICRO, 80, 85),
    ("expressway", FOG, 90, 93), ("class_1", FOG, 88, 90), ("class_2", FOG, 88, 90),
    ("expressway", OVERLAY, 85, 88), ("class_1", OVERLAY, 80, 83), ("class_2", OVERLAY, 80, 83),
    ("class_3", OVERLAY, 75, 80), ("class_4", OVERLAY, 75, 80),
    ("class_2", "TRT_CHIP_SEAL", 80, 82), ("class_3", "TRT_FIBER_SEAL", 75, 80),
    ("class_4", "TRT_COMPOSITE_SEAL", 70, 75), ("class_1", "TRT_THIN_OVERLAY", 75, 80)])
def test_floors_windows_and_linear_ramp(engine, grade, tid, floor, window):
    def screen(value):
        return engine.screen(tid, BASE | dict(highway_grade=grade, pci=value))
    assert screen(floor-.01).region == "NEG"
    bottom, mid, top = (screen(x) for x in (floor, (floor+window)/2, window))
    assert bottom.region == mid.region == "BND_ADVISORY"
    assert not bottom.obstacles and bottom.advisory_deviations[0]["score"] == 0
    assert mid.advisory_deviations[0]["score"] == pytest.approx(.5)
    assert bottom.S_adv < mid.S_adv < top.S_adv == 1
    assert bottom.Bel_hard == mid.Bel_hard == top.Bel_hard
    assert mid.Bel_eff == pytest.approx(mid.Bel_hard * (1 - .25 * (1 - mid.S_adv)))


def test_dash_and_footnote_are_not_numeric_thresholds(engine):
    assert engine.screen(MICRO, BASE | dict(highway_grade="class_3", pci=79, rdi=0)).region == "BND_ADVISORY"
    assert engine.screen(MICRO, BASE | dict(highway_grade="class_4", pci=80, rdi=0)).region == "POS_L1"
    assert engine.screen(FOG, BASE | dict(highway_grade="class_4", sri=0)).region == "POS_L1"
    assert engine.screen(FOG, BASE | dict(highway_grade="class_2", sri=69.9)).region == "NEG"
    assert engine.screen(FOG, BASE | dict(highway_grade="class_1", sri=70)).region == "BND_ADVISORY"
    assert engine.screen(OVERLAY, BASE | dict(highway_grade="class_1", rdi=79)).region == "BND_ADVISORY"
    assert engine.screen(OVERLAY, BASE | dict(highway_grade="class_2", rdi=79)).region == "POS_L1"
    assert engine.screen(HOT, BASE | dict(highway_grade="class_4")).region == "NEG"
    assert engine.screen("TRT_CHIP_SEAL", BASE).region == "NEG"
    assert engine.screen(FOG, BASE | dict(aggregate_type="acidic_rock")).region == "NEG"


@pytest.mark.parametrize("rdi,expected", [(59.99, "BND_ADVISORY"), (60, "POS_PRETREAT"),
                                          (89.999, "POS_PRETREAT"), (90, "POS_L1")])
def test_rut_note_a_and_observed_resolution(engine, rdi, expected):
    decision = engine.screen(MICRO, BASE | dict(rdi=rdi))
    assert decision.region == expected
    assert decision.requires_pretreatment == (60 <= rdi < 90)
    if decision.requires_pretreatment:
        assert decision.pretreatment_codes == ["PRE_MICRO_RUT_FILL"]
        verified = engine.screen(MICRO, BASE | dict(rdi=rdi, rut_filled_before_sealing=True))
        assert not verified.requires_pretreatment
        assert verified.region == "BND_ADVISORY"


def test_depth_only_excludes_direct_filling(engine):
    for mode in (None, "surface_seal", "direct_rut_filling"):
        facts = BASE | dict(treatment_application_mode=mode, untreated_severe_crack_or_pothole=False)
        at = engine.screen(MICRO, facts | dict(rut_depth_mm=30))
        assert at.region == "POS_FULL" and at.l2_verified and at.U == 0
        above = engine.screen(MICRO, facts | dict(rut_depth_mm=30.01))
        if mode == "direct_rut_filling":
            assert above.region == "NEG" and above.obstacles and above.Bel == above.Pl == above.U == 0
        else:
            assert above.region == "POS_PRETREAT" and above.pretreatment_codes == ["PRE_MILL_OR_RUT_REPAIR"]
            assert not above.obstacles
    low = engine.screen(MICRO, BASE | dict(pci=84.99, rut_depth_mm=32))
    assert low.region == "NEG" and not low.l2_verified
    both = engine.screen(MICRO, BASE | dict(rut_depth_mm=31, rdi=70))
    assert both.pretreatment_codes == ["PRE_MILL_OR_RUT_REPAIR"]
    assert engine.screen(OVERLAY, BASE | dict(untreated_heavy_deformation=True)).region == "POS_PRETREAT"
    assert engine.screen(OVERLAY, BASE | dict(structural_strength_adequate=False)).region == "NEG"


@pytest.mark.parametrize("field", list(CORE))
def test_hir_never_verifies_missing_core(engine, field):
    data = BASE | CORE | RAP
    complete = engine.screen(HOT, data)
    assert complete.region == "POS_FULL" and complete.l2_verified
    data.pop(field)
    d = engine.screen(HOT, data)
    assert d.region == "POS_L1" and not d.l2_verified and field in d.min_verification_set
    assert not d.obstacles and d.Bel_hard <= .65 and d.U_hard >= .35
    assert engine.screen(HOT, BASE | CORE).l2_verified  # only L3 RAP checks remain


def test_hir_ratio_design_limit_and_soft_checks(engine):
    d = engine.screen(HOT, BASE | CORE | RAP | dict(pssi=79, original_asphalt_thickness_mm=69))
    assert d.region == "BND_ADVISORY" and d.l2_verified and d.S_adv < 1
    assert {x["field"] for x in d.advisory_deviations} == {"pssi", "original_asphalt_thickness_mm"}
    for failure in [dict(aged_asphalt_penetration_01mm=19), dict(aged_asphalt_content_pct=3.79),
                    dict(rap_max_particle_size_ok=False)]:
        assert engine.screen(HOT, BASE | CORE | RAP | failure).region == "NEG"
    compared = BASE | CORE | dict(rap_max_particle_size_mm=31.5, design_max_particle_size_mm=31.5)
    assert engine.screen(HOT, compared).region != "NEG"
    assert engine.screen(HOT, compared | dict(design_max_particle_size_mm=31.49)).region == "NEG"
    with pytest.raises(ValueError, match="Conflicting"):
        engine.screen(HOT, compared | dict(rap_max_particle_size_ok=False))


@pytest.mark.parametrize("scheme", ["equal", "tier", "tier_steep"])
def test_support_mass_discount_and_missing_hard_fields(engine, scheme):
    d = engine.screen(OVERLAY, BASE | dict(pci=None, rqi=86), weights=scheme)
    assert d.region == "BND_L1_MISSING" and "pci" in d.l2_missing and not d.l2_verified
    assert 0 < d.Bel_eff <= d.Bel == d.Bel_hard < d.Pl == d.Pl_hard == 1
    assert d.U == d.U_hard == d.Pl - d.Bel
    assert fsum(w for _, w in d.hard_terms) == pytest.approx(d.U)
    a = engine.screen(OVERLAY, BASE | dict(pci=86), weights=scheme, lambda_adv=0)
    b = engine.screen(OVERLAY, BASE | dict(pci=86), weights=scheme, lambda_adv=1)
    assert a.Bel_eff == a.Bel and b.Bel_eff == pytest.approx(a.Bel * b.S_adv)
    assert a.U < d.U
    c = engine.screen(OVERLAY, BASE | dict(treatment_thickness_cm=2.5))
    assert c.region == "NEG" and c.obstacles[0]["field"] == "treatment_thickness_cm"


@pytest.mark.parametrize("bad", [dict(pssi=True), dict(pci=-1), dict(sri=101), dict(rdi=float("inf")),
                                 dict(rap_max_particle_size_ok=1), dict(treatment_application_mode="typo")])
def test_typed_observations(engine, bad):
    with pytest.raises(ValidationError):
        engine.screen(HOT, BASE | bad)


def test_external_table_and_parquet_roundtrip(tmp_path):
    cfg = load_config()
    cfg["column_map"].update({"road": "route_id", "roughness_score": "rqi"})
    df = pd.DataFrame([
        dict(road="N-Ø", start_m=0., end_m=19.25, highway_grade="class_2", pavement_type="asphalt",
             pci_standard=86., roughness_score=90., lane_code="X"),
        dict(road="N-Ø", start_m=0., end_m=19.25, highway_grade="class_2", pavement_type="asphalt",
             pci_standard=None, roughness_score=87., lane_code="Y"),
        dict(road="地方案例甲", start_m=1020., end_m=2310., highway_grade="class_4", pavement_type="cement",
             pci_standard=80., roughness_score=80., concrete_only_light_cracks=True)])
    n = NetworkAdapter.from_dataframe(df, cfg)
    path = tmp_path / "test.parquet"
    df.to_parquet(path)
    assert n.units == NetworkAdapter.from_parquet(path, cfg).units
    assert len({u.segment_id for u in n}) == len(n)
    assert [u.candidate for u in n] == [True, False, True]
    assert n[1].candidate_state == "unknown" and "pci" not in n[1].facts
    s = Screening(cfg)
    assert s.screen(FOG, n[1].facts).region == "NEG"  # known RQI below its floor dominates missing PCI
    assert s.screen(MICRO, n[1].facts).region == "BND_L1_MISSING"
    assert s.screen(MICRO, n[2].facts).region == "NEG"
    concrete = s.screen_unit(n[2])
    assert next(d for d in concrete if d.treatment_id == "TRT_CONCRETE_CRACK_SEAL").region == "POS_FULL"
    assert all(s.catalog[d.treatment_id]["pavement_type"] == "cement" for d in concrete)
    assert n[2].length_m == 1290 and n[0].length_m == 19.25
    assert n[0].segment_id == NetworkAdapter.from_dataframe(df.iloc[::-1], cfg)[-1].segment_id


def test_adapter_nonunique_locations_and_invalid_intervals():
    valid = BASE | dict(route_id="N", start_m=3, end_m=15)
    for rows in [[valid, valid], [valid | {"end_m": 3}], [valid | {"route_id": None}],
                 [valid | {"pavement_type": None}], [valid | {"highway_grade": "unmapped"}]]:
        with pytest.raises(ValueError):
            NetworkAdapter.from_dataframe(pd.DataFrame(rows))
    with pytest.raises(ValueError):
        NetworkAdapter.from_dataframe(pd.DataFrame([valid]), boundary_convention="guess")


def test_all_grade_and_pavement_combinations_with_renamed_indicators(engine):
    cfg = load_config()
    keys = list(product(cfg["domains"]["highway_grade"], cfg["domains"]["pavement_type"]))
    frame = pd.DataFrame([dict(route_id=f"external/{i}", start_m=2*i, end_m=5*i+32.25, highway_grade=g,
                               pavement_type=p, PCI_standard=86, RQI=87, RDI=91, SRI=84, PSSI=76)
                          for i, (g, p) in enumerate(keys)])
    units = NetworkAdapter.from_dataframe(frame, cfg)
    assert len(units) == len(keys)
    for u, (grade, kind) in zip(units, keys, strict=True):
        assert u.candidate and (u.highway_grade, u.pavement_type) == (grade, kind)
        assert u.facts["pssi"] == 76
        decisions = engine.screen_unit(u)
        assert any(d.region != "NEG" for d in decisions)
        assert {d.treatment_id for d in decisions} == {
            t for t, spec in cfg["treatment_catalog"].items() if spec["pavement_type"] == kind}


def test_late_optional_fields_survive_parquet_row_groups(engine, monkeypatch, tmp_path):
    monkeypatch.syspath_prepend(str(ROOT))
    from scripts.knowledge_v4_1.run_knowledge_v4_1_pipeline import screening

    size = 8192 // len(engine.treatments_for("asphalt")) + 3
    rows = [BASE | dict(route_id="late-samples", start_m=i * 17, end_m=i * 17 + 17) for i in range(size)]
    rows[-1].update(pssi=82., source_record_id="S", detail_id="D", direction_code="WEST", lane_code="outer")
    network = NetworkAdapter.from_dataframe(pd.DataFrame(rows))
    screening(network, engine, tmp_path)
    path = tmp_path / "evidential_unit_matrix_v4_1.parquet"
    with duckdb.connect() as db:
        found = db.execute("""select distinct pssi,source_record_id,detail_id,direction_code,lane_code
                              from read_parquet(?) where pssi is not null""", [str(path)]).fetchall()
    assert found == [(82., "S", "D", "WEST", "outer")]


def test_tilde_endpoints_strict_skid_and_conflicts():
    row = BASE | dict(route_id="Z9", start_m=400., end_m=1288., pci=90., rqi=96., rdi=91., sri=75.)
    for change, strict, inclusive in [
            ({}, "no", "yes"), (dict(sri=74.99), "yes", "yes"), (dict(pci=93, sri=74, pwi=78), "conflict", "conflict"),
            (dict(pci=93, rqi=90, rdi=88), "no", "yes"), (dict(pci=93, rqi=86, rdi=90), "no", "yes"),
            (dict(pci=96, pavement_type="cement", rqi=81), "yes", "yes")]:
        frame = pd.DataFrame([row | change])
        for conv, expected in (("strict_upper_open", strict), ("inclusive_boundary", inclusive)):
            assert NetworkAdapter.from_dataframe(frame, boundary_convention=conv)[0].candidate_state == expected


def test_operational_boundary_and_hir_observations(network, engine):
    closed = NetworkAdapter.load_operational_benchmark(ROOT, "inclusive_boundary")
    assert len(network) == len(closed) == 14090
    ids = {u.segment_id for u in network if u.candidate}
    other = {u.segment_id for u in closed if u.candidate}
    assert (len(ids), len(other)) == (388, 389)
    assert other == {u.segment_id for u in network if u.candidate_inclusive}
    assert other - ids == {"G2518_YUNLUO_UP_A_314100_314200"}
    assert next(u.facts["pci"] for u in closed if u.segment_id in other - ids) == 90.
    assert len({u.length_m for u in network}) > 1
    assert sum("pssi" in u.facts for u in network) == 1203
    assert sum("pssi" in u.facts and u.candidate for u in network) == 75
    assert not any(engine.screen(HOT, u.facts).l2_verified for u in network if u.candidate and "pssi" not in u.facts)
    report = json_output("boundary_convention_comparison.json")
    assert report["strict_upper_open"] == len(ids) and report["inclusive_boundary"] == len(other)
    assert {r["segment_id"] for r in report["added"]} == other - ids


def planner_fixture(engine):
    cfg = deepcopy(engine.config)
    cfg["test_packages"] = {
        "beam": dict(mobilisation_cost_yuan=15, unit_cost_yuan=4, fields=["structural_strength_adequate"],
                     method_ref="synthetic"),
        "surface": dict(mobilisation_cost_yuan=7, unit_cost_yuan=2, fields=["untreated_heavy_deformation",
                    "untreated_severe_crack_or_pothole", "rut_depth_mm"], method_ref="synthetic"),
        "repeat": dict(mobilisation_cost_yuan=11, unit_cost_yuan=5,
                       fields=["structural_strength_adequate", "rut_depth_mm"], method_ref="synthetic")}
    cfg["voi"].update(default_pass_probability=.8, dual_l2_bonus=2.5, treatment_weights={OVERLAY: .6})
    n = NetworkAdapter.from_dataframe(pd.DataFrame([
        BASE | dict(route_id=r, start_m=a, end_m=b, pci=87, segment_id=sid)
        for r, a, b, sid in [("west", 2, 9, "X"), ("west", 9, 161, "Y"), ("east", 1, 520, "Z")]
    ]), cfg)
    groups = [[engine.screen(tid, u.facts) for tid in (MICRO, OVERLAY)] for u in n]
    return n, groups, cfg


def test_exact_milp_vs_all_subsets_shared_route_and_overlapping_fields(engine):
    n, groups, cfg = planner_fixture(engine)
    planner = PackagePlanner(n, groups, cfg)
    pairs = [(u, g) for u in n for g in cfg["test_packages"]]
    @lru_cache(None)
    def oracle(fields):
        # Re-screen all strength outcomes independently of the optimization code.
        outcomes = [(True, .8), (False, .2)] if "structural_strength_adequate" in fields else [(None, 1.)]
        value = 0.
        for strength, prob in outcomes:
            facts = n[0].facts | {k: False for k in fields if k.startswith("untreated_")}
            if strength is not None:
                facts["structural_strength_adequate"] = strength
            if "rut_depth_mm" in fields:
                facts["rut_depth_mm"] = 10
            after = [engine.screen(d.treatment_id, facts) for d in groups[0]]
            delta = sum(w * (a.U - b.U) for w, a, b in zip((1., .6), groups[0], after))
            value += prob * (delta + 2.5 * all(d.l2_verified for d in after))
        return value

    feasible = []
    for switches in product((0, 1), repeat=len(pairs)):
        chosen = [(u, g) for (u, g), on in zip(pairs, switches, strict=True) if on]
        starts = {(u.route_id, g) for u, g in chosen}
        cost = sum(cfg["test_packages"][g]["mobilisation_cost_yuan"] for _, g in starts)
        cost += sum(cfg["test_packages"][g]["unit_cost_yuan"] for _, g in chosen)
        score = 0.
        for unit, group in zip(n, groups, strict=True):
            fields = {f for u, g in chosen if u == unit for f in cfg["test_packages"][g]["fields"]}
            score += oracle(frozenset(fields))
        feasible.append((cost, score))
    for budget in [0, 9, 16, 19, 23, 28, 34, 44, 85]:
        row, orders = planner.solve(budget)
        assert row["objective"] == pytest.approx(max(v for cost, v in feasible if cost <= budget))
        assert row["spent_yuan"] == sum(o["mobilisation_cost_yuan"] + o["unit_cost_yuan"] for o in orders)
        assert row["spent_yuan"] <= budget
        assert len(orders) == len({(o["segment_id"], o["package_id"]) for o in orders})
        assert row["mobilisations"] == len({(o["route_id"], o["package_id"]) for o in orders})
        for algo in (planner.greedy, planner.cost_aware_greedy):
            assert algo(budget)[0]["objective"] <= row["objective"] + 1e-8
    row, orders = planner.cost_aware_greedy(11)
    assert row["tested_units"] == 2 and row["mobilisations"] == 1
    assert {o["route_id"] for o in orders} == {"west"}


def test_shared_pass_event_no_double_count_and_joint_unlock(engine):
    n, groups, cfg = planner_fixture(engine)
    other = engine.screen("TRT_OGFC_10", n[0].facts)
    group = [groups[0][1], other]
    strength = {"structural_strength_adequate"}
    surface = {"untreated_heavy_deformation", "untreated_severe_crack_or_pothole"}
    gain = lambda fields: expected_gain(group, fields, cfg["voi"])
    assert gain(strength).expected_dual_unlocks == gain(surface).expected_dual_unlocks == 0
    assert gain(strength | surface).expected_dual_unlocks == .8
    assert gain(strength | surface).optimistic_dual_unlocks == 1
    assert gain(strength | surface).delta_U_hard > gain(strength).delta_U_hard
    assert gain(strength | surface).objective > gain(strength).objective + gain(surface).objective
    assert gain(strength | surface | {"irrelevant"}) == gain(strength | surface)
    single = engine.screen("TRT_THIN_OVERLAY", BASE)
    g = expected_gain([single], {"treatment_thickness_cm"}, cfg["voi"])
    assert g.delta_U_hard == pytest.approx(.8 * .15 + .2 * .5)  # one field, two comparisons


def test_voi_missing_core_operands_and_three_way_packages(engine):
    a = engine.screen(HOT, BASE)
    b = engine.screen(MICRO, BASE | dict(rut_depth_mm=0, untreated_severe_crack_or_pothole=False))
    assert b.l2_verified and not a.l2_verified
    for field in CORE:
        assert expected_gain([a, b], set(CORE) - {field}, engine.config["voi"]).expected_dual_unlocks == 0
    assert expected_gain([a, b], set(CORE), engine.config["voi"]).expected_dual_unlocks == 1.
    assert expected_gain([a, b], set(CORE) | set(RAP), engine.config["voi"]).expected_dual_unlocks == .125
    assert expected_gain([a, b], set(RAP), engine.config["voi"]).delta_U_hard == pytest.approx(a.U_hard - .125 * .35)


def test_rap_split_measurements_shared_and_already_known_operands(engine):
    cfg = deepcopy(engine.config)
    measured, limit, outcome = "rap_max_particle_size_mm", "design_max_particle_size_mm", "rap_max_particle_size_ok"
    cfg["test_packages"] = {
        k: dict(mobilisation_cost_yuan=0, unit_cost_yuan=cost, fields=fields, method_ref="synthetic")
        for k, fields, cost in [("sample", [measured], 3), ("design", [limit], 5), ("both", [measured, limit], 10),
                                ("review", [outcome], 12)]}
    row = BASE | CORE | RAP | dict(pci=87, route_id="external", start_m=0, end_m=46, rap_max_particle_size_ok=None)
    units = NetworkAdapter.from_dataframe(pd.DataFrame([
        row | dict(segment_id="missing"), row | dict(segment_id="partial", start_m=46, end_m=57,
                                                    rap_max_particle_size_mm=19)]), cfg)
    groups = [[engine.screen(HOT, u.facts)] for u in units]
    planner = PackagePlanner(units, groups, cfg)
    a, b = planner.profiles.values()
    assert all(d[0].min_verification_set == [outcome] for d in groups)
    assert planner.value(a, frozenset([measured])).objective == planner.value(a, frozenset([limit])).objective == 0
    gain = planner.value(a, frozenset([measured, limit]))
    assert gain == planner.value(a, frozenset([measured, limit, outcome])) == planner.value(b, frozenset([limit]))
    assert gain.delta_U_hard == pytest.approx(groups[0][0].U_hard)
    assert planner.solve(4)[0]["objective"] == 0
    row, work = planner.solve(13)
    assert row["objective"] == pytest.approx(2 * gain.objective)
    assert {(o["segment_id"], o["package_id"]) for o in work} == {
        ("missing", "sample"), ("missing", "design"), ("partial", "design")}


def test_planner_excludes_non_candidates_and_rejects_bad_costs(engine):
    n, groups, cfg = planner_fixture(engine)
    with pytest.raises(ValueError):
        PackagePlanner(n, groups[:-1], cfg)
    with pytest.raises(ValueError):
        PackagePlanner(n, [group*2 for group in groups], cfg)
    one = NetworkAdapter.from_dataframe(pd.DataFrame([BASE | dict(route_id="unique", start_m=1, end_m=23)]))
    assert not one[0].candidate
    row, orders = PackagePlanner(one, groups[:1], cfg).solve(10**6)
    assert not orders and row["objective"] == row["spent_yuan"] == 0
    cfg["test_packages"]["beam"]["unit_cost_yuan"] = -1
    with pytest.raises(ValueError):
        PackagePlanner(n, groups, cfg)


def test_frontier_reconciles_all_workorders_and_costs():
    cfg = load_config()
    rows = csv_output("combinatorial_voi_frontier.csv")
    work = csv_output("voi_workorder_preview.csv")
    assert len(rows) == 3 * len(cfg["voi_budgets_yuan"])
    scores = defaultdict(dict)
    for r in rows:
        budget, method = int(r["budget_yuan"]), r["method"]
        orders = [x for x in work if int(x["budget_yuan"]) == budget and x["method"] == method]
        assert int(r["unit_tests"]) == len(orders) == len({(o["segment_id"], o["package_id"]) for o in orders})
        assert int(r["tested_units"]) == len({o["segment_id"] for o in orders})
        counts = Counter()
        for o in orders:
            g = o["package_id"]
            key = o["route_id"], g
            pkg = cfg["test_packages"][g]
            assert float(o["unit_cost_yuan"]) == pkg["unit_cost_yuan"]
            assert float(o["mobilisation_cost_yuan"]) == (0 if counts[key] else pkg["mobilisation_cost_yuan"])
            assert set(json.loads(o["fields"])) == set(pkg["fields"])
            assert o["knowledge_kind"] == "research_scenario"
            counts[key] += 1
        assert int(r["mobilisations"]) == len(counts)
        assert float(r["spent_yuan"]) == sum(float(o["mobilisation_cost_yuan"]) + float(o["unit_cost_yuan"])
                                              for o in orders) <= budget
        assert float(r["expected_dual_unlocks"]) <= int(r["optimistic_dual_unlocks"]) <= int(r["tested_units"])
        scores[method][budget] = float(r["objective"])
        if method == "milp":
            assert float(r["mip_gap"]) < 1e-8
    assert set(scores) == {"milp", "single_field_greedy", "cost_aware_greedy"}
    opt = scores["milp"]
    assert all(opt[b] + 1e-6 >= scores["cost_aware_greedy"][b] for b in opt)
    assert list(opt) == cfg["voi_budgets_yuan"]
    assert list(opt.values()) == sorted(opt.values())
    assert all(opt[b] >= scores["single_field_greedy"][b] for b in opt)
    assert any(opt[b] > scores["single_field_greedy"][b] for b in opt)


def test_rescreen_workorders_across_all_hard_outcomes(network, engine):
    """Recompute the frontier with actual screening calls, independently of planner gains."""
    policy = engine.config["voi"]
    assert policy["default_pass_probability"] == .5 and not policy["pass_probabilities"]
    assert policy["alternative_target"] == 2 and not policy["treatment_weights"]
    units = {u.segment_id: u for u in network if u.candidate}
    plans = defaultdict(lambda: defaultdict(set))
    for o in csv_output("voi_workorder_preview.csv"):
        assert units[o["segment_id"]].route_id == o["route_id"]
        plans[o["method"], o["budget_yuan"]][o["segment_id"]].update(json.loads(o["fields"]))
    # Synthetic pass/fail branches of hard fields. The first combination passes all checks.
    outcomes = dict(structural_strength_adequate=(True, False), aggregate_type=("basalt_diabase", "acidic_rock"),
                    aged_asphalt_content_pct=(4.1, 3.6), aged_asphalt_penetration_01mm=(25, 15),
                    rap_max_particle_size_ok=(True, False))
    other = CORE | dict(rut_depth_mm=12, untreated_heavy_deformation=False, untreated_severe_crack_or_pothole=False)

    @lru_cache(None)
    def replay(sid, fields):
        u = units[sid]
        gaps = fields.difference(u.facts)
        assert gaps <= outcomes.keys() | other.keys()
        before = engine.screen_unit(u)
        original = fsum(d.U_hard for d in before)
        assert sum(d.l2_verified for d in before) < 2
        fixed = u.facts | {k: other[k] for k in gaps & other.keys()}
        keys = sorted(gaps & outcomes.keys())
        drops, unlocks = [], []
        for values in product(*(outcomes[k] for k in keys)):
            facts = fixed | dict(zip(keys, values, strict=True))
            after = [engine.screen(d.treatment_id, facts) for d in before]
            drops.append(original - fsum(d.U_hard for d in after))
            unlocks.append(sum(d.l2_verified for d in after) >= 2)
        return fsum(drops)/len(drops), sum(unlocks)/len(unlocks), int(unlocks[0])

    for row in csv_output("combinatorial_voi_frontier.csv"):
        plan = plans[row["method"], row["budget_yuan"]]
        totals = [fsum(col) for col in zip(*(replay(sid, frozenset(fields)) for sid, fields in plan.items()))]
        assert totals == pytest.approx([float(row[k]) for k in
                                      ("delta_U_hard", "expected_dual_unlocks", "optimistic_dual_unlocks")])
        assert float(row["objective"]) == pytest.approx(totals[0] + policy["dual_l2_bonus"] * totals[1])


def card(key, size, kind="normative_clause"):
    return dict(id=key, kind=kind, text="路"*size, candidate_id=key, clause_id=key)


def test_pcst_pays_steiner_path_and_blocks_disconnected_cycle():
    cfg = load_config()["pcst"] | dict(char_budget=9, edge_cost=.25)
    cards = [card(k, n) for k, n in zip("abcdef", [2, 2, 4, 6, 1, 1], strict=True)]
    prizes = dict(a=1, b=0, c=20, d=5, e=100, f=100)
    arcs = [("a", "b"), ("b", "c"), ("e", "f"), ("f", "e")]
    result = pack_pcst(cards, arcs, ["a", "d"], cfg, prizes=prizes)
    assert [c["id"] for c in result["cards"]] == list("abc")
    assert result["used_chars"] == 8 and result["objective"] == pytest.approx(21-3*.25)
    assert (None, "a") in result["selected_edges"] and ("b", "c") in result["selected_edges"]
    assert [c["id"] for c in pack_pcst(cards, arcs, ["a", "d"], cfg | dict(char_budget=7),
                                      prizes=prizes)["cards"]] == ["d"]
    assert not pack_pcst(cards, arcs, [], cfg, prizes=prizes)["cards"]


@pytest.mark.parametrize("budget", [0, 4, 7, 8, 10, 12, 16, 30])
def test_pcst_knapsack_matches_exhaustive_oracle_with_case_cap(budget):
    cards = [card("root", 3), card("a", 3), card("b", 2), card("case", 2, "historical_case"),
             card("c", 6), card("alt", 4)]
    prizes = dict(root=1, a=3, b=6, case=10, c=12, alt=2)
    cfg = load_config()["pcst"] | dict(char_budget=budget, max_case_char_ratio=.25, edge_cost=.25)
    roots = {"root", "case", "alt"}
    arcs = [("root", "a"), ("root", "c"), ("a", "b"), ("alt", "b")]
    best = 0
    for mask in product((0, 1), repeat=len(cards)):
        chosen = {c["id"] for c, on in zip(cards, mask, strict=True) if on}
        size = sum(len(c["text"]) for c in cards if c["id"] in chosen)
        if size > budget or ("case" in chosen and 2 > .25*size):
            continue
        reachable = chosen & roots
        for _ in cards:
            reachable |= {b for a, b in arcs if a in reachable and b in chosen}
        if reachable == chosen:
            best = max(best, sum(prizes[key]-.25 for key in chosen))
    packed = pack_pcst(cards, arcs, roots, cfg, prizes=prizes)
    assert packed["objective"] == pytest.approx(best)
    assert packed["case_chars"] <= packed["used_chars"]*.25 <= budget*.25


def test_preserve_e_without_reference_answers_and_reject_missing_edges():
    cfg = load_config()["pcst"] | dict(char_budget=10)
    raw = card("measured", 6, "inspection_history") | dict(source_id="raw_record")
    seed, expanded = card("seed", 4), card("expanded", 2)
    d = dict(evidence=dict(cards=[raw, seed, expanded]), clauses=[seed], graph=dict(edges=[
        dict(from_clause_id="seed", to_clause_id="expanded")]))
    selected = pack_result(d, [raw], cfg)
    assert [c["id"] for c in selected["cards"]] == ["measured", "seed"]
    with pytest.raises(ValueError, match="direct retrieval"):
        pack_result(d, [raw | dict(source_id="not_present")], cfg)


def test_paired_question_replay_and_no_crowding():
    graph = csv_output("pcst_graph_ablation_v4_1.csv")
    groups = defaultdict(dict)
    for r in graph:
        assert 0 <= int(r["used_chars"]) <= int(r["char_budget"]) == 6000
        assert int(r["cloud_calls"]) == 0
        assert len(json.loads(r["delivered_required"])) == int(r["D_hits"]) <= int(r["required_count"])
        groups[r["split"], r["query_id"]][r["version"]] = r
    assert Counter(k[0] for k in groups) == {"knowledge_v4_unexposed": 21, "regression": 96}
    for variants in groups.values():
        assert set(variants) == {"v3", "v4", "v4_1"}
        assert len({r["seed_ids"] for r in variants.values()}) == 1
        assert len({r["E_hits"] for r in variants.values()}) == 1
        d = variants["v4_1"]
        assert variants["v4"]["candidate_graph_sha256"] == d["candidate_graph_sha256"]
        assert int(d["delta_vs_E"]) >= 0 and not json.loads(d["lost_vs_E"])
        assert int(d["case_chars"]) <= .25 * int(d["used_chars"])
        tree = json.loads(d["selected_edges"])
        selected = set(json.loads(d["selected_ids"]))
        reach = {None}
        for _ in tree:
            reach.update(b for a, b in tree if a in reach)
        assert len(tree) == len(selected) and selected == reach - {None}
    for split in ("regression", "knowledge_v4_unexposed"):
        summaries = {r["version"]: r for r in json_output("manifest.json")["graph"] if r["split"] == split}
        for v, summary in summaries.items():
            rows = [r for r in graph if r["version"] == v and r["split"] == split and int(r["required_count"])]
            assert summary["D"] == sum(int(r["D_hits"]) for r in rows)
            assert summary["anchors_per_1k"] == pytest.approx(1000*sum(int(r["anchors"]) for r in rows)
                                                            / sum(int(r["used_chars"]) for r in rows))
        if split == "regression":
            assert summaries["v3"]["delta"] == -7
        for baseline in ("v3", "v4"):
            for key in ("anchors_per_1k", "required_per_1k", "D"):
                assert summaries["v4_1"][key] > summaries[baseline][key]


def test_regression_reproduces_frozen_v3_card_order_and_required_groups():
    ref = ROOT / load_config()["pcst"]["regression_reference"]
    with ref.open(newline="", encoding="utf-8-sig") as stream:
        frozen = {(r["query_id"], r["method"]): r for r in csv.DictReader(stream)
                  if r["cohort"] == "regression" and r["design"] == "fixed_budget"}
    rows = [r for r in csv_output("pcst_graph_ablation_v4_1.csv")
            if r["split"] == "regression" and r["version"] == "v3"]
    assert {r["query_id"] for r in rows} == {qid for qid, m in frozen if m == "D"}
    for r in rows:
        d, e = (frozen[r["query_id"], m] for m in ("D", "E"))
        assert r["E_hits"] == e["hits"] and r["D_hits"] == d["hits"]
        for key in ("used_chars", "candidate_ids", "delivered_required", "delta_vs_E", "lost_vs_E"):
            assert r[key] == d[key]


def test_full_parquet_csv_contract_and_downstream_invariants(network, engine):
    base = OUT / "evidential_unit_matrix_v4_1"
    with duckdb.connect() as db:
        db.execute(f"CREATE VIEW m AS SELECT * FROM read_parquet('{base}.parquet')")
        columns = {r[0] for r in db.execute("describe m").fetchall()}
        assert set("""segment_id route_id source_record_id detail_id candidate candidate_inclusive treatment_id
            region Bel_hard Pl_hard U_hard S_adv Bel_eff Bel Pl U requires_pretreatment pretreatment_codes
            l2_verified min_verification_set advisory_deviations obstacles boundary_convention""".split()) <= columns
        count = sum(len(engine.treatments_for(u.pavement_type)) for u in network)
        assert db.execute("""select count(*),count(distinct (segment_id,treatment_id)),
            count(distinct segment_id) filter (where candidate),
            count(distinct segment_id) filter (where candidate_inclusive) from m""").fetchone() == (count,count,388,389)
        assert not db.execute("""select * from m where not (
            0<=Bel_eff and Bel_eff<=Bel_hard and Bel_hard<=Pl_hard and Pl_hard<=1
            and S_adv between 0 and 1 and abs(Bel_eff-Bel_hard*(1-0.25*(1-S_adv)))<1e-10
            and Bel=Bel_hard and Pl=Pl_hard and U=U_hard and U=Pl-Bel and U>=0
            and (region='NEG')=(Pl=0) and (region='NEG')=(json_array_length(obstacles)>0)
            and requires_pretreatment=(json_array_length(pretreatment_codes)>0)
            and (json_array_length(l2_missing)=0 or Bel_hard<=0.65)
            and l2_verified=(region!='NEG' and json_array_length(l2_missing)=0)
            and boundary_convention='strict_upper_open') limit 1""").fetchall()
        assert db.execute("select count(*) from m where treatment_id=? and pssi is null and l2_verified",
                          [HOT]).fetchone()[0] == 0
        # Read the CSV using the Parquet schema and compare every column in both directions.
        schema = {name: dtype for name, dtype, *_ in db.execute("describe m").fetchall()}
        db.execute(f"CREATE VIEW c AS SELECT * FROM read_csv('{base}.csv', header=true, columns={schema})")
        assert db.execute("""select count(*) from (
            (select * from m except all select * from c) union all
            (select * from c except all select * from m))""").fetchone()[0] == 0


def test_synthetic_validation_and_weight_grid():
    example = json_output("generalizability_multi_grade_validation.json")
    assert example["knowledge_kind"] == "synthetic" and all(example["checks"].values())
    assert {u["grade"] for u in example["units"]} == set(load_config()["domains"]["highway_grade"])
    assert {u["pavement_type"] for u in example["units"]} == {"asphalt", "cement"}
    assert not set(example["test_packages"]) & set(load_config()["test_packages"])
    sensitivity = csv_output("sensitivity.csv")
    cfg = load_config()
    assert {(r["weights"], float(r["lambda_adv"])) for r in sensitivity} == set(product(
        cfg["weights"], cfg["advisory_discount_lambda"]["grid"]))
    for name in cfg["weights"]:
        rows = [r for r in sensitivity if r["weights"] == name]
        assert len({r["mean_U_hard"] for r in rows}) == 1
        scores = [float(r["mean_Bel_eff"]) for r in rows]
        assert scores == sorted(scores, reverse=True)


def test_zero_drift_core_unexposed_and_phase_a():
    check = verify_archived_manifests(ROOT)
    assert check["all_intact"] and sum(x["checked"] for x in check["manifests"].values()) == 830
    assert all(not x["drift"] for x in check["manifests"].values())
    locked = json.loads((ROOT / "archive/legacy_data/benchmark/knowledge_v3_unexposed/manifest.json").read_text())
    assert len([p for p in locked["inputs_sha256"] if p.startswith("app/")]) == 5
    assert all(sha256(release_path(ROOT, p)) == h for p,h in (locked["inputs_sha256"] | locked["outputs_sha256"]).items())
    doc = json_output("manifest.json")
    assert doc["protected"]["core"] == check and doc["drift"] == [] and doc["cloud_calls"] == 0
    assert all(sha256(published_path(ROOT, p)) == h for p,h in doc["inputs_sha256"].items())
    assert all(sha256(OUT / p) == h for p,h in doc["outputs_sha256"].items())


def test_every_numeric_grade_cell_against_markdown():
    """Independent extraction of all numeric cells, including the footnote on class I RDI."""
    import re

    grades = {"高速公路": ["expressway"], "一级及二级公路": ["class_1", "class_2"],
              "三级及四级公路": ["class_3", "class_4"], "二级公路": ["class_2"]}
    for rule in yaml.safe_load(RULES.read_text())["rules"]:
        leaves = [c for c in rule["conditions_ast"]["conditions"] if "grade_values" in c and c["operator"] == ">="]
        if not leaves:
            continue
        text = rule["raw_source_excerpt"]
        table = [[cell.strip() for cell in line.strip("|").split("|")] for line in text.splitlines()
                 if line.startswith("|")]
        headers = [name for name in table[0] if name in grades]
        if not headers:
            headers = [line.split(": ")[1] for line in text.splitlines() if line.startswith("表格说明: ")
                       and line.split(": ")[1] in grades]
        for leaf in leaves:
            row = next(row for row in table if leaf["field"].upper() in row[0])
            if rule["source_clause_number"] == "表5.3.2":
                cells = row[1::2] if rule["treatment_id"] == "TRT_THIN_OVERLAY" else row[2::2]
            else:
                cells = row[-len(headers):]
            expected = {}
            for heading, cell in zip(headers, cells, strict=True):
                if cell in ("—", "-"):
                    continue
                value = float(re.search(r"geqslant\s*(\d+)", cell)[1])
                group = grades[heading]
                if "^{a}" in cell:
                    assert any("适用于一级公路" in s["raw_source_excerpt"] for s in rule["source_spans"])
                    group = ["class_1"]
                expected.update({grade: value for grade in group})
            assert leaf["grade_values"] == expected, (rule["id"], leaf["field"])


def test_replay_both_conventions_against_each_frozen_h2_row(network):
    cfg = load_config()["operational_benchmark"]
    source = ROOT / cfg["release"] / "assessments.jsonl"
    by_id = {u.segment_id: u for u in network}
    with source.open() as stream:
        for r in map(json.loads, stream):
            if r["status"] not in cfg["statuses"]:
                assert r["segment_id"] not in by_id
                continue
            unit = by_id.pop(r["segment_id"])
            ref = r["need"]["preventive_reference"]
            assert unit.candidate == ("yes" in ref["half_open"])
            assert unit.candidate_inclusive == ("yes" in ref["closed"])
            assert unit.route_id == r["route_id"] and unit.source_record_id == r["source_record_id"]
            assert unit.detail_id == r["detail"]["source_record_id"]
            assert unit.facts.get("pci") == r["need"]["observed"]["pci_standard"]
            assert unit.length_m == pytest.approx(r["segment_length_m"])
    assert not by_id


def test_graph_paths_use_approved_edges_and_locatable_seeds():
    with (ROOT / "ontology/clause_edge_reviews_v4.jsonl").open() as stream:
        approved = {e["edge_id"]: (e["from_clause_id"], e["to_id"]) for e in map(json.loads, stream)
                    if e["review_status"] == "approved"}
    expanded = 0
    for r in csv_output("pcst_graph_ablation_v4_1.csv"):
        if r["version"] != "v4_1":
            continue
        nodes = dict(zip(json.loads(r["selected_ids"]), json.loads(r["candidate_ids"]), strict=True))
        tree = json.loads(r["selected_edges"])
        edge_ids = iter(json.loads(r["selected_graph_edge_ids"]))
        for a, b in tree:
            cid = nodes[b].split("#")[0]
            if a is not None:
                assert approved[next(edge_ids)] == (nodes[a].split("#")[0], cid)
                expanded += 1
            elif cid.startswith("CLS_"):
                assert cid in json.loads(r["seed_ids"])
        assert not list(edge_ids)
        assert int(r["D_hits"]) + len(json.loads(r["lost_to_budget"])) + len(json.loads(r["not_retrieved"])) == int(r["required_count"])
        if r["split"] == "knowledge_v4_unexposed":
            assert not json.loads(r["lost_to_budget"])
    assert expanded > 0

def test_l2_core_mass_and_non_veto_observations(engine):
    facts = BASE | dict(untreated_severe_crack_or_pothole=False)
    micro = engine.screen(MICRO, facts)
    assert micro.l2_missing == ["rut_depth_mm"] and micro.Bel_hard <= .65
    assert expected_gain([micro], {"rut_depth_mm"}, engine.config["voi"]).delta_U_hard == pytest.approx(micro.U)
    assert engine.screen(MICRO, facts | dict(rut_depth_mm=40)).region == "POS_PRETREAT"
    hot = engine.screen(HOT, facts)
    assert len(hot.l2_missing) == 4 and len(hot.min_verification_set) == 7
    for tid in (OVERLAY, "TRT_HIGH_TOUGHNESS_ULTRA_THIN"):
        assert hot.Bel_hard <= engine.screen(tid, facts).Bel_hard
    for tid in ("TRT_ULTRA_BOND_WEARING", "TRT_UHPP", "TRT_HET_P"):
        assert engine.screen(tid, facts).region == "POS_L1"
        assert engine.screen(tid, facts | dict(treatment_thickness_cm=2.5)).region == "NEG"


def test_shared_network_observations_do_not_favour_hir_on_pci_only_units(engine):
    facts = dict(highway_grade="expressway", pavement_type="asphalt", pci=87.)
    hot = engine.screen(HOT, facts)
    assert hot.region == "BND_L1_MISSING" and {"rqi", "rdi"} <= set(hot.l2_missing)
    for tid in (OVERLAY, "TRT_HIGH_TOUGHNESS_ULTRA_THIN"):
        assert hot.Bel_hard <= engine.screen(tid, facts).Bel_hard
    # A measured advisory deviation is not a hard exclusion for HIR.
    assert engine.screen(HOT, facts | dict(rqi=83., rdi=79.)).region != "NEG"


def test_complete_exclusive_triage_and_rule_evidence(network, engine):
    rows = csv_output("network_triage_queues_v4_1.csv")
    assert len(rows) == len({r["segment_id"] for r in rows}) == len(network)
    assert Counter(r["maintenance_triage"] for r in rows) == {
        "preventive_candidate": 388, "rehab_review_queue": 86,
        "fallback_low_pci_inspection_queue": 268, "routine_monitoring": 13348}
    assert {r["segment_id"] for r in rows if r["maintenance_triage"] == "preventive_candidate"} == {
        u.segment_id for u in network if u.candidate}
    rehab = [r for r in rows if r["maintenance_triage"] == "rehab_review_queue"]
    assert Counter(r["input_mode"] for r in rehab) == {"full_5": 40, "pci_fallback": 46}
    rule_ids = {rule["id"] for rule in engine.rehab_rules}
    assert len(rule_ids) == 4
    for row in rows:
        screened = row["input_mode"] == "full_5" and row["maintenance_triage"] == "rehab_review_queue"
        evidence = json.loads(row["rehab_screening"])
        assert {r["rule_id"] for r in evidence} == (rule_ids if screened else set())
        if row["maintenance_triage"] == "fallback_low_pci_inspection_queue":
            assert 85 <= float(row["pci"]) < 90 and row["full_5_inspection_required"] == "True"
