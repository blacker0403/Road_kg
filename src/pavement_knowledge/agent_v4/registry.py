"""Direct Python calls and registry calls use the same gate and receipt format."""
import csv
from functools import wraps
from inspect import signature
from time import perf_counter
from uuid import uuid4

from . import EMPTY, WORKSPACE
from .capability_gate import CAPABILITIES, CapabilityGate, CapabilityViolationError
from .schemas import ToolReceiptV4


def output(result, summary, *, mode, source, units, refs=(), dependencies=(), missing=(), uncertainty=None,
           counterfactual=False):
    return dict(result=result, summary=summary, execution_mode=mode, data_source=source,
                unit_and_scope=units, evidence_refs=list(refs), upstream_dependencies=list(dependencies),
                missing_fields=sorted(set(missing)), uncertainty=uncertainty or {},
                is_counterfactual=counterfactual)


def tool(fn):
    name, sig = fn.__name__, signature(fn)

    @wraps(fn)
    def invoke(*args, **kwargs) -> ToolReceiptV4:
        started = perf_counter()
        try:
            bound = sig.bind(*args, **kwargs)
        except TypeError as exc:
            raise CapabilityViolationError(str(exc)) from exc
        bound.apply_defaults()
        params = dict(bound.arguments)
        manager_root = params.pop("projects_root", None)
        meta = CapabilityGate(manager_root).validate(name, params)
        values = fn(*bound.args, **bound.kwargs)
        if values["execution_mode"] not in CAPABILITIES[name][1:]:
            raise ValueError(f"Unexpected execution mode for {name}")
        scope = {k: v for k, v in params.items() if k in ("route_id", "segment_id", "route_ids",
                 "segment_ids", "as_of_year", "boundary", "scenario") and v is not None}
        if meta:
            scope["completeness_tier"] = meta.completeness_tier
        return ToolReceiptV4(receipt_id=uuid4().hex, tool_name=name, params=params, reproducible_params=params,
                             input_data_version=meta.data_version if meta else "local_corpus_v4_1",
                             applicable_scope=scope, project_id=params.get("project_id", EMPTY),
                             elapsed_ms=(perf_counter()-started)*1000, authority_level="advisory_only", **values)
    return invoke


class ToolRegistryV4:
    def __init__(self, projects_root=None):
        from . import tools_decision, tools_knowledge, tools_prediction

        self.projects_root = projects_root
        modules = {"A1": tools_knowledge, "A2": tools_knowledge, "A3": tools_prediction,
                   "A4": tools_decision, "A5": tools_decision}
        self.tools = {name: getattr(modules[spec[0]], name) for name, spec in CAPABILITIES.items()}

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
        for name, fn in ToolRegistryV4().tools.items():
            group, *modes = CAPABILITIES[name]
            args = [p for p in signature(fn).parameters if p != "projects_root"]
            writer.writerow([group, name, "|".join(modes), "|".join(args), "advisory_only"])
    return path
