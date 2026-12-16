"""V5 project scope and public entry points for project-bound tools."""
from . import data_onboarding
from .capability_gate import CapabilityGate as CapabilityGateV5
from .data_onboarding import confirm_and_ingest
from .delivery import export_report
from .planning_inputs import PLAN_TOKEN, project_scope
from .registry import ToolRegistryV5
from .project_parameters import pricing_geometry
from .workspace_manager import WorkspaceManager as WorkspaceManagerV5, select_rows

__all__ = ["PLAN_TOKEN", "CapabilityGateV5", "ToolRegistryV5", "WorkspaceManagerV5",
           "confirm_and_ingest", "export_report", "project_scope", "scope_inputs"]


def scope_inputs(meta, manager, route_ids=None, segment_ids=None):
    """Limit current-year coverage to the requested rows, including older project imports."""
    if meta.data_source != "project_parquet" or meta.input_coverage and not (route_ids or segment_ids):
        return meta
    units = select_rows(manager.units(meta.project_id), route_ids or None, segment_ids or None)
    units = pricing_geometry(units, meta.parameters.width_m if meta.parameters else None)
    tier, missing = data_onboarding._tier(units, meta.years)
    # A historical-only selection can still be used for facts and prediction.
    return meta.model_copy(update=dict(missing_fields=missing, input_coverage=data_onboarding.input_coverage(units),
                                       completeness_tier=tier if len(units) else meta.completeness_tier,
                                       unit_count=len(units)))
