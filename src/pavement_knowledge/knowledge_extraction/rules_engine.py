"""P4.4 Deterministic Applicability Rule DSL/AST validator, extractor, and 3-valued evaluator."""

from __future__ import annotations

from typing import Any

from .standards_parser import TRANSFORM_VERSION


ALLOWED_OPERATORS = {"=", "!=", ">", ">=", "<", "<=", "between", "in", "not_in"}
ALLOWED_LOGICS = {"all", "any", "not"}
ALLOWED_MODALITIES = {"required_condition", "recommended_condition", "exclusion_condition"}
ALLOWED_MISSING_POLICIES = {"insufficient_information", "skip_optional"}
ALLOWED_REVIEW_STATUSES = {"draft", "pending_review", "approved", "active", "conflict", "rejected"}

# Controlled field specifications for rule validation (no arbitrary code or undeclared variables)
RULE_FIELD_SPECS: dict[str, dict[str, Any]] = {
    "highway_grade": {
        "type": "categorical",
        "allowed": {"expressway", "class_1", "class_2", "class_3", "class_4", "rural_class_3", "rural_class_4"},
    },
    "pavement_type": {
        "type": "categorical",
        "allowed": {"asphalt", "cement", "composite"},
    },
    "structure_category": {
        "type": "categorical",
        "allowed": {"subgrade", "bridge", "tunnel"},
    },
    "traffic_load_class": {
        "type": "categorical",
        "allowed": {"light", "medium", "heavy", "extra_heavy", "extremely_heavy"},
    },
    "maintenance_stage": {
        "type": "categorical",
        "allowed": {"preventive", "functional_rehab", "structural_rehab", "general_maintenance"},
    },
    "pci": {"type": "numeric", "unit": "index_0_100", "min": 0.0, "max": 100.0, "indicator_id": "IND_PCI_STD"},
    "rqi": {"type": "numeric", "unit": "index_0_100", "min": 0.0, "max": 100.0, "indicator_id": "IND_RQI"},
    "rdi": {"type": "numeric", "unit": "index_0_100", "min": 0.0, "max": 100.0, "indicator_id": "IND_RDI"},
    "sri": {"type": "numeric", "unit": "index_0_100", "min": 0.0, "max": 100.0, "indicator_id": "IND_SRI"},
    "pssi": {"type": "numeric", "unit": "index_0_100", "min": 0.0, "max": 100.0, "indicator_id": "IND_PSSI"},
    "pqi": {"type": "numeric", "unit": "index_0_100", "min": 0.0, "max": 100.0, "indicator_id": "IND_PQI"},
    "mqi": {"type": "numeric", "unit": "index_0_100", "min": 0.0, "max": 100.0, "indicator_id": "IND_MQI"},
    "rut_depth_mm": {"type": "numeric", "unit": "mm", "min": 0.0, "max": 200.0},
    "rut_continuous_length_m": {"type": "numeric", "unit": "m", "min": 0.0, "max": 100000.0},
    "rut_total_length_m": {"type": "numeric", "unit": "m", "min": 0.0, "max": 500000.0},
    "treatment_thickness_cm": {"type": "numeric", "unit": "cm", "min": 0.0, "max": 100.0},
    "existing_asphalt_thickness_mm": {"type": "numeric", "unit": "mm", "min": 0.0, "max": 1000.0},
    "aged_asphalt_penetration_01mm": {"type": "numeric", "unit": None, "min": 0.0, "max": 300.0},
    "aged_asphalt_content_pct": {"type": "numeric", "unit": "pct", "min": 0.0, "max": 20.0},
    "aggregate_type": {
        "type": "categorical",
        "allowed": {"alkaline_crushed_stone", "basalt_diabase", "acidic_rock", "pebble_crushed", "steel_slag"},
    },
    "drainage_zero_slope_poor": {"type": "boolean"},
    "structural_strength_adequate": {"type": "boolean"},
    "base_intact": {"type": "boolean"},
    "elevation_constrained": {"type": "boolean"},
    "untreated_severe_crack_or_pothole": {"type": "boolean"},
    "untreated_heavy_deformation": {"type": "boolean"},
    "dominant_distress": {
        "type": "categorical",
        "allowed": {
            "cracking_frequent",
            "raveling_aging",
            "skid_resistance_low",
            "rutting_moderate",
            "rutting_severe",
            "bleeding",
            "surface_ distress_severe",
            "base_void_or_settlement",
            "base_structural_failure",
        },
    },
}


def validate_condition_ast(node: dict[str, Any], path: str = "root") -> set[str]:
    """Validate an AST node recursively and return referenced PerformanceIndicator IDs."""
    if not isinstance(node, dict):
        raise ValueError(f"{path}: AST node must be a dict")
    indicators: set[str] = set()
    if "logic" in node:
        logic = node["logic"]
        if logic not in ALLOWED_LOGICS:
            raise ValueError(f"{path}: invalid logic {logic!r}")
        children = node.get("conditions")
        if not isinstance(children, list) or not children:
            raise ValueError(f"{path}: composite node must have non-empty 'conditions' list")
        if logic == "not" and len(children) != 1:
            raise ValueError(f"{path}: 'not' combinator must wrap exactly 1 child condition")
        for idx, child in enumerate(children):
            indicators |= validate_condition_ast(child, f"{path}.conditions[{idx}]")
        return indicators

    field = node.get("field")
    op = node.get("operator")
    if field not in RULE_FIELD_SPECS:
        raise ValueError(f"{path}: undeclared rule field {field!r}")
    if op not in ALLOWED_OPERATORS:
        raise ValueError(f"{path}: invalid operator {op!r}")
    if "value" not in node:
        raise ValueError(f"{path}: missing 'value'")
    val = node["value"]
    fspec = RULE_FIELD_SPECS[field]
    if fspec.get("indicator_id"):
        indicators.add(fspec["indicator_id"])

    if "unit" in node and node["unit"] is not None:
        expected_unit = fspec.get("unit")
        if expected_unit and node["unit"] != expected_unit:
            raise ValueError(f"{path}: unit mismatch on {field}: {node['unit']} != {expected_unit}")

    ftype = fspec["type"]
    if ftype == "numeric":
        lo_bound, hi_bound = fspec["min"], fspec["max"]
        if op == "between":
            if (
                not isinstance(val, list)
                or len(val) != 2
                or not all(isinstance(v, (int, float)) and not isinstance(v, bool) for v in val)
                or val[0] > val[1]
            ):
                raise ValueError(f"{path}: 'between' requires [min, max] with min <= max")
            if val[0] < lo_bound or val[1] > hi_bound:
                raise ValueError(f"{path}: numeric bounds {val} outside [{lo_bound}, {hi_bound}]")
        elif op in ("in", "not_in"):
            if not isinstance(val, list) or not val:
                raise ValueError(f"{path}: {op} requires non-empty list")
        else:
            if not isinstance(val, (int, float)) or isinstance(val, bool):
                raise ValueError(f"{path}: numeric field {field} requires float/int value")
            if not (lo_bound <= float(val) <= hi_bound):
                raise ValueError(f"{path}: threshold {val} outside [{lo_bound}, {hi_bound}]")
    elif ftype == "categorical":
        allowed_vals = fspec["allowed"]
        if op in ("in", "not_in"):
            if not isinstance(val, list) or not val or not set(val) <= allowed_vals:
                raise ValueError(f"{path}: categorical list {val} not subset of {allowed_vals}")
        elif op in ("=", "!="):
            if val not in allowed_vals:
                raise ValueError(f"{path}: categorical value {val!r} not in {allowed_vals}")
        else:
            raise ValueError(f"{path}: invalid operator {op} for categorical field {field}")
    elif ftype == "boolean":
        if op not in ("=", "!=") or not isinstance(val, bool):
            raise ValueError(f"{path}: boolean field {field} requires '=' / '!=' with bool value")

    return indicators


def validate_rule_record(
    rule: dict[str, Any],
    known_treatments: set[str],
    known_clauses: set[str],
    known_sources: set[str],
) -> set[str]:
    """Validate complete rule record structure, provenance, and synthetic safeguards."""
    rid = rule.get("rule_id") or rule.get("id")
    if not rid or not str(rid).startswith("RULE_"):
        raise ValueError(f"Rule ID must start with RULE_: {rid!r}")
    if rule.get("rule_modality") not in ALLOWED_MODALITIES:
        raise ValueError(f"{rid}: invalid rule_modality {rule.get('rule_modality')!r}")
    if rule.get("missing_field_policy") not in ALLOWED_MISSING_POLICIES:
        raise ValueError(f"{rid}: invalid missing_field_policy {rule.get('missing_field_policy')!r}")
    status = rule.get("review_status")
    if status not in ALLOWED_REVIEW_STATUSES:
        raise ValueError(f"{rid}: invalid review_status {status!r}")
    is_syn = rule.get("synthetic")
    if not isinstance(is_syn, bool):
        raise ValueError(f"{rid}: 'synthetic' must be boolean")

    if is_syn:
        if status in {"approved", "active"}:
            raise ValueError(f"{rid}: synthetic rule MUST NEVER be approved or active!")
    else:
        trt_id = rule.get("treatment_id")
        if trt_id not in known_treatments:
            raise ValueError(f"{rid}: unknown treatment_id {trt_id!r}")
        if not rule.get("raw_source_excerpt") or not str(rule["raw_source_excerpt"]).strip():
            raise ValueError(f"{rid}: non-synthetic rule must preserve verbatim raw_source_excerpt")
        cls_id = rule.get("source_clause_id")
        src_id = rule.get("source_id")
        if cls_id not in known_clauses:
            raise ValueError(f"{rid}: source_clause_id {cls_id!r} not found in extracted clauses")
        if src_id not in known_sources:
            raise ValueError(f"{rid}: source_id {src_id!r} not found in source manifest")

    ast = rule.get("conditions_ast")
    indicators = validate_condition_ast(ast, path=rid)
    return indicators


def evaluate_ast_three_valued(
    node: dict[str, Any],
    context: dict[str, Any],
) -> tuple[str, list[dict[str, Any]], list[str]]:
    """Evaluate AST node under Kleene 3-valued logic ('TRUE', 'FALSE', 'UNKNOWN')."""
    if "logic" in node:
        logic = node["logic"]
        traces: list[dict[str, Any]] = []
        missing: list[str] = []
        child_states: list[str] = []
        for child in node["conditions"]:
            st, tr, ms = evaluate_ast_three_valued(child, context)
            child_states.append(st)
            traces.extend(tr)
            for m in ms:
                if m not in missing:
                    missing.append(m)
        if logic == "all":
            if "FALSE" in child_states:
                return "FALSE", traces, missing
            if all(s == "TRUE" for s in child_states):
                return "TRUE", traces, missing
            return "UNKNOWN", traces, missing
        if logic == "any":
            if "TRUE" in child_states:
                return "TRUE", traces, missing
            if all(s == "FALSE" for s in child_states):
                return "FALSE", traces, missing
            return "UNKNOWN", traces, missing
        # logic == 'not'
        st0 = child_states[0]
        inv = "FALSE" if st0 == "TRUE" else ("TRUE" if st0 == "FALSE" else "UNKNOWN")
        return inv, traces, missing

    field = node["field"]
    op = node["operator"]
    target = node["value"]
    actual = context.get(field)
    if actual is None:
        return (
            "UNKNOWN",
            [{"field": field, "operator": op, "expected": target, "actual": None, "result": "UNKNOWN"}],
            [field],
        )

    matched = False
    if op == "=":
        matched = actual == target
    elif op == "!=":
        matched = actual != target
    elif op == ">":
        matched = float(actual) > float(target)
    elif op == ">=":
        matched = float(actual) >= float(target)
    elif op == "<":
        matched = float(actual) < float(target)
    elif op == "<=":
        matched = float(actual) <= float(target)
    elif op == "between":
        matched = float(target[0]) <= float(actual) <= float(target[1])
    elif op == "in":
        matched = actual in target
    elif op == "not_in":
        matched = actual not in target

    res = "TRUE" if matched else "FALSE"
    return (
        res,
        [{"field": field, "operator": op, "expected": target, "actual": actual, "result": res}],
        [],
    )


def evaluate_treatment_rules(
    treatment_id: str,
    rules: list[dict[str, Any]],
    context: dict[str, Any],
    as_of_year: int | None = None,
) -> dict[str, Any]:
    """Deterministic 4-state rule reasoning for a candidate treatment."""
    trt_rules = [r for r in rules if r.get("treatment_id") == treatment_id and not r.get("synthetic")]

    # Separate conflict-flagged rules vs active/approved rules
    conflict_flagged = [r for r in trt_rules if r["review_status"] == "conflict"]
    eligible = [
        r
        for r in trt_rules
        if r["review_status"] in {"active", "approved"}
        and (as_of_year is None or r.get("effective_year") is None or r["effective_year"] <= as_of_year)
    ]

    if not eligible:
        if conflict_flagged:
            return {
                "treatment_id": treatment_id,
                "status": "conflict",
                "within_verified_rules_only": True,
                "reason": "该工法仅有存在来源冲突的规则，无已核实启用规则可决断。",
                "rule_evaluations": [],
                "unresolved_conflicts": [r["rule_id"] for r in conflict_flagged],
            }
        return {
            "treatment_id": treatment_id,
            "status": "insufficient_information",
            "within_verified_rules_only": True,
            "reason": "当前知识库无该工法在指定时间截面下已审核启用的规范规则。",
            "rule_evaluations": [],
            "unresolved_conflicts": [],
        }

    eval_details: list[dict[str, Any]] = []
    missing_fields_union: list[str] = []
    exclusion_hit = False
    required_failed_by_std: dict[str, bool] = {}
    required_passed_by_std: dict[str, bool] = {}
    has_unknown_required_or_exclusion = False

    for r in sorted(eligible, key=lambda x: (-int(x.get("priority") or 0), x["rule_id"])):
        state, traces, missing = evaluate_ast_three_valued(r["conditions_ast"], context)
        modality = r["rule_modality"]
        std_key = r.get("standard_id") or "UNKNOWN_STD"
        eval_details.append(
            {
                "rule_id": r["rule_id"],
                "standard_id": std_key,
                "standard_version": r.get("standard_version"),
                "source_clause_id": r.get("source_clause_id"),
                "modality": modality,
                "ast_state": state,
                "traces": traces,
                "missing_fields": missing,
            }
        )
        for mf in missing:
            if mf not in missing_fields_union:
                missing_fields_union.append(mf)

        if modality == "exclusion_condition":
            if state == "TRUE":
                exclusion_hit = True
            elif state == "UNKNOWN" and r["missing_field_policy"] == "insufficient_information":
                has_unknown_required_or_exclusion = True
        elif modality == "required_condition":
            if state == "FALSE":
                required_failed_by_std[std_key] = True
                required_passed_by_std.setdefault(std_key, False)
            elif state == "TRUE":
                required_passed_by_std.setdefault(std_key, True)
            elif state == "UNKNOWN" and r["missing_field_policy"] == "insufficient_information":
                has_unknown_required_or_exclusion = True

    if exclusion_hit:
        return {
            "treatment_id": treatment_id,
            "status": "not_applicable",
            "within_verified_rules_only": True,
            "reason": "命中已审核排除条件（禁止被文本描述或相似案例覆盖）。",
            "rule_evaluations": eval_details,
            "missing_fields": missing_fields_union,
            "unresolved_conflicts": [],
        }

    # Check if two different active standards disagree on required_condition pass vs fail!
    passed_stds = {s for s, ok in required_passed_by_std.items() if ok and not required_failed_by_std.get(s)}
    failed_stds = {s for s, bad in required_failed_by_std.items() if bad}
    if passed_stds and failed_stds:
        return {
            "treatment_id": treatment_id,
            "status": "conflict",
            "within_verified_rules_only": True,
            "reason": f"不同有效标准对必要路况阈值判定不一致（满足：{sorted(passed_stds)}；不满足：{sorted(failed_stds)}）。",
            "rule_evaluations": eval_details,
            "missing_fields": missing_fields_union,
            "unresolved_conflicts": sorted(passed_stds | failed_stds),
        }

    if failed_stds:
        return {
            "treatment_id": treatment_id,
            "status": "not_applicable",
            "within_verified_rules_only": True,
            "reason": "未满足已审核规范必要条件阈值。",
            "rule_evaluations": eval_details,
            "missing_fields": missing_fields_union,
            "unresolved_conflicts": [],
        }

    if has_unknown_required_or_exclusion:
        return {
            "treatment_id": treatment_id,
            "status": "insufficient_information",
            "within_verified_rules_only": True,
            "reason": "存在未提供的必要判别字段，按三值逻辑不默认按满足处理。",
            "rule_evaluations": eval_details,
            "missing_fields": missing_fields_union,
            "unresolved_conflicts": [],
        }

    return {
        "treatment_id": treatment_id,
        "status": "applicable",
        "within_verified_rules_only": True,
        "reason": "在当前已核实规则集合内满足条件（仅代表规则范围内条件成立，不代表最终最优推荐）。",
        "rule_evaluations": eval_details,
        "missing_fields": missing_fields_union,
        "unresolved_conflicts": [],
    }


def _find_clause_id(clauses_by_std_and_num: dict[tuple[str, str], str], std_id: str, num: str) -> str:
    cid = clauses_by_std_and_num.get((std_id, num))
    if not cid:
        raise KeyError(f"Cannot locate clause ({std_id}, {num!r}) in extracted clauses")
    return cid


def build_rule_sets_and_conflicts(
    clauses: list[dict[str, Any]],
    docx_matrices: dict[str, list[dict[str, Any]]],
) -> tuple[dict[str, list[dict[str, Any]]], list[dict[str, Any]]]:
    """Construct verified, pending_review, conflict, and synthetic rule sets with verbatim citations."""
    clause_lookup: dict[tuple[str, str], str] = {}
    clause_map: dict[str, dict[str, Any]] = {}
    for c in clauses:
        clause_map[c["id"]] = c
        clause_lookup.setdefault((c["standard_id"], c["clause_number"]), c["id"])

    def make_rule(
        rule_id: str,
        treatment_id: str,
        modality: str,
        logic_op: str,
        ast: dict[str, Any],
        missing_policy: str,
        std_id: str,
        std_ver: str,
        eff_year: int | None,
        valid_from: str | None,
        clause_num: str,
        source_id: str,
        scope: str,
        priority: int,
        excerpt: str,
        review_status: str,
        review_basis: str,
        conflict_note: str | None = None,
    ) -> dict[str, Any]:
        cid = _find_clause_id(clause_lookup, std_id, clause_num)
        c_obj = clause_map[cid]
        return {
            "id": rule_id,
            "rule_id": rule_id,
            "knowledge_kind": "normative_rule",
            "treatment_id": treatment_id,
            "rule_modality": modality,
            "logic_operator": logic_op,
            "conditions_ast": ast,
            "missing_field_policy": missing_policy,
            "standard_id": std_id,
            "standard_version": std_ver,
            "effective_year": eff_year,
            "valid_from": valid_from,
            "source_clause_id": cid,
            "source_clause_number": clause_num,
            "source_id": source_id,
            "source_locator": c_obj["page_or_location"],
            "applicable_scope": scope,
            "priority": priority,
            "raw_source_excerpt": excerpt,
            "synthetic": False,
            "review_status": review_status,
            "review_basis": review_basis,
            "conflict_note": conflict_note,
            "transform_version": TRANSFORM_VERSION,
        }

    verified_rules: list[dict[str, Any]] = []
    pending_rules: list[dict[str, Any]] = []
    conflict_rules: list[dict[str, Any]] = []

    # ==========================================================================
    # 1. VERIFIED ACTIVE NATIONAL STANDARD RULES (JTG 5142-2019 & JTG/T 5142-01-2021)
    # ==========================================================================
    # R001: 普通微表处 - JTG/T 5142-01-2021 表5.2.5 (高速公路预防养护路况水平)
    verified_rules.append(
        make_rule(
            rule_id="RULE_JTGT5142_2021_MICRO_EXP_COND",
            treatment_id="TRT_MICRO_SURFACING",
            modality="required_condition",
            logic_op="all",
            ast={
                "logic": "all",
                "conditions": [
                    {"field": "highway_grade", "operator": "=", "value": "expressway"},
                    {"field": "pavement_type", "operator": "=", "value": "asphalt"},
                    {"field": "pci", "operator": ">=", "value": 90.0, "unit": "index_0_100"},
                    {"field": "rqi", "operator": ">=", "value": 90.0, "unit": "index_0_100"},
                    {"field": "rdi", "operator": ">=", "value": 60.0, "unit": "index_0_100"},
                ],
            },
            missing_policy="insufficient_information",
            std_id="STD_JTGT_5142_01_2021",
            std_ver="JTG/T 5142-01-2021",
            eff_year=2021,
            valid_from="2021-12-01",
            clause_num="表5.2.5",
            source_id="SRC_0135",
            scope="highway_grade=expressway;pavement_type=asphalt;maintenance_stage=preventive",
            priority=100,
            excerpt="表5.2.5 微表处适用的各等级公路路况水平：高速公路 PCI、RQI ≥90，RDI ≥90（注a：当60≤RDI<90时，应采用微表处车辙填充后再进行微表处封层）。",
            review_status="active",
            review_basis="逐字核对 JTG/T 5142-01-2021 第5.2.5条及表5.2.5原文及表注a。",
            conflict_note="与 JTG 5142-2019 表8.4.1（高速公路 PCI、RQI ≥85，未单列RDI下限）存在跨版本阈值差异，参见冲突表 CONF_002。",
        )
    )

    # R002: 普通微表处 - JTG 5142-2019 表8.4.1 (2019规范路况水平)
    verified_rules.append(
        make_rule(
            rule_id="RULE_JTG5142_2019_MICRO_EXP_COND",
            treatment_id="TRT_MICRO_SURFACING",
            modality="required_condition",
            logic_op="all",
            ast={
                "logic": "all",
                "conditions": [
                    {"field": "highway_grade", "operator": "=", "value": "expressway"},
                    {"field": "pavement_type", "operator": "=", "value": "asphalt"},
                    {"field": "pci", "operator": ">=", "value": 85.0, "unit": "index_0_100"},
                    {"field": "rqi", "operator": ">=", "value": 85.0, "unit": "index_0_100"},
                ],
            },
            missing_policy="insufficient_information",
            std_id="STD_JTG_5142_2019",
            std_ver="JTG 5142-2019",
            eff_year=2019,
            valid_from="2019-09-01",
            clause_num="表8.4.1",
            source_id="SRC_0131",
            scope="highway_grade=expressway;pavement_type=asphalt;maintenance_stage=general_maintenance",
            priority=90,
            excerpt="8.4.1 微表处适用于二级及二级以上公路、需要改善抗滑等使用性能的沥青路面；表8.4.1 高速公路 PCI、RQI ≥85。",
            review_status="active",
            review_basis="逐字核对 JTG 5142-2019 第8.4.1条及表8.4.1原文（2019-09-01实施，适用于2020-2021历史截面及一般养护）。",
            conflict_note="当 85≤PCI<90 或 85≤RQI<90 时，满足 JTG 5142-2019 表8.4.1 但不满足 JTG/T 5142-01-2021 表5.2.5。",
        )
    )

    # R003: 普通微表处 - 车辙深度 >30mm 排除直接微表处填补 (JTG 5142-2019 6.4.2 & 表6.4.6 & 8.4.11)
    verified_rules.append(
        make_rule(
            rule_id="RULE_JTG5142_2019_MICRO_RUT_EXCL",
            treatment_id="TRT_MICRO_SURFACING",
            modality="exclusion_condition",
            logic_op="any",
            ast={
                "logic": "any",
                "conditions": [
                    {"field": "rut_depth_mm", "operator": ">", "value": 30.0, "unit": "mm"},
                    {"field": "untreated_severe_crack_or_pothole", "operator": "=", "value": True},
                ],
            },
            missing_policy="skip_optional",
            std_id="STD_JTG_5142_2019",
            std_ver="JTG 5142-2019",
            eff_year=2019,
            valid_from="2019-09-01",
            clause_num="表6.4.6",
            source_id="SRC_0131",
            scope="highway_grade=expressway;pavement_type=asphalt",
            priority=110,
            excerpt="表6.4.6 车辙处治措施选用：RD>30mm 直接填充为'×（不推荐）'；8.4.11 深度为15~30mm的车辙填补应采用专用V形摊铺箱分两层摊铺；8.1.5 施工前应处治原路面病害。",
            review_status="active",
            review_basis="逐字核对 JTG 5142-2019 表6.4.6、第8.4.11条与第8.1.5条原文。",
        )
    )

    # R004 & R005: 含砂雾封层(CAP) - JTG 5142-2019 表8.2.1 vs JTG/T 5142-01-2021 表5.2.2 + 酸性集料排除
    verified_rules.append(
        make_rule(
            rule_id="RULE_JTGT5142_2021_FOG_EXP_COND",
            treatment_id="TRT_CAP_FOG_SEAL",
            modality="required_condition",
            logic_op="all",
            ast={
                "logic": "all",
                "conditions": [
                    {"field": "highway_grade", "operator": "=", "value": "expressway"},
                    {"field": "pavement_type", "operator": "=", "value": "asphalt"},
                    {"field": "pci", "operator": ">=", "value": 93.0, "unit": "index_0_100"},
                    {"field": "rqi", "operator": ">=", "value": 93.0, "unit": "index_0_100"},
                    {"field": "rdi", "operator": ">=", "value": 93.0, "unit": "index_0_100"},
                    {"field": "sri", "operator": ">=", "value": 80.0, "unit": "index_0_100"},
                ],
            },
            missing_policy="insufficient_information",
            std_id="STD_JTGT_5142_01_2021",
            std_ver="JTG/T 5142-01-2021",
            eff_year=2021,
            valid_from="2021-12-01",
            clause_num="表5.2.2",
            source_id="SRC_0135",
            scope="highway_grade=expressway;pavement_type=asphalt;maintenance_stage=preventive",
            priority=100,
            excerpt="5.2.2 雾封层用于高速公路、一级公路时，应采用含砂雾封层；表5.2.2 高速公路 PCI、RQI、RDI ≥93，SRI ≥80。",
            review_status="active",
            review_basis="逐字核对 JTG/T 5142-01-2021 第5.2.2条及表5.2.2原文。",
            conflict_note="与 JTG 5142-2019 表8.2.1（高速公路 PCI、RQI、RDI ≥90，SRI ≥75）存在阈值差异，见冲突表 CONF_001。",
        )
    )

    verified_rules.append(
        make_rule(
            rule_id="RULE_JTG5142_2019_FOG_EXP_COND",
            treatment_id="TRT_CAP_FOG_SEAL",
            modality="required_condition",
            logic_op="all",
            ast={
                "logic": "all",
                "conditions": [
                    {"field": "highway_grade", "operator": "=", "value": "expressway"},
                    {"field": "pavement_type", "operator": "=", "value": "asphalt"},
                    {"field": "pci", "operator": ">=", "value": 90.0, "unit": "index_0_100"},
                    {"field": "rqi", "operator": ">=", "value": 90.0, "unit": "index_0_100"},
                    {"field": "rdi", "operator": ">=", "value": 90.0, "unit": "index_0_100"},
                    {"field": "sri", "operator": ">=", "value": 75.0, "unit": "index_0_100"},
                ],
            },
            missing_policy="insufficient_information",
            std_id="STD_JTG_5142_2019",
            std_ver="JTG 5142-2019",
            eff_year=2019,
            valid_from="2019-09-01",
            clause_num="表8.2.1",
            source_id="SRC_0131",
            scope="highway_grade=expressway;pavement_type=asphalt;maintenance_stage=general_maintenance",
            priority=90,
            excerpt="8.2.1 含砂雾封层适用的各等级公路路况水平应符合表8.2.1的规定：高速公路 PCI、RQI、RDI ≥90，SRI ≥75。",
            review_status="active",
            review_basis="逐字核对 JTG 5142-2019 第8.2.1条及表8.2.1原文。",
            conflict_note="与 JTG/T 5142-01-2021 表5.2.2 存在阈值差异，见冲突表 CONF_001。",
        )
    )

    verified_rules.append(
        make_rule(
            rule_id="RULE_JTG5142_2019_FOG_ACIDIC_EXCL",
            treatment_id="TRT_CAP_FOG_SEAL",
            modality="exclusion_condition",
            logic_op="any",
            ast={
                "logic": "any",
                "conditions": [
                    {"field": "aggregate_type", "operator": "in", "value": ["acidic_rock", "pebble_crushed"]},
                    {"field": "sri", "operator": "<", "value": 75.0, "unit": "index_0_100"},
                ],
            },
            missing_policy="skip_optional",
            std_id="STD_JTG_5142_2019",
            std_ver="JTG 5142-2019",
            eff_year=2019,
            valid_from="2019-09-01",
            clause_num="8.2.1",
            source_id="SRC_0131",
            scope="highway_grade=expressway;pavement_type=asphalt",
            priority=115,
            excerpt="8.2.1 含砂雾封层适用于表面有松散麻面、渗水、沥青老化且抗滑性能较好的沥青路面，但不适用于由酸性岩石、鹅卵石等破碎集料铺筑的沥青路面；表4.4.2 抗滑损失为×（不适用）。",
            review_status="active",
            review_basis="逐字核对 JTG 5142-2019 第8.2.1条及 JTG/T 5142-01-2021 表4.4.2原文。",
        )
    )

    # R007 & R008: 就地热再生 - JTG/T 5142-01-2021 表5.4.2 + 泛油/重度病害排除 (表4.4.3)
    verified_rules.append(
        make_rule(
            rule_id="RULE_JTGT5142_2021_HIR_EXP_COND",
            treatment_id="TRT_HOT_IN_PLACE_RECYCLING",
            modality="required_condition",
            logic_op="all",
            ast={
                "logic": "all",
                "conditions": [
                    {"field": "highway_grade", "operator": "in", "value": ["expressway", "class_1", "class_2"]},
                    {"field": "pavement_type", "operator": "=", "value": "asphalt"},
                    {"field": "pci", "operator": ">=", "value": 85.0, "unit": "index_0_100"},
                    {"field": "rqi", "operator": ">=", "value": 85.0, "unit": "index_0_100"},
                    {"field": "rdi", "operator": ">=", "value": 75.0, "unit": "index_0_100"},
                ],
            },
            missing_policy="insufficient_information",
            std_id="STD_JTGT_5142_01_2021",
            std_ver="JTG/T 5142-01-2021",
            eff_year=2021,
            valid_from="2021-12-01",
            clause_num="表5.4.2",
            source_id="SRC_0135",
            scope="highway_grade=expressway;pavement_type=asphalt;maintenance_stage=preventive",
            priority=100,
            excerpt="5.4.2 就地热再生可用于二级及二级以上公路；表5.4.2 高速公路 PCI、RQI ≥85，RDI ≥75，原路面沥青层厚度≥(再生深度+30)mm，25℃针入度≥20(0.1mm)，沥青含量≥3.8%。",
            review_status="active",
            review_basis="逐字核对 JTG/T 5142-01-2021 第5.4.2条及表5.4.2原文。",
        )
    )

    verified_rules.append(
        make_rule(
            rule_id="RULE_JTGT5142_2021_HIR_MATERIAL_COND",
            treatment_id="TRT_HOT_IN_PLACE_RECYCLING",
            modality="exclusion_condition",
            logic_op="any",
            ast={
                "logic": "any",
                "conditions": [
                    {"field": "pavement_type", "operator": "=", "value": "cement"},
                    {"field": "aged_asphalt_penetration_01mm", "operator": "<", "value": 20.0},
                    {"field": "aged_asphalt_content_pct", "operator": "<", "value": 3.8, "unit": "pct"},
                    {"field": "structural_strength_adequate", "operator": "=", "value": False},
                ],
            },
            missing_policy="skip_optional",
            std_id="STD_JTGT_5142_01_2021",
            std_ver="JTG/T 5142-01-2021",
            eff_year=2021,
            valid_from="2021-12-01",
            clause_num="表5.4.2",
            source_id="SRC_0135",
            scope="highway_grade=expressway",
            priority=115,
            excerpt="表5.4.2 就地热再生适用条件：再生深度范围内沥青25℃针入度(0.1mm)≥20，沥青含量(%)≥3.8，路面病害主要集中在再生深度范围内；4.1.2 路面整体结构强度应满足要求。",
            review_status="active",
            review_basis="逐字核对 JTG/T 5142-01-2021 表5.4.2 及第4.1.2条原文。",
        )
    )

    # R009-R012: 超薄罩面典型代表工法 (高韧超薄 / Novachip / OGFC-10) - JTG 5142-2019 表9.2.1 vs JTG/T 5142-01-2021 表5.3.2
    for trt_id, short_code in [
        ("TRT_HIGH_TOUGHNESS_ULTRA_THIN", "HTUT"),
        ("TRT_NOVACHIP", "NOVACHIP"),
        ("TRT_OGFC_10", "OGFC10"),
    ]:
        verified_rules.append(
            make_rule(
                rule_id=f"RULE_JTGT5142_2021_UTO_{short_code}_COND",
                treatment_id=trt_id,
                modality="required_condition",
                logic_op="all",
                ast={
                    "logic": "all",
                    "conditions": [
                        {"field": "highway_grade", "operator": "=", "value": "expressway"},
                        {"field": "pavement_type", "operator": "=", "value": "asphalt"},
                        {"field": "pci", "operator": ">=", "value": 88.0, "unit": "index_0_100"},
                        {"field": "rqi", "operator": ">=", "value": 88.0, "unit": "index_0_100"},
                        {"field": "rdi", "operator": ">=", "value": 85.0, "unit": "index_0_100"},
                        {"field": "treatment_thickness_cm", "operator": "<", "value": 2.5, "unit": "cm"},
                    ],
                },
                missing_policy="insufficient_information",
                std_id="STD_JTGT_5142_01_2021",
                std_ver="JTG/T 5142-01-2021",
                eff_year=2021,
                valid_from="2021-12-01",
                clause_num="表5.3.2",
                source_id="SRC_0135",
                scope="highway_grade=expressway;pavement_type=asphalt;maintenance_stage=preventive",
                priority=100,
                excerpt="表5.3.2 薄层罩面和超薄罩面适用的各等级公路路况水平：高速公路超薄罩面 PCI、RQI ≥88，RDI ≥85；2.1.6/JTG 5142-2019 9.1.2 超薄罩面铺筑厚度小于25mm。",
                review_status="active",
                review_basis="逐字核对 JTG/T 5142-01-2021 表5.3.2 与 JTG 5142-2019 第9.1.2条超薄罩面定义。",
                conflict_note="与 JTG 5142-2019 表9.2.1（高速公路超薄罩面 PCI、RQI ≥85，RDI ≥80）存在阈值差异，见冲突表 CONF_003。",
            )
        )
        verified_rules.append(
            make_rule(
                rule_id=f"RULE_JTG5142_2019_UTO_{short_code}_COND",
                treatment_id=trt_id,
                modality="required_condition",
                logic_op="all",
                ast={
                    "logic": "all",
                    "conditions": [
                        {"field": "highway_grade", "operator": "=", "value": "expressway"},
                        {"field": "pavement_type", "operator": "=", "value": "asphalt"},
                        {"field": "pci", "operator": ">=", "value": 85.0, "unit": "index_0_100"},
                        {"field": "rqi", "operator": ">=", "value": 85.0, "unit": "index_0_100"},
                        {"field": "rdi", "operator": ">=", "value": 80.0, "unit": "index_0_100"},
                    ],
                },
                missing_policy="insufficient_information",
                std_id="STD_JTG_5142_2019",
                std_ver="JTG 5142-2019",
                eff_year=2019,
                valid_from="2019-09-01",
                clause_num="表9.2.1",
                source_id="SRC_0131",
                scope="highway_grade=expressway;pavement_type=asphalt;maintenance_stage=general_maintenance",
                priority=90,
                excerpt="9.2.1 超薄罩面适用于预防或部分修复病害、需要改善抗滑等使用性能的沥青路面；表9.2.1 高速公路 PCI、RQI ≥85，RDI ≥80。",
                review_status="active",
                review_basis="逐字核对 JTG 5142-2019 第9.2.1条及表9.2.1原文。",
                conflict_note="与 JTG/T 5142-01-2021 表5.3.2 存在阈值差异，见冲突表 CONF_003。",
            )
        )
        verified_rules.append(
            make_rule(
                rule_id=f"RULE_JTG5142_2019_UTO_{short_code}_EXCL",
                treatment_id=trt_id,
                modality="exclusion_condition",
                logic_op="any",
                ast={
                    "logic": "any",
                    "conditions": [
                        {"field": "structural_strength_adequate", "operator": "=", "value": False},
                        {"field": "untreated_severe_crack_or_pothole", "operator": "=", "value": True},
                        {"field": "untreated_heavy_deformation", "operator": "=", "value": True},
                    ],
                },
                missing_policy="skip_optional",
                std_id="STD_JTG_5142_2019",
                std_ver="JTG 5142-2019",
                eff_year=2019,
                valid_from="2019-09-01",
                clause_num="9.1.5",
                source_id="SRC_0131",
                scope="highway_grade=expressway;pavement_type=asphalt",
                priority=115,
                excerpt="9.1.1 功能性罩面适用于结构强度满足使用要求的沥青路面；9.1.5 超过轻度裂缝、轻度松散、轻微泛油及高差10mm变形的病害，应先进行原路面病害处治后再实施。",
                review_status="active",
                review_basis="逐字核对 JTG 5142-2019 第9.1.1条与第9.1.5条原文。",
            )
        )

    # R016-R018: 直接加铺罩面 / 铣刨重铺GAC面层 - JTG 5142-2019 表9.4.1 & JTG 5421-2018 表5.6.2
    verified_rules.append(
        make_rule(
            rule_id="RULE_JTG5142_2019_OVERLAY_EXP_COND",
            treatment_id="TRT_DIRECT_OVERLAY",
            modality="required_condition",
            logic_op="all",
            ast={
                "logic": "all",
                "conditions": [
                    {"field": "highway_grade", "operator": "=", "value": "expressway"},
                    {"field": "pavement_type", "operator": "=", "value": "asphalt"},
                    {"field": "pci", "operator": ">=", "value": 80.0, "unit": "index_0_100"},
                    {"field": "rqi", "operator": ">=", "value": 80.0, "unit": "index_0_100"},
                    {"field": "structural_strength_adequate", "operator": "=", "value": True},
                ],
            },
            missing_policy="insufficient_information",
            std_id="STD_JTG_5142_2019",
            std_ver="JTG 5142-2019",
            eff_year=2019,
            valid_from="2019-09-01",
            clause_num="表9.4.1",
            source_id="SRC_0131",
            scope="highway_grade=expressway;pavement_type=asphalt;maintenance_stage=functional_rehab",
            priority=100,
            excerpt="9.1.1 功能性罩面适用于结构强度满足使用要求的沥青路面；9.4.1 罩面可分为直接罩面和沥青表面层铣刨后罩面，表9.4.1 高速公路 PCI、RQI ≥80。",
            review_status="active",
            review_basis="逐字核对 JTG 5142-2019 第9.1.1条、第9.4.1条及表9.4.1原文。",
        )
    )

    verified_rules.append(
        make_rule(
            rule_id="RULE_JTG5421_2018_DIRECT_OVERLAY_EXCL",
            treatment_id="TRT_DIRECT_OVERLAY",
            modality="exclusion_condition",
            logic_op="any",
            ast={
                "logic": "any",
                "conditions": [
                    {"field": "elevation_constrained", "operator": "=", "value": True},
                    {"field": "base_intact", "operator": "=", "value": False},
                ],
            },
            missing_policy="skip_optional",
            std_id="STD_JTG_5421_2018",
            std_ver="JTG 5421-2018",
            eff_year=2019,
            valid_from="2019-03-01",
            clause_num="表5.6.2",
            source_id="SRC_0134",
            scope="highway_grade=expressway;pavement_type=asphalt",
            priority=110,
            excerpt="JTG 5421-2018 表5.6.2：功能性修复直接加铺罩面要求基层及中下面层保持完好、整体结构强度满足；标高受限或面层较大面积损坏时不宜直接加铺而宜铣刨重铺。",
            review_status="active",
            review_basis="逐字核对 JTG 5421-2018 表5.6.2 与第6.2.4条高程受限规定。",
        )
    )

    verified_rules.append(
        make_rule(
            rule_id="RULE_JTG5421_2018_MILL_REPAVE_GAC_COND",
            treatment_id="TRT_MILL_REPAVE_GAC",
            modality="required_condition",
            logic_op="all",
            ast={
                "logic": "all",
                "conditions": [
                    {"field": "pavement_type", "operator": "=", "value": "asphalt"},
                    {"field": "base_intact", "operator": "=", "value": True},
                    {"field": "structural_strength_adequate", "operator": "=", "value": True},
                ],
            },
            missing_policy="insufficient_information",
            std_id="STD_JTG_5421_2018",
            std_ver="JTG 5421-2018",
            eff_year=2019,
            valid_from="2019-03-01",
            clause_num="表5.6.2",
            source_id="SRC_0134",
            scope="highway_grade=expressway;pavement_type=asphalt;maintenance_stage=functional_rehab",
            priority=100,
            excerpt="表5.6.2 路面修复养护类型划分及养护对策选择：基层及中下面层保持完好、表面层发生较大面积损坏且整体结构强度满足时，建议表面层铣刨重铺；基层完好、面层整体损坏且整体结构强度满足时，建议沥青面层铣刨重铺。",
            review_status="active",
            review_basis="逐字核对 JTG 5421-2018 表5.6.2 与 JTG 5142-2019 第6.4.6条（RD>15mm推荐铣刨重铺）。",
        )
    )

    verified_rules.append(
        make_rule(
            rule_id="RULE_JTG5142_2019_STRUCT_REHAB_THK_COND",
            treatment_id="TRT_LOCAL_BASE_REPAIR_STRENGTHEN",
            modality="required_condition",
            logic_op="all",
            ast={
                "logic": "all",
                "conditions": [
                    {"field": "pavement_type", "operator": "=", "value": "asphalt"},
                    {"field": "structural_strength_adequate", "operator": "=", "value": False},
                    {"field": "treatment_thickness_cm", "operator": ">=", "value": 6.0, "unit": "cm"},
                ],
            },
            missing_policy="insufficient_information",
            std_id="STD_JTG_5142_2019",
            std_ver="JTG 5142-2019",
            eff_year=2019,
            valid_from="2019-09-01",
            clause_num="10.1.2",
            source_id="SRC_0131",
            scope="highway_grade=expressway;pavement_type=asphalt;maintenance_stage=structural_rehab",
            priority=100,
            excerpt="10.1.1 结构性补强适用于路面结构强度不足、旧路病害严重、需要改善使用性能的沥青路面；10.1.2 结构性补强应通过结构验算确定路面结构组合与厚度，并采用铺筑总厚度不小于6cm的双层或双层以上路面结构。",
            review_status="active",
            review_basis="逐字核对 JTG 5142-2019 第10.1.1条与第10.1.2条原文。",
        )
    )

    # ==========================================================================
    # 2. PENDING REVIEW RULES (Extracted from 养护措施费用.docx A.1-1..A.1-4, A.2-1..A.2-2 & 2026 Standard)
    # ==========================================================================
    # P001: EST抗滑封层 PSSI>=85 & PCI>=85 (表A.1-2)
    pending_rules.append(
        make_rule(
            rule_id="RULE_DOCX_A12_EST_PCI_PSSI_COND",
            treatment_id="TRT_EST_SEAL",
            modality="required_condition",
            logic_op="all",
            ast={
                "logic": "all",
                "conditions": [
                    {"field": "pavement_type", "operator": "=", "value": "asphalt"},
                    {"field": "pssi", "operator": ">=", "value": 85.0, "unit": "index_0_100"},
                    {"field": "pci", "operator": ">=", "value": 85.0, "unit": "index_0_100"},
                ],
            },
            missing_policy="insufficient_information",
            std_id="STD_GD_APPENDIX_A_COST",
            std_ver="GD-APPENDIX-A-COST",
            eff_year=None,
            valid_from=None,
            clause_num="表A.1-2",
            source_id="SRC_0022",
            scope="highway_grade=expressway;pavement_type=asphalt",
            priority=60,
            excerpt="表A.1-2 EST抗滑封层适用路段：原路面存在轻微裂缝，路面PSSI≥85、PCI≥85。",
            review_status="pending_review",
            review_basis="源自《养护措施费用.docx》表A.1-2项目资料（发布年份未注明且材料厚度0.5cm与正文'仅1cm'存在差异），保留为pending_review不自动启用。",
            conflict_note="表A.1-4中重、特重交通下CAP/EST全列标记为'不推荐'。",
        )
    )

    # P002: 就地热再生车辙长度推荐条件 (表A.1-1: 单幅连续长度≥500m、单幅总长≥4km)
    pending_rules.append(
        make_rule(
            rule_id="RULE_DOCX_A11_HIR_RUT_LEN_REC",
            treatment_id="TRT_HOT_IN_PLACE_RECYCLING",
            modality="recommended_condition",
            logic_op="all",
            ast={
                "logic": "all",
                "conditions": [
                    {"field": "pavement_type", "operator": "=", "value": "asphalt"},
                    {"field": "rut_continuous_length_m", "operator": ">=", "value": 500.0, "unit": "m"},
                    {"field": "rut_total_length_m", "operator": ">=", "value": 4000.0, "unit": "m"},
                ],
            },
            missing_policy="insufficient_information",
            std_id="STD_GD_APPENDIX_A_COST",
            std_ver="GD-APPENDIX-A-COST",
            eff_year=None,
            valid_from=None,
            clause_num="表A.1-1",
            source_id="SRC_0022",
            scope="highway_grade=expressway;pavement_type=asphalt",
            priority=50,
            excerpt="表A.1-1 就地热再生特点（5）：考虑就地热再生工艺特点，路面车辙病害单幅连续长度≥500m、单幅总长≥4km，优先推荐采用就地热再生技术。",
            review_status="pending_review",
            review_basis="源自《养护措施费用.docx》表A.1-1经验性施工规模推荐条件，待工程专家复核后决定是否启用。",
        )
    )

    # P003-P010: Systematic extraction of key rules from 表A.1-4 (重、特重交通)
    a14_rows = {row["raw_measure_label"]: row for row in docx_matrices["表A.1-4"]}
    # HET-Y(A) & UTAC: 车辙深度>15mm 推荐3cm以上; 12~15mm 推荐2cm以上; 零坡排水不畅 不推荐
    for label, trt_id, code in [
        ("HET-Y（A）", "TRT_HET_Y_A", "HETYA"),
        ("UTAC", "TRT_UTAC", "UTAC"),
    ]:
        r_info = a14_rows[label]
        pending_rules.append(
            make_rule(
                rule_id=f"RULE_DOCX_A14_{code}_HEAVY_EXCL_ZEROSLOPE",
                treatment_id=trt_id,
                modality="exclusion_condition",
                logic_op="all",
                ast={
                    "logic": "all",
                    "conditions": [
                        {"field": "traffic_load_class", "operator": "in", "value": ["heavy", "extra_heavy"]},
                        {"field": "drainage_zero_slope_poor", "operator": "=", "value": True},
                    ],
                },
                missing_policy="skip_optional",
                std_id="STD_GD_APPENDIX_A_COST",
                std_ver="GD-APPENDIX-A-COST",
                eff_year=None,
                valid_from=None,
                clause_num="表A.1-4",
                source_id="SRC_0022",
                scope="highway_grade=expressway;traffic_load_class=heavy,extra_heavy",
                priority=60,
                excerpt=f"表A.1-4（重、特重交通）{label}：路基段沥青-排水不畅的零坡段 = '{r_info['scenario_decisions']['路基段沥青::排水不畅的零坡段']}'。",
                review_status="pending_review",
                review_basis="矩阵自动抽取自《养护措施费用.docx》表A.1-4，按P4.4要求未经人工审核不自动启用。",
            )
        )
        pending_rules.append(
            make_rule(
                rule_id=f"RULE_DOCX_A14_{code}_RUT_THK_REC",
                treatment_id=trt_id,
                modality="recommended_condition",
                logic_op="all",
                ast={
                    "logic": "all",
                    "conditions": [
                        {"field": "traffic_load_class", "operator": "in", "value": ["heavy", "extra_heavy"]},
                        {"field": "rut_depth_mm", "operator": "between", "value": [12.0, 15.0], "unit": "mm"},
                        {"field": "treatment_thickness_cm", "operator": ">=", "value": 2.0, "unit": "cm"},
                    ],
                },
                missing_policy="insufficient_information",
                std_id="STD_GD_APPENDIX_A_COST",
                std_ver="GD-APPENDIX-A-COST",
                eff_year=None,
                valid_from=None,
                clause_num="表A.1-4",
                source_id="SRC_0022",
                scope="highway_grade=expressway;traffic_load_class=heavy,extra_heavy",
                priority=55,
                excerpt=f"表A.1-4（重、特重交通）{label}：车辙深度(12~15mm)='{r_info['scenario_decisions']['路基段沥青::车辙深度(12~15mm)']}'，车辙深度(大于15mm)='{r_info['scenario_decisions']['路基段沥青::车辙深度 / (大于15mm)']}'。",
                review_status="pending_review",
                review_basis="矩阵自动抽取自《养护措施费用.docx》表A.1-4，待人工复核。",
            )
        )

    # Drainage overlays (HET-Y(C), Novachip, UHPP, 沥可贴) in 表A.1-4:
    # 推荐用于排水不畅零坡段/抗滑不足/松散老化；不推荐用于裂缝较多、车辙>=12mm、路基段水泥路面
    for label, trt_id, code in [
        ("HET-Y（C）", "TRT_HET_Y_C", "HETYC"),
        ("Novachip", "TRT_NOVACHIP", "NOVACHIP"),
        ("UHPP", "TRT_UHPP", "UHPP"),
        ("沥可贴（温拌）", "TRT_LIKETIE_WARM_MIX", "LIKETIE"),
    ]:
        r_info = a14_rows[label]
        pending_rules.append(
            make_rule(
                rule_id=f"RULE_DOCX_A14_{code}_DRAINAGE_EXCL",
                treatment_id=trt_id,
                modality="exclusion_condition",
                logic_op="all",
                ast={
                    "logic": "all",
                    "conditions": [
                        {"field": "traffic_load_class", "operator": "in", "value": ["heavy", "extra_heavy"]},
                        {
                            "logic": "any",
                            "conditions": [
                                {"field": "rut_depth_mm", "operator": ">=", "value": 12.0, "unit": "mm"},
                                {
                                    "field": "dominant_distress",
                                    "operator": "in",
                                    "value": ["cracking_frequent", "rutting_moderate", "rutting_severe"],
                                },
                            ],
                        },
                    ],
                },
                missing_policy="skip_optional",
                std_id="STD_GD_APPENDIX_A_COST",
                std_ver="GD-APPENDIX-A-COST",
                eff_year=None,
                valid_from=None,
                clause_num="表A.1-4",
                source_id="SRC_0022",
                scope="highway_grade=expressway;traffic_load_class=heavy,extra_heavy",
                priority=60,
                excerpt=(
                    f"表A.1-4（重、特重交通）{label}：裂缝较多='{r_info['scenario_decisions']['路基段沥青::裂缝较多']}'，"
                    f"车辙深度(12~15mm)='{r_info['scenario_decisions']['路基段沥青::车辙深度(12~15mm)']}'，"
                    f"路基段水泥='{r_info['scenario_decisions']['路基段::水泥']}'（注：与表A.1-3适用路段写'水泥路面'存在内部张力）。"
                ),
                review_status="pending_review",
                review_basis="矩阵自动抽取自《养护措施费用.docx》表A.1-4，且路基段水泥与表A.1-3文字描述需人工复核。",
            )
        )

    # HET-Y(B) & 高韧 in 表A.1-4: 隧道不推荐、车辙>=12mm不推荐
    for label, trt_id, code in [
        ("HET-Y（B）", "TRT_HET_Y_B", "HETYB"),
        ("高韧", "TRT_HIGH_TOUGHNESS_ULTRA_THIN", "HTUT"),
    ]:
        r_info = a14_rows[label]
        pending_rules.append(
            make_rule(
                rule_id=f"RULE_DOCX_A14_{code}_TUNNEL_RUT_EXCL",
                treatment_id=trt_id,
                modality="exclusion_condition",
                logic_op="all",
                ast={
                    "logic": "all",
                    "conditions": [
                        {"field": "traffic_load_class", "operator": "in", "value": ["heavy", "extra_heavy"]},
                        {
                            "logic": "any",
                            "conditions": [
                                {"field": "structure_category", "operator": "=", "value": "tunnel"},
                                {"field": "rut_depth_mm", "operator": ">=", "value": 12.0, "unit": "mm"},
                                {"field": "rqi", "operator": "<", "value": 80.0, "unit": "index_0_100"},
                            ],
                        },
                    ],
                },
                missing_policy="skip_optional",
                std_id="STD_GD_APPENDIX_A_COST",
                std_ver="GD-APPENDIX-A-COST",
                eff_year=None,
                valid_from=None,
                clause_num="表A.1-4",
                source_id="SRC_0022",
                scope="highway_grade=expressway;traffic_load_class=heavy,extra_heavy",
                priority=60,
                excerpt=(
                    f"表A.1-4（重、特重交通）{label}：隧道='{r_info['scenario_decisions']['隧道::隧道']}'，"
                    f"车辙深度(12~15mm)='{r_info['scenario_decisions']['路基段沥青::车辙深度(12~15mm)']}'，"
                    f"行驶质量(中/次差)='{r_info['scenario_decisions']['路基段沥青::行驶质量(中)']}'。"
                ),
                review_status="pending_review",
                review_basis="矩阵自动抽取自《养护措施费用.docx》表A.1-4（注：表A.1-1适用路段含'隧道路段'，与表A.1-4重特重交通隧道'不推荐'存在细分差异），待复核。",
            )
        )

    # Structural & Functional Rehab from 表A.2-1 / 表A.2-2 & DCG Grouting
    for trt_id, code, tbl_num, ast_cond, excerpt_txt in [
        (
            "TRT_GROUT_PLUS_OVERLAY",
            "GROUT_OVL",
            "表A.2-2",
            {
                "logic": "all",
                "conditions": [
                    {"field": "structural_strength_adequate", "operator": "=", "value": False},
                    {"field": "dominant_distress", "operator": "=", "value": "base_void_or_settlement"},
                    {"field": "elevation_constrained", "operator": "=", "value": False},
                ],
            },
            "表A.2-2 基层或路基注浆补强后加铺罩面适用范围：基层存在裂缝、脱空等病害，路面整体结构强度不足；路基不均匀沉降；路面标高可抬高。",
        ),
        (
            "TRT_FULL_DEPTH_RECONSTRUCTION",
            "FULL_RECON",
            "表A.2-2",
            {
                "logic": "all",
                "conditions": [
                    {"field": "base_intact", "operator": "=", "value": False},
                    {"field": "dominant_distress", "operator": "=", "value": "base_structural_failure"},
                    {"field": "elevation_constrained", "operator": "=", "value": True},
                ],
            },
            "表A.2-2 铣刨面层，挖除基层，重铺面层及基层适用范围：基层结构破坏严重；原基层材料不适宜再生利用；原路面标高受限。",
        ),
    ]:
        pending_rules.append(
            make_rule(
                rule_id=f"RULE_DOCX_A22_{code}_COND",
                treatment_id=trt_id,
                modality="recommended_condition",
                logic_op="all",
                ast=ast_cond,
                missing_policy="insufficient_information",
                std_id="STD_GD_APPENDIX_A_COST",
                std_ver="GD-APPENDIX-A-COST",
                eff_year=None,
                valid_from=None,
                clause_num=tbl_num,
                source_id="SRC_0022",
                scope="highway_grade=expressway;pavement_type=asphalt;maintenance_stage=structural_rehab",
                priority=55,
                excerpt=excerpt_txt,
                review_status="pending_review",
                review_basis="源自《养护措施费用.docx》表A.2-2定性结构组合适用条件，待人工复核后启用。",
            )
        )

    # JTG/T 5310-2026 (2026年6月实施，as-of未来规范规则示例，标记 pending_review / 2026生效)
    pending_rules.append(
        make_rule(
            rule_id="RULE_JTGT5310_2026_PREV_TRIGGER_SRI",
            treatment_id="TRT_MICRO_SURFACING",
            modality="recommended_condition",
            logic_op="all",
            ast={
                "logic": "all",
                "conditions": [
                    {"field": "highway_grade", "operator": "=", "value": "expressway"},
                    {"field": "pci", "operator": ">=", "value": 90.0, "unit": "index_0_100"},
                    {"field": "rqi", "operator": ">=", "value": 90.0, "unit": "index_0_100"},
                    {"field": "sri", "operator": "<", "value": 75.0, "unit": "index_0_100"},
                ],
            },
            missing_policy="insufficient_information",
            std_id="STD_JTGT_5310_2026",
            std_ver="JTG/T 5310-2026",
            eff_year=2026,
            valid_from="2026-06-01",
            clause_num="表B-1",
            source_id="SRC_0136",
            scope="highway_grade=expressway;pavement_type=asphalt;maintenance_stage=preventive",
            priority=70,
            excerpt="JTG/T 5310-2026 第5.3.2条预防养护阈值建议（高速公路 PCI≥90、RQI≥90、SRI<75）及表B-1微表处适用于抗滑性能下降路段（2026-06-01实施）。",
            review_status="pending_review",
            review_basis="2026年6月1日实施的新规范建议阈值，对2020-2025年历史工程截面不得回溯适用，暂置pending_review。",
        )
    )

    # ==========================================================================
    # 3. CONFLICT RULES (Strictly disabled — preserved for audit & Q14 conflict queries!)
    # ==========================================================================
    # C001-C004: All cold-mix / hot-mix rules from 表A.1-5 (标题“中、轻交通” vs 表头首行“重、特重” 冲突!)
    for r_info in docx_matrices["表A.1-5"]:
        m_label = r_info["raw_measure_label"]
        for trt_id in r_info["treatment_ids"]:
            short = trt_id.replace("TRT_", "")
            conflict_rules.append(
                make_rule(
                    rule_id=f"RULE_CONFLICT_DOCX_A15_{short}",
                    treatment_id=trt_id,
                    modality="recommended_condition",
                    logic_op="all",
                    ast={
                        "logic": "all",
                        "conditions": [
                            {"field": "traffic_load_class", "operator": "in", "value": ["light", "medium"]},
                            {"field": "pavement_type", "operator": "=", "value": "asphalt"},
                        ],
                    },
                    missing_policy="insufficient_information",
                    std_id="STD_GD_APPENDIX_A_COST",
                    std_ver="GD-APPENDIX-A-COST",
                    eff_year=None,
                    valid_from=None,
                    clause_num="表A.1-5",
                    source_id="SRC_0022",
                    scope="conflict_disabled",
                    priority=0,
                    excerpt=(
                        f"段落标题：'表A.1-5 各预防性养护方案适用情况（中、轻交通）'；"
                        f"但表内R00首行交通等级全部为：{r_info['header_row0_traffic_levels']}（行措施：{m_label}）。"
                    ),
                    review_status="conflict",
                    review_basis="《养护措施费用.docx》表A.1-5表名写'中、轻交通'而表头单元格全为'重、特重'，真实适用交通等级不明，严禁启用。",
                    conflict_note="CONF_004：表A.1-5标题'中、轻交通'与表头首行'重、特重'直接矛盾。",
                )
            )

    # C005: 表A.1-4 超级微表/超粘磨耗层 重特重交通全面'不推荐' vs JTG/T 5142-01-2021 表4.4.1 微表处重/特重/极重交通'✓适用'
    for trt_id, label, short in [
        ("TRT_SUPER_MICRO_SURFACING", "超级微表", "SUPER_MICRO"),
        ("TRT_ULTRA_BOND_WEARING", "超粘磨耗层", "ULTRA_BOND"),
    ]:
        conflict_rules.append(
            make_rule(
                rule_id=f"RULE_CONFLICT_DOCX_A14_{short}_HEAVY_EXCL",
                treatment_id=trt_id,
                modality="exclusion_condition",
                logic_op="all",
                ast={
                    "logic": "all",
                    "conditions": [
                        {"field": "traffic_load_class", "operator": "in", "value": ["heavy", "extra_heavy"]},
                    ],
                },
                missing_policy="insufficient_information",
                std_id="STD_GD_APPENDIX_A_COST",
                std_ver="GD-APPENDIX-A-COST",
                eff_year=None,
                valid_from=None,
                clause_num="表A.1-4",
                source_id="SRC_0022",
                scope="conflict_disabled",
                priority=0,
                excerpt=f"表A.1-4（重、特重交通）{label}在全部13列工况下均标注为'不推荐'。",
                review_status="conflict",
                review_basis="与行业标准 JTG/T 5142-01-2021 表4.4.1（微表处/薄层罩面在重、特重、极重交通荷载等级下均为'✓适用'）及广东高速实际大量应用记录冲突，暂置conflict待人工裁定。",
                conflict_note="CONF_005：项目参考表A.1-4冷拌措施重特重交通全列'不推荐'与行标 JTG/T 5142-01-2021 表4.4.1 冲突。",
            )
        )

    # ==========================================================================
    # 4. SYNTHETIC UNIT-TEST EXAMPLE RULES (synthetic: True, review_status: draft)
    # ==========================================================================
    synthetic_rules: list[dict[str, Any]] = [
        {
            "id": "RULE_SYNTHETIC_001",
            "rule_id": "RULE_SYNTHETIC_001",
            "knowledge_kind": "normative_rule",
            "treatment_id": "TRT_EXAMPLE_SYNTHETIC",
            "rule_modality": "required_condition",
            "logic_operator": "all",
            "conditions_ast": {
                "logic": "all",
                "conditions": [
                    {"field": "pavement_type", "operator": "=", "value": "asphalt"},
                    {"field": "structural_strength_adequate", "operator": "=", "value": True},
                    {"field": "pci", "operator": "between", "value": [88.0, 100.0], "unit": "index_0_100"},
                ],
            },
            "missing_field_policy": "insufficient_information",
            "standard_id": None,
            "standard_version": None,
            "effective_year": None,
            "valid_from": None,
            "source_clause_id": None,
            "source_clause_number": None,
            "source_id": None,
            "source_locator": None,
            "applicable_scope": "unit_test_only",
            "priority": 0,
            "raw_source_excerpt": None,
            "synthetic": True,
            "review_status": "draft",
            "review_basis": "research_plan.md §6.3 合成规则示例，仅用于规则引擎三值逻辑单元测试，严禁作为正式知识启用。",
            "conflict_note": None,
            "transform_version": TRANSFORM_VERSION,
        },
        {
            "id": "RULE_SYNTHETIC_002_EXCL",
            "rule_id": "RULE_SYNTHETIC_002_EXCL",
            "knowledge_kind": "normative_rule",
            "treatment_id": "TRT_EXAMPLE_SYNTHETIC",
            "rule_modality": "exclusion_condition",
            "logic_operator": "not",
            "conditions_ast": {
                "logic": "not",
                "conditions": [
                    {"field": "rut_depth_mm", "operator": "<=", "value": 15.0, "unit": "mm"},
                ],
            },
            "missing_field_policy": "insufficient_information",
            "standard_id": None,
            "standard_version": None,
            "effective_year": None,
            "valid_from": None,
            "source_clause_id": None,
            "source_clause_number": None,
            "source_id": None,
            "source_locator": None,
            "applicable_scope": "unit_test_only",
            "priority": 10,
            "raw_source_excerpt": None,
            "synthetic": True,
            "review_status": "draft",
            "review_basis": "合成排除条件测试样例（测试 NOT 算子与排除条件优先拦截），严禁入库正式图谱。",
            "conflict_note": None,
            "transform_version": TRANSFORM_VERSION,
        },
    ]

    # ==========================================================================
    # 5. EXPLICIT RULE & STANDARD CONFLICT REGISTRY TABLE
    # ==========================================================================
    rule_conflicts_table: list[dict[str, Any]] = [
        {
            "conflict_id": "CONF_001",
            "conflict_type": "cross_standard_threshold_difference",
            "subject": "含砂雾封层高速公路适用路况指数阈值",
            "treatment_ids": "TRT_CAP_FOG_SEAL",
            "source_a": "JTG 5142-2019 表8.2.1 (2019-09-01实施)",
            "source_a_claim": "高速公路 PCI≥90, RQI≥90, RDI≥90, SRI≥75",
            "source_b": "JTG/T 5142-01-2021 表5.2.2 (2021-12-01实施)",
            "source_b_claim": "高速公路 PCI≥93, RQI≥93, RDI≥93, SRI≥80",
            "handling_policy": "按标准版本与工程性质并存保留；当指标落入 [90,93) 或 SRI∈[75,80) 且未指定单一标准口径时，推理引擎显式返回 conflict 并列出双来源依据。",
            "status": "unresolved_version_difference_preserved",
        },
        {
            "conflict_id": "CONF_002",
            "conflict_type": "cross_standard_threshold_difference",
            "subject": "微表处高速公路适用路况指数阈值",
            "treatment_ids": "TRT_MICRO_SURFACING",
            "source_a": "JTG 5142-2019 表8.4.1 (2019-09-01实施)",
            "source_a_claim": "高速公路 PCI≥85, RQI≥85（未单列RDI下限）",
            "source_b": "JTG/T 5142-01-2021 表5.2.5 (2021-12-01实施)",
            "source_b_claim": "高速公路 PCI≥90, RQI≥90, RDI≥90（60≤RDI<90须先微表处车辙填充）",
            "handling_policy": "按生效年份与预防/一般养护口径区分；2021-12后若PCI/RQI∈[85,90)，规则引擎返回两标准阈值差异冲突说明。",
            "status": "unresolved_version_difference_preserved",
        },
        {
            "conflict_id": "CONF_003",
            "conflict_type": "cross_standard_threshold_difference",
            "subject": "超薄罩面高速公路适用路况指数阈值",
            "treatment_ids": "TRT_HIGH_TOUGHNESS_ULTRA_THIN|TRT_NOVACHIP|TRT_OGFC_10",
            "source_a": "JTG 5142-2019 表9.2.1 (2019-09-01实施)",
            "source_a_claim": "高速公路（预防或部分修复）PCI≥85, RQI≥85, RDI≥80",
            "source_b": "JTG/T 5142-01-2021 表5.3.2 (2021-12-01实施)",
            "source_b_claim": "高速公路（预防养护）PCI≥88, RQI≥88, RDI≥85",
            "handling_policy": "保留双标准规则；PCI/RQI∈[85,88) 或 RDI∈[80,85) 区间显式区分'预防养护推荐标准'与'一般功能性超薄罩面标准'，不静默覆盖。",
            "status": "unresolved_version_difference_preserved",
        },
        {
            "conflict_id": "CONF_004",
            "conflict_type": "internal_table_header_vs_caption_conflict",
            "subject": "《养护措施费用.docx》表A.1-5标题与首行交通荷载等级矛盾",
            "treatment_ids": "TRT_HET_Y_A|TRT_HET_Y_B|TRT_HIGH_TOUGHNESS_ULTRA_THIN|TRT_UTAC|TRT_HET_Y_C|TRT_NOVACHIP|TRT_UHPP|TRT_LIKETIE_WARM_MIX|TRT_HOT_IN_PLACE_RECYCLING|TRT_SUPER_MICRO_SURFACING|TRT_ULTRA_BOND_WEARING|TRT_CAP_FOG_SEAL|TRT_EST_SEAL",
            "source_a": "养护措施费用.docx 段落P[12] 表题",
            "source_a_claim": "表A.1-5 各预防性养护方案适用情况（中、轻交通）",
            "source_b": "养护措施费用.docx Table 4 第0行全列单元格",
            "source_b_claim": "交通等级：重、特重（13列全部写为'重、特重'，且表内推荐值与表A.1-4多处不同）",
            "handling_policy": "表A.1-5抽取的全部13条候选规则统一标记 review_status='conflict'，严禁启用参与正式适用性推理。",
            "status": "blocked_pending_source_verification",
        },
        {
            "conflict_id": "CONF_005",
            "conflict_type": "project_reference_vs_industry_standard_conflict",
            "subject": "重、特重交通下微表处/冷拌封层适用性分歧",
            "treatment_ids": "TRT_SUPER_MICRO_SURFACING|TRT_ULTRA_BOND_WEARING|TRT_MICRO_SURFACING",
            "source_a": "JTG/T 5142-01-2021 表4.4.1 & 5.2.5",
            "source_a_claim": "微表处、薄层罩面在重、特重、极重交通荷载等级及高速公路下均为'✓适用'",
            "source_b": "养护措施费用.docx 表A.1-4 R12-R14",
            "source_b_claim": "超级微表、超粘磨耗层、CAP/EST在重、特重交通全部13类工况下均标为'不推荐'",
            "handling_policy": "表A.1-4对应排除规则标记为 conflict 不自动启用，避免在无正式规范依据下将项目内部偏好误判为行业禁用。",
            "status": "blocked_pending_source_verification",
        },
        {
            "conflict_id": "CONF_006",
            "conflict_type": "document_filename_vs_actual_standard_conflict",
            "subject": "JTG 5210-2018 文件实际内容为农村公路标准 JTG 5211-2024",
            "treatment_ids": "ALL",
            "source_a": "data/standard/JTG 5210-2018 公路技术状况评定标准.md 文件名与YAML头",
            "source_a_claim": "source_document: JTG 5210-2018 公路技术状况评定标准.pdf",
            "source_b": "该文件正文第10-18行及第1.0.2条",
            "source_b_claim": "JTG 5211—2024《农村公路技术状况评定标准》，适用于技术等级三级及以下的农村公路",
            "handling_policy": "整份文档及所属条款全部标记 review_status='conflict'、applicable_scope限定农村公路，严禁用于高速公路指标换算或养护推理；将正本 JTG 5210-2018 列入缺失标准清单。",
            "status": "blocked_wrong_standard_file",
        },
        {
            "conflict_id": "CONF_007",
            "conflict_type": "internal_docx_parameter_conflict",
            "subject": "含砂雾封层(CAP)与EST抗滑封层厚度及排水罩面水泥路面适用性内部不一致",
            "treatment_ids": "TRT_CAP_FOG_SEAL|TRT_EST_SEAL|TRT_HET_Y_C|TRT_NOVACHIP|TRT_UHPP",
            "source_a": "养护措施费用.docx 表A.1-2 R01 / 表A.1-3 R03",
            "source_a_claim": "CAP、EST材料厚度=0.5cm；HET-Y(C)/Novachip/UHPP适用路段含'水泥路面、隧道路段'",
            "source_b": "养护措施费用.docx 表A.1-2 R02(3) / 表A.1-4 R07-R09",
            "source_b_claim": "CAP、EST优点(3)写'厚度薄，仅1cm'；表A.1-4重特重交通下路基段水泥列标为'不推荐'",
            "handling_policy": "保留原始数值与文本并标记 review_status='pending_review'，记入待审核队列。",
            "status": "preserved_in_pending_review",
        },
        {
            "conflict_id": "CONF_008",
            "conflict_type": "national_baseline_vs_provincial_target_difference",
            "subject": "高速公路MQI/PQI养护目标值国家底线与广东省管理目标差异",
            "treatment_ids": "ALL",
            "source_a": "JTG 5110-2023 表3.5.2 & JTG/T 5310-2026 表A.0.1",
            "source_a_claim": "高速公路 MQI≥90（优等路率≥90%），PQI≥90（优等路率≥88%）",
            "source_b": "广东省高速公路养护管理办法 第十四条（一）",
            "source_b_claim": "广东省高速公路路段 MQI≥91，PQI≥93，MQI优等路率≥90%，PQI优等路率≥91%，无中、次、差评定单元",
            "handling_policy": "属于地方高于国标的管养考核目标而非逻辑矛盾，但因广东办法文本缺印发日期，保留 pending_review 并区分国标底线与省管养目标。",
            "status": "scoped_national_vs_provincial_target",
        },
    ]

    rule_sets = {
        "verified_standard_rules": verified_rules,
        "docx_pending_rules": pending_rules,
        "conflict_rules": conflict_rules,
        "synthetic_examples": synthetic_rules,
    }
    return rule_sets, rule_conflicts_table
