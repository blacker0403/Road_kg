"""Deterministic model, comparator and calibration selection."""

from dataclasses import dataclass

from . import CFG
from .profile import DataConditionProfile

_R = CFG["routing"]
_G = CFG["guard"]


@dataclass(frozen=True)
class RoutingDecision:
    scenario: str
    model: str
    calibration_mode: str
    warnings: tuple[str, ...]
    comparators: tuple[str, ...]
    validation_status: str
    feature: str
    annual_model: str
    use_donors: bool


def select_route(profile: DataConditionProfile) -> RoutingDecision:
    p = profile
    flags = []
    local = (
        p.history_cycles >= 1
        and p.natural_pairs >= _R["min_pairs"]
        and p.spatial_blocks >= _R["min_blocks"]
    )
    donor = (
        not local
        and p.donor_routes >= _R["min_donor_routes"]
        and p.donor_pairs >= _R["min_pairs"]
        and p.donor_cycles >= 2
        and p.donor_blocks >= _R["min_blocks"]
    )
    network = p.route_count >= _R["network_routes"]
    rich = (
        p.distress_fraction >= _R["distress_fraction"]
        and p.maintenance_events
        and p.f1_available
    )
    jump = (
        p.non_c1a_rate >= _R["non_c1a_rate"]
        or p.positive_jump_rate >= _R["positive_jump_rate"]
        or p.large_jump_rate >= _R["large_jump_rate"]
        or p.jump_rate_change >= _R["jump_rate_change"]
    )
    if jump:
        flags.append("non_stationary_jump_warning")
    if p.excluded_donor_rows:
        flags.append("donor_overlap_excluded")
    if p.unique_ages < _G["min_ages"] or p.age_span < _G["min_span"]:
        flags.append("narrow_age_guard_triggered")
    if p.missing_age_fraction:
        flags.append("missing_age_markov_tail")
    if any(n < _R["min_metric_pairs"] for n in p.metric_counts.values()):
        flags.append("sparse_metric_support")
    if p.natural_pairs < _R["sparse_pairs"] and not donor:
        flags.append("sparse_history")
    calibration = "spatial_single_cycle"
    status = "research_candidate"
    if donor:
        scenario, annual = "D", "CrossRoute_B4-H"
        calibration = "donor_loro_cross_year"
        status = "sealed_loro_candidate"
    elif not local:
        scenario = "D" if p.history_cycles == 0 else "C1" if network else "C2"
        annual = "Local_Markov" if p.natural_pairs else "B1_persistence"
        flags.append("uncalibrated_fallback")
        status = "fallback"
    elif p.history_cycles == 1:
        scenario, annual = ("C1" if network else "C2"), "B4-H"
        flags.append("single_cycle_spatial_calibration")
        status = "spatial_only"
    else:
        scenario = "A" if network and rich else "B1" if network else "B2"
        annual = {"A": "B4-F1-H", "B1": "Ensemble(B3-H,B4-H)", "B2": "B4-H"}[scenario]
        calibration = "prequential_cross_year"
    model = annual
    if p.horizon > 1:
        scenario = "E2" if p.missing_age_fraction else "E1"
        if local or donor:
            model, annual = "TwoStage(B4-H)", "B4-H"
    refs = ["B1_persistence", "B2_modified_s_guarded"]
    if scenario.startswith(("C", "E")):
        refs.append("Local_Markov")
    if jump and local and annual != "B4-H":
        refs.append("B4-H")
    return RoutingDecision(
        scenario,
        model,
        calibration,
        tuple(flags),
        tuple(m for m in refs if m != model),
        status,
        CFG["features"][scenario],
        annual,
        donor,
    )
