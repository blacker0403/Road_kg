"""Keep safety obligations and special structures visible independent of pavement spending."""
import numpy as np
import pandas as pd

from . import LANE, METHOD, UNIT

FIELDS = [UNIT, *LANE, "start_m", "end_m", "length_m", "area_m2", "structure", "special_kind",
          "verification_reason", "safety_recheck", "pci_standard_t", "sri_t", "spatial_block_id",
          "source_record_id", "detail_id", "ood_warning_level"]


class SafetyPreemptionQueue:
    """Reserve whole feasible work zones. Extra safety benefit may arise in the ordinary competition."""

    def __init__(self, model, budget, cfg, *, ratio=None, policy=None, route_cap=1.):
        settings = cfg["safety"]
        self.policy = policy or settings["primary"]
        self.ratio = settings["safety_budget_cap_ratio"] if ratio is None else ratio
        if self.policy not in ("mandatory_preempt", "unconstrained_tradeoff"):
            raise ValueError("Unknown safety policy")
        if not (0 <= self.ratio <= 1 and 0 < route_cap <= 1):
            raise ValueError("Invalid budget share")
        self.model, self.budget, self.route_limit = model, budget, route_cap*budget
        self.limit = self.ratio*budget if self.policy == "mandatory_preempt" else 0.
        self.reserve = model.solve(self.limit, safety=True, route_limit=self.route_limit)

    def solve(self, **kwargs):
        return self.model.solve(self.budget, route_limit=self.route_limit, fixed=self.reserve.chosen, **kwargs)

    def greedy(self, strategy):
        return self.model.greedy(self.budget, route_limit=self.route_limit, fixed=self.reserve.chosen, strategy=strategy)

    def ledger(self, candidates, plan):
        m = self.model
        flags = candidates.loc[candidates.safety_recheck].reindex(columns=FIELDS).copy()
        flags["queue"] = "SafetyPreemptionQueue"
        flags["policy"] = self.policy
        flags["pavement_budget_yuan"] = self.budget
        flags["priority_cap_yuan"] = self.limit
        flags["priority_commitment_yuan"] = self.reserve.spend
        priced = set(m.o[UNIT]) if m.n else set()
        skid = set(m.o.loc[m.safe, UNIT]) if m.n else set()
        buildable = {m.ids[i] for i in m.feasible if m.safe[i]}
        chosen = {m.ids[i]: i for i in plan.chosen}
        flags["has_priced_skid_option"] = flags[UNIT].isin(skid)
        flags["has_sectional_skid_option"] = flags[UNIT].isin(buildable)
        flags["treatment_id"] = flags[UNIT].map({sid: m.o.at[i, METHOD] for sid, i in chosen.items()})
        flags["covered"] = flags[UNIT].isin({s for s, i in chosen.items() if m.safe[i]})
        flags["preempted"] = flags[UNIT].isin({m.ids[i] for i in self.reserve.chosen if m.safe[i]})
        flags["status"] = np.select([flags.preempted, flags.covered], ["priority", "ordinary"], "pending")
        spot = flags.special_kind.eq("") & ~flags.has_sectional_skid_option
        flags.loc[spot, "status"] = "routine_spot_remediation"
        flags["warning_reason"] = np.select(
            [flags.covered, flags.special_kind.ne(""), ~flags[UNIT].isin(priced),
             ~flags.has_priced_skid_option, ~flags.has_sectional_skid_option,
             flags.treatment_id.notna()],
            ["", "structure_special_verification", "unpriced_or_evidence_excluded",
             "no_skid_restoring_option", "no_feasible_contiguous_window", "selected_method_not_skid_restoring"],
            "budget_or_route_limit" if self.policy == "mandatory_preempt" else "unconstrained_tradeoff")
        flags["verification"] = "优先核实抗滑、坑槽、现场安全及既有处治回执"
        return flags.sort_values(["covered", *LANE, "start_m"]).reset_index(drop=True)


class StructureSpecialQueue:
    """Verification allowances are separate from the ordinary construction envelope."""

    def __init__(self, cfg):
        self.spec = cfg["structure"]

    def schedule(self, candidates):
        trace = ["h3_original_structure", "structure_review", "special_structure_ids", "structure_map_ids",
                 "special_overlap_m", "obstruction_start_m", "obstruction_end_m"]
        d = candidates.loc[candidates.is_special].reindex(columns=FIELDS+trace).copy()
        d = d.sort_values(["safety_recheck", *LANE, "start_m"], ascending=[False, True, True, True, True])
        d["queue"] = "StructureSpecialQueue"
        d["verification_order"] = np.arange(1, len(d)+1)
        d["batch"] = np.where(d.safety_recheck, "优先核查", "专项核查")
        d["verification"] = d.special_kind.map(self.spec["verification"])
        crossing = d.structure_review.eq(True) & d.special_kind.ne("boundary")
        d.loc[crossing, "verification"] += "，" + self.spec["verification"]["boundary"]
        d["reserve_per_m_yuan"] = d.special_kind.map(self.spec["reserve_per_m_yuan"])
        if d[["verification", "reserve_per_m_yuan"]].isna().any().any() or d.reserve_per_m_yuan.lt(0).any():
            raise ValueError("Missing structure verification or reserve rate")
        d["reserve_yuan"] = (d.length_m*d.reserve_per_m_yuan).round(2)
        d["cumulative_reserve_yuan"] = d.reserve_yuan.cumsum()
        d["scope"] = "按整单元核验长度单列专项费，跨界只计一次"
        d["basis"] = np.where(d.special_kind.isin(["bridge", "tunnel"]),
                              "JTG 5142—2019 §12.1.4、§12.1.5", "结构资料及边界复核")
        d["overlay_review"] = "JTG 5142—2019 §9.1.5、§9.2.1"
        return d.reset_index(drop=True)
