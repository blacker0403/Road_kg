"""Regional planning tools. Ordinary V5 queries never enter this task namespace."""
from ..config_v5 import CONFIG

LIMITS = CONFIG["agentic_v5_3"]
MAX_STEPS = min(8, LIMITS["max_steps"])
MAX_CANDIDATES = min(4, LIMITS["max_candidates"])

CAPABILITIES = {
    "read_project_parameters": ("A1", "archived_query"),
    "audit_data_readiness": ("A1", "archived_query"),
    "profile_network_condition": ("A1", "archived_query"),
    "benchmark_decay_models": ("A3", "live_inference"),
    "project_no_maintenance_baseline": ("A3", "live_inference"),
    "query_normative_evidence": ("A1", "live_inference"),
    "plan_investigation_voi": ("A2", "live_optimization"),
    "generate_baseline_program": ("A4", "live_optimization"),
    "optimize_program_exchange": ("A4", "live_optimization"),
    "solve_constrained_variant": ("A4", "live_optimization"),
    "compare_candidate_plans": ("A5", "live_inference"),
    "compute_gap_lower_bound": ("A4", "counterfactual"),
    "run_sensitivity_probe": ("A4", "counterfactual"),
    "trace_unit_samples": ("A2", "live_inference"),
}
CANDIDATE_TOOLS = frozenset(("generate_baseline_program", "optimize_program_exchange", "solve_constrained_variant"))
