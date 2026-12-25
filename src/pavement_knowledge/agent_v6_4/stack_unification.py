"""Version bindings and a local, digest-pinned view of published research outputs."""
import csv
from collections import Counter
from dataclasses import asdict, dataclass, replace
from hashlib import sha256
from io import StringIO
import json
from pathlib import Path
from types import MappingProxyType
from typing import Literal

import yaml

from ..agent_v5 import ROAD
from ..agent_v6.domain_adapter import DomainAdapter

ROOT = Path(__file__).resolve().parents[3]
CONFIG = yaml.safe_load((ROOT / "configs/agent_v6_4/orchestration_v6_4.yaml").read_bytes())
ProfileName = Literal["legacy", "research_v4"]


@dataclass(frozen=True, slots=True)
class StackProfile:
    name: ProfileName
    corpus_version: str
    forecast_version: str
    decision_version: str
    orchestration_version: str

    def effective(self, backend="workspace", project_id=ROAD):
        if self.name == "legacy":
            return self
        if backend != "workspace":
            raise ValueError("research_v4 不支持 S03，请使用 legacy 或 workspace")
        if project_id != ROAD:
            return replace(self, forecast_version="v3_3_regional", decision_version="agent_v5_regional_library")
        return self

    def binding(self, backend="workspace", project_id=ROAD):
        # Legacy session and evidence digests predate named profiles.
        if self.name == "legacy":
            return {}
        profile = self.effective(backend, project_id)
        return {"stack_profile": self.name, **{k: v for k, v in asdict(profile).items() if k != "name"}}

    def adapter_options(self, backend="workspace", project_id=ROAD):
        from ..agent_v6.knowledge_index import KnowledgeIndex

        self.effective(backend, project_id)
        index = KnowledgeIndex(corpus_version=self.corpus_version,
                               include_verbatim_verified_pending=self.name == "research_v4")
        options = dict(standards=index.standards, forecast_version=self.forecast_version,
                       decision_version=self.decision_version if project_id == ROAD else "v3")
        if self.name == "research_v4":
            _verify_releases(index.standards)
        return options

    def build_adapter(self, backend, source, project_id, data_version=None):
        options = self.adapter_options(backend, project_id)
        if self.name == "legacy":
            return DomainAdapter(backend, source, project_id, data_version, **options)
        return ResearchDomainAdapter(backend, source, project_id, data_version, **options)

    def check_adapter(self, adapter):
        if self.name == "legacy":
            return
        self.effective(adapter.backend, adapter.project_id)
        # Frozen V6 selectors route regional projects through model_selector.regional_forecast
        # and agent_v5.regional_library. Their public binding names describe these backends.
        if (getattr(adapter.standards, "corpus_version", None) != self.corpus_version
                or not adapter.standards.include_verbatim_verified_pending
                or adapter.forecast_version != self.forecast_version
                or adapter.decision_version != (self.decision_version if adapter.project_id == ROAD else "v3")):
            raise ValueError("stale_version_conflict")
        _verify_releases(adapter.standards)


STACK_PROFILES = MappingProxyType({name: StackProfile(name, **options)
                                   for name, options in CONFIG["stack_profiles"].items()})


class ResearchDomainAdapter(DomainAdapter):
    """Keep the pinned V6 adapter unchanged, including its native selector vocabulary."""
    stack_profile = STACK_PROFILES["research_v4"]

    def __init__(self, backend, source, project_id, data_version=None, **options):
        self.effective_profile = self.stack_profile.effective(backend, project_id)
        super().__init__(backend, source, project_id, data_version, **options)
        self.stack_profile.check_adapter(self)

    def execute(self, tool_name, args, scope, **kwargs):
        self.stack_profile.check_adapter(self)
        return super().execute(tool_name, args, scope, **kwargs)


def get_stack_profile(name: ProfileName = "legacy") -> StackProfile:
    if name not in STACK_PROFILES:
        raise ValueError("Unknown stack_profile")
    return STACK_PROFILES[name]


def _checked(path, expected):
    content = path.read_bytes()
    if sha256(content).hexdigest() != expected:
        raise ValueError(f"SHA-256 mismatch: {path.name}")
    return content


def _manifest(root, layer):
    return json.loads(_checked(root / layer / "manifest.json", CONFIG["manifest_sha256"][layer]))


def _verify_releases(standards):
    for layer in ("knowledge_v4_2", "prediction_v3_3", "decision_v4"):
        manifest = _manifest(ROOT / "results/research", layer)
        if layer == "knowledge_v4_2" and standards.corpus_sha256 != manifest["corpus_sha256"]:
            raise ValueError("SHA-256 mismatch: normative corpus")


def load_research_stack_summary(root: Path | None = None) -> dict:
    """Read only the public members used below. root is the results/research directory."""
    root = Path(root or ROOT / "results/research")
    k, p, d = "knowledge_v4_2", "prediction_v3_3", "decision_v4"
    manifests = {key: _manifest(root, key) for key in (k, p, d)}

    def member(layer, name):
        key = f"results/research/{layer}/{name}" if layer == p else name
        raw = _checked(root / layer / name, manifests[layer]["outputs_sha256"][key])
        if name.endswith(".json"):
            return json.loads(raw)
        return list(csv.DictReader(StringIO(raw.decode("utf-8-sig"))))

    audit = member(k, "normative_corpus_audit.json")
    regions = {}
    for kind, group in member(k, "exp_k1_plus.json")["summary"].items():
        counts = Counter()
        for transition, count in group["transitions"].items():
            counts[transition.split(" -> ")[1]] += count
        regions[kind] = dict(units=group["units"], pairs=group["pairs"], counts=dict(counts))
    matrix = member(p, "model_selection_matrix.json")
    tracks = [dict(model=r["model"], target_year=int(r["target_year"]), **{
        key: float(r[key]) for key in ("annual_mean", "natural_mean", "mean_gap")})
        for r in member(p, "year1_coupling_audit.csv") if r["indicator"] == "pci_standard" and r["stratum"] == "all"]
    forecast, decision = manifests[p], manifests[d]
    reference = decision["reference_plans"]["5"]
    frontier = member(d, "d2/dynamic_frontier.csv")
    plan, = (r for r in frontier if r["plan_id"] == reference)
    budgets = {h: sorted(float(r["budget_yuan"]) for r in frontier
                         if r["horizon"] == h and r["gap_mode"] == "allow_gap_bridging")
               for h in decision["reference_plans"]}
    risks = [dict(strategy=r["strategy"], **{key: float(r[key]) for key in
             ("worst_regret_yuan", "cvar_regret_yuan", "alpha")}) for r in member(d, "d2/robust_comparison.csv")]
    info = member(d, "d2/evpi_evsi_summary.json")
    packages = [dict(package_id=r["package_id"], evsi_yuan=float(r["evsi_yuan"]),
                     net_value_yuan=float(r["net_value_yuan"])) for r in member(d, "d2/evpi_evsi_packages.csv")]
    bounds = [dict(year=int(r["year"]), excellent_pct_status=r["excellent_pct_status"],
                   mean_pqi_status=r["mean_pqi_status"], **{key: float(r[key]) for key in
                   ("excellent_pct_lo", "excellent_pct_hi", "mean_pqi_lo", "mean_pqi_hi")})
              for r in member(d, "d2/jtg5110_kpi_2026_2030.csv")
              if r["plan_id"] == reference and r["scope"] == "full_network"]
    return {
        **get_stack_profile("research_v4").binding(),
        "advisory_only": True, "is_reference_cost_only": True, "not_administrative_approval": True,
        "manifest_sha256": dict(CONFIG["manifest_sha256"]),
        "knowledge": {"evidence_regions": regions, **{key: audit[key] for key in
                      ("total", "by_retrieval_tier", "verbatim_matched", "mismatches")}},
        "prediction": {**{key: forecast[key] for key in ("as_of_year", "annual_rows", "full_5", "pci_fallback",
                       "joint_n", "joint_adjusted_n", "joint_subset_violations", "knowledge_kind")},
                       "dual_track": tracks, "copula": matrix["evidence"]["annual_v3_3"]["copula"],
                       "joint_event": matrix["evidence"]["annual_v3_3"]["joint_event"]},
        "decision": dict(plan_id=reference, available_budgets_yuan=budgets,
                         horizon_years=int(plan["horizon"]), sections=int(plan["sections"]),
                         budget_yuan=float(plan["budget_yuan"]), spend_yuan=float(plan["spend"]),
                         annual_spend=json.loads(plan["annual_spend"]), mip_gap=float(plan["mip_gap"]),
                         solver_status=plan["status"], regret=risks, evpi_yuan=info["evpi_yuan"],
                         evsi_packages=packages, jtg5110_manski_bounds=bounds,
                         normative_review_status=decision["normative_review_status"]),
    }
