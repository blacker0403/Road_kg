"""Three modalities, with observed hard support kept separate from soft agreement."""
from collections import Counter, defaultdict
from dataclasses import dataclass
from math import fsum, isfinite
from statistics import fmean

from pavement_knowledge.core.io import read_yaml
from pavement_knowledge.core.rules_eval import OPS

from . import ROOT, load_config
from .network_adapter import observation_schema, observations
from .verbatim_audit_v4_1 import LEVELS, audit

# Outstanding project verification reserves at least the reference L2 mass.
L2_RESERVE = .35


@dataclass(frozen=True, slots=True)
class Decision:
    treatment_id: str
    region: str
    Bel_hard: float
    Pl_hard: float
    S_adv: float
    Bel_eff: float
    obstacles: list
    pretreatment_codes: list
    min_verification_set: list
    l2_missing: list
    advisory_deviations: list
    advisory_gaps: list
    # Each unresolved hard predicate has one mass, even if it has several missing operands.
    hard_terms: tuple
    mandatory_missing: frozenset

    @property
    def U_hard(self):
        return self.Pl_hard - self.Bel_hard

    @property
    def l2_verified(self):
        return self.region != "NEG" and not self.l2_missing

    @property
    def requires_pretreatment(self):
        return bool(self.pretreatment_codes)

    @property
    def advisory_score(self):
        return self.S_adv

    Bel = property(lambda self: self.Bel_hard)
    Pl = property(lambda self: self.Pl_hard)
    U = property(lambda self: self.U_hard)


def _mass(terms, weights):
    counts = Counter(level for level, _ in terms)
    raw = [weights[level] / counts[level] if isinstance(weights, dict) else weights for level, _ in terms]
    total = fsum(raw)
    if total <= 0 or not all(isfinite(w) and w > 0 for w in raw):
        raise ValueError("Hard support requires positive finite weights")
    pending = Counter()
    for (_, missing), w in zip(terms, raw):
        if missing:
            pending[missing] += w / total
    support = fsum(w for (_, missing), w in zip(terms, raw) if not missing) / total
    gate = {f for level, missing in terms if level in ("L1", "L2") for f in missing}
    if gate and support > 1 - L2_RESERVE:
        pending[tuple(sorted(gate))] += support - (1 - L2_RESERVE)
        support = 1 - L2_RESERVE
    return support, tuple(pending.items())


def _check(leaf, facts, grade):
    field, op = leaf["field"], leaf["operator"]
    required = {field}
    target = leaf.get("value")
    if "grade_values" in leaf:
        target = leaf["grade_values"][grade]
    if ref := leaf.get("value_from"):
        other = ref["field"]
        required.add(other)
        if other in facts:
            target = facts[other] + ref.get("offset", 0)
    missing = required - facts.keys()
    if missing:
        return None, target, tuple(sorted(missing))
    value = facts[field]
    ok = target[0] <= value < target[1] if op == "between_upper_open" else OPS[op](value, target)
    return ok, target, ()


class Screening:
    def __init__(self, config=None, *, root=ROOT):
        self.config = config or load_config()
        self.schema = observation_schema(self.config)
        self.layers = {k: level for level, fields in self.config["layers"].items() for k in fields}
        # All alternatives share the observations required by every row of the applicable L1 matrix.
        self.screen_fields = {(m["pavement_type"], grade): set.intersection(*map(set, m["rows"])) & self.layers.keys()
                              for m in self.config["matrix"] for grade in m["grades"]}
        path = root / self.config["rules_path"]
        review = audit(path, root)
        if not review["passed"]:
            raise ValueError(f"Unverified rule set: {review['failed']}")
        self.catalog = self.config["treatment_catalog"]
        self.rehab_rules = []
        by_treatment = defaultdict(list)
        for rule in read_yaml(path)["rules"]:
            stages = rule["applicable_scope"]["maintenance_stage"]
            if set(stages) & {"functional_rehab", "structural_rehab"}:
                self.rehab_rules.append(rule)
            if self.config["field_defaults"]["maintenance_stage"] not in stages:
                continue
            exclusion = rule["rule_modality"] == "exclusion_condition"
            if rule["conditions_ast"]["logic"] != ("any" if exclusion else "all"):
                raise ValueError(rule["id"])
            for leaf in rule["conditions_ast"]["conditions"]:
                fields = {leaf["field"], *leaf.get("when", {})}
                if "value_from" in leaf:
                    fields.add(leaf["value_from"]["field"])
                if "resolved_by" in leaf:
                    fields.add(leaf["resolved_by"])
                if (not fields <= self.layers.keys() or leaf["deontic_level"] not in LEVELS
                        or leaf["operator"] not in {*OPS, "between_upper_open"}
                        or (leaf["deontic_level"] == "conditional_pretreatment" and not leaf.get("pretreatment_code"))):
                    raise ValueError(rule["id"])
            by_treatment[rule["treatment_id"]].append(rule)
        self.rules = {}
        for tid, spec in self.catalog.items():
            rules = by_treatment[spec.get("rule_treatment", tid)]
            grades = spec.get("grades", self.config["domains"]["highway_grade"])
            if not rules or any(not any(g in r["applicable_scope"]["highway_grade"] and
                    spec["pavement_type"] in r["applicable_scope"]["pavement_type"] for r in rules) for g in grades):
                raise ValueError(f"Uncovered treatment scope: {tid}")
            self.rules[tid] = rules

    def treatments_for(self, pavement_type):
        return [tid for tid, spec in self.catalog.items() if spec["pavement_type"] == pavement_type]

    def screen(self, treatment_id, facts, weights=None, lambda_adv=None):
        return self._evaluate(treatment_id, observations(facts, self.schema, self.config), weights, lambda_adv)

    def screen_unit(self, unit, weights=None, lambda_adv=None):
        facts = observations(unit.facts, self.schema, self.config)
        return [self._evaluate(t, facts, weights, lambda_adv) for t in self.treatments_for(unit.pavement_type)]

    def rehab_review(self, unit):
        """Keep rule-level evidence separate from the preventive treatment matrix."""
        results = []
        for rule in self.rehab_rules:
            scope = rule["applicable_scope"]
            if unit.highway_grade not in scope["highway_grade"] or unit.pavement_type not in scope["pavement_type"]:
                continue
            exclusion = rule["rule_modality"] == "exclusion_condition"
            missing, failed, advisory = set(), [], []
            for leaf in rule["conditions_ast"]["conditions"]:
                ok, _, gaps = _check(leaf, unit.facts, unit.highway_grade)
                missing.update(gaps)
                if ok is not None and ok == exclusion:
                    (failed if leaf["deontic_level"] == "mandatory_hard" else advisory).append(leaf["field"])
            status = ("NEG" if failed else "BND_ADVISORY" if advisory else
                      "pending_verification" if missing else "passed")
            results.append(dict(rule_id=rule["id"], treatment_id=rule["treatment_id"], status=status,
                                stage=scope["maintenance_stage"][0], missing=sorted(missing),
                                obstacles=failed, advisory_deviations=advisory))
        return results

    def _evaluate(self, tid, facts, weights, lambda_adv):
        discount = self.config["advisory_discount_lambda"]["default"] if lambda_adv is None else lambda_adv
        if not 0 <= discount <= 1:
            raise ValueError("lambda_adv must be in [0, 1]")
        scheme = self.config["weights"][weights or self.config["default_weights"]]
        spec, grade = self.catalog[tid], facts.get("highway_grade")
        shared = self.screen_fields.get((spec["pavement_type"], grade), set()).copy()
        terms, obstacles, soft = [], [], []
        floors, codes, superseded = {}, set(), set()
        core, gaps, conditional = {}, set(), set()
        scope = {"pavement_type": [spec["pavement_type"]],
                 "highway_grade": spec.get("grades", self.config["domains"]["highway_grade"])}
        for key, allowed in scope.items():
            terms.append((self.layers[key], () if key in facts else (key,)))
            if key in facts and facts[key] not in allowed:
                obstacles.append(dict(rule_id=tid, field=key, actual=facts[key], operator="in", threshold=allowed))

        for rule in self.rules[tid]:
            if grade and grade not in rule["applicable_scope"]["highway_grade"]:
                continue
            exclude = rule["rule_modality"] == "exclusion_condition"
            for leaf in rule["conditions_ast"]["conditions"]:
                if "grade_values" in leaf and grade not in leaf["grade_values"]:
                    continue
                if any(facts.get(k) != v for k, v in leaf.get("when", {}).items()):
                    continue
                field, level = leaf["field"], leaf["deontic_level"]
                ok, target, missing = _check(leaf, facts, grade)
                if leaf.get("l2_core_required") and level != "mandatory_hard":
                    core[field, leaf.get("value_from", {}).get("field")] = missing
                if level == "conditional_pretreatment":
                    if not facts.get(leaf.get("resolved_by")):
                        conditional.update(missing)
                        if ok:
                            codes.add(leaf["pretreatment_code"])
                            superseded.update(leaf.get("supersedes_codes", []))
                    continue
                if level == "advisory_soft":
                    gaps.update(missing)
                    if ok is not None:
                        soft.append((rule["id"], field, leaf["operator"], target, ok != exclude))
                    continue
                shared.discard(field)
                terms.append((self.layers[field], missing))
                if not exclude and leaf["operator"] == ">=" and target is not None:
                    floors[field] = max(target, floors.get(field, target))
                if ok is not None and ok == exclude:
                    obstacles.append(dict(rule_id=rule["id"], field=field, actual=facts[field],
                                          operator=leaf["operator"], threshold=target))

        deviations, scores = [], []
        for rid, field, op, target, success in soft:
            floor = floors.get(field)
            score = float(success)
            if op == ">=" and floor is not None and target > floor:
                score = min(1., max(0., (facts[field] - floor) / (target - floor)))
            scores.append(score)
            if not success:
                deviations.append(dict(rule_id=rid, field=field, actual=facts[field], operator=op,
                                       target=target, hard_floor=floor, score=score))
        agreement = fmean(scores) if scores else 1.
        if obstacles:
            return Decision(tid, "NEG", 0., 0., agreement, 0., obstacles, [], [], [], deviations, sorted(gaps), (), frozenset())
        mandatory = frozenset(f for _, fields in terms for f in fields)
        # Missing common observations reduce support, without imposing any new treatment threshold.
        terms.extend(("L1", () if f in facts else (f,)) for f in sorted(shared))
        # Observing a core recommendation resolves uncertainty even if it is not met.
        terms.extend(("L2", missing) for missing in core.values() if not missing or not mandatory.issuperset(missing))
        bel, pending = _mass(terms, scheme)
        codes -= superseded
        hard = {f for fields, _ in pending for f in fields}
        verify = hard | conditional
        l2 = {f for f in hard if self.layers[f] in ("L1", "L2")}
        if any(self.layers[f] == "L1" for f in hard):
            region = "BND_L1_MISSING"
        elif codes:
            region = "POS_PRETREAT"
        elif deviations:
            region = "BND_ADVISORY"
        else:
            region = "POS_L1" if verify else "POS_FULL"
        return Decision(tid, region, bel, 1., agreement, bel * (1 - discount * (1 - agreement)),
                        [], sorted(codes), sorted(verify), sorted(l2), deviations, sorted(gaps), pending, mandatory)


DeonticScreening = Screening
