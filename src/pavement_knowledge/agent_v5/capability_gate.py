"""Closed set of computational operations. There is no free-form command channel."""
from math import isfinite

from . import EMPTY, ROAD
from .agentic_v5_3 import CAPABILITIES as REGIONAL_TOOLS
from .decision_loop_v1 import AUDIT, REVIEW, TRACE, TOOLS
from .workspace_manager import WorkspaceManager

# Group and permitted execution modes. A hypothetical input is a separate flag.
CAPABILITIES = {
    "search_domain_knowledge": ("A1", "live_inference"),
    "query_engineering_facts": ("A1", "archived_query"),
    "run_deontic_screening": ("A2", "archived_query", "live_inference", "counterfactual"),
    "optimize_combinatorial_voi": ("A2", "live_optimization"),
    "query_archived_forecast": ("A3", "archived_query"),
    "predict_pavement_performance": ("A3", "live_inference"),
    "compute_smaa_ranking": ("A4", "archived_query", "live_inference", "live_optimization"),
    "analyze_treatment_lcca": ("A4", "live_inference"),
    "solve_sectional_portfolio": ("A4", "live_optimization"),
    "inspect_engineering_ledger": ("A5", "archived_query"),
    "compare_portfolio_plans": ("A5", "live_inference"),
    "preview_maintenance_library": ("A4", "live_optimization"),
    AUDIT: ("A3", "live_inference"),
    REVIEW: ("A4", "live_optimization"),
    TRACE: ("A2", "live_inference"),
    **REGIONAL_TOOLS,
}


class CapabilityViolationError(ValueError):
    pass


def _number(value, field, *, zero=False, upper=None):
    if (type(value) not in (int, float) or not isfinite(value) or value < 0 or
            (not zero and value == 0) or (upper is not None and value > upper)):
        raise CapabilityViolationError(f"Invalid {field}: {value}")


class CapabilityGate:
    def __init__(self, projects_root=None):
        self.manager = WorkspaceManager(projects_root)

    def validate(self, tool_name, params):
        if tool_name not in CAPABILITIES:
            raise CapabilityViolationError(f"Operation is not advisory: {tool_name}")
        project = params.get("project_id", EMPTY)
        if {"action", "sql", "write_back", "approve", "sign_off", "dispatch", "submit", "mutate_db",
                "projects_root", "cache_path", "output_dir"} & params.keys():
            raise CapabilityViolationError("Operation or file access outside the tool contract")
        if params.get("investment_yuan") is not None:
            _number(params["investment_yuan"], "investment_yuan")
        for k in ("budget_yuan", "voi_budget_yuan", "cost_scale"):
            if k in params and (k != "voi_budget_yuan" or params[k] is not None):
                _number(params[k], k, zero=k == "voi_budget_yuan" or
                        (k == "budget_yuan" and tool_name == "optimize_combinatorial_voi"))
        for k in ("route_equity_cap", "safety_budget_cap_ratio", "bel_eff_threshold", "gamma_green"):
            if params.get(k) is not None:
                _number(params[k], k, zero=k != "route_equity_cap", upper=1)
        for k in ("discount_rate", "skid_priority_tilt", "min_length_override_m", "rapid_decay_threshold"):
            if params.get(k) is not None:
                _number(params[k], k, zero=True)
        for k in ("top_k", "limit", "char_budget", "as_of_year"):
            if params.get(k) is not None and (type(params[k]) is not int or params[k] <= 0):
                raise CapabilityViolationError(f"Expected positive integer {k}")
        if tool_name == "search_domain_knowledge":
            if project not in (EMPTY, ROAD):
                try:
                    self.manager.get_project(project)
                except (ValueError, KeyError) as exc:
                    raise CapabilityViolationError("Unknown project") from exc
            return None
        if tool_name == "query_archived_forecast" and project != ROAD:
            raise CapabilityViolationError("Forecast archive is only mounted on road_kg_default")
        meta = self.manager.get_project(project)
        if (tool_name in TOOLS or tool_name in REGIONAL_TOOLS) and meta.data_source != "project_parquet":
            raise CapabilityViolationError("自主决策仅用于已导入的地区项目。")
        if meta.completeness_tier == "empty":
            raise CapabilityViolationError("No engineering data. Use search_domain_knowledge or import a dataset.")
        selected = {}
        for key in ("route_id", "segment_id"):
            one, many = params.get(key), params.get(key+"s")
            if one is not None and many is not None:
                raise CapabilityViolationError(f"Specify either {key} or {key}s")
            ids = [one] if one is not None else many
            if ids is not None and (not isinstance(ids, (list, tuple)) or not ids or
                                    not all(isinstance(x, str) and x.strip() for x in ids)):
                raise CapabilityViolationError(f"Expected nonempty {key} list")
            selected[key] = set(ids or ())
        routes, segments = selected.values()
        if routes.difference(meta.route_ids):
            raise CapabilityViolationError("Unknown route_id for this project")
        if segments:
            index = self.manager.segment_routes(project)
            if any(s not in index or (routes and index[s] not in routes) for s in segments):
                raise CapabilityViolationError("Unknown or mismatched segment_id for this project")
        return meta
