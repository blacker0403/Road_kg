"""Project frozen rule decisions onto one unit. Hypothetical values stay request-local."""
from dataclasses import asdict
import json
from math import fsum
from pathlib import Path

from pavement_knowledge.audits.manifest_guard import sha256
from pavement_knowledge.knowledge_v4_1.combinatorial_voi import expected_gain
from pavement_knowledge.knowledge_v4_1.deontic_screening import Screening
from pavement_knowledge.knowledge_v4_1.network_adapter import observations


def decode(value):
    return json.loads(value) if isinstance(value, str) else value


class Evidence:
    def __init__(self, config, standards_root, assumptions, anchors):
        # Screening runs Phase A's exact span, clause, version and review audit.
        self.engine = Screening(config, root=standards_root)
        self.packages = config["test_packages"]
        self.assumptions = assumptions
        sources = {}
        for item in anchors:
            name = item["source"]
            if name != Path(name).name:
                raise ValueError("Invalid standard anchor filename")
            if name not in sources:
                path = standards_root / "data/standard" / name
                sources[name] = sha256(path), path.read_text(encoding="utf-8-sig").splitlines()
            digest, lines = sources[name]
            line = item["line"]
            if (item.get("sha256", digest) != digest or not 1 <= line <= len(lines)
                    or not item["verbatim"] or item["verbatim"] not in lines[line-1]):
                raise ValueError(f"Unverified standard anchor: {name} L{line}")
        self.anchors = anchors

    def provenance(self, rows, facts, location):
        """Separate observed deviations and triggered conditions from general design anchors."""
        triggered, screening = [], []
        inputs = observations(facts, self.engine.schema, self.engine.config)
        grade = inputs.get("highway_grade")
        for row in rows:
            method = row["treatment_id"]
            events = {}
            for key in ("obstacles", "advisory_deviations"):
                for event in row.get(key, []):
                    events.setdefault(event["rule_id"], []).append(dict(event, kind=key))
            for rule in self.engine.rules.get(method, []):
                scope = rule["applicable_scope"]
                if grade not in scope["highway_grade"] or inputs.get("pavement_type") not in scope["pavement_type"]:
                    continue
                rid = rule["id"]
                fields = set()
                for leaf in rule["conditions_ast"]["conditions"]:
                    if (("grade_values" in leaf and grade not in leaf["grade_values"])
                            or any(inputs.get(k) != v for k, v in leaf.get("when", {}).items())
                            or inputs.get(leaf.get("resolved_by"))):
                        continue
                    fields.add(leaf["field"])
                    if "value_from" in leaf:
                        fields.add(leaf["value_from"]["field"])
                    code = leaf.get("pretreatment_code")
                    if code and code in row.get("pretreatment_codes", []):
                        events.setdefault(rid, []).append(dict(kind="pretreatment", code=code, field=leaf["field"]))
                if not fields:
                    continue
                target = triggered if rid in events else screening
                target.append(dict(
                    treatment_id=method, events=events.get(rid, []), missing_fields=sorted(fields - inputs.keys()),
                    inputs={k: inputs[k] for k in sorted(fields & inputs.keys())},
                    **{k: rule[k] for k in ("rule_id", "deontic_level", "standard_version", "source_clause_id",
                                          "source_clause_number", "source_locator", "raw_source_excerpt", "review_status")},
                    source_spans=rule.get("source_spans", [])))
        ids = [location.get(k) for k in ("source_record_id", "detail_id")]
        defaults = self.engine.config["field_defaults"]
        return dict(source_record_ids=list(dict.fromkeys(x for x in ids if x)),
                    source_locator=location.get("area_source"), observed_facts={
                        k: v for k, v in facts.items() if k not in defaults},
                    screening_inputs=facts, screening_defaults={k: v for k, v in facts.items() if k in defaults},
                    triggered_rules=triggered, screening_rules=screening, standard_anchors=self.anchors)

    def simulate(self, sid, facts, treatments, selected_packages, assume_pass):
        package_ids = sorted(set(selected_packages))
        if not set(package_ids) <= self.packages.keys():
            raise ValueError("Unknown test package")
        key = "pass_values" if assume_pass else "fail_values"
        fields, assumed, costs = set(), {}, []
        for pid in package_ids:
            package = self.packages[pid]
            costs.append(package["unit_cost_yuan"] + package["mobilisation_cost_yuan"])
            values = self.assumptions.get(key, {}) | package.get(key, {})
            for field in package["fields"]:
                if facts.get(field) is not None:
                    continue
                fields.add(field)
                if field in values:
                    if field in assumed and values[field] != assumed[field]:
                        raise ValueError(f"Conflicting test assumptions for {field}")
                    assumed[field] = values[field]
        before, after = [], []
        for tid in treatments:
            before.append(self.engine.screen(tid, facts))
            after.append(self.engine.screen(tid, facts | assumed))
        gain = expected_gain(before, assumed, self.engine.config["voi"])
        return dict(segment_id=sid, knowledge_kind="counterfactual", advisory_only=True,
                    selected_packages=package_ids, assume_pass=assume_pass, assumed_facts=assumed,
                    unresolved_fields=sorted(fields - assumed.keys()), single_unit_cost_yuan=fsum(costs),
                    delta_U_hard=fsum(x.U_hard - y.U_hard for x, y in zip(before, after)),
                    expected_gain=asdict(gain), l2_before=sum(d.l2_verified for d in before),
                    l2_after=sum(d.l2_verified for d in after),
                    treatments=[dict(treatment_id=d.treatment_id, region=d.region, Bel_hard=d.Bel_hard,
                                     Pl_hard=d.Pl_hard, S_adv=d.S_adv, Bel_eff=d.Bel_eff, U_hard=d.U_hard,
                                     l2_verified=d.l2_verified, l2_missing=d.l2_missing, obstacles=d.obstacles,
                                     pretreatment_codes=d.pretreatment_codes, advisory_deviations=d.advisory_deviations,
                                     min_verification_set=d.min_verification_set)
                                for d in after])
