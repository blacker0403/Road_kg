"""Pack complete, addressable evidence units under a visible-text character budget."""

from pavement_knowledge.retrieval.chunking import _extract_table_structure, _format_table_block

from . import encode

MISSING_STATES = ("source_not_present", "source_blank", "time_unavailable", "retrieval_miss",
                  "budget_dropped", "same_caliber_conflict")
FACT_FIELDS = ("source_start_m", "source_end_m", "confidence_status", "quality_flags", "route_id", "segment_id", "evaluation_year", "traffic_year", "reported_year",
               "direction_code", "lane_code", "source_table_type", "spatial_granularity",
               "pqi", "pci_standard", "pci_repaired", "rqi", "rdi", "pbi", "pwi", "sri", "pssi",
               "mqi", "sci", "bci", "tci", "natural_traffic_veh_per_day", "traffic_metric_unit",
               "heavy_vehicle_ratio_pct", "distress_name_cn", "severity", "measured_value", "unit",
               "structure_category", "surface_thickness_cm", "raw_measure_name", "event_status")
ID_KEYS = ("candidate_id", "chunk_id", "assertion_id", "case_id", "conflict_id", "id",
           "distress_record_id", "inspection_id", "traffic_record_id", "event_id", "structure_id",
           "rule_id", "treatment_id", "clause_id", "source_record_id")


def overlaps_request(row, target):
    """Use half-open source intervals, including when a point lies on a boundary."""
    start = target.get("req_start_m")
    if start is None:
        return True
    end = target.get("req_end_m", start)
    left = row.get("source_start_m", row.get("start_stake_m"))
    right = row.get("source_end_m", row.get("end_stake_m"))
    if left is None or right is None:
        return False
    return left <= start < right if start == end else left < end and right > start


def unresolved_mapping(row):
    confidence = row.get("confidence_status") or ""
    flags = row.get("quality_flags") or ""
    return (confidence.startswith("conflict") or confidence == "partial_boundary_shift"
            or "direction_conflict" in flags)


def normative_text(clause):
    if clause.get("matched_row") is not None:
        caption, headers, _, notes = _extract_table_structure(clause)
        row = clause["matched_row"]
        cells = [c.strip() for c in row.strip("|").split("|")] if isinstance(row, str) else row
        return _format_table_block(caption, headers, [cells], notes)
    chunk = clause.get("matched_chunk") or clause.get("matched_chunk_text") or clause.get("chunk_text")
    if isinstance(chunk, dict):
        chunk = chunk.get("text")
    return chunk or clause.get("text") or clause["raw_text"]


def pack_evidence_v3(*, data=None, target=None, rule_trace=(), derived_assertions=(), conflicts=(),
                     missingness=(), clauses=(), retrieved_cases=(), background=(), char_budget=12000):
    target = target or {}
    candidates, missing = [], {name: [] for name in MISSING_STATES}

    def add(priority, kind, item, text, **attrs):
        cid = next((str(item[k]) for k in ID_KEYS if item.get(k)), f"{kind}_{len(candidates)}")
        candidates.append(dict(candidate_id=cid, kind=kind, priority=priority, text=text,
                               privacy_scope="public_normative" if kind == "normative_clause" else "private_engineering",
                               source_id=item.get("source_id") or item.get("source_record_id"),
                               source_locator=item.get("source_locator") or item.get("locator"), **attrs))

    metric = (target.get("metric") or "").lower()
    if metric == "pci":
        metric = "pci_standard"
    target_year = target.get("year")
    records = []
    for group, items in (data or {}).items():
        for row in items:
            if group == "inspection_history" and not overlaps_request(row, target):
                continue
            year = row.get("evaluation_year") or row.get("traffic_year") or row.get("reported_year")
            keys = ["route_id", "direction_code", "segment_id"]
            if metric not in ("mqi", "sci", "bci", "tci", "natural_traffic_veh_per_day", "heavy_vehicle_ratio_pct"):
                keys.append("lane_code")
            match = all(target.get(k) is None or target[k] == row.get(k) for k in keys)
            if metric in ("mqi", "sci", "bci", "tci"):
                match = match and row.get("source_table_type") == "MQI"
            hit = match and (not metric or row.get(metric) is not None)
            exact = hit and (year == target_year if target_year else year is not None)
            records.append((not exact, not hit, unresolved_mapping(row), -(year or 0), group, row))
    for nonexact, _, _, _, group, row in sorted(records, key=lambda x: x[:4]):
        values = {k: row[k] for k in FACT_FIELDS if row.get(k) is not None}
        if group == "inspection_history":
            values.update(source_start_m=row.get("source_start_m", row.get("start_stake_m")),
                          source_end_m=row.get("source_end_m", row.get("end_stake_m")))
            values.update({k: row.get(k) for k in ("pbi", "spatial_granularity", "source_table_type")})
        add(6 if nonexact else 1, group, row, " ".join(f"{k}={v}" for k, v in values.items()), **values)
    for result in rule_trace:
        if not result.get("active", True) or result.get("review_status", "active") != "active":
            continue
        for rule in result.get("rules", [result]):
            if not rule.get("active", True) or rule.get("review_status", "active") != "active":
                continue
            status = result.get("status", rule.get("status"))
            modality = rule.get("modality") or rule.get("rule_modality")
            text = " ".join(str(v) for v in (rule.get("rule_id"), modality, status,
                            result.get("recommendation_status"), rule.get("excerpt") or rule.get("text")) if v)
            add(2, "rule", rule, text, candidate_only=result.get("candidate_only", False),
                maintenance_stage=rule.get("maintenance_stage"), status=status, modality=modality, matched=rule.get("matched"),
                recommendation_status=result.get("recommendation_status"), clause_id=rule.get("clause_id"),
                treatment_id=result.get("treatment_id"), checks=rule.get("checks", []))
    for assertion in derived_assertions:
        add(2, "derived_assertion", assertion, encode(assertion), rule_id=assertion["rule_id"])
    for conflict in conflicts:
        add(3, "conflict", conflict, encode(conflict))
        if conflict.get("state") == "same_caliber_conflict":
            missing["same_caliber_conflict"].append(candidates[-1]["candidate_id"])
    for item in missingness:
        add(3, "missingness", item, encode(item), state=item["state"])
        missing[item["state"]].append(candidates[-1]["candidate_id"])
    for clause in clauses:
        add(4, "normative_clause", clause, normative_text(clause),
            **{k: clause.get(k) for k in ("chunk_id", "standard_code", "clause_number", "review_status",
                                         "additional_note_locators")},
            clause_id=clause.get("clause_id") or clause.get("id"))
    for case in retrieved_cases:
        sim, score = case.get("similarity"), case.get("score")
        add(5, "historical_case", case, f"{case['case_id']} {case.get('historical_treatment', '')} "
            f"similarity={sim} score={score}", similarity=sim, score=score)
    for item in background:
        add(6, "background", item, item["text"])
    cards, used = [], 0
    for card in sorted(candidates, key=lambda x: x["priority"]):
        length = len(card["text"])
        if used + length > char_budget:
            missing["budget_dropped"].append(card["candidate_id"])
            continue
        used += length
        cards.append(dict(card, id=f"E{len(cards)+1}"))
    return dict(cards=cards, used_chars=used, missingness=missing,
                dropped_due_to_budget=missing["budget_dropped"])
