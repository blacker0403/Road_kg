import pytest

from pavement_knowledge.knowledge_eval import eval_k3_tables as k3


def test_independent_raw_labels():
    crack = {
        "distress_code": "ASPHALT_ALLIGATOR_CRACK",
        "severity": "light",
        "measured_value": 0.2,
        "unit": "m2",
        "is_patch_trace": False,
    }
    other = dict(crack, distress_code="ASPHALT_LONG_CRACK", severity="heavy", unit="m")
    patch = dict(crack, is_patch_trace=True)
    assert k3._expected_labels([dict(crack, measured_value=0)]) == ("empty", [False, False])
    assert k3._expected_labels([patch]) == ("patch_only", [False, False])
    assert k3._expected_labels([patch, other]) == ("other", [True, False])
    assert k3._expected_labels([other, crack]) == ("alligator", [True, True])
    with pytest.raises(ValueError, match="measurement"):
        k3._expected_labels([dict(crack, unit="m")])
    with pytest.raises(ValueError, match="severity"):
        k3._expected_labels([dict(crack, severity="invalid")])


def test_h1_filtered_before_stratification_and_runtime_independent(monkeypatch):
    sample, counts = k3._real_sample(1)
    assert counts["source_observations"] == 14744
    assert counts["h1_excluded"] == 654
    assert counts["eligible_observations"] == 14090
    assert counts["h1_overlap"] == 0
    assert all(row["passed"] for row in sample)
    # Block only one side of two different pairs, then require both strata to refill.
    extra = {(sample[0]["pci_inspection_id"], 2025), (sample[1]["pqi_inspection_id"], 2025)}
    original = k3.blocked_keys
    monkeypatch.setattr(k3, "blocked_keys", lambda db: original(db) | extra)
    monkeypatch.setattr(
        k3.store,
        "diagnose_unit_distresses",
        lambda rows: {"requires_pretreatment": False, "requires_dual_point_coring": False},
    )
    filtered, after = k3._real_sample(1)
    assert after["h1_excluded"] == 656
    assert after["h1_overlap"] == 0
    assert after["sample_by_stratum"] == counts["sample_by_stratum"]
    assert not any(r["source_ids"] == prior["source_ids"] for r in filtered for prior in sample[:2])
    assert {r["stratum"] for r in filtered if not r["passed"]} == {"alligator", "other"}
