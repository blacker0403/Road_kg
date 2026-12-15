"""Evaluate audited P4 condition trees with three-valued logic."""

import math
import operator

OPS = {
    "=": operator.eq,
    "!=": operator.ne,
    ">": operator.gt,
    ">=": operator.ge,
    "<": operator.lt,
    "<=": operator.le,
    "in": lambda x, y: x in y,
    "not_in": lambda x, y: x not in y,
    "between": lambda x, y: y[0] <= x <= y[1],
}


def _read_input(inputs, key, spec, expected_unit):
    raw = inputs.get(key, inputs.get(spec.get("input_alias")))
    value = raw.get("value") if isinstance(raw, dict) else raw
    unit = raw.get("unit") if isinstance(raw, dict) else None
    normalized = (
        spec.get("aliases", {}).get(value, value) if isinstance(value, str) else value
    )
    reason = None
    if value is None:
        reason = "missing"
    elif spec["type"] == "numeric":
        if type(value) not in (float, int) or (
            isinstance(value, float) and not math.isfinite(value)
        ):
            reason = "invalid_number"
        elif unit != spec.get("unit") or (
            expected_unit is not None and unit != expected_unit
        ):
            reason = "unit_missing_or_incompatible"
        elif not spec.get("min", value) <= value <= spec.get("max", value):
            reason = "outside_range"
        elif (
            spec.get("integer") and isinstance(value, float) and not value.is_integer()
        ):
            reason = "invalid_integer"
    elif spec["type"] == "boolean" and type(value) is not bool:
        reason = "invalid_boolean"
    elif "allowed" in spec and normalized not in spec["allowed"]:
        reason = "unknown_category"
    return {"field": key, "actual": value, "unit": unit, "reason": reason}, normalized


def evaluate(tree, inputs, fields, trace):
    if "logic" in tree:
        values = [evaluate(c, inputs, fields, trace) for c in tree["conditions"]]
        logic = tree["logic"]
        if logic == "not" and len(values) == 1:
            return None if values[0] is None else not values[0]
        if not values or logic not in ("all", "any"):
            raise ValueError("invalid rule combination")
        decisive = logic == "any"
        return (
            decisive
            if decisive in values
            else (None if None in values else not decisive)
        )
    key, op = tree["field"], tree["operator"]
    check, actual = _read_input(inputs, key, fields[key], tree.get("unit"))
    invalid_inputs = [key] if check["reason"] else []
    target = tree.get("value")
    if reference := tree.get("value_from"):
        other = reference["field"]
        threshold, measured = _read_input(inputs, other, fields[other], tree["unit"])
        check["expected_from"] = threshold | {"offset": reference["offset"]}
        if threshold["reason"]:
            invalid_inputs.append(other)
            if not check["reason"]:
                check["reason"] = "comparison_input_unavailable"
        else:
            target = measured + reference["offset"]
    result = None if invalid_inputs else OPS[op](actual, target)
    check.update(
        operator=op, expected=target, result=result, invalid_inputs=invalid_inputs
    )
    if isinstance(check["actual"], str) and actual != check["actual"]:
        check["normalized_actual"] = actual
    trace.append(check)
    return result


def infer(
    treatment,
    inputs,
    rules,
    fields,
    cutoff=None,
    standard=None,
    strict=False,
    *,
    qualification,
):
    traces = []
    fields = fields | {
        name: fields.get(name, {}) | overrides
        for name, overrides in qualification.get("fields", {}).items()
    }
    for rule in rules:
        if (
            rule["treatment_id"] != treatment
            or rule["synthetic"]
            or rule["review_status"] != "active"
            or (
                standard
                and standard not in (rule["standard_version"], rule["standard_id"])
            )
        ):
            continue
        if cutoff and (
            not rule.get("valid_from")
            or rule["valid_from"] > cutoff
            or (rule.get("valid_to") and rule["valid_to"] < cutoff)
            or (
                rule.get("superseded_year")
                and int(cutoff[:4]) >= rule["superseded_year"]
            )
        ):
            continue
        if strict and (
            not rule.get("available_date") or rule["available_date"] > cutoff
        ):
            continue
        scope = dict(
            pair.split("=", 1)
            for pair in rule["applicable_scope"].split(";")
            if "=" in pair
        )
        if any(
            k in inputs and inputs[k] is not None and inputs[k] != v
            for k, v in scope.items()
        ):
            continue
        missing_scope = [k for k in scope if inputs.get(k) is None]
        checks = []
        tree = rule["conditions_ast"]
        extra = qualification.get("conditions", {}).get(rule["id"])
        if extra:
            tree = {"logic": "all", "conditions": [tree, extra]}
        matched = evaluate(tree, inputs, fields, checks)
        traces.append(
            dict(
                rule_id=rule["id"],
                modality=rule["rule_modality"],
                standard=rule["standard_version"],
                priority=rule["priority"],
                matched=matched,
                missing_scope=missing_scope,
                source_id=rule["source_id"],
                clause_id=rule["source_clause_id"],
                locator=rule["source_locator"],
                excerpt=rule["raw_source_excerpt"],
                checks=checks,
            )
        )
    required = [r for r in traces if r["modality"] == "required_condition"]
    excluded = [r for r in traces if r["modality"] == "exclusion_condition"]
    # Resolve priority within a single version. Different standards retain their own judgments.
    active = [
        r
        for r in required
        if r["priority"]
        == max(x["priority"] for x in required if x["standard"] == r["standard"])
    ]
    verdicts = {r["matched"] for r in active}
    if any(r["matched"] is True and not r["missing_scope"] for r in excluded):
        status = "not_applicable"
    elif True in verdicts and False in verdicts:
        status = "conflict"
    elif not active or any(r["missing_scope"] for r in active):
        status = "insufficient_information"
    elif False in verdicts:
        status = "not_applicable"
    elif None in verdicts or any(r["matched"] is not False for r in excluded):
        status = "insufficient_information"
    else:
        status = "applicable"
    return dict(
        treatment_id=treatment,
        status=status,
        rules=traces,
        missing_fields=sorted(
            {k for r in traces for k in r["missing_scope"]}
            | {
                field
                for r in traces
                if r["matched"] is None
                for c in r["checks"]
                for field in c["invalid_inputs"]
            }
        ),
    )
