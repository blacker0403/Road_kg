import pytest
from pydantic import ValidationError

from pavement_knowledge.knowledge_v4_2 import ANCHORS, load_config, verbatim_audit_v4_2 as audit
from pavement_knowledge.knowledge_v4_2.holistic_view import load_holistic_view
from pavement_knowledge.knowledge_v4_2.mechanism_screening import (
    CORING, FUNCTIONAL, PRETREAT, MechanismScreening, legacy_facts, run_exp_k1_plus, verify_evidential_axioms,
)

OBS = dict(highway_grade="expressway", pavement_type="asphalt", pci=95., rqi=95., rdi=96., sri=95.,
           structure_category="subgrade", has_alligator_crack=False, has_non_patch_distress=False,
           has_bridge_overlap=False, has_tunnel_overlap=False,
           untreated_severe_crack_or_pothole=False, untreated_heavy_deformation=False, rut_depth_mm=5.)


@pytest.fixture(scope="module")
def engine():
    return MechanismScreening()


@pytest.fixture(scope="module")
def network():
    return load_holistic_view()


def test_verbatim_and_refuse_drift(monkeypatch):
    report = audit.audit_v4_2()
    assert report["spans"] == 16 and report["mismatches"] == 0 and report["passed"]
    doc = audit.read_yaml(ANCHORS)
    doc["anchors"][0]["raw_source_excerpt"] += " "
    monkeypatch.setattr(audit, "read_yaml", lambda _: doc)
    assert audit.audit_v4_2()["mismatches"] == 1
    with pytest.raises(ValueError, match="Unverified JTG"):
        MechanismScreening()


def test_all_bridge_seals_and_overlays_include_thin_layers(engine):
    groups = load_config()["treatment_groups"]
    for tid in groups["surface_seals"] + groups["functional_overlays"]:
        grade = engine.base.catalog.get(tid, {}).get("grades", ["expressway"])[0]
        facts = OBS | dict(highway_grade=grade, structure_category="bridge", has_bridge_overlap=None, has_thickness_conflict=True)
        if tid == "TRT_HIGH_TOUGHNESS_ULTRA_THIN":
            facts["treatment_thickness_cm"] = 1.
        d = engine.screen(tid, facts)
        assert "bridge_load_check_passed" in d.l2_missing and d.has_thickness_conflict
        assert "JTG 5142-2019 §12.2.2(3)" in d.clause_ids
        assert any(g["clause_id"] == "JTG 5142-2019 §12.1.4" and g["deontic_level"] == "mandatory_hard"
                   and g["field"] == "bridge_load_check_passed" and g["source_locator"].endswith("#L2089")
                   for g in d.gates)
        failed = engine.screen(tid, facts | {"bridge_load_check_passed": False})
        assert failed.region == "NEG" and failed.Bel == failed.Pl == failed.Bel_eff == 0
        checked = engine.screen(tid, facts | {"bridge_load_check_passed": True})
        assert "bridge_load_check_passed" not in checked.l2_missing and checked.Bel >= d.Bel
    with pytest.raises(ValidationError):
        engine.screen("TRT_CAP_FOG_SEAL", OBS | dict(structure_category="bridge", bridge_load_check_passed=1))


def test_clearance_requires_actual_check_even_if_elevation_unconstrained(engine):
    facts = OBS | dict(structure_category="tunnel", has_tunnel_overlap=None, elevation_constrained=False)
    for tid in ("TRT_THIN_OVERLAY", "TRT_DIRECT_OVERLAY", "TRT_MILL_REPAVE_GAC"):
        d = engine.screen(tid, facts)
        assert "tunnel_clearance_verified" in d.l2_missing and not d.l2_verified
        assert {"JTG 5142-2019 §12.1.4", "JTG 5142-2019 §12.4.5"} <= set(d.clause_ids)
        assert engine.screen(tid, facts | dict(tunnel_clearance_verified=False)).region == "NEG"
        assert "tunnel_clearance_verified" not in engine.screen(
            tid, facts | dict(tunnel_clearance_verified=True)).l2_missing
        assert "elevation_constrained" in engine.screen(
            tid, OBS | dict(structure_category="tunnel", has_tunnel_overlap=None, tunnel_clearance_verified=True)).l2_missing
    assert "tunnel_clearance_verified" not in engine.screen("TRT_CAP_FOG_SEAL", facts).l2_missing


def test_partial_structures_trigger_separate_checks_without_changing_dominance(engine, network):
    for u in (u for u in network if u.has_bridge_overlap and u.has_tunnel_overlap):
        overlay = next(d for d in engine.screen_unit(u) if d.treatment_id == "TRT_THIN_OVERLAY")
        direct = engine.screen("TRT_THIN_OVERLAY", u.facts)
        gates = {g["field"]: g for g in overlay.gates}
        for kind, check in (("bridge", "bridge_load_check_passed"), ("tunnel", "tunnel_clearance_verified")):
            assert gates[check]["overlap_mode"] == ("dominant" if u.structure_category == kind else "partial")
            assert gates[check] in direct.gates
    partial = OBS | dict(has_bridge_overlap=True, has_tunnel_overlap=True)
    for tid in ("TRT_CAP_FOG_SEAL", "TRT_THIN_OVERLAY"):
        decision = engine.screen(tid, partial)
        assert "bridge_load_check_passed" in decision.l2_missing
        assert engine.screen(tid, partial | dict(bridge_load_check_passed=False)).region == "NEG"
    for tid in ("TRT_THIN_OVERLAY", "TRT_MILL_REPAVE_GAC"):
        assert "tunnel_clearance_verified" in engine.screen(tid, partial).l2_missing
        assert engine.screen(tid, partial | dict(tunnel_clearance_verified=False)).region == "NEG"
    with pytest.raises(ValueError, match="contradicts"):
        engine.screen("TRT_CAP_FOG_SEAL", OBS | dict(structure_category="bridge", has_bridge_overlap=False))
    with pytest.raises(ValidationError):
        engine.screen("TRT_THIN_OVERLAY", OBS | dict(has_tunnel_overlap=1))


def test_unknown_triggers_preserve_plausibility_and_reserve_l2(engine):
    for key in ("structure_category", "has_alligator_crack", "has_non_patch_distress", "has_bridge_overlap"):
        d = engine.screen("TRT_MICRO_SURFACING", {k: v for k, v in OBS.items() if k != key})
        assert key in d.l2_missing and d.Pl == 1 and d.U >= .35 and not d.l2_verified


    for tid in ("TRT_THIN_OVERLAY", "TRT_MILL_REPAVE_GAC"):
        d = engine.screen(tid, OBS | dict(has_tunnel_overlap=None))
        assert "has_tunnel_overlap" in d.l2_missing and d.region == "BND_L1_MISSING"
    assert "has_tunnel_overlap" not in engine.screen(
        "TRT_MICRO_SURFACING", OBS | dict(has_tunnel_overlap=None)).l2_missing
    d = engine.screen("TRT_CAP_FOG_SEAL", OBS | dict(has_bridge_overlap=None))
    assert "has_bridge_overlap" in d.l2_missing and d.Pl == 1 and d.Bel <= .65


def test_clause_authority_and_scope_do_not_become_signoff(engine):
    for rules in engine.extensions.values():
        for rule in rules:
            assert rule["review_status"] == "pending_review" and rule["rule_scope"]
            leaf, = rule["conditions_ast"]["conditions"]
            if leaf["deontic_level"] in {"mandatory_hard", "conditional_pretreatment"}:
                assert rule["authority_tier"] == "mandatory_normative_rule"
                assert rule["id"] in {"JTG 5142-2019 §12.1.4", CORING, PRETREAT}
            if rule["id"] == FUNCTIONAL:
                assert rule["authority_tier"] == "advisory_normative_rule"
                assert leaf["deontic_level"] == "advisory_soft" and leaf["l2_core_required"]
    d = engine.screen("TRT_THIN_OVERLAY", OBS | dict(has_tunnel_overlap=True, hist_pssi_value=99.))
    assert all(g["review_status"] and g["rule_scope"] and g["source_locator"] and g["authority_tier"]
               for g in (*d.gates, *d.advisories))
    assert next(g for g in d.gates if g["field"] == "elevation_constrained")["authority_tier"] == (
        "research_prior_or_scenario")


def test_coring_is_indispensable_and_pretreatment_is_separate(engine):
    tid = "TRT_MICRO_SURFACING"
    facts = OBS | dict(has_alligator_crack=True, has_non_patch_distress=True, hist_pssi_value=99.)
    d = engine.screen(tid, facts)
    checks = {"dual_point_coring_completed", "base_intact", "structural_strength_adequate"}
    assert checks <= set(d.l2_missing) and d.Bel <= .65 and d.U >= .35
    assert {"JTG 5421-2018 §A.2.7", "JTG 5421-2018 表5.6.2", "JTG 5421-2018 §5.5.3"} <= set(d.clause_ids)
    assert any(g["field"] == "dual_point_coring_completed" and g["package_id"] == "PKG_CORING"
               and g["source_locator"].endswith("#L961") for g in d.gates)
    boundary = engine.screen(tid, facts | dict(base_intact=False))
    assert boundary.region == "BND_ADVISORY" and boundary.requires_pretreatment and not boundary.obstacles
    assert any(a["field"] == "base_intact" and a["rule_id"] == FUNCTIONAL for a in boundary.advisory_deviations)
    assert "base_intact" not in boundary.l2_missing and "base_intact" not in d.mandatory_missing
    for completed in (None, False):
        state = engine.screen(tid, facts | dict(dual_point_coring_completed=completed,
                                                base_intact=True, structural_strength_adequate=True))
        assert "dual_point_coring_completed" in state.l2_missing and not state.obstacles
        assert state.Pl_hard == 1 and state.Bel_hard <= .65 and not state.l2_verified
        assert next(g for g in state.gates if g["clause_id"] == CORING)["status"] == "pending"
    with pytest.raises(ValidationError):
        engine.screen(tid, facts | {"dual_point_coring_completed": 0})
    verified = facts | dict.fromkeys(checks, True)
    assert engine.screen(tid, verified).l2_verified and engine.screen(tid, verified).requires_pretreatment
    assert not engine.screen(tid, verified | dict(existing_distress_repaired=True)).requires_pretreatment


def test_separate_distress_and_coring_triggers_and_fact_parity(engine, network):
    tid = "TRT_MICRO_SURFACING"
    for u in (u for u in network if u.candidate):
        assert engine.screen_unit(u) == [engine.screen(t, u.facts) for t in engine.base.treatments_for(u.pavement_type)]
        original = legacy_facts(u.facts)
        assert not {"structure_category", "has_alligator_crack", "has_non_patch_distress", "screening_context",
                    "has_bridge_overlap", "has_tunnel_overlap"} & original.keys()
        d = engine.screen(tid, u.facts)
        assert (PRETREAT in d.clause_ids) == u.has_non_patch_distress
        assert (CORING in d.clause_ids) == u.has_alligator_crack
    patch = next(u for u in network if u.candidate and not u.has_non_patch_distress and u.distress["strip_patch"].count)
    assert PRETREAT not in engine.screen(tid, patch.facts).clause_ids
    facts = OBS | dict(has_non_patch_distress=True)
    d = engine.screen(tid, facts)
    assert "REPAIR_EXISTING_DISTRESS" in d.pretreatment_codes and CORING not in d.clause_ids
    repaired = engine.screen(tid, facts | dict(existing_distress_repaired=True))
    assert "REPAIR_EXISTING_DISTRESS" not in repaired.pretreatment_codes
    assert next(g for g in repaired.gates if g["clause_id"] == PRETREAT)["status"] == "resolved"
    with pytest.raises(ValidationError):
        engine.screen(tid, facts | dict(screening_context={"structural_strength_adequate": True}))


def test_scenarios_and_stale_pssi_cannot_substitute_for_checks(engine):
    tid = "TRT_HOT_IN_PLACE_RECYCLING"
    enriched = OBS | dict(hist_pssi_value=100., traffic_load_class_interval=("heavy", "very_heavy"),
                          base_category="rigid_base", surface_thickness_cm=12.)
    d, raw = engine.screen(tid, enriched), engine.screen(tid, OBS)
    assert (d.Bel, d.Pl, d.region) == (raw.Bel, raw.Pl, raw.region)
    assert "pssi" in d.l2_missing and not d.l2_verified
    assert {"JTG 5421-2018 §4.3.1", "JTG 5421-2018 表5.5.2-2", "JTG 5142-2019 §13.0.5"} <= set(d.clause_ids)


def test_all_operational_pairs_and_randomized_axioms(network, engine):
    result = verify_evidential_axioms(network, engine, synthetic_trials=256, seed=42)
    assert result["operational_pairs"] == 211350 and result["synthetic_pairs"] == 256
    assert result["rehab_pairs"] == 258
    assert result["violations"] == dict(A1=0, A2=0, A3=0, A4=0) and result["passed"]
    assert all(result["checks"][name] > 0 for name in result["violations"])


def test_paired_transitions_and_stratified_grid(network, engine):
    k1 = run_exp_k1_plus(network, engine)
    assert len(k1["preventive"]) == 5820 and k1["summary"]["preventive"]["units"] == 388
    assert len(k1["rehab"]) == 258 and k1["summary"]["rehab"]["units"] == 86
    assert len({r["segment_id"] for r in k1["rehab"] if r["v41"] == "not_screened_pci_fallback"}) == 46
    assert all(r["clause_ids"] for r in k1["preventive"] + k1["rehab"])
    assert k1["summary"]["preventive"]["changed_missing"] == 913
    for kind, field, counts in (("bridge", "bridge_load_check_passed", (41, 31)),
                                ("tunnel", "tunnel_clearance_verified", (6, 0))):
        gates = {r["segment_id"]: g["overlap_mode"] for r in k1["preventive"]
                 for g in r["gates"] if g["field"] == field}
        assert set(gates) == {u.segment_id for u in network if u.candidate and kind in u.structure_categories}
        assert tuple(list(gates.values()).count(mode) for mode in ("dominant", "partial")) == counts
    for section in ("preventive", "rehab"):
        s = k1["summary"][section]
        assert "gating_counts" not in s
        for name, count in s["triggered_pairs"].items():
            triggered = [r for r in k1[section] if any(g["field"] == name for g in r["gates"])]
            assert len(triggered) == count
            assert s["active_pending_pairs"][name] == sum(
                r["v42"] != "NEG" and name in r["missing_after"] for r in triggered)
    s = k1["summary"]["preventive"]
    for key, expected in [("bridge_load_check_passed", (1008, 720)), ("tunnel_clearance_verified", (48, 48)),
                          ("dual_point_coring_completed", (225, 165)), ("has_non_patch_distress", (2640, 0))]:
        assert (s["triggered_pairs"][key], s["active_pending_pairs"][key]) == expected
    assert len(k1["sensitivity"]) == 18
    for scheme in ("tier", "tier_steep", "equal"):
        for subset, pairs in (("all", 5820), ("active_discount", 2355)):
            rows = [r for r in k1["sensitivity"] if r["weights"] == scheme and r["subset"] == subset]
            assert [r["lambda_adv"] for r in rows] == [.15, .25, .35] and {r["pairs"] for r in rows} == {pairs}
            assert len({r["mean_U_hard"] for r in rows}) == 1
            assert rows[0]["mean_Bel_eff"] > rows[1]["mean_Bel_eff"] > rows[2]["mean_Bel_eff"]
