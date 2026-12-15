"""Fixed comparisons defined before reading the test rankings."""

from .case_retrieval_eval import variant


def plans(p7):
    weights = p7["case_weights"]
    dimensions = list(weights)
    result = {}
    for label, keys in [
        ("C0_semantic", {"semantic"}),
        ("C1_condition", {"condition"}),
        ("C2_condition_distress", {"condition", "distress"}),
        ("C3_plus_structure", {"condition", "distress", "structure"}),
        ("C4_plus_traffic_history", set(dimensions) - {"semantic"}),
        ("C5_all", set(dimensions)),
        *((f"without_{key}", set(dimensions) - {key}) for key in dimensions),
    ]:
        result[label] = (
            variant(
                p7, {key: weights[key] if key in keys else 0 for key in dimensions}
            ),
            True,
        )
    result.update(
        equal_weights=(variant(p7, dict.fromkeys(dimensions, 1.0)), True),
        no_coverage_penalty=(variant(p7, coverage_power=0.0), True),
        no_minimum_coverage=(variant(p7, minimum_coverage=0.0), True),
        no_compatibility_filter=(variant(p7, incompatible=[]), True),
        no_quality_filter=(variant(p7, allowed_grades=["A", "B", "C", "D"]), True),
        no_group_deduplication=(variant(p7), False),
    )
    return result
