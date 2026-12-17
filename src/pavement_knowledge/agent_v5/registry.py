"""Direct Python calls and registry calls use the same gate and receipt format."""
import csv
from functools import cache, wraps
from inspect import signature
from time import perf_counter
from typing import Annotated, Literal
from uuid import uuid4

from pydantic import ConfigDict, Field, NonNegativeFloat, PositiveFloat, PositiveInt, create_model

from pavement_knowledge.prediction_v3_1 import CFG

from . import EMPTY, WORKSPACE
from .capability_gate import CAPABILITIES, CapabilityGate, CapabilityViolationError
from .schemas import DecayModel, Strategy, ToolReceipt
from .workspace_manager import WorkspaceManager
from .engineering_state import Constraints
from .decision_loop_v1 import TOOLS as REVIEW_TOOLS
from .agentic_v5_3 import CAPABILITIES as REGIONAL_TOOLS
from .agentic_v5_3.schemas import CandidateId, TreatmentId


_ORIGIN = CFG["operational_origin"]
_TARGET = Annotated[int, Field(gt=_ORIGIN, le=_ORIGIN + CFG["markov"]["horizons"])]
_PROBABILITY = Annotated[float, Field(ge=0, le=1)]
_PARAMETERS = {
    **{k: field.rebuild_annotation() for k, field in Constraints.model_fields.items()},
    "query": Annotated[str, Field(min_length=1)], "route_id": str, "segment_id": str, "treatment_id": str,
    "top_k": PositiveInt, "limit": PositiveInt, "char_budget": PositiveInt, "budget_yuan": PositiveFloat,
    "execution_mode": Literal[*CAPABILITIES["run_deontic_screening"][1:]], "overrides": dict,
    "traffic_scenario": Literal[*CFG["markov"]["growth"]], "assessment": bool, "readiness": bool, "region": str,
    "horizon_years": Annotated[int, Field(ge=1, le=CFG["markov"]["horizons"])],
    "allowed_packages": list[str], "cost_scale": PositiveFloat, "pass_prob_overrides": dict[str, _PROBABILITY],
    "discount_rate": NonNegativeFloat, "gamma_green": _PROBABILITY, "life_case": Literal["lo", "hi"],
    "plan_id": str, "plan_a": str, "plan_b": str, "sheet_name": str,
    "ledger_id": Annotated[str, Field(pattern="^0?[1-6]$")] | Annotated[int, Field(ge=1, le=6)],
    "direction_code": str, "rapid_decay_threshold": NonNegativeFloat,
    "library_years": Literal[1, 5], "metric": Literal["PQI", "MQI"], "strategy": Strategy,
    "investment_yuan": PositiveFloat, "decay_model": DecayModel,
    "priority": Literal["network", "expressway"], "hold_spending": bool, "evaluation_year": PositiveInt,
    "candidate_id": CandidateId, "base_candidate_id": CandidateId, "hold_spending_of": CandidateId,
    "candidate_ids": Annotated[list[CandidateId], Field(min_length=2, max_length=4)],
    "include_budget_counterfactual": bool, "assumption": Literal["recovery_lower"],
    "focus": Literal["changed_unit", "missing_price", "survey_gap"],
    "sample_count": Annotated[int, Field(ge=1, le=3)],
    "target_year": _TARGET,
    "target_years": Annotated[list[_TARGET], Field(min_length=1)],
    "scenarios": Annotated[list[Literal[*CFG["markov"]["growth"]]], Field(min_length=1)],
    "aggregate_by": Annotated[Literal["route", "direction"], Field(
        description="仅用于包络均值。单元 PCI 降幅排名由 rapid_decay 返回，取前 top_k 个。")],
}
_TRAFFIC = Annotated[Literal[*CFG["markov"]["growth"], "all"], Field(
    description="交通增长情景，独立于会话的养护决策情景。")]


@cache
def parameter_model(fn):
    """One contract for the planner's JSON schema and pre-execution validation."""
    fields = {}
    for name, p in signature(fn).parameters.items():
        if name in ("project_id", "projects_root"):
            continue
        kind = _TRAFFIC if fn.__name__ == "query_archived_forecast" and name == "scenario" else _PARAMETERS[name]
        if fn.__name__ == "optimize_combinatorial_voi" and name == "budget_yuan":
            kind = NonNegativeFloat
        if fn.__name__ in REGIONAL_TOOLS:
            kind = {"treatment_id": TreatmentId, "excluded_treatments": Annotated[list[TreatmentId], Field(max_length=24)],
                    "query": Annotated[str, Field(min_length=1, max_length=180)],
                    "top_k": Annotated[int, Field(ge=1, le=8)]}.get(name, kind)
        fields[name] = (kind | None if p.default is None else kind, ... if p.default is p.empty else p.default)
    return create_model(fn.__name__, __config__=ConfigDict(extra="forbid", strict=True, allow_inf_nan=False),
                        **fields)


def output(result, summary, *, mode, source, units, refs=(), dependencies=(), missing=(), uncertainty=None,
           counterfactual=False):
    return dict(result=result, summary=summary, execution_mode=mode, data_source=source,
                unit_and_scope=units, evidence_refs=list(refs), upstream_dependencies=list(dependencies),
                missing_fields=sorted(set(missing)), uncertainty=uncertainty or {},
                is_counterfactual=counterfactual)


def tool(fn):
    name, sig = fn.__name__, signature(fn)

    @wraps(fn)
    def invoke(*args, **kwargs) -> ToolReceipt:
        started = perf_counter()
        try:
            bound = sig.bind(*args, **kwargs)
        except TypeError as exc:
            raise CapabilityViolationError(str(exc)) from exc
        bound.apply_defaults()
        params = dict(bound.arguments)
        manager_root = params.pop("projects_root", None)
        meta = CapabilityGate(manager_root).validate(name, params)
        if name in REVIEW_TOOLS or name in REGIONAL_TOOLS:
            parameter_model(fn).model_validate({k:v for k,v in params.items() if k != "project_id"})
        values = fn(*bound.args, **bound.kwargs)
        if values["execution_mode"] not in CAPABILITIES[name][1:]:
            raise ValueError(f"Unexpected execution mode for {name}")
        scope = {k: v for k, v in params.items() if k in ("route_id", "segment_id", "route_ids",
                 "segment_ids", "as_of_year", "boundary", "scenario", "target_year", "target_years",
                 "horizon_years", "traffic_scenario", "decay_model", "region", "direction_code") and v is not None}
        if params.get("scenarios"):
            scope.pop("scenario", None)
            scope["scenarios"] = params["scenarios"]
        if values["result"].get("catalogue"):
            scope["parameter_version"] = values["result"]["parameter_version"]
        if meta:
            scope["completeness_tier"] = meta.completeness_tier
            if meta.parameters and (params.get("decay_model") or params.get("horizon_years", 1) > 1
                                    or params.get("readiness") or params.get("assessment") or name in REVIEW_TOOLS
                                    or name in REGIONAL_TOOLS or name in {
                    "preview_maintenance_library",
                    "compute_smaa_ranking", "analyze_treatment_lcca", "solve_sectional_portfolio"}):
                if WorkspaceManager(manager_root).get_project(meta.project_id).parameter_version != meta.parameter_version:
                    raise ValueError("计算期间项目参数已变更，请按新参数重试。")
                scope["parameter_version"] = meta.parameter_version
                if name in REGIONAL_TOOLS:
                    # Local source notes and rate tables are not copied into every atomic receipt.
                    scope["data_version"] = meta.data_version
                elif params.get("readiness"):
                    values["uncertainty"]["width_m"] = meta.parameters.width_m
                elif params.get("assessment"):
                    values["uncertainty"]["mqi_same_unit"] = meta.parameters.planning.mqi_same_unit
                else:
                    values["uncertainty"]["project_parameters"] = meta.parameters.model_dump()
        return ToolReceipt(receipt_id=uuid4().hex, tool_name=name, params=params, reproducible_params=params,
                             input_data_version=meta.data_version if meta else "local_corpus_v4_1",
                             applicable_scope=scope, project_id=params.get("project_id", EMPTY),
                             elapsed_ms=(perf_counter()-started)*1000, authority_level="advisory_only", **values)
    return invoke


class ToolRegistryV5:
    """Expose the full catalogue for inspection, or an isolated executor for one planner."""
    def __init__(self, projects_root=None, *, task: Literal["dialogue", "agentic_v5_3", "all"] = "all"):
        from . import tools_decision, tools_knowledge, tools_prediction
        from .decision_loop_v1 import tools as review_tools
        from .agentic_v5_3 import tools as regional_tools

        self.projects_root = WorkspaceManager(projects_root).projects_root
        modules = {"A1": tools_knowledge, "A2": tools_knowledge, "A3": tools_prediction,
                   "A4": tools_decision, "A5": tools_decision}
        allowed = {"all": CAPABILITIES.keys(), "dialogue": CAPABILITIES.keys() - REGIONAL_TOOLS.keys(),
                   "agentic_v5_3": REGIONAL_TOOLS.keys()}[task]
        self.tools = {name: getattr(regional_tools if name in REGIONAL_TOOLS else
                                    review_tools if name in REVIEW_TOOLS else modules[spec[0]], name)
                      for name, spec in CAPABILITIES.items() if name in allowed}

    def execute(self, tool_name, params):
        if tool_name not in self.tools or "projects_root" in params:
            raise CapabilityViolationError("Unregistered operation or workspace override")
        return self.tools[tool_name](**params, projects_root=self.projects_root)


def export_capability_matrix():
    path = WORKSPACE["results"] / "tool_capability_matrix.csv"
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8-sig", newline="") as stream:
        writer = csv.writer(stream)
        writer.writerow(["group", "tool_name", "execution_modes", "parameters", "authority_level"])
        for name, fn in ToolRegistryV5().tools.items():
            group, *modes = CAPABILITIES[name]
            args = [p for p in signature(fn).parameters if p != "projects_root"]
            writer.writerow([group, name, "|".join(modes), "|".join(args), "advisory_only"])
    return path
