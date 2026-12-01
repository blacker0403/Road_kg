"""Run each case ranker with the same dated catalogue and fixed query split."""

from copy import deepcopy
from time import perf_counter

from pavement_knowledge.retrieval.similarity import search_cases


def variant(p7, weights=None, **policy):
    spec = deepcopy(p7)
    spec["case_policy"].update(policy)
    if weights is not None:
        total = sum(weights.values())
        spec["case_weights"] = {key: value / total for key, value in weights.items()}
    return spec


def run_cases(service, questions, members, settings, *, deduplicate=True, k=10):
    catalogues = {
        split: [
            case
            for case in service.cases.values()
            if case["retrospective_pre_state_features"]["route_id"] in routes
        ]
        for split, routes in members.items()
    }
    observations = []
    for q in questions:
        start = perf_counter()
        results, excluded = search_cases(
            service.cases[q["case_id"]],
            catalogues[q["split"]],
            settings,
            service.index.semantic,
            q["case_level"],
            q["as_of_date"],
            q["knowledge_time_mode"],
            k,
            q["cross_road"],
            deduplicate=deduplicate,
        )
        elapsed = (perf_counter() - start) * 1000
        cutoff_year = int(q["as_of_date"][:4])
        violations = []
        for ranked in results:
            candidate = service.cases[ranked["case_id"]]
            state = candidate["retrospective_pre_state_features"]
            if (
                state["route_id"] not in members[q["split"]]
                or candidate["case_group_id"] == q["engineering_group_id"]
                or candidate["spatial_eval_block_id"] == q["spatial_eval_block_id"]
                or (q["cross_road"] and state["route_id"] == q["route_id"])
                or candidate["historical_action_and_post_observations"]["reported_year"]
                > cutoff_year
                or (candidate["outcome_year"] or 0) > cutoff_year
            ):
                violations.append(ranked["case_id"])
        observations.append(
            dict(
                query_id=q["query_id"],
                duration_ms=elapsed,
                ranked=results,
                excluded=excluded,
                scope_violations=violations,
                source_pool_count=len(catalogues[q["split"]]),
            )
        )
    return observations
