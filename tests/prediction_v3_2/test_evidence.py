"""Checks on provenance, evidence timing, non-identification, and the legacy risk set."""
import numpy as np
import pandas as pd
import pytest

from pavement_knowledge.prediction_v3_2.evidence import (
    INCREASED, MEASURES, NEW, NONE, as_of, build_evidence, patch_flags,
)


@pytest.fixture(scope="module")
def reconstruction():
    return build_evidence()


def test_full_reconstruction_and_old_denominator(reconstruction):
    p, links, tables = reconstruction
    assert len(p) == 52_836 and p.panel_row_id.is_unique
    assert p.pci_source_id_t.eq(p.distress_source_record_id).all()
    assert p[["pci_row_t", "pci_row_t1"]].notna().all().all()
    assert links.event_id.nunique() == 771
    assert not links.duplicated(["segment_id", "event_id"]).any()
    assert links.coverage_ratio.between(0, 1, inclusive="right").all()
    assert (links.first_evidence_year >= links.reported_year).all()
    c = tables["evidence_recount"].iloc[0]
    assert (c.fit_85_to_lt90, c.ends_ge90, c.patch_total) == (838, 617, 280)
    assert (c.new_patch, c.increased_patch, c.patch_2023, c.patch_below90) == (174, 106, 217, 64)
    assert c.strict_pattern == 125 and c.reach90_with_event == 0
    assert tables["audit_reconciliation"].disagreements.eq(0).all()
    headers = tables["patch_headers"]
    assert headers.evaluation_year.value_counts().to_dict() == {2023: 6, 2024: 6}
    assert headers.header_W_Z_AL_AP.nunique() == 1
    batches = tables["patch_by_batch"]
    shift = batches[batches.as_of_year.eq(2023) & batches.crack_t1.eq(0)]
    assert shift.old_flagged.sum() == 214


def test_repeated_labels_and_unknown_order(reconstruction):
    p, links, _ = reconstruction
    g = p[p.segment_id.eq("G80_GUANGYUN_DOWN_B_83200_83300")].set_index("as_of_year")
    old = g.loc[2020]
    assert old.evidence_class == "same_lane_same_year_order_unknown" and not old.strict_order
    assert set(old.event_ids.split("|")) == {"MEVT_00404", "MEVT_00355"} and old.candidate_count == 1
    witness = links[links.segment_id.eq(old.segment_id) & links.event_id.eq("MEVT_00404")].iloc[0]
    assert witness.source_count == 12 and witness.coverage_ratio == 1
    assert old.neighbor_rises == 2
    assert g.loc[2024].evidence_class == "no_record_found"
    assert not g.loc[2024].suspected_routine_patch


def test_yunluo_trace_does_not_certify_treatment(reconstruction):
    p, _, _ = reconstruction
    r = p[p.segment_id.eq("G2518_YUNLUO_DOWN_D_316300_316400") & p.as_of_year.eq(2022)].iloc[0]
    assert (r.pci_row_t, r.pci_row_t1) == (1238, 1238)
    assert (r.trans_crack_m_t, r.trans_patch_m_t1) == (8.27, 8.34)
    assert (r.pci_standard_t, r.target_pci_standard_t1) == (89.29, 95.84)
    assert r.trans_crack_m_state_t1 == "blank" and r.trans_new
    assert r.evidence_class == "suspected_routine_patch"
    assert r.history_unprovided and not r.event_ids


def test_cutoff_masks_late_reports_and_conflicts(reconstruction):
    p, _, _ = reconstruction
    view = as_of(p, 2022)
    assert view.after_eval_year.max() == 2022
    assert view.conflict.sum() == 0
    assert view.first_lane_year.gt(2022).any()
    assert not view.loc[view.first_lane_year.gt(2022), "same_lane"].any()
    assert view.candidate_count.eq(0).equals(view.event_ids.eq(""))
    later = as_of(p, 2024)
    assert later.conflict.any() and later.loc[later.conflict, "conflict_year"].le(2024).all()
    assert not later.loc[later.conflict, "same_lane"].any()


def test_patch_states_and_precedence_independent_of_scores():
    d = pd.DataFrame({f"{name}_{t}": [np.nan]*5 for name in MEASURES for t in ["t", "t1"]})
    d["pci_inspection_id_t"] = "pre"
    d["pci_inspection_id_t1"] = ["post"]*4+[None]
    d["distress_status_t1"] = "inspected_only_patch_trace"
    d["long_crack_m_t"] = [1, 1, 1, 0, 1]
    d["long_crack_m_t1"] = [0, np.nan, np.nan, np.nan, np.nan]
    d["long_patch_m_t"] = [np.nan, 1, 2, 1, np.nan]
    d["long_patch_m_t1"] = 3
    d["trans_crack_m_t"] = [1, 0, 1, 0, 0]
    d["trans_patch_m_t1"] = 4
    flags = patch_flags(d)
    assert flags.patch_pattern.tolist() == [NEW, INCREASED, NEW, NONE, NONE]
    assert flags.long_crack_m_state_t1.tolist() == ["measured_zero", "blank", "blank", "blank", "not_inspected"]
    pd.testing.assert_frame_equal(flags, patch_flags(d.assign(pci_standard_t=10, target_pci_standard_t1=100)))
