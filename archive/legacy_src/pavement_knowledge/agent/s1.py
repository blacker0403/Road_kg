"""Scope-checked S1 reads for the released operational inventory and source review."""

from datetime import date

from httpx import RequestError

from pavement_knowledge.knowledge_v3.decision_context import ORIGIN

from .contracts import RunContext
from .tools import Rejected

CUTOFF = date(ORIGIN, 12, 31)
COMPONENTS = ("pci_standard", "rqi", "rdi", "pbi", "sri")
OBSERVED = (*COMPONENTS, "pwi", "pqi")
PAGE_SIZE = 50


def authorize(ctx: RunContext, role: str, capability: str, route: str):
    if ctx.role != role or capability not in ctx.capabilities:
        raise Rejected("permission_denied")
    if route not in ctx.allowed_routes:
        raise Rejected("outside_scope")
    if ctx.time_mode != "operational_forecast" or ctx.fact_cutoff != CUTOFF:
        # There is no verified filing-date ledger for the operational snapshot.
        raise Rejected("time_unavailable")


def _read(client, path, **params):
    try:
        response = client.post("/api/v2/" + path, json=dict(
            **params, knowledge_time_mode="operational_forecast", as_of_date=CUTOFF.isoformat(),
        ))
        if response.status_code != 200:
            raise Rejected("s1_unavailable")
        data = response.json()
    except Rejected:
        raise
    except (RequestError, OSError, ValueError):
        raise Rejected("s1_unavailable") from None
    if not isinstance(data, dict):
        raise Rejected("invalid_s1_response")
    status = data.get("status")
    if status in ("time_unavailable", "quality_blocked"):
        raise Rejected(status)
    temporal = data.get("temporal_context") or {}
    if (not isinstance(temporal, dict)
            or temporal.get("effective_as_of_date") != CUTOFF.isoformat()
            or temporal.get("annual_cutoff_year") != ORIGIN
            or temporal.get("knowledge_time_mode") != "operational_forecast"):
        raise Rejected("cutoff_mismatch")
    quality = data.get("data_quality") or {}
    if (not isinstance(quality, dict) or quality.get("status") != "not_flagged"
            or quality.get("prediction_excluded") is not False
            or quality.get("decision_evidence_excluded") is not False):
        raise Rejected("quality_blocked")
    return data


def _projection(item, route):
    """Retain only server-bound observations and limits. Forecasts are not evidence."""
    facts, limits = item["observed_facts"], item["decision_limits"]
    mode = item["input_mode"]
    fallback = mode == "pci_fallback"
    if (item["route_id"] != route or item["as_of_year"] != ORIGIN
            or item["knowledge_kind"] != "model_prediction" or item["advisory_only"] is not True
            or item["data_quality"]["status"] != "not_flagged"
            or item["data_quality"]["decision_evidence_excluded"] is not False
            or item["data_quality"]["prediction_excluded"] is not False
            or mode not in ("pci_fallback", "full_5")
            or facts["pavement_type"] != "asphalt" or not facts["source_record_id"]
            or limits["pci_trend_only"] is not fallback or limits["pqi_available"] is not (mode == "full_5")
            or limits["can_rule_out_maintenance"] is not False
            or limits["human_review_required"] is not True
            or item["normative_status"] != "not_evaluated" or item["rules"] != []
            or item["recommendation_status"] != "not_applicable"):
        raise Rejected("snapshot_guard_mismatch")
    context = item["structural_maintenance_context"]
    if any(type(context[k]) is not bool for k in (
            "has_thickness_conflict", "has_maint_conflict_le_t", "structure_effective_time_unknown")):
        raise Rejected("invalid_s1_response")
    if any(type(facts[k + "_t"]) not in (int, float, type(None)) for k in COMPONENTS):
        raise Rejected("invalid_s1_response")
    return dict(route_id=route, direction_code=item["direction_code"], lane_code=item["lane_code"],
                source_record_id=facts["source_record_id"], input_mode=mode,
                observed={k: facts[k + "_t"] for k in COMPONENTS},
                thickness_conflict=context["has_thickness_conflict"],
                maintenance_conflict=context["has_maint_conflict_le_t"],
                structure_time_unknown=context["structure_effective_time_unknown"])


def read_route(client, ctx: RunContext, route: str, grid_ids: set[str]):
    """Read a single authorized route. A missing grid member is reconciled by A1."""
    authorize(ctx, "A1", "inventory_read", route)
    units = {}
    total = None
    page = 1
    while True:
        data = _read(client, "prediction/query", route_id=route, as_of_year=ORIGIN,
                     page=page, limit=PAGE_SIZE, evaluation_limit=0)
        try:
            count = data["total"]
            if (type(count) is not int or not 0 <= count <= len(grid_ids)
                    or data["temporal_context"]["as_of_year"] != ORIGIN
                    or (total is not None and count != total)
                    or data["page"] != page or data["limit"] != PAGE_SIZE
                    or data["status"] != ("ok" if count else "no_data")
                    or len(data["items"]) != min(PAGE_SIZE, count - len(units))
                    or data["has_next"] is not (page * PAGE_SIZE < count)):
                raise Rejected("incomplete_page")
            total = count
            for item in data["items"]:
                sid = item["segment_id"]
                if sid not in grid_ids or sid in units:
                    raise Rejected("unexpected_or_duplicate_segment")
                units[sid] = _projection(item, route)
        except (KeyError, TypeError):
            raise Rejected("invalid_s1_response") from None
        if not data["has_next"]:
            return units, page
        page += 1


def read_source(client, unit, snapshot_id):
    """Require the exact source in both the structured response and delivered evidence."""
    data = _read(client, "knowledge/query", segment_id=unit["segment_id"], year=ORIGIN,
                 metric="pci", allowed_modules=[1], privacy_mode="strict_local",
                 llm_assist=False, include_pending_standards=False)
    if (data.get("status") != "ok" or data.get("snapshot_id") != snapshot_id
            or data.get("cloud_calls") != 0 or data.get("allowed_modules") != [1]
            or data.get("include_pending_standards") is not False):
        raise Rejected("knowledge_not_verified")
    locators = ("segment_id", "route_id", "direction_code", "lane_code", "start_stake_m", "end_stake_m")
    if data.get("segments") != [{k: unit[k] for k in locators}]:
        raise Rejected("source_scope_mismatch")
    matches = [row for row in data["engineering_facts"]["inspection_history"]
               if (row["segment_id"], row["evaluation_year"], row["source_record_id"])
               == (unit["segment_id"], ORIGIN, unit["source_record_id"])]
    if len(matches) != 1:
        raise Rejected("source_not_unique")
    row = matches[0]
    if (row["source_table_type"] != "PQI" or row["confidence_status"] != "verified_lane_unit"
            or any(row[k] != unit[k] for k in (*locators, "inspection_id", "source_locator",
                                              "inspection_date", "pavement_type", *OBSERVED))
            or data.get("conflicts") != []):
        raise Rejected("source_conflict")
    evidence = data["evidence"]
    cards = [c for c in evidence["cards"] if c.get("kind") == "inspection_history"
             and c.get("candidate_id") == unit["inspection_id"]
             and c.get("source_id") == unit["source_record_id"]
             and c.get("source_locator") == unit["source_locator"]
             and c.get("evaluation_year") == ORIGIN
             and all(c.get(k) == unit[k] for k in ("segment_id", "route_id", "direction_code", "lane_code"))]
    if len(cards) != 1:
        raise Rejected("required_evidence_missing")
    return dict(snapshot_id=snapshot_id, inspection_id=row["inspection_id"],
                source_record_id=row["source_record_id"], source_locator=row["source_locator"],
                dropped_card_count=len(evidence["dropped_due_to_budget"]),
                missing_information=data["missing_information"], conflicts=data["conflicts"])
