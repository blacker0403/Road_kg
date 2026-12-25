"""Exp-K1+. Keep the reviewed V4.1 matrix, adding project checks to the same mass model."""
from collections import Counter, defaultdict
from copy import copy, deepcopy
from dataclasses import dataclass, fields, replace
from random import Random
from statistics import fmean
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from pavement_knowledge.knowledge_v4_1.deontic_screening import Decision, L2_RESERVE, Screening
from pavement_knowledge.knowledge_v4_1.network_adapter import observation_schema, observations

from . import KNOWLEDGE_KIND, ROOT, load_config
from .verbatim_audit_v4_2 import audit_v4_2

BRIDGE_TUNNEL = "JTG 5142-2019 §12.1.4"
WATERPROOF = "JTG 5142-2019 §12.2.2(3)"
INTERFACE = "JTG 5142-2019 §12.4.2(3)"
WARM_MIX = "JTG 5142-2019 §12.4.5"
RIGID = "JTG 5142-2019 §13.0.5"
CORING = "JTG 5421-2018 §A.2.7"
FUNCTIONAL = "JTG 5421-2018 表5.6.2"
FUNCTIONAL_SCOPE = "JTG 5421-2018 §5.6.2"
PRETREAT = "JTG 5421-2018 §5.5.3"
REHAB = "JTG 5421-2018 §5.6.3"
HEAVY = "JTG 5421-2018 表5.5.2-2"
TRAFFIC = "JTG 5421-2018 §4.2.3"
FRESH = "JTG 5421-2018 §4.3.1"
OVERLAPS = {"has_bridge_overlap": "bridge", "has_tunnel_overlap": "tunnel"}


class _Context(BaseModel):
    """Descriptive data have no path into the predicate evaluator."""
    model_config = ConfigDict(strict=True, allow_inf_nan=False, extra="forbid")
    knowledge_kind: Literal["research_prior_or_scenario"] = KNOWLEDGE_KIND
    has_thickness_conflict: bool = False
    base_category: str | None = None
    surface_thickness_cm: float | None = Field(default=None, ge=0)
    traffic_load_class_interval: tuple[str, str] | None = None
    hist_pssi_value: float | None = Field(default=None, ge=0, le=100)


_TRIGGERS = ("has_alligator_crack", "has_non_patch_distress", *OVERLAPS)
_CHECKS = ("tunnel_clearance_verified", "dual_point_coring_completed", "existing_distress_repaired")
_EXTENSION_FIELDS = {*_TRIGGERS, *_CHECKS, *_Context.model_fields, "structure_category", "screening_context"}


def legacy_facts(raw):
    """Compare against exactly the original H2 evidence, without v4.2 scope or context."""
    return {k: v for k, v in raw.items() if k not in _EXTENSION_FIELDS}


@dataclass(frozen=True, slots=True)
class MechanismDecision(Decision):
    gates: tuple[dict, ...]
    advisories: tuple[dict, ...]
    has_thickness_conflict: bool

    @property
    def clause_ids(self):
        return tuple(dict.fromkeys(r["clause_id"] for r in (*self.gates, *self.advisories)))


_DECISION_KEYS = tuple(f.name for f in fields(Decision))


def _gate(field, clause, when, package):
    leaf = dict(field=field, operator="=", value=True, when=when, deontic_level="mandatory_hard")
    if clause == FUNCTIONAL or field == "elevation_constrained":
        leaf.update(deontic_level="advisory_soft", l2_core_required=True)
        if field == "elevation_constrained":
            leaf.update(operator="in", value=[True, False])
    elif clause == PRETREAT:
        leaf.update(deontic_level="conditional_pretreatment", pretreatment_code="REPAIR_EXISTING_DISTRESS",
                    resolved_by="existing_distress_repaired")
    return dict(id=clause, package_id=package, conditions_ast=dict(logic="all", conditions=[leaf]),
                rule_modality="applicability_condition")


class MechanismScreening:
    """Compile extension predicates into a private copy of the audited evaluator.

    §A.2.7 requires investigation. Table 5.6.2 supplies the functional-repair
    profile used to screen surface-only proposals, not a new statutory ban.
    """
    def __init__(self, config=None, *, root=ROOT):
        audit = audit_v4_2(root=root)
        required = {BRIDGE_TUNNEL, WATERPROOF, INTERFACE, WARM_MIX, RIGID, CORING,
                    FUNCTIONAL, FUNCTIONAL_SCOPE, PRETREAT, REHAB, HEAVY, TRAFFIC, FRESH}
        if not audit["passed"] or audit["mismatches"] or not required <= audit["anchors"].keys():
            raise ValueError(f"Unverified JTG extensions: {audit['failed']}")
        self.anchors = audit["anchors"]
        groups = (config or load_config())["treatment_groups"]
        seals, overlays, mill = (set(groups[k]) for k in
                                 ("surface_seals", "functional_overlays", "mill_replacement"))
        self.base = Screening(root=root)
        engine = self._engine = copy(self.base)
        cfg = engine.config = deepcopy(self.base.config)
        # V4.1 declares the bridge field at L3 but has no active predicate for it.
        cfg["layers"]["L3"].remove("bridge_load_check_passed")
        cfg["layers"]["L2"].extend(["bridge_load_check_passed", *_CHECKS])
        cfg["layers"]["L1"].extend(_TRIGGERS)
        cfg["boolean_fields"].extend([*_TRIGGERS, *_CHECKS])
        engine.layers = {k: layer for layer, names in cfg["layers"].items() for k in names}
        engine.schema = observation_schema(cfg)
        self._evaluators = {}
        engine.rules = {t: list(rules) for t, rules in self.base.rules.items()}
        engine.catalog = cfg["treatment_catalog"]
        self.rehab = defaultdict(list)
        for r in deepcopy(self.base.rehab_rules):
            tid, scope = r["treatment_id"], r["applicable_scope"]
            # Preserve the V4.1 review gaps in the stratified output. Observing
            # an advisory field resolves uncertainty even when it disagrees.
            for leaf in r["conditions_ast"]["conditions"]:
                if leaf["deontic_level"] == "advisory_soft" and engine.layers[leaf["field"]] == "L2":
                    leaf["l2_core_required"] = True
            self.rehab[tid].append(r)
            engine.rules.setdefault(tid, []).append(r)
            engine.catalog.setdefault(tid, dict(pavement_type=scope["pavement_type"][0],
                                                grades=scope["highway_grade"]))
        self.extensions = {}
        for tid, rules in engine.rules.items():
            self._evaluators[tid] = engine
            additions = self.extensions[tid] = []
            if engine.catalog[tid]["pavement_type"] != "asphalt":
                continue
            if tid in seals | overlays:
                additions.append(_gate("bridge_load_check_passed", BRIDGE_TUNNEL,
                                       {"has_bridge_overlap": True}, "PKG_BRIDGE_LOAD"))
            if tid in overlays | mill:
                additions.append(_gate("tunnel_clearance_verified", BRIDGE_TUNNEL,
                                       {"has_tunnel_overlap": True}, "PKG_TUNNEL_CLEARANCE"))
                # Both height states are possible. Record the constraint independently
                # of the clearance calculation, without treating True as a prohibition.
                if not any(c["field"] == "elevation_constrained" for rule in rules
                           for c in rule["conditions_ast"]["conditions"]):
                    additions.append(_gate("elevation_constrained", BRIDGE_TUNNEL,
                                           {"has_tunnel_overlap": True}, "PKG_TUNNEL_CLEARANCE"))
            crack = {"has_alligator_crack": True}
            additions.append(_gate("dual_point_coring_completed", CORING, crack, "PKG_CORING"))
            if tid not in self.rehab:
                additions.extend([_gate("base_intact", FUNCTIONAL, crack, "PKG_CORING"),
                                  _gate("structural_strength_adequate", FUNCTIONAL, crack, "PKG_FWD"),
                                  _gate("has_non_patch_distress", PRETREAT, {"has_non_patch_distress": True}, None)])
            hard = {c["field"] for r in rules for c in r["conditions_ast"]["conditions"]
                    if c["deontic_level"] == "mandatory_hard" and not c.get("when")}
            triggers = {"structure_category"}
            for rule in additions:
                leaf = rule["conditions_ast"]["conditions"][0]
                triggers.update(leaf["when"])
                meta = self._metadata(rule["id"])
                if leaf["field"] == "elevation_constrained":
                    meta.update(authority_tier=KNOWLEDGE_KIND, rule_scope="tunnel_height_context_only")
                if leaf["deontic_level"] != "advisory_soft" and (
                        meta["authority_tier"] != "mandatory_normative_rule"
                        or rule["id"] not in {BRIDGE_TUNNEL, CORING, PRETREAT}):
                    raise ValueError(f"Unsupported mandatory extension: {rule['id']}")
                rule.update(meta, applicable_scope={"highway_grade": cfg["domains"]["highway_grade"]})
                # Retain the additional citation without double-counting inherited strength checks.
                if leaf["field"] not in hard:
                    rules.append(rule)
            # V4.1 shares L1 matrix fields by grade. Add only this treatment's triggers.
            view = self._evaluators[tid] = copy(engine)
            view.screen_fields = {k: names | triggers for k, names in self.base.screen_fields.items()}

    def _metadata(self, clause):
        return {k: self.anchors[clause][k] for k in ("source_locator", "review_status", "authority_tier", "rule_scope")}

    def _facts(self, raw):
        context = dict(raw.get("screening_context", {}))
        context.update({k: raw[k] for k in _Context.model_fields if raw.get(k) is not None})
        extra = _Context.model_validate(context)
        raw = {k: v for k, v in raw.items() if k not in _Context.model_fields and k != "screening_context"}
        facts = observations(raw, self._engine.schema, self._engine.config)
        # False records an unfinished investigation, never an adverse core result.
        if facts.get("dual_point_coring_completed") is False:
            del facts["dual_point_coring_completed"]
        if facts.get("has_alligator_crack"):
            if facts.get("has_non_patch_distress") is False:
                raise ValueError("Alligator cracking contradicts has_non_patch_distress=False")
            facts["has_non_patch_distress"] = True
        for key, category in OVERLAPS.items():
            if facts.get("structure_category") == category:
                if facts.get(key) is False:
                    raise ValueError(f"Dominant {category} contradicts {key}=False")
                facts[key] = True
        return facts, extra

    def _unit(self, unit):
        return self._facts(unit.facts)

    def _evaluate(self, tid, facts, weights, lambda_adv):
        d = self._evaluators[tid]._evaluate(tid, facts, weights, lambda_adv)
        # Keep the repair obligation visible even when an observed reference
        # deviation takes priority in the displayed boundary classification.
        if d.region == "POS_PRETREAT" and any(a["rule_id"] == FUNCTIONAL for a in d.advisory_deviations):
            d = replace(d, region="BND_ADVISORY")
        return d

    def _decision(self, tid, facts, ctx, weights=None, lambda_adv=None):
        d = self._evaluate(tid, facts, weights, lambda_adv)
        gates, notes = [], []
        for rule in self.extensions[tid]:
            leaf = rule["conditions_ast"]["conditions"][0]
            if not leaf["when"].items() <= facts.items():
                continue
            field = leaf["field"]
            status = ("pending" if field not in facts else "passed" if facts[field] else "failed")
            if field == "elevation_constrained" and field in facts:
                status = "observed"
            if leaf.get("resolved_by"):
                status = "resolved" if facts.get(leaf["resolved_by"]) else "required"
            if status == "failed" and leaf["deontic_level"] == "advisory_soft":
                status = "advisory_deviation"
            gates.append(dict(clause_id=rule["id"], source_locator=rule["source_locator"],
                              field=field, status=status, deontic_level=leaf["deontic_level"],
                              review_status=rule["review_status"], authority_tier=rule["authority_tier"],
                              rule_scope=rule["rule_scope"], l2_core_required=leaf.get("l2_core_required", False),
                              package_id=rule["package_id"],
                              basis="research_L2_profile" if rule["id"] == FUNCTIONAL or
                              field == "elevation_constrained" else "clause"))
            if rule["id"] == BRIDGE_TUNNEL:
                category = OVERLAPS[next(iter(leaf["when"]))]
                gates[-1]["overlap_mode"] = "dominant" if facts.get("structure_category") == category else "partial"

        def note(clause, topic, **details):
            level = "design_requirement" if clause in {TRAFFIC, FRESH, REHAB} else "advisory_soft"
            notes.append(dict(clause_id=clause, topic=topic, deontic_level=level, **self._metadata(clause), **details))

        if facts.get("has_bridge_overlap"):
            note(WATERPROOF, "concrete_deck_bond_waterproofing_if_milled")
        if facts.get("has_tunnel_overlap"):
            note(WARM_MIX, "flame_retardant_or_warm_mix")
            note(INTERFACE, "interface_if_milled", elevation_constrained=facts.get("elevation_constrained"))
        if facts.get("has_alligator_crack") and tid not in self.rehab:
            note(FUNCTIONAL_SCOPE, "reference_table_for_surface_only_L2_profile")
        if ctx.base_category in ("rigid_base", "cement_pavement_slab"):
            h = ctx.surface_thickness_cm
            note(RIGID, "confirm_direct_overlay_on_old_concrete", surface_thickness_cm=h,
                 thickness_band="unverified" if h is None or ctx.has_thickness_conflict else
                 "at_most_12_cm" if h <= 12 else "over_12_cm")
        if tid not in self.rehab and ctx.traffic_load_class_interval and (
                ctx.traffic_load_class_interval[1] in {"heavy", "very_heavy", "extremely_heavy"}):
            note(HEAVY, "check_recommendation_if_heavy", load_interval=ctx.traffic_load_class_interval,
                 knowledge_kind=KNOWLEDGE_KIND)
            note(TRAFFIC, "verify_traffic_history_and_axle_survey")
        if ctx.hist_pssi_value is not None:
            note(FRESH, "historical_pssi_is_not_current_verification")
        if tid in self.rehab:
            note(REHAB, "investigate_cause_extent_depth_before_repair")
        return MechanismDecision(*(getattr(d, k) for k in _DECISION_KEYS), tuple(gates), tuple(notes),
                                 ctx.has_thickness_conflict)

    def screen(self, treatment_id, facts, weights=None, lambda_adv=None):
        return self._decision(treatment_id, *self._facts(facts), weights, lambda_adv)

    def screen_unit(self, unit, weights=None, lambda_adv=None):
        facts, ctx = self._unit(unit)
        return [self._decision(tid, facts, ctx, weights, lambda_adv)
                for tid in self.base.treatments_for(unit.pavement_type)]

    def rehab_review(self, unit):
        facts, ctx = self._unit(unit)
        return [self._decision(t, facts, ctx) for t, rules in self.rehab.items()
                if any(unit.highway_grade in r["applicable_scope"]["highway_grade"] and
                       unit.pavement_type in r["applicable_scope"]["pavement_type"] for r in rules)]


def sensitivity_grid(units, engine=None):
    engine = engine or MechanismScreening()
    candidates = [u for u in units if u.candidate]
    rows = []
    for scheme in engine.base.config["weights"]:
        all_pairs = [d for u in candidates for d in engine.screen_unit(u, weights=scheme)]
        active = [d for d in all_pairs if d.region in {"BND_ADVISORY", "POS_PRETREAT"}]
        for subset, group in (("all", all_pairs), ("active_discount", active)):
            for lam in engine.base.config["advisory_discount_lambda"]["grid"]:
                row = dict(subset=subset, pairs=len(group), weights=scheme, lambda_adv=lam)
                if group:
                    row.update(mean_Bel_hard=fmean(d.Bel_hard for d in group),
                               mean_U_hard=fmean(d.U_hard for d in group),
                               mean_Bel_eff=fmean(d.Bel_hard * (1-lam*(1-d.S_adv)) for d in group))
                rows.append(row)
    return rows


def run_exp_k1_plus(units, engine=None):
    """Paired treatment states. A PCI-only rehab case had no V4.1 rule review."""
    engine = engine or MechanismScreening()
    preventive, rehab, candidates = [], [], []
    for unit in units:
        if not unit.candidate and unit.maintenance_triage != "rehab_review_queue":
            continue
        if unit.candidate:
            candidates.append(unit)
            raw = legacy_facts(unit.facts)
            before = {d.treatment_id: d for d in
                      (engine.base.screen(t, raw) for t in engine.base.treatments_for(unit.pavement_type))}
            after = engine.screen_unit(unit)
        else:
            before = defaultdict(list)
            if unit.input_mode == "full_5":
                for row in engine.base.rehab_review(replace(unit, facts=legacy_facts(unit.facts))):
                    before[row["treatment_id"]].append(row["status"])
            after = engine.rehab_review(unit)
        for d in after:
            tid = d.treatment_id
            rules = engine.base.rules[tid] if unit.candidate else engine.rehab[tid]
            # Keep the scope citation even for methods excluded by road grade.
            inherited = tuple(dict.fromkeys(f"{r['standard_version']} {r['source_clause_number']}" for r in rules))
            record = dict(segment_id=unit.segment_id, treatment_id=tid, input_mode=unit.input_mode,
                          v42=d.region, l2_after=d.l2_verified, missing_after=d.l2_missing,
                          clause_ids=inherited + d.clause_ids, gates=d.gates)
            if unit.candidate:
                old = before[tid]
                record.update(v41=old.region, l2_before=old.l2_verified, missing_before=old.l2_missing,
                              delta_Bel_hard=d.Bel_hard-old.Bel_hard)
                preventive.append(record)
            else:
                status = next((s for s in ("NEG", "BND_ADVISORY", "pending_verification", "passed")
                               if s in before[tid]), "not_screened_pci_fallback")
                rehab.append(dict(record, v41=status))
    summary = {}
    for key, group in (("preventive", preventive), ("rehab", rehab)):
        triggered, pending = Counter(), Counter()
        for row in group:
            triggered.update(sorted({g["field"] for g in row["gates"]}))
            if row["v42"] != "NEG":
                pending.update({g["field"] for g in row["gates"]
                                if g["status"] == "pending" and g["field"] in row["missing_after"]})
        summary[key] = dict(units=len({r["segment_id"] for r in group}), pairs=len(group),
                            transitions=dict(Counter(f"{r['v41']} -> {r['v42']}" for r in group)),
                            l2_after=sum(r["l2_after"] for r in group),
                            triggered_pairs=dict(triggered), active_pending_pairs={f: pending[f] for f in triggered})
    summary["preventive"].update(l2_before=sum(r["l2_before"] for r in preventive),
                                changed_missing=sum(r["missing_after"] != r["missing_before"] for r in preventive))
    return dict(preventive=preventive, rehab=rehab, summary=summary, sensitivity=sensitivity_grid(candidates, engine))


def verify_evidential_axioms(units, engine=None, *, synthetic_trials=256, seed=42):
    """Hold applicability fixed; compare each observed pair to its masked counterpart.

    A1 compares consistent evidence. A2 takes precedence once a known conflict
    exists. A3 permits only observed scope conflicts in the masked evaluation.
    """
    engine = engine or MechanismScreening()
    rng = Random(seed)
    counts, failures = Counter(), Counter({k: 0 for k in ("A1", "A2", "A3", "A4")})
    scope = {"highway_grade", "pavement_type", "maintenance_stage", "structure_category",
             "treatment_application_mode", *_TRIGGERS}
    masked = {}

    def check(tid, facts, source, weights):
        counts[source] += 1
        known = {k: v for k, v in facts.items() if k in scope or
                 (source == "synthetic_pairs" and rng.random() < .5)}
        key = (tid, tuple(sorted(known.items())), weights)
        if key not in masked:
            masked[key] = engine._evaluate(tid, known, weights, None)
        prior = masked[key]
        d = engine._evaluate(tid, facts, weights, None)
        if not d.obstacles:
            counts["A1"] += 1
            failures["A1"] += int(prior.Bel_hard > d.Bel_hard + 1e-12 or prior.U_hard + 1e-12 < d.U_hard)
        for state, obs in ((prior, known), (d, facts)):
            counts["A3"] += 1
            failures["A3"] += int(any(o["field"] not in obs for o in state.obstacles) or
                                  (not state.obstacles and (state.region == "NEG" or state.Pl_hard != 1)))
            if state.obstacles:
                counts["A2"] += 1
                failures["A2"] += int(state.region != "NEG" or (state.Bel, state.Pl, state.Bel_eff) != (0, 0, 0))
            elif state.l2_missing or any(engine._engine.layers[f] in {"L1", "L2"}
                                         for missing, _ in state.hard_terms for f in missing):
                counts["A4"] += 1
                failures["A4"] += int(state.Bel_hard > 1-L2_RESERVE+1e-12 or state.U_hard < L2_RESERVE-1e-12
                                      or state.l2_verified)

    for unit in units:
        facts, _ = engine._unit(unit)
        for tid in engine.base.treatments_for(unit.pavement_type):
            check(tid, facts, "operational_pairs", None)
        if unit.maintenance_triage == "rehab_review_queue":
            for tid in engine.rehab:
                check(tid, facts, "rehab_pairs", None)
    for _ in range(synthetic_trials):
        raw = dict(pavement_type="asphalt", highway_grade="expressway",
                   structure_category=rng.choice(["subgrade", "bridge", "tunnel"]),
                   has_alligator_crack=rng.choice([True, False]))
        for key in ("bridge_load_check_passed", "tunnel_clearance_verified", "base_intact",
                    "dual_point_coring_completed", "structural_strength_adequate"):
            raw[key] = rng.choice([True, False, None])
        for key in ("pci", "rqi", "rdi", "pssi", "sri"):
            raw[key] = rng.choice([None, rng.uniform(70, 100), 96.])
        check(rng.choice(engine.base.treatments_for("asphalt")), engine._facts(raw)[0],
              "synthetic_pairs", rng.choice(list(engine.base.config["weights"])))
    return dict(passed=not any(failures.values()), violations=dict(failures), checks=dict(counts),
                seed=seed, operational_pairs=counts["operational_pairs"], rehab_pairs=counts["rehab_pairs"],
                synthetic_pairs=counts["synthetic_pairs"])
