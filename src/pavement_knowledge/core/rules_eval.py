"""Offline Phase A candidate replay and the prior screening model for Phase E."""
from collections import Counter, defaultdict
from dataclasses import dataclass
from datetime import date
from functools import cache
import gzip
import json
from math import fsum
import operator
import re
from typing import Literal
import unicodedata

from pydantic import ConfigDict, Field, create_model

from .hashing import digest, sha256
from .io import ROOT, encode, read_yaml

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


def rows(db, sql, params=()):
    cur = db.execute(sql, params)
    names = [d[0] for d in cur.description]
    return [dict(zip(names, row)) for row in cur.fetchall()]


def visible_request(question, routes):
    """Parse only the public case features and historical cutoff needed for replay."""
    def norm(text):
        return unicodedata.normalize("NFKC", text).upper().replace(" ", "")

    query = norm(question)
    route_ids = {r["route_id"] for r in routes if norm(r["route_id"]) in query}
    if not route_ids:
        names = {
            r["route_id"] for r in routes if norm(r["display_name"].split()[0]) in query
        }
        codes = {
            r["route_id"]
            for r in routes
            if re.search(re.escape(r["route_code"]) + r"(?!\d)", query)
        }
        route_ids = names & codes if names and codes else names | codes
    directions = [v for name, v in (("上行", "UP"), ("下行", "DOWN")) if name in query]
    lane_match = re.search(r"(?:车道([A-Z])|([A-Z])车道)", query)
    lane = next((v for v in lane_match.groups() if v), None) if lane_match else None
    spaced = unicodedata.normalize("NFKC", question).upper()
    stakes = [int(k) * 1000 + float(m) for k, m in re.findall(r"K\s*(\d+)\s*\+\s*(\d{1,3}(?:\.\d+)?)", spaced)]
    strict = '截至' in question and '当时' in question
    cutoff = None
    if strict:
        m = re.search(r'截至\s*(\d{4})\s*年\s*(\d+)\s*月\s*(\d+)\s*日', question)
        if not m:
            raise ValueError('严格历史题缺截止日')
        cutoff = f'{int(m[1]):04}-{int(m[2]):02}-{int(m[3]):02}'
    features = {}
    if '业务方提供' in question:
        for metric in ('PCI', 'RQI', 'RDI', 'SRI'):
            m = re.search(metric+r'\s*([\d.]+)', question)
            if m:
                features['pre_'+('pci_standard' if metric == 'PCI' else metric.lower())] = float(m[1])
        for word, value in [('路基','subgrade'), ('桥梁','bridge'), ('隧道','tunnel')]:
            if word in question.split('。')[1 if '回顾' in question else 0]:
                features['pre_structure_category'] = value
        if '沥青' in question:
            features['pre_pavement_type'] = 'asphalt'
        for word, value in [('半刚性基层','semi_rigid_base'), ('碾压混凝土基层','rigid_base'),
                            ('组合式基层','composite_base')]:
            if word in question:
                features['pre_base_category'] = value
    if len(route_ids) == 1:
        route_id, = route_ids
        features["route_id"] = route_id
        if len(directions) == 1 and lane and len(stakes) == 2:
            a, b = sorted(int(s) for s in stakes)
            features["segment_id"] = f"{route_id}_{directions[0]}_{lane}_{a}_{b}"
    return dict(strict=strict, cutoff=cutoff, public_features=features,
                needs_cases=bool(re.search("相似|案例|其他工程|跨路段", question)))


def case_features(result, public):
    data, target = result["engineering_facts"], result["target"]
    current = [i for i in data["inspection_history"] if i["evaluation_year"] == target["year"]
               and i["confidence_status"] == "verified_lane_unit"]
    features = dict(public)
    for i in current:
        if i["source_table_type"] == "PQI":
            features.update({"pre_"+k: i[k] for k in ("pci_standard", "rqi", "rdi", "sri", "pavement_type")})
        elif i["source_table_type"].endswith("PCI"):
            features["pre_distress_observation_status"] = i["distress_observation_status"]
    for field in ("structure_category", "base_category"):
        values = {s[field] for s in data["structures"] if s[field]}
        if len(values) == 1:
            features["pre_"+field] = values.pop()
    ids = {r["inspection_id"] for r in current}
    features["pre_distress_items"] = [{k: d[k] for k in ("distress_code", "severity", "unit", "measured_value")}
        for d in data["distress"] if d["inspection_id"] in ids and d["measured_value"] is not None
        and not d["is_patch_trace"] and d["severity"] and d["unit"]]
    return {k: v for k, v in features.items() if v is not None}


POOL_PATH = ROOT / "data/operational_inputs/pcst_candidate_pools.json.gz"
POOL_SHA256 = "a82517b044b9dd28ff0f7283495527b67a90109161157247676e83e9d0401d23"
EDGES_SHA256 = "8bc07dc1d214f6e12d91c470cf6a6aca4479501f689eca50cd4951acdb3c3fd8"
REGISTRY = ROOT / "archive/legacy_results/research/knowledge_v3/active_rules_v3.json"


class OfflineEvaluatorV3:
    """Replay the sealed pre-packing inputs only, never answers, scores or gold groups."""

    def __init__(self):
        if sha256(POOL_PATH) != POOL_SHA256:
            raise ValueError("PCST candidate pool changed")
        with gzip.open(POOL_PATH, "rt", encoding="utf-8") as stream:
            self.pools = json.load(stream)
        self.graph = self.pools["versions"]["v3"]
        if self.graph["registry_id"] != load_registry_v3()["registry_id"]:
            raise ValueError("V3 replay registry changed")

    def execute(self, request, *, method):
        # The complete visible request includes cutoff, graph depth, seeds and case features.
        key = digest(encode(request))
        try:
            if method == "H1":
                return self.pools["H1"][key]
            return self.graph["queries"][key][method]
        except KeyError as exc:
            raise ValueError(f"Request outside the frozen PCST replay: {method} {key}") from exc


def apply_corrections(engine, registry):
    """Use the pool expanded with approved v4 edges, preserving identical lexical seeds."""
    graph = engine.pools["versions"]["v4"]
    if (graph["registry_id"] != registry["registry_id"]
            or sha256(ROOT / "ontology/clause_edge_reviews_v4.jsonl") != EDGES_SHA256):
        raise ValueError("V4 replay registry or edges changed")
    engine.graph = graph


RULES = ROOT / "ontology/rules/verified_standard_rules_v4.yaml"
H2 = ROOT / "data/operational_inputs/h2"
HIR = "RULE_JTGT5142_2021_HIR_COND"
MODES = ("direct_pssi", "strict_deflection_pending")
STRENGTH = "structural_strength_adequate"
FILL = "rut_filled_before_sealing"


@cache
def _prior_parameters():
    config = read_yaml(ROOT / "configs/knowledge_v4_1/prior_screening.yaml")
    layers = {field: level for level, names in config["layers"].items() for field in names}
    return layers, config["weights"]


def registry_v4():
    reg = load_registry_v3()
    old = {r["id"]: r for r in reg["rules"]}
    # Reuse only the approved WP1 compilation and edition metadata. Replace the v3 HIR qualification.
    rules = []
    for r in read_yaml(RULES)["rules"]:
        if r["review_status"] != "active" or r["synthetic"]:
            raise ValueError(r["id"])
        inherited = old.get(r["id"], old["RULE_JTGT5142_2021_HIR_EXP_COND"])
        rules.append({k: inherited[k] for k in ("available_date", "valid_to", "superseded_year", "active")} | r)
    reg["rules"] = rules + [r for r in old.values() if "method" in r and r["approved"]]
    del reg["qualification"]["conditions"]["RULE_JTGT5142_2021_HIR_EXP_COND"]
    reg["registry_id"] = "knowledge_v4:" + sha256(RULES)
    return reg


def _schema(reg, layers):
    specs = reg["fields"].copy()
    for k, v in reg["qualification"]["fields"].items():
        specs[k] = specs.get(k, {}) | v
    definitions = {}
    for key in layers:
        spec = specs[key]
        if spec["type"] == "categorical":
            typ = Literal[tuple(spec["allowed"])]
        elif spec["type"] == "boolean":
            typ = bool
        else:
            typ = int if spec.get("integer") else float
        definitions[key] = (typ | None, Field(None, ge=spec.get("min"), le=spec.get("max")))
    return create_model("ObservedFacts", __config__=ConfigDict(extra="forbid", strict=True, allow_inf_nan=False),
                        **definitions)


def load_registry_v3():
    registry = json.loads(REGISTRY.read_text())
    signature = registry.pop("registry_id")
    if digest(encode(registry)) != signature:
        raise ValueError("Registry content mismatch")
    registry["registry_id"] = signature
    return registry


def methods(registry, as_of):
    valid, treatments = [], set()
    for r in registry["rules"]:
        if (not r.get("valid_from") or r["valid_from"] > as_of.isoformat()
                or r.get("valid_to") and r["valid_to"] < as_of.isoformat()
                or r.get("superseded_year") and as_of.year >= r["superseded_year"]):
            continue
        scope = r["applicable_scope"]
        if isinstance(scope, str):
            scope = {k: [v] for k, v in (part.split("=") for part in scope.split(";"))}
        if any(k in scope and v not in scope[k] for k, v in (
                ("highway_grade", "expressway"), ("pavement_type", "asphalt"), ("maintenance_stage", "preventive"))):
            continue
        if r["rule_modality"] in ("required_condition", "eligibility") and "maintenance_stage" in scope:
            treatments.add(r["treatment_id"])
        valid.append(r)
    if not treatments:
        raise ValueError("no_reviewed_preventive_methods")
    return {tid: [r for r in valid if r["treatment_id"] == tid]
            for tid in sorted(treatments)}


def _test(leaf, facts):
    value = facts.get(leaf["field"])
    target = leaf.get("value")
    if ref := leaf.get("value_from"):
        other = facts.get(ref["field"])
        if other is None:
            return None
        target = other + ref["offset"]
    return None if value is None else OPS[leaf["operator"]](value, target)


@dataclass
class Decision:
    region: str
    Bel: float
    Pl: float
    U: float
    obstacles: list
    min_verification_set: list
    advisory: dict
    # Probability mass resolved by a successful measurement of each missing field.
    gains: dict
    advisory_gaps: list

    @property
    def l2_verified(self):
        layers, _ = _prior_parameters()
        return self.region in ("POS_FULL", "POS_L1") and all(layers[f] == "L3" for f in self.min_verification_set)


class Screening:
    def __init__(self, registry=None):
        self.layers, self.weights = _prior_parameters()
        reg = registry or registry_v4()
        self.schema = _schema(reg, self.layers)
        as_of = date.fromisoformat(json.loads((H2 / "manifest.json").read_text())["decision_date"])
        self.rules = methods(reg, as_of)
        self.extra = reg["qualification"]["conditions"]
        advice = next(r for r in reg["rules"] if r["id"] == HIR)
        self.pssi_limit = next(c["value"] for c in advice["conditions_ast"]["conditions"] if c["field"] == "pssi")
        for rule in reg["rules"]:
            for ast in (rule["conditions_ast"], self.extra.get(rule["id"], {})):
                for c in ast.get("conditions", []):
                    for key in (c["field"], c.get("value_from", {}).get("field")):
                        if key and key not in self.layers:
                            raise ValueError(key)

    def inputs(self, facts, mode):
        if mode not in MODES:
            raise ValueError(mode)
        data = self.schema.model_validate(facts).model_dump(exclude_none=True)
        if data.get("maintenance_stage", "preventive") != "preventive":
            raise ValueError("Expected preventive scope")
        if mode == "direct_pssi" and "pssi" in data:
            data.setdefault(STRENGTH, data["pssi"] >= self.pssi_limit)
        return data

    def screen(self, treatment, facts, mode="direct_pssi", weights="equal"):
        return self._evaluate(treatment, self.inputs(facts, mode), weights)

    def _evaluate(self, treatment, facts, weights):
        checks, obstacles, advisory = [], [], {}
        advisory_gaps = set()
        pending = False
        for r in self.rules[treatment]:
            ast, rid = r["conditions_ast"], r["id"]
            if r["rule_modality"] == "recommendation":
                for c in ast["conditions"]:
                    key = c["field"]
                    advisory[key] = _test(c, facts)
                    for f in (key, c.get("value_from", {}).get("field")):
                        if f and f not in facts:
                            advisory_gaps.add(f)
                continue
            exclude = r["rule_modality"] == "exclusion_condition"
            if ast["logic"] != ("any" if exclude else "all"):
                raise ValueError(rid)
            for leaf in ast["conditions"]:
                key, result = leaf["field"], _test(leaf, facts)
                if result is exclude:
                    obstacles.append(dict(rule_id=rid, field=key, actual=facts[key],
                                          operator=leaf["operator"], threshold=leaf["value"]))
                checks.append((key, result is not None))
            if extra := self.extra.get(rid):
                # One disjunction, one mass. Failed low-RDI branch alone cannot veto.
                alternatives = [(c, _test(c, facts)) for c in extra["conditions"]]
                if extra["logic"] != "any":
                    raise ValueError(rid)
                success = next((c for c, ok in alternatives if ok), None)
                missing = [c["field"] for c, ok in alternatives if ok is None]
                if success:
                    checks.append((success["field"], True))
                elif missing:
                    checks.append((missing[0], False))
                    pending = True
                else:
                    obstacles.append(dict(rule_id=rid, field=FILL, any_of=extra["conditions"],
                                          actual={c["field"]: facts[c["field"]] for c, _ in alternatives}))
        if obstacles:
            return Decision("NEG", 0., 0., 0., obstacles, [], advisory, {}, sorted(advisory_gaps))
        layers = self.layers
        counts = Counter(layers[k] for k, _ in checks)
        cfg = self.weights[weights]
        masses = [cfg if weights == "equal" else cfg[layers[k]] / counts[layers[k]] for k, _ in checks]
        total = fsum(masses)
        gains = defaultdict(float)
        for (k, known), w in zip(checks, masses):
            if not known:
                gains[k] += w / total
        bel = fsum(w for (_, known), w in zip(checks, masses) if known) / total
        region = ("POS_FULL" if not gains else "BND" if pending or any(layers[k] == "L1" for k in gains)
                  else "POS_L1")
        return Decision(region, bel, 1., 1.-bel, [], sorted(gains), advisory, dict(gains), sorted(advisory_gaps))


def compute_field_voi(matrix, priors):
    """Expected reduction summed over pairs. A shared field is revealed once per unit."""
    layers, _ = _prior_parameters()
    totals = defaultdict(Counter)
    for decisions in matrix:
        verified = sum(d.l2_verified for d in decisions)
        unlock = Counter()
        for d in decisions:
            if d.region == "NEG":
                continue
            for field in d.advisory_gaps:
                if layers[field] != "L1":
                    totals[field]["advisory"] += 1
            for field, gain in d.gains.items():
                if layers[field] == "L1":
                    continue
                totals[field]["pairs"] += 1
                totals[field]["pass"] += gain
                totals[field]["fail"] += d.U
                if (not d.l2_verified and all(k == field or layers[k] == "L3" for k in d.gains)
                        and (d.region != "BND" or field == FILL)):
                    unlock[field] += 1
        for field, n in unlock.items():
            totals[field]["cross"] += int(verified < 2 <= verified + n)
    rows = []
    for prior in ("optimistic", "empirical"):
        group = []
        for f, v in totals.items():
            passed, n = priors.get(f, (0, 0))
            p = 1. if prior == "optimistic" else passed/n if n else .5
            gain = p*v["pass"] + (1-p)*v["fail"]
            group.append(dict(field=f, layer=layers[f], prior=prior, pass_rate=p, observed_pass=passed,
                              observed_n=n, neutral_fallback=prior == "empirical" and not n,
                              affected_pairs=v["pairs"], advisory_gaps=v["advisory"], delta_U=gain, delta_U_per_unit=gain/len(matrix),
                              gain_ge2_units=p*v["cross"], optimistic_crossings=v["cross"]))
        for rank, row in enumerate(sorted(group, key=lambda x: (-x["gain_ge2_units"], -x["delta_U"], x["field"])), 1):
            row["rank_ge2"] = rank
        for rank, row in enumerate(sorted(group, key=lambda x: (-x["delta_U"], -x["gain_ge2_units"], x["field"])), 1):
            rows.append(dict(rank=rank, **row))
    return rows
