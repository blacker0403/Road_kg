"""Score independent normative decision probes and their citation traces."""

from collections import Counter

from pavement_knowledge.reasoning.rule_engine import infer

STATES = ["applicable", "not_applicable", "insufficient_information", "conflict"]


def assess(q, result, clauses):
    judgment = next(
        (r for r in result["rule_trace"] if r["treatment_id"] == q["treatment_id"]),
        None,
    )
    rules = [] if judgment is None else judgment["rules"]
    checks = []
    for item in rules:
        clause = clauses.get(item["clause_id"])
        source_correct = bool(
            clause
            and item["clause_id"] in q["evidence_ids"]
            and item["source_id"] == clause["source_id"]
            and item["locator"].split("#")[0]
            == clause["page_or_location"].split("#")[0]
        )
        checks.append(
            dict(
                rule_id=item["rule_id"],
                clause_id=item["clause_id"],
                locator=item["locator"],
                source_correct=source_correct,
                matched=item["matched"],
                conditions=item["checks"],
            )
        )
    return dict(
        predicted=judgment["status"] if judgment else "unanswered",
        expected=q["answer"],
        verified_links=sum(c["source_correct"] for c in checks),
        links=len(checks),
        checked=checks,
        missing_fields=judgment["missing_fields"] if judgment else [],
    )


def replay_input_contract(service, questions, observations):
    """Post-hoc diagnostic with equivalent encodings and unchanged gold decisions."""
    original = {row["query_id"]: row for row in observations if row["task"] == "rule"}
    for identity, row in original.items():
        q = questions[identity]
        inputs = q["inputs"].copy()
        changes = []
        if inputs.get("aggregate_type") == "limestone":
            inputs["aggregate_type"] = "alkaline_crushed_stone"
            changes.append("limestone → alkaline_crushed_stone (same test aggregate)")
        measurement = inputs.get("aged_asphalt_penetration_01mm")
        expected_unit = (
            service.settings["rule_qualification"]
            .get("fields", {})
            .get(
                "aged_asphalt_penetration_01mm",
                service.fields["aged_asphalt_penetration_01mm"],
            )
            .get("unit")
        )
        if measurement and measurement["unit"] == "0.1mm" and expected_unit != "0.1mm":
            inputs["aged_asphalt_penetration_01mm"] = measurement | {
                "unit": service.fields["aged_asphalt_penetration_01mm"]["unit"]
            }
            changes.append(
                "0.1 mm magnitude unchanged; unit field uses the P7 DSL code"
            )
        if not changes:
            continue
        verdict = infer(
            q["treatment_id"],
            inputs,
            service.rules,
            service.fields,
            qualification=service.settings["rule_qualification"],
        )
        yield dict(
            query_id=identity,
            split=q["split"],
            family=q["engineering_group_id"],
            expected=q["answer"],
            original_prediction=row["predicted"],
            contractual_prediction=verdict["status"],
            transformations=changes,
            contractual_inputs=inputs,
            rules=verdict["rules"],
        )


def confusion(rows):
    predicted_labels = STATES + (
        ["unanswered"] if any(s["predicted"] == "unanswered" for s in rows) else []
    )
    counts = Counter((r["expected"], r["predicted"]) for r in rows)
    states = {}
    for label in STATES:
        tp = counts[label, label]
        support = sum(counts[label, v] for v in predicted_labels)
        predicted = sum(counts[v, label] for v in STATES)
        f1 = 2 * tp / (support + predicted) if support + predicted else None
        states[label] = dict(
            support=support, correct=tp, recall=tp / support if support else None, f1=f1
        )
    f1s = [v["f1"] for v in states.values() if v["f1"] is not None]
    block = sum(r["expected"] == "not_applicable" for r in rows)
    missing = sum(r["expected"] == "insufficient_information" for r in rows)
    links = sum(r["links"] for r in rows)
    return dict(
        observed=len(rows),
        labels=predicted_labels,
        matrix=[[counts[a, b] for b in predicted_labels] for a in STATES],
        accuracy=sum(counts[s, s] for s in STATES) / len(rows) if rows else None,
        macro_f1=sum(f1s) / len(f1s) if f1s else None,
        states=states,
        blocker_probes=block,
        necessary_condition_bypass=(
            counts["not_applicable", "applicable"] / block if block else None
        ),
        unknown_allowed=(
            counts["insufficient_information", "applicable"] / missing
            if missing
            else None
        ),
        link_count=links,
        verified_links=sum(r["verified_links"] for r in rows),
        evidence_precision=(
            sum(r["verified_links"] for r in rows) / links if links else None
        ),
    )
