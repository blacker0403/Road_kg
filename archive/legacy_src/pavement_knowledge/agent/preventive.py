"""Two disjoint screens. Only reviewed preventive requirements can introduce a method."""

import json
from math import isfinite

from pavement_knowledge.audits.manifest_guard import sha256
from pavement_knowledge.knowledge_v3.rule_registry_v3 import REGISTRY
from pavement_knowledge.prediction_v2.decision_service import screen_forecast
from pavement_knowledge.prediction_v2.interval_rules import TypedRuleInput, load_rules, prescreen

from .inventory import ACTIVE
from .preflight import check_s1
from .s1 import COMPONENTS, ORIGIN, PAGE_SIZE, _projection, _read, authorize
from .tools import Rejected, digest


def reviewed(root, snapshot_id):
    path = root / "results/research/knowledge_v3/manifest.json"
    if sha256(root / REGISTRY) != json.loads(path.read_text())["inputs_sha256"][str(REGISTRY)]:
        raise Rejected("unbound_registry")
    registry = load_rules(root)
    if registry["snapshot_id"] != snapshot_id:
        raise Rejected("registry_snapshot_mismatch")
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
        raise Rejected("no_reviewed_preventive_methods")
    return {tid: {**registry, "rules": [r for r in valid if r["treatment_id"] == tid]}
            for tid in sorted(treatments)}


def _summary(result):
    issues = {"unknown": set(), "boundary": set(), "conflict": set()}
    failed = set()
    for rule in result["rules"]:
        fill = next((c["state"] for c in rule["checks"] if c["field"] == "rut_filled_before_sealing"), None)
        for c in rule["checks"]:
            # A failed RDI >= 90 branch alone is not a failure of (RDI >= 90 OR verified fill).
            if fill is not None and c["field"] == "rdi" and c.get("threshold") == 90:
                if fill == "true" or (c["state"] == "false" and fill != "false"):
                    continue
            if c["field"] == "rut_filled_before_sealing" and any(
                    x["field"] == "rdi" and x.get("threshold") == 90 and x["state"] == "true"
                    for x in rule["checks"]):
                continue
            if c["state"] in issues:
                issues[c["state"]].add(c["field"])
            if rule["verdict"] == "certain_trigger" and c["state"] == (
                    "true" if rule["modality"] == "exclusion_condition" else "false"):
                failed.add(c["field"])
    return dict(status=result["normative_status"], gaps=sorted(issues["unknown"]), obstacles=sorted(failed),
                boundaries=sorted(issues["boundary"]), conflicts=sorted(issues["conflict"]))


def observed_screen(need, scoped):
    """Do not use forecast bands, planned work or imputed field values in this input."""
    if need["knowledge_kind"] != "observed_comparison":
        raise Rejected("expected_observations")
    obs = need["observed"]
    facts = dict(highway_grade="expressway", pavement_type="asphalt", maintenance_stage="preventive",
                 **{k: obs[k] for k in COMPONENTS})
    data = TypedRuleInput(observed_facts=facts)
    matrix = {}
    for tid, registry in scoped.items():
        result = prescreen(data, registry, tid)
        entry = _summary(result)
        if (entry["status"] == "insufficient_data" and "rut_filled_before_sealing" in entry["gaps"]
                and obs["rdi"] is not None and 60 <= obs["rdi"] < 90):
            entry["precondition"] = "verify_rut_fill_before_sealing"
        matrix[tid] = entry
    return matrix


def forecast_item(item, unit, registry, treatments):
    route = unit["route_id"]
    verified = _projection(item, route)
    if (unit["status"] not in ACTIVE or item["segment_id"] != unit["segment_id"]
            or verified["input_mode"] != unit["status"] or item["target_year"] != ORIGIN + 1
            or item["structural_maintenance_context"]["maintenance_stage"] != "preventive"
            or any(verified[k] != unit[k] for k in ("source_record_id", "direction_code", "lane_code",
                    "maintenance_conflict", "thickness_conflict", "structure_time_unknown"))
            or verified["observed"] != {k: unit[k] for k in COMPONENTS}):
        raise Rejected("forecast_binding_mismatch")
    model = item["model_predictions"]
    fallback = unit["status"] == "pci_fallback"
    keys = ("pci_standard",) if fallback else COMPONENTS
    bands = {}
    for k in keys:
        b = model[k]
        names = ("point",) if fallback else ("joint_lo", "point", "joint_hi")
        values = [b.get(n) for n in names]
        if (not all(type(v) in (int, float) and isfinite(v) and 0 <= v <= 100 for v in values)
                or sorted(values) != values):
            raise Rejected("invalid_forecast_interval")
        bands[k] = dict(zip(names, values))
    if fallback and (any(model.get(k) is not None for k in (*COMPONENTS[1:], "pqi"))
                     or model.get("pqi_risk_status") != "unavailable_pci_only"):
        raise Rejected("fallback_leak")
    return dict(knowledge_kind="model_prediction", target_year=item["target_year"], model=item["model"],
                source_record_id=unit["source_record_id"], basis="pci_trend_only" if fallback else "joint_5",
                bands=bands, methods={} if fallback else {
                    tid: _summary(screen_forecast(item, registry, tid)) for tid in treatments})


def forecast(client, ctx, units, registry, treatments):
    """Consume authorized S1 pages, then call the same S1 joint-band evaluator in process."""
    check_s1(client)
    results, samples, pages = {}, set(), 0
    for route in ctx.allowed_routes:
        authorize(ctx, "A2", "prescreen_preventive", route)
        wanted = {u["segment_id"]: u for u in units if u["route_id"] == route and u["status"] in ACTIVE}
        total = len(wanted)
        for start in range(0, total, PAGE_SIZE):
            page = start // PAGE_SIZE + 1
            data = _read(client, "prediction/query", route_id=route, as_of_year=ORIGIN, page=page,
                         limit=PAGE_SIZE, evaluation_limit=0, maintenance_stage="preventive")
            pages += 1
            if (data["status"] != "ok" or data["total"] != total or data["page"] != page
                    or data["limit"] != PAGE_SIZE or data["has_next"] is not (start + PAGE_SIZE < total)
                    or len(data["items"]) != min(total - start, PAGE_SIZE)):
                raise Rejected("incomplete_forecast_page")
            for item in data["items"]:
                sid = item["segment_id"]
                if sid not in wanted:
                    raise Rejected("unexpected_forecast")
                results[sid] = forecast_item(item, wanted.pop(sid), registry, treatments)
                # Cross-check one full unit per route/method and one fallback per route against REST.
                fallback = item["input_mode"] == "pci_fallback"
                for tid in (list(treatments)[:1] if fallback else treatments):
                    key = (route, item["input_mode"], tid)
                    if key in samples:
                        continue
                    remote = _read(client, "normative/prescreen", segment_id=sid, treatment_id=tid,
                                   as_of_year=ORIGIN, maintenance_stage="preventive")
                    local = screen_forecast(item, registry, tid)
                    if (remote["status"] != "ok" or remote["segment_id"] != sid or remote["treatment_id"] != tid
                            or remote["input_mode"] != item["input_mode"]
                            or digest({k: remote[k] for k in local}) != digest(local)):
                        raise Rejected("prescreen_api_mismatch")
                    samples.add(key)
        if wanted:
            raise Rejected("incomplete_forecast")
    return dict(units=results, pages=pages, api_checks=len(samples))
