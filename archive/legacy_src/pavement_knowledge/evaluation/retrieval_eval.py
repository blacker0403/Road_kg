"""Collect P7 text, exact facts, and graph evidence through their normal entry points."""

from time import perf_counter

from pavement_knowledge.retrieval.graph import paths
from pavement_knowledge.retrieval.query_parser import parse

TEXT_METHODS = {"R0_bm25": "bm25", "R1_dense": "dense", "R2_hybrid": "hybrid"}


def evaluate_text(service, questions, limit):
    for q in questions:
        strict = q["knowledge_time_mode"] == "strict_as_of"
        query = q.get("search_text", q["question"])
        for method, channel in TEXT_METHODS.items():
            start = perf_counter()
            found = service.index.search(
                query,
                cutoff=q["as_of_date"],
                standard=q.get("standard"),
                pavement=q["pavement"],
                limit=limit,
                strict=strict,
                method=channel,
            )
            duration = (perf_counter() - start) * 1000
            yield dict(
                query_id=q["query_id"],
                task="text",
                method=method,
                duration_ms=duration,
                availability_match=(
                    bool(found) == q["expected_available"] if strict else None
                ),
                ranked=[
                    {
                        k: item[k]
                        for k in (
                            "id",
                            "rrf",
                            "ranks",
                            "locator",
                            "source_id",
                            "standard",
                        )
                    }
                    for item in found
                ],
            )


def normative_graph(service, q, limit):
    p = parse(q["question"], service.routes, service.taxonomy, service.concepts)
    anchors = [("Treatment", key) for key in p["treatment_ids"]]
    anchors += [("DistressType", key) for key in p["distresses"]]
    if not anchors:
        return dict(status="not_routed", paths=[])
    return paths(service.root, anchors, 3, limit, q["as_of_date"], False)


def evaluate_engineering(service, q, limit):
    start = perf_counter()
    result = service.query(
        q["question"], as_of_date=q["as_of_date"], hops=2, limit=limit
    )
    duration = (perf_counter() - start) * 1000
    table = {
        "road_fact": ("structure_id", result["road_context"]["structures"]),
        "annual_status": ("inspection_id", result["inspection_history"]),
        "multi_hop": ("inspection_id", result["inspection_history"]),
        "maintenance_event": ("event_id", result["maintenance_history"]),
        "missing_conflict": ("event_id", result["maintenance_history"]),
    }
    key, candidates = table[q["question_type"]]
    candidate = next((v for v in candidates if v[key] == q["item_id"]), None)
    expected_field = q["answer_field"]
    source = None
    matched = []
    if expected_field == "route_ambiguous":
        actual = result["parsed"]["route_ambiguous"]
        correct = actual == q["expected_value"]
        if correct:
            matched = result["parsed"]["route_ids"]
    else:
        actual = candidate.get(expected_field) if candidate else None
        correct = candidate is not None and actual == q["expected_value"]
        if candidate:
            matched.append(candidate[key])
            source = candidate.get(
                "source_record_id", candidate.get("sample_source_locator")
            )
            # The candidate may cite another original cell from the same event.
            equivalent = (
                key == "event_id"
                and source
                and service.db.execute(
                    """
                SELECT 1 FROM maintenance_event_observations m
                JOIN maintenance_observation_sources s USING(observation_id)
                WHERE m.event_id=? AND s.source_locator=? LIMIT 1
            """,
                    [candidate[key], source],
                ).fetchone()
            )
            if (
                source in q["evidence_ids"]
                or source == q["source_locator"]
                or equivalent
            ):
                matched.append(q["evidence_ids"][1])
        if q.get("paired_id"):
            earlier = next((v for v in candidates if v[key] == q["paired_id"]), None)
            earlier_value = earlier.get(expected_field) if earlier else None
            actual = {q["item_id"]: actual, q["paired_id"]: earlier_value}
            correct = (
                correct and earlier is not None and earlier_value == q["paired_value"]
            )
            if earlier:
                matched += [earlier[key], earlier["source_record_id"]]
        correct = correct and result["segment_id"] == q["expected_segment_id"]
    exact_path = any(
        path["nodes"] == q.get("path") for path in result["graph"]["paths"]
    )
    expected_locator = q.get("raw_evidence", {}).get("locator")
    return dict(
        query_id=q["query_id"],
        task="facts",
        method="P7_structured_plus_graph",
        duration_ms=duration,
        actual=actual,
        correct=correct,
        evidence_found=sorted(set(matched)),
        returned_segment_id=result["segment_id"],
        returned_locator=source,
        expected_locator=expected_locator,
        raw_status=result["missing_information"],
        graph_status=result["graph"]["status"],
        exact_path=exact_path,
        graph_paths=(
            result["graph"]["paths"] if q["question_type"] == "multi_hop" else []
        ),
    )


def evaluate_strict_engineering(service, q, limit):
    start = perf_counter()
    args = dict(case_id=q["case_id"], level=q["case_level"]) if q["case_id"] else {}
    result = service.query(
        q["question"],
        **args,
        as_of_date=q["as_of_date"],
        knowledge_time_mode="strict_as_of",
        limit=limit
    )
    duration = (perf_counter() - start) * 1000
    context = result["road_context"]
    returned = {
        "inspections": len(result["inspection_history"]),
        "maintenance": len(result["maintenance_history"]),
        "distress": len(result["distress"]),
        "structures": len(context["structures"]),
        "traffic": len(context["traffic"]),
        "cases": len(result["retrieved_cases"]),
        "engineering_paths": len(result["graph"]["paths"]),
    }
    return dict(
        query_id=q["query_id"],
        task="availability",
        method="P7_strict",
        duration_ms=duration,
        returned=returned,
        leaked=sum(returned.values()),
        appropriate_abstention=not any(returned.values())
        and bool(result["missing_information"]),
        graph_status=result["graph"]["status"],
        notes=result["missing_information"],
    )
