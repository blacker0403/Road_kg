"""Weighted simple support over required checks, with exclusion dominance and shared-field VoI."""
from collections import Counter, defaultdict
from dataclasses import dataclass
from datetime import date
import json
from math import fsum
from typing import Literal

import duckdb
from pydantic import ConfigDict, Field, create_model

from pavement_knowledge.agent.preventive import methods
from pavement_knowledge.audits.manifest_guard import sha256
from pavement_knowledge.knowledge_v3 import read_yaml
from pavement_knowledge.knowledge_v3.experiments import DB
from pavement_knowledge.knowledge_v3.rule_registry_v3 import load_registry_v3
from pavement_knowledge.reasoning.rule_engine import OPS
from . import H2, ROOT, RULES
from .verbatim_audit import HIR

CONFIG = read_yaml(ROOT / "configs/knowledge_v4/rule_layers.yaml")
LAYER = {field: level for level, names in CONFIG["layers"].items() for field in names}
MODES = ("direct_pssi", "strict_deflection_pending")
STRENGTH = "structural_strength_adequate"
CRACK = "untreated_severe_crack_or_pothole"
FILL = "rut_filled_before_sealing"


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


def _schema(reg):
    specs = reg["fields"].copy()
    for k, v in reg["qualification"]["fields"].items():
        specs[k] = specs.get(k, {}) | v
    definitions = {}
    for key in LAYER:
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


@dataclass(frozen=True)
class Unit:
    segment_id: str
    source_record_id: str
    detail_id: str
    candidate: bool
    facts: dict
    distress: tuple
    diagnoses: tuple


def operational_units():
    manifest = json.loads((H2 / "manifest.json").read_text())
    path = H2 / "assessments.jsonl"
    if sha256(path) != manifest["files"][path.name]:
        raise ValueError("H2 assessments changed")
    with duckdb.connect(str(DB), read_only=True) as db:
        measured = dict(db.execute("""SELECT source_record_id, (inspection_id, paired_pqi_inspection_id, pssi)
            FROM inspections WHERE source_table_type='PQI' AND evaluation_year=? AND pavement_type='asphalt'""",
            [date.fromisoformat(manifest["fact_cutoff"]).year]).fetchall())
    units = []
    with path.open() as stream:
        for row in map(json.loads, stream):
            if row["status"] not in ("full_5", "pci_fallback"):
                continue
            need, detail = row["need"], row["detail"]
            sid, rid = row["segment_id"], row["source_record_id"]
            pqi, pci, pssi = measured[rid]
            if ((pqi, pci) != (detail["pqi_id"], detail["inspection_id"])
                    or need["knowledge_kind"] != "observed_comparison"):
                raise ValueError(sid)
            obs = need["observed"]
            facts = dict(highway_grade="expressway", pavement_type="asphalt", pci=obs["pci_standard"],
                         rqi=obs["rqi"], rdi=obs["rdi"], sri=obs["sri"], pssi=pssi)
            items = tuple({k: x[k] for k in ("distress_record_id", "distress_code", "severity", "measured_value", "unit")}
                          for x in detail["items"] if not x["is_patch_trace"] and x["measured_value"] is not None)
            severe = any(x["measured_value"] > 0 and (x["distress_code"] == "ASPHALT_POTHOLE" or
                         (x["distress_code"].endswith("_CRACK") and x["severity"] == "heavy")) for x in items)
            # A positive observation does not establish the absence of subsequent pretreatment.
            if not severe and detail["distress_observation_status"] in (
                    "inspected_no_distress", "inspected_only_patch_trace", "inspected_with_distress"):
                facts[CRACK] = False
            units.append(Unit(sid, rid, detail["source_record_id"], "preventive_review" in need["actions"],
                              facts, items, tuple(need["diagnosis_keys"])))
    if len(units) != len({u.segment_id for u in units}) or len(units) != manifest["audit"]["operational"]:
        raise ValueError("H2 operational coverage")
    return units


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
        return self.region in ("POS_FULL", "POS_L1") and all(LAYER[f] == "L3" for f in self.min_verification_set)


class Screening:
    def __init__(self, registry=None):
        reg = registry or registry_v4()
        self.schema = _schema(reg)
        as_of = date.fromisoformat(json.loads((H2 / "manifest.json").read_text())["decision_date"])
        self.rules = {k: v["rules"] for k, v in methods(reg, as_of).items()}
        self.extra = reg["qualification"]["conditions"]
        advice = next(r for r in reg["rules"] if r["id"] == HIR)
        self.pssi_limit = next(c["value"] for c in advice["conditions_ast"]["conditions"] if c["field"] == "pssi")
        for rule in reg["rules"]:
            for ast in (rule["conditions_ast"], self.extra.get(rule["id"], {})):
                for c in ast.get("conditions", []):
                    for key in (c["field"], c.get("value_from", {}).get("field")):
                        if key and key not in LAYER:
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
        counts = Counter(LAYER[k] for k, _ in checks)
        cfg = CONFIG["weights"][weights]
        masses = [cfg if weights == "equal" else cfg[LAYER[k]] / counts[LAYER[k]] for k, _ in checks]
        total = fsum(masses)
        gains = defaultdict(float)
        for (k, known), w in zip(checks, masses):
            if not known:
                gains[k] += w / total
        bel = fsum(w for (_, known), w in zip(checks, masses) if known) / total
        region = ("POS_FULL" if not gains else "BND" if pending or any(LAYER[k] == "L1" for k in gains)
                  else "POS_L1")
        return Decision(region, bel, 1., 1.-bel, [], sorted(gains), advisory, dict(gains), sorted(advisory_gaps))


def compute_field_voi(matrix, priors):
    """Expected reduction summed over pairs. A shared field is revealed once per unit."""
    totals = defaultdict(Counter)
    for decisions in matrix:
        verified = sum(d.l2_verified for d in decisions)
        unlock = Counter()
        for d in decisions:
            if d.region == "NEG":
                continue
            for field in d.advisory_gaps:
                if LAYER[field] != "L1":
                    totals[field]["advisory"] += 1
            for field, gain in d.gains.items():
                if LAYER[field] == "L1":
                    continue
                totals[field]["pairs"] += 1
                totals[field]["pass"] += gain
                totals[field]["fail"] += d.U
                if (not d.l2_verified and all(k == field or LAYER[k] == "L3" for k in d.gains)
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
            group.append(dict(field=f, layer=LAYER[f], prior=prior, pass_rate=p, observed_pass=passed,
                              observed_n=n, neutral_fallback=prior == "empirical" and not n,
                              affected_pairs=v["pairs"], advisory_gaps=v["advisory"], delta_U=gain, delta_U_per_unit=gain/len(matrix),
                              gain_ge2_units=p*v["cross"], optimistic_crossings=v["cross"]))
        for rank, row in enumerate(sorted(group, key=lambda x: (-x["gain_ge2_units"], -x["delta_U"], x["field"])), 1):
            row["rank_ge2"] = rank
        for rank, row in enumerate(sorted(group, key=lambda x: (-x["delta_U"], -x["gain_ge2_units"], x["field"])), 1):
            rows.append(dict(rank=rank, **row))
    return rows


def empirical_priors(units, engine):
    """One sample per unit, pooled across the operational network (no alternative duplication)."""
    pssi = [u.facts["pssi"] for u in units if u.facts["pssi"] is not None]
    cracks = [u.facts[CRACK] for u in units if u.facts.get(CRACK) is not None]
    return {STRENGTH: (sum(x >= engine.pssi_limit for x in pssi), len(pssi)),
            CRACK: (cracks.count(False), len(cracks))}


def walkthrough(units, engine):
    """Purposeful, reproducible selection. Reveal only scenarios, keeping the baseline immutable."""
    trials = {
        STRENGTH: ("T 0953-2008 落锤式弯沉仪测试弯沉方法", 90, True, "假设弯沉检测后工程复核通过"),
        CRACK: ("T 0974-2019 路面表观损坏测试方法", 147, False, "假设复测并核对处治记录，已无未处治重裂或坑槽"),
        "untreated_heavy_deformation": ("T 0973-2019 沥青路面车辙测试方法", 141, False,
                                        "假设车辙复测并补充其他变形及预处理核查通过"),
        "rut_depth_mm": ("T 0973-2019 沥青路面车辙测试方法", 141, 12., "假设最大车辙深度为12 mm"),
    }
    cases = []
    for profile, observed, target in [
        ("skid", False, "TRT_MICRO_SURFACING"), ("ASPHALT_TRANS_CRACK", False, "TRT_NOVACHIP"),
        ("ASPHALT_POTHOLE", False, "TRT_NOVACHIP"), ("ASPHALT_ALLIGATOR_CRACK", False, "TRT_OGFC_10"),
        ("ride", True, "TRT_HIGH_TOUGHNESS_ULTRA_THIN")
    ]:
        unit = next(u for u in units if u.candidate and u.diagnoses == (profile,)
                    and (u.facts["pssi"] is not None) == observed
                    and engine.screen(target, u.facts).region == "POS_L1")
        facts = unit.facts.copy()
        result = engine.screen(target, facts)
        def state():
            return dict(Bel=result.Bel, Pl=result.Pl, U=result.U, region=result.region,
                        remaining=result.min_verification_set)
        baseline, steps = state(), []
        for key, (method, page, value, note) in trials.items():
            if key in result.gains:
                facts[key] = value
                before = result.U
                result = engine.screen(target, facts)
                steps.append(dict(knowledge_kind="counterfactual", field=key, assumed=value, method=method,
                                  pdf_page=page, assumption=note, delta_U=before-result.U, **state()))
        cases.append(dict(segment_id=unit.segment_id, source_record_id=unit.source_record_id, detail_id=unit.detail_id,
                          profile=profile, treatment_id=target, observed=unit.facts, distress=unit.distress,
                          baseline=baseline, steps=steps))
    return cases
