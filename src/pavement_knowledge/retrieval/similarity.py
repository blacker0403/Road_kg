from collections import Counter
import numpy as np

from .text import semantic_text


def distress_similarity(a, b):
    def quantities(row):
        if not row.get("pre_distress_items"):
            return (
                Counter()
                if row.get("pre_distress_observation_status") == "inspected_no_distress"
                else None
            )
        values = Counter()
        for d in row["pre_distress_items"]:
            values[d["distress_code"], d["severity"], d["unit"]] += d["measured_value"]
        return values

    x, y = quantities(a), quantities(b)
    if x is None or y is None:
        return None
    # Separate physical units before averaging the within-unit weighted Jaccard.
    by_unit = []
    for unit in {k[2] for k in x.keys() | y.keys()}:
        keys = [k for k in x.keys() | y.keys() if k[2] == unit]
        union = sum(max(x[k], y[k]) for k in keys)
        if union:
            by_unit.append(sum(min(x[k], y[k]) for k in keys) / union)
    return float(np.mean(by_unit)) if by_unit else 1.0


def compare(a, b, cfg, semantic):
    policy = cfg["case_policy"]
    weights = cfg["case_weights"]
    scores, support, missing = {}, {}, []

    def known(v):
        return v is not None and v not in (
            "unknown",
            "not_applicable_or_unspecified",
            "mixed",
            "",
        )

    groups = dict(
        condition=["pre_pci_standard", "pre_rqi", "pre_rdi", "pre_sri"],
        structure=[
            "pre_pavement_type",
            "pre_structure_category",
            "pre_base_category",
            "pre_wearing_material_code",
        ],
        traffic=["pre_natural_traffic_veh_per_day", "pre_heavy_vehicle_ratio_pct"],
        history=[
            "pre_service_age_years",
            "pre_prior_treatment_count",
            "pre_latest_prior_treatment_id",
        ],
    )
    for group, keys in groups.items():
        vals = []
        for k in keys:
            x, y = a.get(k), b.get(k)
            if not known(x) or not known(y):
                missing.append(k)
                continue
            scale = policy["scales"].get(k)
            vals.append(max(0.0, 1 - abs(x - y) / scale) if scale else float(x == y))
        scores[group] = sum(vals) / len(vals) if vals else None
        support[group] = len(vals) / len(keys)
    scores["distress"] = distress_similarity(a, b)
    x, y = semantic.get(semantic_text(a)), semantic.get(semantic_text(b))
    scores["semantic"] = (
        float(np.clip((x @ y + 1) / 2, 0, 1))
        if x is not None and y is not None
        else None
    )
    for k in ("semantic", "distress"):
        support[k] = float(scores[k] is not None)
        if not support[k]:
            missing.append(k)
    effective = sum(weights[k] * support[k] for k in weights)
    coverage = effective / sum(weights.values())
    sim = (
        sum(weights[k] * support[k] * (scores[k] or 0) for k in weights) / effective
        if effective
        else None
    )
    return dict(
        dimensions=scores,
        missing=missing,
        coverage=coverage,
        similarity=sim,
        score=sim * coverage ** policy["coverage_power"] if sim is not None else None,
    )


def search_cases(
    query,
    cases,
    cfg,
    semantic,
    level,
    cutoff,
    mode,
    limit,
    cross_road=False,
    *,
    deduplicate=True,
):
    name = (
        "decision_time_retrieval_features"
        if mode == "strict_as_of"
        else "retrospective_pre_state_features"
    )
    features = query[name]
    policy = cfg["case_policy"]
    skipped = Counter()
    groups = {}
    related_groups = {query.get("case_group_id")} - {None}
    related_blocks = {query.get("spatial_eval_block_id")} - {None}
    if features.get("segment_id"):
        for c in cases:
            if (
                c["retrospective_pre_state_features"].get("segment_id")
                == features["segment_id"]
            ):
                related_groups.add(c["case_group_id"])
                related_blocks.add(c["spatial_eval_block_id"])
    for c in cases:
        row = c[name]
        action = c["historical_action_and_post_observations"]
        source = c["provenance"]
        reason = None
        if (
            c["case_level"] != level
            or c["case_quality_grade"] not in policy["allowed_grades"]
        ):
            reason = "level_or_grade"
        elif (
            c["case_id"] == query.get("case_id")
            or c["case_group_id"] in related_groups
            or c["spatial_eval_block_id"] in related_blocks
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
            or not features
            or (
                mode == "strict_as_of"
                and (
                    not action.get("available_date")
                    or action["available_date"] > cutoff
                )
            )
        ):
            reason = "unavailable_at_cutoff"
        elif cross_road and features.get("route_id") == row.get("route_id"):
            reason = "same_road"
        elif any(
            features.get(k) not in (None, "unknown", "mixed")
            and row.get(k) not in (None, "unknown", "mixed", features[k])
            for k in policy["incompatible"]
            if k in features
        ):
            reason = "incompatible_engineering_context"
        if reason:
            skipped[reason] += 1
            continue
        similarity = compare(features, row, cfg, semantic)
        if (
            similarity["similarity"] is None
            or similarity["coverage"] < policy["minimum_coverage"]
        ):
            skipped["insufficient_coverage"] += 1
            continue
        group = c["case_group_id"] if deduplicate else c["case_id"]
        item = dict(
            case_id=c["case_id"],
            case_group_id=c["case_group_id"],
            grade=c["case_quality_grade"],
            **similarity,
            historical_treatment=action["treatment_id"],
            observed_pci_delta=action["observed_pci_delta"],
            locator=source["primary_source_locator"],
            source_id=source["primary_source_record_id"],
        )
        if group not in groups or item["score"] > groups[group]["score"]:
            groups[group] = item
    return sorted(groups.values(), key=lambda x: (-x["score"], x["case_id"]))[
        :limit
    ], dict(skipped)
