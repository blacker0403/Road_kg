"""Two-level case retrieval rankers (E3-0 to E3-7), deterministic task-profile classifier,
and pre-maintenance MMR diversity selector for Stage P13 (RQ3).

Reuses `pavement_knowledge.retrieval.similarity.compare` and `semantic_text` without post-observation leakage.
"""

from __future__ import annotations

from collections import Counter
from copy import deepcopy
from typing import Any, Mapping, Sequence

import numpy as np

from pavement_knowledge.retrieval.similarity import compare, distress_similarity
from pavement_knowledge.retrieval.text import semantic_text


def classify_case_query_task(
    query_text: str,
    pre_features: Mapping[str, Any],
) -> str:
    """Deterministically map query text & pre-maintenance features to one of 4 pre-registered task profiles.
    Never inspects relevance labels, historical treatments, or post-maintenance observations."""
    t = (query_text or "").lower()
    rdi = pre_features.get("pre_rdi")
    pci = pre_features.get("pre_pci_standard")
    dist_codes = {
        str(d.get("distress_code", "")).upper()
        for d in pre_features.get("pre_distress_items", [])
        if not d.get("is_patch_trace", False) and float(d.get("measured_value", 0)) > 0
    }

    if (
        any(k in t for k in ("车辙", "rdi", "流动变形", "rut"))
        or "RUTTING" in dist_codes
        or any("RUT" in c for c in dist_codes)
        or (rdi is not None and float(rdi) < 85.0)
    ):
        return "rutting_focused"

    if (
        any(k in t for k in ("结构", "基层", "补强", "沉陷", "龟裂", "桥面", "构造"))
        or any(k in c for c in dist_codes for k in ("ALLIGATOR", "SUBSIDENCE", "PUMPING", "POTHOLE"))
        or (pci is not None and float(pci) < 82.0)
    ):
        return "structural_distress"

    if (
        any(k in t for k in ("预防", "微表处", "雾封层", "超薄", "抗滑", "sri"))
        or (
            pci is not None
            and float(pci) >= 90.0
            and (rdi is None or float(rdi) >= 88.0)
        )
    ):
        return "preventive_experience"

    return "default_general"


def _known(v: Any) -> bool:
    return v is not None and v not in ("unknown", "not_applicable_or_unspecified", "mixed", "")


def _gower_similarity(
    a: Mapping[str, Any],
    b: Mapping[str, Any],
    scales: Mapping[str, float],
) -> tuple[float | None, float]:
    """Mixed-type Gower similarity over pre-maintenance numeric and categorical fields."""
    num_keys = [
        "pre_pci_standard",
        "pre_rqi",
        "pre_rdi",
        "pre_sri",
        "pre_natural_traffic_veh_per_day",
        "pre_heavy_vehicle_ratio_pct",
        "pre_service_age_years",
        "pre_prior_treatment_count",
    ]
    cat_keys = [
        "pre_pavement_type",
        "pre_structure_category",
        "pre_base_category",
        "pre_wearing_material_code",
    ]
    sims: list[float] = []
    total_fields = len(num_keys) + len(cat_keys) + 1
    for k in num_keys:
        x, y = a.get(k), b.get(k)
        if _known(x) and _known(y):
            sc = float(scales.get(k, 100.0))
            sims.append(max(0.0, 1.0 - abs(float(x) - float(y)) / sc))
    for k in cat_keys:
        x, y = a.get(k), b.get(k)
        if _known(x) and _known(y):
            sims.append(1.0 if x == y else 0.0)
    d_sim = distress_similarity(a, b)
    if d_sim is not None:
        sims.append(d_sim)
    if not sims:
        return None, 0.0
    return float(sum(sims) / len(sims)), len(sims) / total_fields


def pre_maintenance_redundancy(
    cand_a: Mapping[str, Any],
    cand_b: Mapping[str, Any],
    scales: Mapping[str, float],
) -> float:
    """Compute pre-maintenance redundancy D(c, r) in [0, 1] between two candidate cases.
    Uses ONLY group ID, spatial block / route proximity, and pre-maintenance features."""
    same_group = 1.0 if cand_a["case_group_id"] == cand_b["case_group_id"] else 0.0
    same_block = (
        1.0
        if (
            cand_a.get("spatial_eval_block_id")
            and cand_a.get("spatial_eval_block_id") == cand_b.get("spatial_eval_block_id")
        )
        else 0.0
    )
    fa = cand_a["retrospective_pre_state_features"]
    fb = cand_b["retrospective_pre_state_features"]
    prof_sim, _ = _gower_similarity(fa, fb, scales)
    prof_term = prof_sim if prof_sim is not None else 0.0
    # Weighted combination in [0, 1]: heavily penalizes same project group while allowing genuinely distinct subcases
    return float(min(1.0, 0.65 * same_group + 0.20 * same_block + 0.15 * prof_term))


def filter_eligible_case_candidates(
    query_case: Mapping[str, Any],
    cases: Sequence[Mapping[str, Any]],
    policy: Mapping[str, Any],
    *,
    level: str = "unit_subcase",
    cutoff: str | None = None,
    mode: str = "retrospective",
    cross_road: bool = False,
) -> tuple[list[Mapping[str, Any]], dict[str, int]]:
    """Apply identical safety, temporal, split/group/block isolation, and compatibility gates across ALL rankers."""
    feat_key = (
        "decision_time_retrieval_features"
        if mode == "strict_as_of"
        else "retrospective_pre_state_features"
    )
    q_feat = query_case.get(feat_key) or {}
    skipped: Counter[str] = Counter()
    related_groups = {query_case.get("case_group_id")} - {None}
    related_blocks = {query_case.get("spatial_eval_block_id")} - {None}
    related_parents = {query_case.get("parent_case_id"), query_case.get("case_id")} - {None}

    if q_feat.get("segment_id"):
        for c in cases:
            if c.get("retrospective_pre_state_features", {}).get("segment_id") == q_feat["segment_id"]:
                if c.get("case_group_id"):
                    related_groups.add(c["case_group_id"])
                if c.get("spatial_eval_block_id"):
                    related_blocks.add(c["spatial_eval_block_id"])

    eligible: list[Mapping[str, Any]] = []
    for c in cases:
        row = c.get(feat_key) or {}
        action = c["historical_action_and_post_observations"]
        reason = None
        if c["case_level"] != level or c["case_quality_grade"] not in policy["allowed_grades"]:
            reason = "level_or_grade"
        elif (
            c["case_id"] == query_case.get("case_id")
            or c["case_id"] in related_parents
            or (c.get("parent_case_id") and c.get("parent_case_id") in related_parents)
            or c["case_group_id"] in related_groups
            or c.get("spatial_eval_block_id") in related_blocks
        ):
            reason = "self_or_related_group"
        elif cutoff and (
            action["reported_year"] > int(cutoff[:4])
            or (cutoff[5:] != "12-31" and action["reported_year"] == int(cutoff[:4]))
            or (c.get("outcome_year") or action.get("after_eval_year") or 0)
            > int(cutoff[:4]) - int(cutoff[5:] != "12-31")
        ):
            reason = "later_case"
        elif (
            not row
            or not q_feat
            or (
                mode == "strict_as_of"
                and (not action.get("available_date") or action["available_date"] > str(cutoff))
            )
        ):
            reason = "unavailable_at_cutoff"
        elif cross_road and q_feat.get("route_id") == row.get("route_id"):
            reason = "same_road"
        elif any(
            q_feat.get(k) not in (None, "unknown", "mixed")
            and row.get(k) not in (None, "unknown", "mixed", q_feat[k])
            for k in policy["incompatible"]
            if k in q_feat
        ):
            reason = "incompatible_engineering_context"

        if reason:
            skipped[reason] += 1
            continue
        eligible.append(c)

    return eligible, dict(skipped)


def run_case_ranker(
    method_id: str,
    query_case: Mapping[str, Any],
    cases: Sequence[Mapping[str, Any]],
    base_settings: Mapping[str, Any],
    task_profiles: Mapping[str, Mapping[str, float]],
    semantic_vectors: Mapping[str, np.ndarray],
    *,
    query_text: str = "",
    level: str = "unit_subcase",
    cutoff: str | None = None,
    mode: str = "retrospective",
    limit: int = 10,
    cross_road: bool = False,
    mmr_lambda: float = 0.7,
    coverage_power_override: float | None = None,
    min_coverage_override: float | None = None,
    max_per_group: int | None = None,
) -> tuple[list[dict[str, Any]], dict[str, int], str]:
    """Execute one of E3-0 .. E3-7 (or controlled ablations) with deterministic tie-breaking by `case_id`."""
    cfg = deepcopy(dict(base_settings))
    policy = cfg["case_policy"]
    if coverage_power_override is not None:
        policy["coverage_power"] = float(coverage_power_override)
    if min_coverage_override is not None:
        policy["minimum_coverage"] = float(min_coverage_override)

    feat_key = (
        "decision_time_retrieval_features"
        if mode == "strict_as_of"
        else "retrospective_pre_state_features"
    )
    q_feat = query_case.get(feat_key) or {}
    inferred_task = classify_case_query_task(query_text, q_feat)

    if method_id in ("E3-6", "E3-7", "E3-6_cap2_per_group"):
        cfg["case_weights"] = dict(task_profiles[inferred_task])
    elif method_id == "E3-3":
        policy["coverage_power"] = 0.0

    eligible, skipped = filter_eligible_case_candidates(
        query_case,
        cases,
        policy,
        level=level,
        cutoff=cutoff,
        mode=mode,
        cross_road=cross_road,
    )

    scored_pool: list[tuple[dict[str, Any], Mapping[str, Any]]] = []
    scales = policy["scales"]

    for c in eligible:
        row = c[feat_key]
        action = c["historical_action_and_post_observations"]
        source = c["provenance"]

        if method_id == "E3-0":
            # Single standard PCI similarity (strictly pre-maintenance)
            qp, cp = q_feat.get("pre_pci_standard"), row.get("pre_pci_standard")
            if not _known(qp) or not _known(cp):
                skipped["missing_pci_for_e3_0"] = skipped.get("missing_pci_for_e3_0", 0) + 1
                continue
            sim = max(0.0, 1.0 - abs(float(qp) - float(cp)) / float(scales["pre_pci_standard"]))
            cov = 1.0
            final_score = sim
            dims = {"condition_pci_only": sim}
            miss = []
        elif method_id == "E3-1":
            sim, cov = _gower_similarity(q_feat, row, scales)
            if sim is None or cov < policy["minimum_coverage"]:
                skipped["insufficient_coverage"] = skipped.get("insufficient_coverage", 0) + 1
                continue
            final_score = sim
            dims = {"gower": sim}
            miss = []
        elif method_id == "E3-2":
            qx = semantic_vectors.get(semantic_text(q_feat))
            cx = semantic_vectors.get(semantic_text(row))
            if qx is None or cx is None:
                skipped["missing_semantic_vector"] = skipped.get("missing_semantic_vector", 0) + 1
                continue
            sim = float(np.clip((qx @ cx + 1.0) / 2.0, 0.0, 1.0))
            cov = 1.0
            final_score = sim
            dims = {"semantic": sim}
            miss = []
        else:
            comp = compare(q_feat, row, cfg, semantic_vectors)
            if comp["similarity"] is None or comp["coverage"] < policy["minimum_coverage"]:
                skipped["insufficient_coverage"] = skipped.get("insufficient_coverage", 0) + 1
                continue
            sim = comp["similarity"]
            cov = comp["coverage"]
            final_score = comp["score"]
            dims = comp["dimensions"]
            miss = comp["missing"]

        item = {
            "case_id": c["case_id"],
            "parent_case_id": c.get("parent_case_id"),
            "case_group_id": c["case_group_id"],
            "spatial_eval_block_id": c.get("spatial_eval_block_id"),
            "grade": c["case_quality_grade"],
            "task_profile": inferred_task,
            "dimensions": dims,
            "missing": miss,
            "coverage": float(cov),
            "similarity": float(sim),
            "score": float(final_score),
            # Post-ranking display fields (NEVER read during scoring or selection!)
            "historical_treatment": action["treatment_id"],
            "observed_pci_delta": action["observed_pci_delta"],
            "locator": source["primary_source_locator"],
            "source_id": source["primary_source_record_id"],
        }
        scored_pool.append((item, c))

    # Selection & group diversity constraint
    scored_pool.sort(key=lambda pair: (-pair[0]["score"], pair[0]["case_id"]))

    if method_id in ("E3-0", "E3-1", "E3-2", "E3-3", "E3-4"):
        # No project-group deduplication (unless max_per_group explicitly passed)
        selected = [it for it, _ in scored_pool[:limit]]
        return selected, skipped, inferred_task

    if method_id in ("E3-5", "E3-6") and max_per_group is None:
        # Hard 1-per-project-group deduplication (v0.9.0 baseline policy)
        seen_groups: set[str] = set()
        selected = []
        for it, _ in scored_pool:
            gid = it["case_group_id"]
            if gid in seen_groups:
                continue
            seen_groups.add(gid)
            selected.append(it)
            if len(selected) >= limit:
                break
        return selected, skipped, inferred_task

    if method_id == "E3-6_cap2_per_group" or max_per_group is not None:
        cap = max_per_group or 2
        g_counts: Counter[str] = Counter()
        selected = []
        for it, _ in scored_pool:
            gid = it["case_group_id"]
            if g_counts[gid] >= cap:
                continue
            g_counts[gid] += 1
            selected.append(it)
            if len(selected) >= limit:
                break
        return selected, skipped, inferred_task

    if method_id in ("E3-7", "E3-5_plus_MMR"):
        # MMR selection over top-60 pre-scored candidates using pre-maintenance redundancy D(c, r)
        shortlist = scored_pool[: max(limit * 6, 60)]
        chosen_pairs: list[tuple[dict[str, Any], Mapping[str, Any]]] = []
        remaining = list(shortlist)
        while remaining and len(chosen_pairs) < limit:
            best_idx = 0
            best_mmr = -1e9
            best_cid = ""
            for idx, (cand_item, cand_raw) in enumerate(remaining):
                rel = cand_item["score"]
                max_red = (
                    max(
                        pre_maintenance_redundancy(cand_raw, sel_raw, scales)
                        for _, sel_raw in chosen_pairs
                    )
                    if chosen_pairs
                    else 0.0
                )
                mmr_val = mmr_lambda * rel - (1.0 - mmr_lambda) * max_red
                if mmr_val > best_mmr + 1e-12 or (
                    abs(mmr_val - best_mmr) <= 1e-12 and cand_item["case_id"] < best_cid
                ):
                    best_mmr = mmr_val
                    best_idx = idx
                    best_cid = cand_item["case_id"]
            picked_item, picked_raw = remaining.pop(best_idx)
            picked_out = dict(picked_item, mmr_score=round(float(best_mmr), 6))
            chosen_pairs.append((picked_out, picked_raw))
        return [it for it, _ in chosen_pairs], skipped, inferred_task

    raise ValueError(f"Unsupported case ranker method_id: {method_id}")


def grade_raw_workbook_proxy_relevance(
    query_case: Mapping[str, Any],
    cand_case: Mapping[str, Any],
) -> tuple[str | int, str]:
    """Independent static multi-criteria rubric (`raw_workbook_proxy_rubric`) returning ('U' | 0 | 1 | 2 | 3, reason).

    Strictly inspects ONLY raw pre-maintenance engineering state (pavement type, structure category,
    base category, raw condition tier, and dominant functional/distress syndrome).
    NEVER reads similarity scores, weights, historical treatments, or post-maintenance changes.
    """
    if cand_case["case_quality_grade"] == "C":
        return "U", "grade_c_missing_clear_pre_inspection"
    if cand_case["case_quality_grade"] == "D":
        return 0, "grade_d_conflicting_annotation"

    qf = query_case.get("retrospective_pre_state_features") or {}
    cf = cand_case.get("retrospective_pre_state_features") or {}

    qp, cp = qf.get("pre_pavement_type"), cf.get("pre_pavement_type")
    qs, cs = qf.get("pre_structure_category"), cf.get("pre_structure_category")
    if not _known(qp) or not _known(cp) or not _known(qs) or not _known(cs):
        return "U", "missing_pavement_or_structure_category"
    if qp != cp or qs != cs:
        return 0, "incompatible_pavement_or_structure_type"

    q_pci, c_pci = qf.get("pre_pci_standard"), cf.get("pre_pci_standard")
    q_rqi, c_rqi = qf.get("pre_rqi"), cf.get("pre_rqi")
    if q_pci is None or c_pci is None:
        return "U", "missing_pre_pci_standard_in_workbook"

    def _pci_band(val: float) -> int:
        # Standard JTG condition grade bands: >=90 (优=4), >=80 (良=3), >=70 (中=2), >=60 (次=1), <60 (差=0)
        if val >= 90.0:
            return 4
        if val >= 80.0:
            return 3
        if val >= 70.0:
            return 2
        if val >= 60.0:
            return 1
        return 0

    b_q, b_c = _pci_band(float(q_pci)), _pci_band(float(c_pci))
    if abs(b_q - b_c) >= 2:
        return 0, "condition_grade_differs_by_two_or_more_tiers"

    def _syndrome(feat: Mapping[str, Any]) -> set[str]:
        tags: set[str] = set()
        rdi = feat.get("pre_rdi")
        sri = feat.get("pre_sri")
        if rdi is not None and float(rdi) < 85.0:
            tags.add("rutting_issue")
        if sri is not None and float(sri) < 82.0:
            tags.add("skid_issue")
        for d in feat.get("pre_distress_items", []):
            if d.get("is_patch_trace", False) or float(d.get("measured_value", 0)) <= 0:
                continue
            code = str(d.get("distress_code", "")).upper()
            if "CRACK" in code or "ALLIGATOR" in code:
                tags.add("cracking")
            elif "RUT" in code or "SUBSIDENCE" in code or "SHOVING" in code:
                tags.add("deformation")
            else:
                tags.add("surface_defect")
        if not tags and feat.get("pre_distress_observation_status") == "inspected_no_distress":
            tags.add("clean_preventive")
        return tags

    syn_q, syn_c = _syndrome(qf), _syndrome(cf)
    same_base = (
        _known(qf.get("pre_base_category"))
        and _known(cf.get("pre_base_category"))
        and qf.get("pre_base_category") == cf.get("pre_base_category")
    )
    rqi_close = q_rqi is not None and c_rqi is not None and abs(float(q_rqi) - float(c_rqi)) <= 6.0
    syn_match = bool(syn_q and syn_c and (syn_q & syn_c))

    if b_q == b_c and same_base and (syn_match or rqi_close):
        return 3, "exact_tier_base_and_functional_syndrome_match"
    if b_q == b_c and (same_base or syn_match or rqi_close):
        return 2, "same_condition_tier_with_minor_secondary_difference"
    if abs(b_q - b_c) <= 1:
        return 1, "adjacent_condition_tier_limited_reference"
    return 0, "dissimilar_pre_state"
