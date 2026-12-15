"""Phase 1 regressions, using only the read-only H2 and normative sources."""
import csv
import json

import pytest
from pydantic import ValidationError

from pavement_knowledge.audits.manifest_guard import MARKOV, PROTECTED, verify_all_protected_manifests
from pavement_knowledge.knowledge_v3 import read_jsonl
from pavement_knowledge.knowledge_v4 import EDGES, OUT, QUESTIONS, ROOT
from pavement_knowledge.knowledge_v4.evidential_screening import (
    CRACK, FILL, MODES, STRENGTH, Screening, compute_field_voi, empirical_priors, operational_units, walkthrough,
)
from pavement_knowledge.knowledge_v4.verbatim_audit import ART, EXCERPT, FIXES, REF, TABLE, audit, check_span

MICRO = "TRT_MICRO_SURFACING"
HOT = "TRT_HOT_IN_PLACE_RECYCLING"
OVERLAY = "TRT_NOVACHIP"
BASE = dict(highway_grade="expressway", pavement_type="asphalt", pci=95, rqi=95, rdi=95, sri=90)


@pytest.fixture(scope="module")
def engine():
    return Screening()


@pytest.fixture(scope="module")
def units():
    return operational_units()


def test_verbatim_and_negative_controls():
    a = audit()
    assert a["passed"] and (a["rules"], a["approved_edges"]) == (27, 44)
    assert len(a["legacy_negative_controls"]) == 3 and not any(x["matched"] for x in a["legacy_negative_controls"])
    assert check_span(EXCERPT + "#L111", "PSSI | ≥80")
    assert not check_span(EXCERPT + "#L110", "PSSI | ≥80")
    assert not check_span(EXCERPT + "#L111", "PSSI | ≥81")
    edges = read_jsonl(EDGES)
    assert {e["edge_id"] for e in edges if e["to_id"] == REF} == FIXES
    assert {e["to_id"] for e in edges if e["from_clause_id"] == REF and e["relation_type"] == "REFERENCES"} == {ART, TABLE}


def test_paired_ablation():
    new = read_jsonl(QUESTIONS)
    old = read_jsonl(ROOT / "data/benchmark/knowledge_v3_unexposed/questions.jsonl")
    assert len(new) == 21 and [q["query_id"] for q, r in zip(new, old, strict=True) if q != r] == ["KU3_011"]
    with (OUT / "graph_ablation_v4.csv").open() as f:
        rows = {(x["version"], x["arm"]): x for x in csv.DictReader(f) if x["query_id"] == "KU3_011"}
    for arm in ("G0", "G1", "G2", "G3"):
        assert rows["v3", arm]["seeds"] == rows["v4", arm]["seeds"]
        assert int(rows["v3", arm]["complete_pass"]) == 0
        assert int(rows["v4", arm]["complete_pass"]) == int(arm != "G0")


@pytest.mark.parametrize("weights", ["equal", "tier"])
def test_bounds_branches_and_obstacle_dominance(engine, weights):
    def screen(**values):
        return engine.screen(MICRO, BASE | values, weights=weights)
    pending = screen(rdi=89)
    assert pending.region == "BND" and FILL in pending.min_verification_set
    assert screen(rdi=None).region == "BND"
    assert screen(rdi=90, rut_filled_before_sealing=False).region == "POS_L1"
    assert screen(rdi=60, rut_filled_before_sealing=True).region == "POS_L1"
    assert screen(rdi=89, rut_filled_before_sealing=False).region == "NEG"
    a, b, c = screen(), screen(rut_depth_mm=30), screen(rut_depth_mm=30, **{CRACK: False})
    assert a.Bel < b.Bel < c.Bel == c.Pl == 1 and c.region == "POS_FULL"
    assert a.U > b.U > c.U == 0
    for d in (screen(pci=89), screen(rut_depth_mm=31), screen(**{CRACK: True})):
        assert d.obstacles and d.region == "NEG" and d.Bel == d.Pl == d.U == 0
    with pytest.raises(ValidationError):
        screen(pssi=True)


def test_recommendation_and_strength_sensitivity(engine):
    low = BASE | dict(pssi=79, original_asphalt_thickness_mm=69, recycling_depth_mm=40)
    hot = engine.screen(HOT, low)
    assert hot.region != "NEG" and hot.advisory["pssi"] is hot.advisory["original_asphalt_thickness_mm"] is False
    assert engine.screen(HOT, BASE | dict(pssi=80)).advisory["pssi"] is True
    rap = BASE | dict(aged_asphalt_content_pct=3.8, aged_asphalt_penetration_01mm=20)
    assert engine.screen(HOT, rap).region == "POS_FULL"
    assert engine.screen(HOT, rap | dict(aged_asphalt_content_pct=3.79)).region == "NEG"
    assert engine.screen(HOT, rap | dict(aged_asphalt_penetration_01mm=19)).region == "NEG"
    assert engine.screen(OVERLAY, low).region == "NEG"
    assert STRENGTH in engine.screen(OVERLAY, low, MODES[1]).gains
    assert STRENGTH not in engine.screen(OVERLAY, BASE | dict(pssi=80)).gains


def test_real_ingestion_and_walkthrough(units, engine):
    cohort = [u for u in units if u.candidate]
    assert (len(units), len(cohort)) == (14090, 388)
    assert [sum(u.facts["pssi"] is not None for u in group) for group in (units, cohort)] == [1203, 75]
    assert sum(u.facts.get("pssi") is not None and u.facts["pssi"] < 80 for u in units) == 6
    assert any(x["distress_code"] == "ASPHALT_POTHOLE" and x["measured_value"] > 0
               and CRACK not in u.facts for u in cohort for x in u.distress)
    cases = walkthrough(cohort, engine)
    assert len({x["profile"] for x in cases}) == len({x["segment_id"] for x in cases}) == 5
    for c in cases:
        chain = [c["baseline"], *c["steps"]]
        assert c["steps"] and all(a["U"] > b["U"] for a, b in zip(chain, chain[1:]))


def test_voi_shared_field_and_determinism(engine, units):
    facts = BASE | {CRACK: False, STRENGTH: True}
    pair = [engine.screen(t, facts) for t in (OVERLAY, "TRT_OGFC_10")]
    ranking = compute_field_voi([pair], {})
    assert ranking[0]["gain_ge2_units"] == 1 and ranking[0]["delta_U"] == pytest.approx(2/9)
    assert next(r for r in ranking if r["prior"] == "empirical")["gain_ge2_units"] == .5
    matrix = [[engine.screen(t, u.facts) for t in engine.rules] for u in units if u.candidate]
    priors = empirical_priors(units, engine)
    assert priors[STRENGTH] == (1197, 1203)
    ranking = compute_field_voi(matrix, priors)
    assert ranking == compute_field_voi(matrix, priors)
    rut = next(r for r in ranking if r["prior"] == "optimistic" and r["field"] == "rut_depth_mm")
    after = [[engine.screen(t, u.facts | {"rut_depth_mm": 12}) for t in engine.rules] for u in units if u.candidate]
    assert rut["gain_ge2_units"] == sum(sum(d.l2_verified for d in row) >= 2 for row in after)
    assert rut["delta_U"] == pytest.approx(sum(d.U-e.U for rows in zip(matrix, after) for d, e in zip(*rows)))


def test_operational_matrix():
    seen, passed = set(), set()
    with (OUT / "evidential_unit_matrix.csv").open() as f:
        for row in csv.DictReader(f):
            key = row["segment_id"], row["treatment_id"]
            assert key not in seen
            seen.add(key)
            for prefix in ("", "strict_"):
                bel, pl, u = (float(row[prefix+k]) for k in ("Bel", "Pl", "U"))
                assert 0 <= bel <= pl <= 1 and u == pl-bel
                assert (row[prefix+"region"] == "NEG") == (pl == 0)
                assert float(row[prefix+"tier_U"]) == pl-float(row[prefix+"tier_Bel"])
            if row["candidate"] == "True" and row["region"] == "POS_L1":
                passed.add(key[0])
    assert len(seen) == 14090*6 and len(passed) > 0


def test_eight_seals_and_markov_anchor():
    checks = verify_all_protected_manifests(ROOT)
    assert len(set(PROTECTED) - {MARKOV}) == 8
    assert checks["all_intact"] and all(not x["drift"] for x in checks["manifests"].values())
