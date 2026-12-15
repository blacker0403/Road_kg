"""Use the frozen V4 tools with a private V5 workspace binding.

V4 constructs a manager inside both its gate and its tool bodies, and its constructor
only accepts V4 paths in the repository. Bind those dependencies in private function
namespaces. No V4 module globals, locks, registries or files are patched, even briefly.
"""
import re
from types import FunctionType

from ..agent_v4 import data_onboarding, delivery, planner, registry, tools_prediction
from ..agent_v4.capability_gate import CapabilityGate
from ..agent_v4.tools_knowledge import L1_KEYS
from ..agent_v4.workspace_manager import WorkspaceManager, select_rows
from .config_v5 import ROOT, WORKSPACE, local_db_path_v5
from .evidence_selector import search

PLAN_TOKEN = re.compile(r"(?<![\w-])plan_v[1-9]\d*(?![\w-])", re.I | re.ASCII)


def project_scope(text, meta, manager):
    return planner._scope(PLAN_TOKEN.sub(" ", text).upper(), meta, manager)


def scope_inputs(meta, manager, route_ids=None, segment_ids=None):
    """Return scope completeness and, for mixed L1 coverage, the measurable VoI subset."""
    if meta.data_source != "project_parquet":
        return meta, None
    if not (route_ids or segment_ids or set(L1_KEYS).intersection(meta.missing_fields)):
        return meta, None
    units = select_rows(manager.units(meta.project_id), route_ids or None, segment_ids or None)
    tier, missing = data_onboarding._tier(units, meta.years)
    # A historical-only selection can still be used for facts and prediction.
    scoped = meta.model_copy(update=dict(missing_fields=missing, completeness_tier=tier if len(units)
                                         else meta.completeness_tier, unit_count=len(units)))
    eligible = units.reindex(columns=L1_KEYS).notna().all(axis=1)
    return scoped, sorted(units.loc[eligible, "segment_id"]) if eligible.any() and not eligible.all() else None


class WorkspaceManagerV5(WorkspaceManager):
    def __init__(self, projects_root=None):
        self.projects_root = local_db_path_v5(projects_root or WORKSPACE["projects_root"])
        if self.projects_root.is_relative_to(ROOT) and not self.projects_root.is_relative_to(WORKSPACE["projects_root"]):
            raise ValueError("Repository projects must stay inside the Agent V5 projects directory")


class CapabilityGateV5(CapabilityGate):
    def __init__(self, projects_root=None):
        self.manager = WorkspaceManagerV5(projects_root)


def _bind(fn, **dependencies):
    bound = FunctionType(fn.__code__, fn.__globals__ | dependencies, fn.__name__, fn.__defaults__, fn.__closure__)
    bound.__kwdefaults__ = fn.__kwdefaults__
    return bound


confirm_and_ingest = _bind(data_onboarding.confirm_and_ingest, WorkspaceManager=WorkspaceManagerV5)
export_report = _bind(delivery.export_report, WORKSPACE=WORKSPACE)
_tool = _bind(registry.tool, CapabilityGate=CapabilityGateV5)
# A missing mounted bundle must never trigger V4's fit-and-write path.
_forecast = _bind(tools_prediction.forecast_frame, ensure_frozen_bundle=tools_prediction.load_frozen_bundle)


class ToolRegistryV5(registry.ToolRegistryV4):
    def __init__(self, projects_root=None):
        super().__init__(WorkspaceManagerV5(projects_root).projects_root)
        self.tools = {
            name: _tool(_bind(fn.__wrapped__, WorkspaceManager=WorkspaceManagerV5, search=search,
                              forecast_frame=_forecast))
            for name, fn in self.tools.items()
        }
