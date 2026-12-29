"""JSON contracts. Only the host binds a session to a project and release."""
from __future__ import annotations

from functools import cache
import json
import re
from hashlib import sha256
from html import escape
from typing import Annotated, Any, Literal

from pydantic import BaseModel, BeforeValidator, ConfigDict, Field, field_validator, model_validator


def canonical(value) -> str:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False)


def escape_untrusted(text):
    """Keep quoted host markup and decision identifiers inert, with reversible escaping."""
    return re.sub(r"hitl\.decision", lambda m: m[0].replace(".", "&#46;"), escape(str(text)), flags=re.I)


def split_project_memory(content):
    """Only the host's canonical, numeric summary is accepted before a real request."""
    if not content.startswith("<project_memory>"):
        return {}, content
    raw, sep, request = content.partition("</project_memory>\n")
    if not sep or not request.startswith("<user_request>") or len(raw.encode()) + len("</project_memory>") > 320:
        raise ValueError("无效的项目记忆卡")
    body = raw.removeprefix("<project_memory>")
    card = json.loads(body)
    counts = ("confirmed_count", "proposed_count", "conflict_count", "stale_count")
    if (not isinstance(card, dict) or set(card) != {"knowledge_version", *counts} or canonical(card) != body
            or not isinstance(card["knowledge_version"], str) or not re.fullmatch(r"kv_[0-9]{4,}", card["knowledge_version"])
            or any(type(card[key]) is not int or card[key] < 0 for key in counts)):
        raise ValueError("无效的项目记忆卡")
    return card, request


def split_experience_hints(content):
    """Consume one canonical experience card immediately before memory or the user request."""
    if not content.startswith("<experience_hints>"):
        if re.search(r"<\s*/?\s*experience_hints\b", content, re.I):
            raise ValueError("经验卡只能由宿主在首轮请求前提供")
        return {}, content
    from .experience_bank import check_evolution_ingress
    raw, sep, rest = content.partition("</experience_hints>\n")
    if (not sep or not rest.startswith(("<project_memory>", "<user_request>"))
            or len((raw + sep).encode()) > 320 or re.search(r"<\s*/?\s*experience_hints\b", rest, re.I)):
        raise ValueError("无效的经验卡")
    body = raw.removeprefix("<experience_hints>")
    value = json.loads(body)
    check_evolution_ingress(value)
    if (not isinstance(value, dict) or set(value) != {"items"} or canonical(value) != body
            or not isinstance(value["items"], list) or not value["items"]):
        raise ValueError("无效的经验卡")
    ids = set()
    for row in value["items"]:
        if (not isinstance(row, dict) or set(row) != {"entry_id", "hint"}
                or not isinstance(row["entry_id"], str) or not re.fullmatch(r"exp_[a-zA-Z0-9_-]{1,64}", row["entry_id"])
                or row["entry_id"] in ids or not isinstance(row["hint"], str)
                or not row["hint"].strip() or len(row["hint"]) > 48 or len(row["hint"].splitlines()) != 1):
            raise ValueError("无效的经验卡")
        ids.add(row["entry_id"])
    return value, rest


def split_host_cards(content, *, include_experience=False):
    """Compaction may prepend a handoff to a retained first-turn card."""
    handoff = {}
    if content.startswith("<handoff>"):
        card, end = json.JSONDecoder().raw_decode(content, len("<handoff>"))
        if not isinstance(card, dict) or not content.startswith("</handoff>\n", end):
            raise ValueError("无效的交接卡")
        handoff = card
        content = content[end + len("</handoff>\n"):]
    hints, content = split_experience_hints(content)
    memory, request = split_project_memory(content)
    if "<project_memory>" in request or "</project_memory>" in request:
        raise ValueError("记忆卡只能由宿主在首轮请求前提供")
    split_pending_events(request)
    if include_experience:
        return handoff, hints, memory, request
    return handoff, memory, request


def split_pending_events(request):
    """A single canonical host batch may follow, never occur inside, an escaped request."""
    if "<pending_events" not in request and "</pending_events" not in request:
        return [], request
    from .event_bus import validate_event_card
    head, sep, rest = request.partition("</user_request>\n<pending_events>")
    body, end, suffix = rest.partition("</pending_events>")
    if (not sep or not end or not head.startswith("<user_request>") or "</user_request>" in head
            or any(marker in head + suffix for marker in ("<pending_events", "</pending_events"))
            or suffix and not suffix.startswith("\n<agent_status>")):
        raise ValueError("事件卡只能由宿主在请求后提供")
    return validate_event_card(body), head + "</user_request>" + suffix


def split_handoff(content):
    handoff, _, request = split_host_cards(content)
    return handoff, request


def real_request(message):
    return message["role"] == "user" and split_handoff(message.get("content") or "")[1].startswith("<user_request>")


class Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, allow_inf_nan=False)


TREATMENT_CODE = r"TRT_[A-Z0-9_]{1,80}"


@cache
def canonical_treatment_ids() -> frozenset[str]:
    """The unmodified decision catalog is independent of project-supplied overrides."""
    from ..decision_v3 import load_catalog
    return frozenset(load_catalog()["treatments"])


SupplementalRole = Literal["traffic", "structure", "section", "distress_detail", "maintenance_history", "environment"]
Jtg5310Slot = Literal[SupplementalRole, "inspection_append"]
ConflictCategory = Literal["direction_label_conflict", "structure_thickness_conflict",
                           "maintenance_event_year_conflict", "traffic_volume_extreme_outlier",
                           "indicator_out_of_range", "supplemental_field_conflict", "supplemental_boundary_ambiguous"]
ConflictTable = Literal["inspections", "pavement_structures", "maintenance_events", "traffic_records", "supplemental_tables"]
ConflictSeverity = Literal["high", "medium", "low"]
ConflictCount = Annotated[int, Field(ge=0)]


class DataConflictsSummary(Strict):
    """Aggregate the conflict ledger, never identifiers, locators, values or free text."""
    total_count: ConflictCount
    by_category: dict[ConflictCategory, ConflictCount] = Field(default_factory=dict)
    by_table: dict[ConflictTable, ConflictCount] = Field(default_factory=dict)
    by_severity: dict[ConflictSeverity, ConflictCount] = Field(default_factory=dict)
    scoped_to_route: bool = False

    @model_validator(mode="after")
    def check_totals(self):
        # Older ledgers lack some dimensions. Supplemental events have no severity.
        if any(sum(group.values()) > self.total_count for group in (self.by_category, self.by_table, self.by_severity)):
            raise ValueError("冲突分类计数超过总数")
        return self


class SupplementalTablesSummary(Strict):
    """Public aggregate of regional table joins. Source identifiers stay local."""
    table_count: int = Field(0, ge=0)
    active_table_count: int = Field(0, ge=0)
    appended_source_count: int = Field(0, ge=0)
    roles_present: list[SupplementalRole] = Field(default_factory=list, max_length=6)
    traffic_matched_rows: int = Field(0, ge=0)
    structure_matched_rows: int = Field(0, ge=0)
    section_matched_rows: int = Field(0, ge=0)
    distress_matched_rows: int = Field(0, ge=0)
    maintenance_history_matched_rows: int = Field(0, ge=0)
    environment_matched_rows: int = Field(0, ge=0)
    local_case_count: int = Field(0, ge=0)
    has_distress_detail: bool = False
    has_maintenance_history: bool = False
    has_environment_data: bool = False
    jtg5310_coverage: dict[Jtg5310Slot, bool] = Field(default_factory=dict)
    conflict_count: int = Field(0, ge=0)
    ambiguous_count: int = Field(0, ge=0)
    has_heavy_traffic: bool = False
    has_asphalt_thickness: bool = False
    has_service_age: bool = False


class ProjectParametersSummary(Strict):
    """Public settings only. Quotes, sources, file names and notes stay in the workspace."""
    configured: bool
    default_read_only: bool
    parameter_version: str = Field(pattern=r"^(not_provided|[a-f0-9]{64})$")
    annual_budget_yuan: float | None = Field(gt=0)
    planning_total_yuan: float | None = Field(ge=0)
    annual_caps_count: int = Field(ge=0, le=5)
    width_m: float | None = Field(gt=0)
    custom_rate_count: int = Field(ge=0)
    custom_rate_methods: list[Annotated[str, Field(pattern=f"^{TREATMENT_CODE}$")]]
    target_pqi: float | None = Field(ge=0, le=100)
    target_mqi: float | None = Field(ge=0, le=100)
    budget_available: bool

    @field_validator("custom_rate_methods")
    @classmethod
    def canonical_methods(cls, methods):
        if methods and not set(methods) <= canonical_treatment_ids():
            raise ValueError("项目自定义工法别名不可外发")
        return methods


ForecastMaturityTier = Literal["L0_seed_frozen", "L1_cold_start", "L2_two_year_local", "L3_multi_year_adaptive"]
ForecastModelName = Literal[
    "B4-F1-H", "Ensemble(B3-H,B4-H)", "B4-H", "CrossRoute_B4-H",
    "TwoStage(B4-H)", "Local_Markov", "B1_persistence",
    "gd_hybrid_f0_v3_5", "gd_b3_linear_v3_5", "gd_b4_lgbm_v3_5",
    "annual_v3_3", "appendix_c_modified_s_age", "mechanistic_multi_index_v3_3",
    "regional_three_state_v3_4", "regional_three_state_lite_v3_4", "zero_shot_transfer_v3_4",
    "regional_markov", "regional_stratified", "appendix_c_exponential", "regional_persistence",
]


class ForecastReadinessSummary(Strict):
    """Public aggregate readiness of the selected forecast version. Never exposes local files, paths or rows."""
    data_maturity_tier: ForecastMaturityTier
    years_available: int = Field(ge=0)
    recommended_short_term: ForecastModelName
    recommended_long_term: ForecastModelName
    cached_ready: bool


Text = Annotated[str, Field(min_length=1, max_length=160)]
Metric = Literal["PCI", "PQI", "RQI", "RDI", "SRI", "PBI", "PWI", "PSSI"]
Status = Literal["complete", "partial", "empty", "superseded"]
SPATIAL = ("route", "section", "direction", "lane", "segment_id", "start_m", "end_m")
ARTIFACT_REF = re.compile(r"(?<![A-Za-z0-9_])art_[0-9a-f]{16}(?![A-Za-z0-9_])")
ArtifactID = Annotated[str, Field(pattern=r"^art_[0-9a-f]{16}$")]
JobID = Annotated[str, Field(pattern=r"^job_[0-9a-f]{32}$")]
RequestID = Annotated[str, Field(pattern=r"^hitl_[0-9a-f]{32}$")]


class Filters(Strict):
    route: Text | None = None
    section: Text | None = None
    direction: Text | None = None
    lane: Text | None = None
    segment_id: Text | None = None
    start_m: float | None = None
    end_m: float | None = None
    year: int | None = Field(None, ge=1900, le=2200)
    as_of_year: int | None = Field(None, ge=1900, le=2200)
    metric: Metric | None = None
    all_segments: bool | None = None

    @model_validator(mode="after")
    def bounds(self):
        if self.year is not None and self.as_of_year is not None and self.year != self.as_of_year:
            raise ValueError("year 与 as_of_year 不能指定不同年份")
        if self.start_m is not None and self.end_m is not None and self.start_m >= self.end_m:
            raise ValueError("桩号区间为空")
        if self.all_segments and any(getattr(self, k) is not None for k in SPATIAL):
            raise ValueError("全路段与局部范围冲突")
        return self


class PlanFilters(Filters):
    metric: Metric | Literal["MQI"] | None = None


TEMPLATE_CONSTRAINTS = ("annual_budget_yuan", "target_good_rate", "target_pqi", "policy_mode")
PolicyMode = Literal["target_inversion", "gradient_remediation", "unified_milp"]


class ScopeBinding(Filters):
    metric: Metric | Literal["MQI", "net_benefit_m2"] = "PCI"
    strategy: Text | None = None
    budget_yuan: float | None = Field(None, ge=0)
    decay_model: Text | None = None
    horizon_years: int = Field(5, ge=1, le=30)
    inherited_from_turn: int | None = None
    annual_budget_yuan: float | None = Field(None, ge=0, exclude_if=lambda v: v is None)
    target_good_rate: float | None = Field(None, ge=0, le=100, exclude_if=lambda v: v is None)
    target_pqi: float | None = Field(None, ge=0, le=100, exclude_if=lambda v: v is None)
    policy_mode: PolicyMode | None = Field(None, exclude_if=lambda v: v is None)

    def summary(self) -> dict:
        return self.model_dump(exclude_none=True, exclude={"inherited_from_turn"})

    def with_default_cutoff(self, latest_year):
        """An explicit survey year also bounds availability. Never replace its row filter."""
        if self.year is not None or self.as_of_year is not None or latest_year is None:
            return self
        return self.merge(as_of_year=latest_year)

    def commission(self):
        """A measured year and a cutoff represent the same origin only for derived products."""
        return {k: getattr(self, k) for k in (*SPATIAL, "all_segments") if getattr(self, k) is not None} | {
            "origin": self.as_of_year or self.year}

    def constraints(self, kind):
        fields = ("strategy", "budget_yuan", "decay_model") if kind == "plan" else ("decay_model",)
        values = {k: getattr(self, k) for k in ("metric", "horizon_years", *fields)}
        if kind == "plan":
            values.update({k: getattr(self, k) for k in TEMPLATE_CONSTRAINTS if getattr(self, k) is not None})
        return values

    @property
    def digest(self) -> str:
        return sha256(canonical(self.summary()).encode()).hexdigest()

    def refine(self, changes: dict) -> ScopeBinding:
        """Apply child filters without the coordinator's implicit resets on a change of task."""
        bound = self.summary()
        if (not isinstance(changes, dict) or "inherited_from_turn" in changes
                or any(k in bound and bound[k] != v for k, v in changes.items())):
            raise ValueError("subagent_scope_forbidden")
        patch = dict(changes)
        if self.year is not None and self.as_of_year is None and patch.get("as_of_year") == self.year:
            # Repeating the same cutoff must not change an exact-year query to cumulative history.
            del patch["as_of_year"]
        try:
            return ScopeBinding.model_validate(bound | patch)
        except ValueError:
            raise ValueError("subagent_scope_forbidden") from None

    def merge(self, changes: dict | None = None, **kwargs) -> ScopeBinding:
        data = self.model_dump(exclude_none=True)
        patch = PlanFilters.model_validate(changes or {}).model_dump(exclude_unset=True) | kwargs
        # A total derived solely from an annual cap must disappear with it.
        if ("annual_budget_yuan" in patch and patch["annual_budget_yuan"] is None
                and self.annual_budget_yuan is not None
                and self.budget_yuan == round(self.annual_budget_yuan * self.horizon_years, 2)):
            data.pop("budget_yuan", None)
        metric = self.metric
        if "metric" not in self.model_fields_set and any(k in data for k in TEMPLATE_CONSTRAINTS):
            metric = "PQI"  # A template commission without an explicit metric uses PQI.
        if "metric" in patch and patch["metric"] != metric and patch.get("strategy") is None:
            for key in ("strategy", "budget_yuan", *TEMPLATE_CONSTRAINTS):
                data.pop(key, None)
        if patch.get("year") is not None:
            data.pop("as_of_year", None)
        if patch.get("as_of_year") is not None:
            data.pop("year", None)
        if patch.get("all_segments"):
            for key in SPATIAL:
                data.pop(key, None)
        elif any(k in patch for k in SPATIAL):
            data.pop("all_segments", None)
        merged = data | patch
        return ScopeBinding.model_validate({k: v for k, v in merged.items() if v is not None})


class IssueItem(Strict):
    code: str
    message: str


class ToolError(IssueItem):
    retryable: bool = False


class PaginationInfo(Strict):
    offset: int = 0
    limit: int = 15
    total_rows: int
    truncated: bool
    next_args: dict | None = None


class AnnualProjection(Strict):
    year: int
    pci: float
    pci_min: float | None = None
    pci_max: float | None = None


_Score = Annotated[float, Field(ge=0, le=100)]
_Probability = Annotated[float, Field(ge=0, le=1)]
REDACTED_YEAR = {"redacted": "regional_persistence"}


class AnnualProjectionV33(Strict):
    """One predicted metric per item. A confidence or sensitivity band belongs to that metric."""
    year: int
    pci: _Score | None = None
    rqi: _Score | None = None
    rdi: _Score | None = None
    sri: _Score | None = None
    pqi: _Score | None = None
    pci_min: _Score | None = None
    pci_max: _Score | None = None
    pci_q50: _Score | None = None
    rqi_min: _Score | None = None
    rqi_max: _Score | None = None
    rqi_q50: _Score | None = None
    rdi_min: _Score | None = None
    rdi_max: _Score | None = None
    rdi_q50: _Score | None = None
    sri_min: _Score | None = None
    sri_max: _Score | None = None
    sri_q50: _Score | None = None
    pqi_min: _Score | None = None
    pqi_max: _Score | None = None
    pqi_q50: _Score | None = None
    prob_lt_threshold: _Probability | None = None
    joint_any_exceed_prob: _Probability | None = None
    pqi_prob_le90_raw: _Probability | None = None
    selected_model: Literal["annual_v3_3", "appendix_c_modified_s_age", "mechanistic_multi_index_v3_3",
                            "regional_markov", "appendix_c_exponential"] | None = None

    @model_validator(mode="after")
    def single_metric(self):
        fields = self.model_fields_set - {"year", "selected_model", "joint_any_exceed_prob", "prob_lt_threshold"}
        metrics = fields & {"pci", "rqi", "rdi", "sri", "pqi"}
        if len(metrics) != 1:
            raise ValueError("Expected a single forecast metric")
        metric = metrics.pop()
        if (getattr(self, metric) is None or any(k.split("_")[0] != metric for k in fields)
                or (metric != "pci" and "prob_lt_threshold" in self.model_fields_set)):
            raise ValueError("Inconsistent forecast metric")
        lo, hi = getattr(self, metric+"_min"), getattr(self, metric+"_max")
        if (lo is None) != (hi is None) or lo is not None and lo > hi:
            raise ValueError("Invalid forecast interval")
        return self


DecisionCheck = Literal[
    "rut_depth_mm", "distress_within_recycling_depth", "original_asphalt_thickness_mm",
    "pssi", "recycling_depth_mm", "structural_strength_adequate", "untreated_heavy_deformation",
    "untreated_severe_crack_or_pothole", "base_intact", "dual_point_coring_completed",
]


class DecisionV4Review(Strict):
    l2_verified: bool
    l2_missing: list[DecisionCheck]
    normative_review_status: Literal["pending_review"]

    @model_validator(mode="after")
    def consistent_review(self):
        if self.l2_verified == bool(self.l2_missing) or self.l2_missing != sorted(set(self.l2_missing)):
            raise ValueError("Inconsistent L2 checks")
        return self


class DecisionV4Metrics(DecisionV4Review):
    decision_version: Literal["v4"]
    decision_release_version: Literal["v4"]
    decision_snapshot_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    advisory_only: Literal[True]
    is_reference_cost_only: Literal[True]
    not_administrative_approval: Literal[True]
    plan_level: Literal["L2"]
    pricing_level: Literal["L2"]
    forecast_backed: bool
    decay_model: Literal["modified_s"]
    effective_budget_yuan: float = Field(gt=0)
    as_of_year: int = Field(ge=1900, le=2200)
    horizon_years: Literal[1, 5]
    library_years: Literal[1, 5]
    metric: Literal["PQI"]
    strategy: Literal["performance"]
    budget_yuan: float = Field(gt=0)
    total_cost_yuan: float = Field(ge=0)
    spend_yuan: float = Field(ge=0)
    scheduled_sections: int = Field(gt=0)
    mip_gap: float = Field(ge=0)
    solver_status: Literal["certified", "time_limit_incumbent"]
    jtg5110_kpi_status: Literal["pass", "fail", "undetermined"]
    robust_policy: Literal["minimax_regret", "cvar_regret", "nominal_expected"]
    risk_reference_horizon_years: Literal[5]
    risk_reference_budget_yuan: float = Field(gt=0)
    evpi_yuan: float = Field(ge=0)

    @field_validator("advisory_only", "is_reference_cost_only", "not_administrative_approval", mode="before")
    @classmethod
    def advisory(cls, value):
        if value is not True:
            raise ValueError("Expected advisory snapshot")
        return value

    @field_validator("horizon_years", "library_years", "risk_reference_horizon_years", mode="before")
    @classmethod
    def integer_horizon(cls, value):
        if type(value) is not int:
            raise ValueError("Expected integer horizon")
        return value

    @model_validator(mode="after")
    def reconcile(self):
        if (self.horizon_years != self.library_years or self.effective_budget_yuan != self.budget_yuan
                or not self.total_cost_yuan == self.spend_yuan <= self.effective_budget_yuan):
            raise ValueError("Inconsistent decision snapshot")
        return self


class DecisionV4Option(DecisionV4Review):
    year: int = Field(ge=2026, le=2030)
    method_id: str
    cost_yuan: float = Field(ge=0)
    level: Literal["L1", "L2"]

    @field_validator("method_id")
    @classmethod
    def known_method(cls, value):
        if value not in canonical_treatment_ids():
            raise ValueError("Unknown snapshot treatment")
        return value


class FieldSlice(Strict):
    field: Literal["treatments", "options", "yearly"]
    offset: int = Field(ge=0)
    total: int = Field(gt=0)
    items: list[dict] = Field(min_length=1, max_length=15)

    @model_validator(mode="after")
    def validate_slice(self):
        if self.offset + len(self.items) > self.total:
            raise ValueError("明细分片越界")
        if self.field == "yearly" and not all(item == REDACTED_YEAR for item in self.items):
            for item in self.items:
                schema = AnnualProjection if item.keys() <= AnnualProjection.model_fields.keys() else AnnualProjectionV33
                schema.model_validate(item)
        return self


class ProvenanceRef(Strict):
    fact_id: str | None = None
    row_key: str | None = None
    file: str | None = None
    sheet: str | None = None
    row: int | None = None
    column: str | None = None
    sha256: str | None = None


class ArtifactMeta(Strict):
    artifact_id: str
    backend: Literal["workspace", "s03"] | None = None
    session_id: str
    created_turn: int
    tool_name: str
    artifact_kind: str
    status: Status
    knowledge_kind: str
    project_id: str
    data_version: str
    parameter_version: str
    scope_digest: str
    scope_summary: dict
    row_count: int
    key_metrics: dict
    storage_path: str
    content_sha256: str


class LedgerEntry(Strict):
    artifact_id: str
    artifact_kind: str
    created_turn: int
    status: Status
    scope_match: bool
    row_count: int
    summary: str
    deliverable: bool
    citation_only: bool = False
    stale_for_active_scope: bool = False


class Commission(Strict):
    """Persistent return point while a parallel query uses a different commission."""
    turn: int
    active_scope: ScopeBinding
    active_scopes: dict[Literal["forecast", "plan"], ScopeBinding]


class ReviewCard(Strict):
    request_id: RequestID
    status: Literal["pending", "approved", "rejected", "expired", "input_received"]
    fallback_policy: Literal["hold_l1_only", "pause_dependent_steps"]


class EventReceipt(Strict):
    event_id: str = Field(pattern=r"^evt_[0-9a-f]{32}$")
    text: str = Field(min_length=1)
    kind: Literal["state", "message"] = "message"
    event_type: str | None = None


class JobCard(Strict):
    job_id: JobID
    status: Literal["queued", "running", "completed", "failed", "cancelled", "interrupted_recoverable"]
    progress: int = Field(ge=0, le=100)
    stale_for_active_scope: bool = False


ExperienceIDs = Annotated[
    tuple[Annotated[str, Field(pattern=r"^exp_[a-zA-Z0-9_-]{1,64}$")], ...],
    BeforeValidator(lambda v: tuple(v) if isinstance(v, list) else v)]


class SessionState(Strict):
    policy_version: str = Field("pol_0000", pattern=r"^pol_[0-9]{4,}$", frozen=True)
    experience_version: str = Field("ev_0000", pattern=r"^ev_[0-9]{4,}$", frozen=True)
    activated_experience_ids: ExperienceIDs = Field((), frozen=True)
    session_id: str
    project_id: str
    data_version: str
    parameter_version: str
    read_only: Literal[True] = True
    turn: int = 0
    active_scope: ScopeBinding = Field(default_factory=ScopeBinding)
    scope_bound: bool = False
    active_scopes: dict[Literal["forecast", "plan"], ScopeBinding] = {}
    artifact_ledger: list[LedgerEntry] = []
    required: list[str] = []
    requested_horizon: int | None = Field(None, ge=1, le=30)
    missing_deliverables: list[str] = []
    loaded_skills: list[str] = []
    step: int = 0
    tool_calls: int = 0
    main_commission: Commission | None = None
    required_job_ids: list[JobID] = []
    review_request_ids: list[RequestID] = []
    review_cards: list[ReviewCard] = []
    event_receipts: list[EventReceipt] = []
    dispatched_at: float | None = None
    job_cards: list[JobCard] = []
    rendered_artifact_ids: list[ArtifactID] = []
    active_jobs: int = Field(0, ge=0)
    completed_jobs: int = Field(0, ge=0)
    pending_hitl: int = Field(0, ge=0)
    max_concurrent_jobs: int = Field(2, ge=1)
    max_steps: int = 8
    max_tool_calls_per_turn: int = 12
    validated_artifact_ids: list[ArtifactID] = []
    review_risk: Literal["stagnated", "limit_reached", "escalate_hitl", "unverified"] | None = None
    active_subagents: int = Field(0, ge=0, le=3)
    active_review_round: int = Field(0, ge=0, le=2)
    coordinator_peak_prompt_tokens: int = Field(0, ge=0)
    subagent_telemetry: dict[str, dict[str, int | float]] = {}

    def scope_for(self, kind):
        previous = self.active_scopes.get(kind)
        if previous is None:
            return self.active_scope
        return self.active_scope.merge(**previous.constraints(kind))


class ToolReceipt(Strict):
    ok: bool
    tool_name: str
    artifact_id: str | None = None
    artifact_kind: str | None = None
    status: Literal["complete", "partial", "empty", "error"]
    summary: str
    metrics: dict[str, Any] = {}
    preview: list[dict] = Field(default_factory=list, max_length=15)
    pagination: PaginationInfo | None = None
    issues: list[IssueItem] = []
    provenance: list[ProvenanceRef] = []
    error: ToolError | None = None


GateCode = Literal["invalid_delivery_json", "horizon_unsupported", "missing_artifact", "authority", "level_mismatch"]


class TurnResult(Strict):
    answer: str
    delivery_status: Literal["complete", "partial", "incomplete"]
    state: SessionState
    receipts: list[ToolReceipt] = []
    gate_failures: list[str] = []
    gate_codes: list[GateCode] = []


class ToolSpec(Strict):
    name: str
    description: str
    inputSchema: dict
    outputSchema: dict
    annotations: dict[str, bool]
