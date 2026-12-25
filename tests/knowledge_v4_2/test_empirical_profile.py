"""Cross-check population boundaries and the denominators behind the printed estimates."""
import pytest

from pavement_knowledge.core.io import read_csv
from pavement_knowledge.knowledge_v4_2 import KNOWLEDGE_KIND
from pavement_knowledge.knowledge_v4_2.empirical_profile import write_profiles
from pavement_knowledge.knowledge_v4_2.holistic_view import load_holistic_view


@pytest.fixture(scope="module")
def profile(tmp_path_factory):
    out = tmp_path_factory.mktemp("profile")
    return out, write_profiles(load_holistic_view(), out)


def test_profiles_keep_pci_bases_and_source_populations_separate(profile):
    out, summary = profile
    network = read_csv(out / "network_age_condition_profile.csv")
    assert len({(r["route_id"], r["evaluation_year"]) for r in network}) == 42
    current = [r for r in network if r["evaluation_year"] == "2025"]
    assert sum(int(r["h2_operational_n"]) for r in current) == 14090
    assert [(r["route_id"], r["outside_h2_n"]) for r in current if int(r["outside_h2_n"])] == [
        ("G80_GUANGYUN", "654")]
    full, h2 = (summary["patch"][name] for name in ("all_records", "h2_all"))
    assert full["patch_share"] == pytest.approx(25606 / 33532)
    assert full["patch_gap_mean"] is None  # No asphalt/cement PCI pooling.
    assert h2["patch_share"] == pytest.approx(6383 / 7599)
    assert h2["patch_gap_mean"] == pytest.approx(h2["pci_repaired_mean"] - h2["pci_standard_mean"])
    assert h2["positive_gap_units"] == 1064
    assert sum(summary["conflicts"].values()) == 866


def test_three_editions_esal_and_archived_denominators(profile):
    _, summary = profile
    spec = summary["spec"]
    assert (spec["micro_2019"]["yes"], spec["micro_2021"]["yes"]) == (8595, 8218)
    assert [spec[f"network_2026_{k}"]["yes"] for k in ("open", "closed")] == [388, 389]
    assert all(sum(states.values()) == 14090 for states in spec.values())
    assert len(summary["esal"]) == 7
    for row in summary["esal"]:
        assert row["knowledge_kind"] == KNOWLEDGE_KIND
        assert row["service_load_ratio_lo"] <= row["service_load_ratio_mid"] <= row["service_load_ratio_hi"]
        assert row["service_load_ratio_mid"] == pytest.approx(
            row["esal_cumulative_mid"] / row["design_cumulative_axle_loads"])
    archive = summary["archive"]
    assert archive["mismatches"] == 0 and archive["P11"]["E1-5"]["accepted_tp"] == 83
    assert archive["P13"]["label_origin"] == "raw_workbook_proxy_rubric"
    assert [archive["P13"][k]["valid_positive_queries"] for k in ("unit_subcase", "parent_corridor_case")] == [4, 2]
