"""Perturb P7 settings on development cases and freeze one choice for test."""

from .case_retrieval_eval import variant
from .metrics import ranking_values


def candidates(p7, evaluation):
    grid = evaluation["sensitivity"]
    weights = p7["case_weights"]
    yield "default", variant(p7)
    for key in weights:
        for factor in grid["weight_factors"]:
            altered = weights | {key: weights[key] * factor}
            yield f"{key}_x{factor:.2f}", variant(p7, altered)
    policy = p7["case_policy"]
    for threshold in grid["coverage_thresholds"]:
        for exponent in grid["coverage_exponents"]:
            if (threshold, exponent) != (
                policy["minimum_coverage"],
                policy["coverage_power"],
            ):
                yield f"coverage_{threshold:.2f}_gamma_{exponent:.1f}", variant(
                    p7, minimum_coverage=threshold, coverage_power=exponent
                )


def select(development, questions, k):
    """Group-weighted development nDCG, stable tie-breaking towards P7 defaults."""
    scores = {}
    for method, rows in development.items():
        grouped = {}
        for row in rows:
            q = questions[row["query_id"]]
            score = ranking_values(
                [r["case_id"] for r in row["ranked"]], q["qrels"], [k]
            )[k]["ndcg"]
            if score is not None:
                grouped.setdefault(q["spatial_eval_block_id"], []).append(score)
        scores[method] = (
            sum(sum(v) / len(v) for v in grouped.values()) / len(grouped)
            if grouped
            else None
        )
    eligible = {name: value for name, value in scores.items() if value is not None}
    best = (
        min(eligible, key=lambda name: (-eligible[name], name != "default", name))
        if eligible
        else "default"
    )
    return best, scores
