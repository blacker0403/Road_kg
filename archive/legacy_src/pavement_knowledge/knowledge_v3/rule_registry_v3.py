"""Compile reviewed rules to the existing three-valued interpreter."""

import json

import duckdb

from pavement_knowledge.knowledge_extraction.rules_engine import validate_condition_ast
from pavement_knowledge.reasoning.rule_engine import evaluate, infer
from pavement_knowledge.retrieval.structured import rows

from . import CONFIG, ROOT, OUTPUT, SNAPSHOT, encode, read_jsonl, read_yaml
from .normative_snapshot_v3 import digest

REGISTRY = OUTPUT / "active_rules_v3.json"
SUPPLEMENT = "ontology/rules/verified_standard_rules_v2_approved.yaml"


def _compile_wp1(record, fields, aliases, clauses, standards, root):
    if (record["review_status"] != "approved" or record["reviewer_kind"] != "human"
            or not record["reviewer_id"] or not record["reviewed_at"]
            or not record["id"].startswith("WP1_DRAFT_")
            or record["modality"] not in ("required_condition", "recommendation")):
        raise ValueError(f"Unapproved or unsupported rule: {record['id']}")
    path, line = record["source_locator"].split("#L")
    n = int(line)
    clause, = [c for c in clauses if c["relative_path"] == path and c["start_line"] <= n <= c["end_line"]
               and c["standard_code"] == record["standard_version"] and c["review_status"] == "approved"]
    if record["raw_source_excerpt"] not in (root / path).read_text("utf-8-sig").splitlines()[n-1]:
        raise ValueError(f"Excerpt mismatch: {record['id']}")
    conditions = []
    for item in record["conditions"]:
        leaf = dict(item)
        spec = fields[leaf["field"]]
        if ("value" in leaf) == ("value_from" in leaf) or spec.get("unit") != leaf.get("unit"):
            raise ValueError(item)
        if spec["type"] == "boolean":
            if leaf["operator"] != "=" or type(leaf.get("value")) is not bool:
                raise ValueError(item)
        elif leaf["operator"] not in (">", "<="):
            raise ValueError(item)
        elif "value_from" in leaf:
            ref = leaf["value_from"]
            if fields[ref]["unit"] != leaf["unit"] or ref == leaf["field"]:
                raise ValueError(item)
            leaf["value_from"] = {"field": ref, "offset": 0}
        elif type(leaf["value"]) not in (int, float):
            raise ValueError(item)
        conditions.append(leaf)
    if not conditions:
        raise ValueError(record["id"])
    std = standards[clause["standard_id"]]
    scope = {"pavement_type": [std["pavement_type"]], "highway_grade": std["highway_grades_applicable"]}
    return dict(record, rule_id=record["id"], treatment_id=aliases[record["method"]],
                approval_status=record["review_status"], review_status="active", synthetic=False,
                rule_modality=record["modality"], priority=100, applicable_scope=scope,
                conditions_ast={"logic": "all", "conditions": conditions}, standard_id=clause["standard_id"],
                source_clause_id=clause["id"], source_id=clause["source_id"], valid_from=clause["valid_from"])


def _probe_boundaries(rule, fields):
    # Exercise the compiled comparison at equality, either side, and with a missing operand.
    for leaf in rule["conditions_ast"]["conditions"]:
        key = leaf["field"]
        spec = fields[key]
        op = leaf["operator"]
        other = leaf.get("value_from", {}).get("field")
        inputs = {}
        if spec["type"] == "numeric":
            limit = leaf.get("value", 4)
            if other:
                inputs[other] = {"value": limit, "unit": spec["unit"]}
            expected = {">": (False, False, True), "<": (True, False, False),
                        ">=": (False, True, True), "<=": (True, True, False)}[op]
            probes = [({"value": limit + offset, "unit": spec["unit"]}, ok)
                      for offset, ok in zip((-0.01, 0, 0.01), expected)]
        elif op == "in":
            probes = [(leaf["value"][0], True)]
        else:
            probes = [(leaf["value"], True)]
            if spec["type"] == "boolean":
                probes.append((not leaf["value"], False))
        for value, answer in [*probes, (None, None)]:
            if evaluate(leaf, inputs | {key: value}, fields, []) is not answer:
                raise ValueError(f"Boundary failure: {rule['id']} {key}")


def compile_registry_v3(root=ROOT):
    manifest = json.loads((root / SNAPSHOT / "snapshot_manifest.json").read_text())
    clauses = read_jsonl(root / SNAPSHOT / "clauses_v3.jsonl")
    by_id = {c["id"]: c for c in clauses}
    config = read_yaml(root / CONFIG)
    taxonomy = read_yaml(root / "ontology/treatment_taxonomy.yaml")["treatments"]
    aliases = {name: t["id"] for t in taxonomy for name in [t["standard_name"], *t["aliases"]]}
    for method, tid in config["supplemental_aliases"].items():
        if aliases.setdefault(method, tid) != tid:
            raise ValueError(f"Conflicting treatment alias: {method}")
    fields = read_yaml(root / "ontology/rules/rule_dsl_schema.yaml")["fields"] | config["fields"]
    qualification = read_yaml(root / "configs/retrieval_weights.yaml")["rule_qualification"]
    with duckdb.connect(str(root / "databases/pavement_knowledge.duckdb"), read_only=True) as db:
        rules = rows(db, """SELECT * FROM applicability_rules WHERE NOT synthetic
                            AND review_status='active' ORDER BY rule_id""")
    legacy = {r["id"]: r for r in read_yaml(root / "ontology/rules/verified_standard_rules.yaml")["rules"]}
    if {r["id"] for r in rules} != legacy.keys():
        raise ValueError("Active inventory differs from verified rules")
    for rule in rules:
        rule["conditions_ast"] = json.loads(rule.pop("conditions_ast_json"))
        validate_condition_ast(rule["conditions_ast"])
        if rule["conditions_ast"] != legacy[rule["id"]]["conditions_ast"]:
            raise ValueError(rule["id"])
    for item in read_yaml(root / SUPPLEMENT)["rules"]:
        rules.append(_compile_wp1(item, config["fields"], aliases, clauses, manifest["standards"], root))
    if len({r["id"] for r in rules}) != len(rules):
        raise ValueError("Duplicate active rule")
    probe_fields = fields | {k: fields.get(k, {}) | v for k, v in qualification["fields"].items()}
    for r in rules:
        c = by_id[r["source_clause_id"]]
        std = manifest["standards"][r["standard_id"]]
        if (c["standard_id"] != r["standard_id"] or c["review_status"] != "approved"
                or std["review_status"] != "approved" or c["standard_code"] != r["standard_version"]):
            raise ValueError(r["id"])
        _probe_boundaries(r, probe_fields)
        r.update(approved=True, compiled=True, active=True, boundary_tested=True,
                 available_date=std["publish_date"], superseded_year=std.get("superseded_year"),
                 valid_to=c["valid_to"], clause_content_sha256=c["clause_content_sha256"])
    registry = dict(snapshot_id=manifest["snapshot_id"], rules=rules, fields=fields, aliases=aliases,
                    qualification=qualification, supplemental_fields=list(config["fields"]),
                    counts=dict(legacy=len(legacy), supplemental=len(rules)-len(legacy), active=len(rules)))
    registry["registry_id"] = digest(encode(registry))
    return registry


def load_registry_v3(root=ROOT):
    registry = json.loads((root / REGISTRY).read_text())
    signature = registry.pop("registry_id")
    if digest(encode(registry)) != signature:
        raise ValueError("Registry content mismatch")
    registry["registry_id"] = signature
    return registry


def normalize_wp1_inputs(inputs, registry):
    result, conflicts = dict(inputs), []
    for key in registry["supplemental_fields"]:
        raw = inputs.get(key)
        unit = registry["fields"][key].get("unit")
        if not unit or raw is None:
            continue
        values = raw.get("values", raw.get("value")) if isinstance(raw, dict) else raw
        if isinstance(values, list):
            readings = [v if isinstance(v, dict) else {"value": v, "unit": raw.get("unit", unit)
                        if isinstance(raw, dict) else unit} for v in values]
            if len({(v.get("value"), v.get("unit")) for v in readings}) > 1:
                conflicts.append(dict(field=key, values=values, sources=raw, state="same_caliber_conflict"))
                result[key] = None
            else:
                result[key] = readings[0] if readings else None
        elif not isinstance(raw, dict):
            result[key] = {"value": raw, "unit": unit}
    return result, conflicts


def evaluate_rules_v3(treatment_id, inputs, registry=None, *, cutoff=None, standard=None, strict=False):
    reg = registry if registry is not None else load_registry_v3()
    treatment = reg["aliases"].get(treatment_id, treatment_id)
    selected = [r for r in reg["rules"] if r["active"] and r["treatment_id"] == treatment]
    wp1 = any("method" in r for r in selected)
    values, conflicts = normalize_wp1_inputs(inputs, reg) if wp1 else (inputs, [])
    if wp1:
        # The legacy interpreter accepts a single value per scope field. Narrow the
        # edition's allowlists only after checking membership, retaining unknowns.
        narrowed = []
        for rule in selected:
            scope = rule["applicable_scope"]
            if any(values.get(k) is not None and values[k] not in allowed for k, allowed in scope.items()):
                continue
            pairs = [f"{k}={values.get(k) or '*'}" for k in scope]
            narrowed.append(dict(rule, applicable_scope=";".join(pairs)))
        selected = narrowed

    def run(scoped_inputs):
        return infer(treatment, scoped_inputs, selected, reg["fields"], cutoff, standard, strict,
                     qualification=reg["qualification"])

    if values.get("maintenance_stage") is None:
        stages = {}
        for rule in selected:
            scope = dict(pair.split("=", 1) for pair in rule["applicable_scope"].split(";") if "=" in pair)
            if "maintenance_stage" in scope:
                stages[rule["id"]] = scope["maintenance_stage"]
        if len(set(stages.values())) > 1:
            scoped, traces = {}, {}
            for stage in sorted(set(stages.values())):
                branch = run(values | {"maintenance_stage": stage})
                if not any(r["rule_id"] in stages for r in branch["rules"]):
                    continue
                scoped[stage] = branch
                for r in branch["rules"]:
                    if r["rule_id"] in stages:
                        r = dict(r, maintenance_stage=stage, missing_scope=[*r["missing_scope"], "maintenance_stage"])
                    traces[r["rule_id"]] = r
            if len(scoped) > 1:
                excluded = any(r["modality"] == "exclusion_condition" and r["matched"] is True
                               and not r["missing_scope"] for r in traces.values())
                return dict(treatment_id=treatment, status="not_applicable" if excluded else "insufficient_information",
                            rules=[traces[r["id"]] for r in selected if r["id"] in traces],
                            missing_fields=[] if excluded else ["maintenance_stage"], scoped_verdicts=scoped)
    result = run(values)
    if wp1 and result["rules"]:
        checks = result["rules"][0]["checks"]
        used = {k for c in checks for k in c["invalid_inputs"]}
        relevant = [c for c in conflicts if c["field"] in used]
        if relevant:
            result.update(status="conflict", conflicts=relevant)
        if result["rules"][0]["modality"] == "recommendation":
            rule = result["rules"][0]
            matched = None if rule["missing_scope"] else rule["matched"]
            result["recommendation_status"] = {True: "met", False: "not_met", None: "unknown"}[matched]
    return result
