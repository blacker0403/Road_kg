"""Decision-facing reads. Preserve the archived v2 experiment and its original interval fields."""
from datetime import date
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from pavement_knowledge.knowledge_v3.decision_context import ORIGIN, TimeMode, exclusions, quality, temporal_context
from pavement_knowledge.prediction.normative import SUBINDICES
from . import META
from .interval_rules import FALLBACK_CHECK, TypedRuleInput, prescreen
from .service_v2 import PredictionQuery, PredictionServiceV2

TREND_ONLY = "仅供 PCI 趋势参考，未触发预警也不能排除养护需求。"


class DecisionQuery(PredictionQuery):
    knowledge_time_mode: TimeMode | None = None
    as_of_date: date | None = None

    def context(self):
        mode = self.knowledge_time_mode or ("operational_forecast" if self.as_of_year == ORIGIN else "retrospective")
        if self.as_of_year == ORIGIN and mode == "retrospective":
            raise ValueError("2025 起报只有运营前瞻快照")
        return temporal_context(self.as_of_year, mode, self.as_of_date)


class ScreenQuery(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    segment_id: str = Field(min_length=1)
    treatment_id: str = Field(min_length=1)
    as_of_year: Literal[2022, 2023, 2024, 2025] = ORIGIN
    knowledge_time_mode: TimeMode | None = None
    as_of_date: date | None = None
    maintenance_stage: Literal["preventive", "general_maintenance", "functional_rehab", "structural_rehab"] | None = None
    structural_maintenance_context: dict = Field(default_factory=dict)


def limits(fallback):
    return dict(pci_trend_only=fallback, can_rule_out_maintenance=False, human_review_required=True,
                pqi_available=not fallback, warning=TREND_ONLY if fallback else None)


def unscreened(status, fallback=False):
    return dict(**META, normative_status=status, recommendation_status="not_applicable", rules=[],
                field_inspection_checklist=[TREND_ONLY, FALLBACK_CHECK] if fallback else [])


def screen_forecast(item, registry, treatment_id):
    if item["input_mode"] == "pci_fallback":
        return unscreened("insufficient_data", True)
    # Pass a separate projection to the sealed predicate evaluator. Never mutate the displayed bands.
    model = item["model_predictions"]
    projected = {"pqi_risk_status": model.get("pqi_risk_status", "not_estimated")}
    for key in SUBINDICES:
        b = model.get(key, {})
        projected[key] = dict(point=b.get("point"), conformal_lo=b.get("joint_lo"),
                              conformal_hi=b.get("joint_hi"))
    typed = TypedRuleInput(observed_facts=item["observed_facts"], model_predictions=projected,
                           structural_maintenance_context=item["structural_maintenance_context"],
                           missing_unknown_fields=item["missing_unknown_fields"])
    cutoff = f"{item['as_of_year']}-12-31"
    rules = [r for r in registry["rules"] if r.get("valid_from") and r["valid_from"] <= cutoff
             and (not r.get("valid_to") or cutoff <= r["valid_to"])
             and (not r.get("superseded_year") or item["as_of_year"] < r["superseded_year"])]
    screened = prescreen(typed, {**registry, "rules": rules}, treatment_id)
    for rule in screened["rules"]:
        for check in rule["checks"]:
            if check["field"] in ("pci", *SUBINDICES):
                check["interval_basis"] = "joint_5"
    return screened


def unavailable(ctx):
    reason = "incomplete_base_year"
    if ctx["knowledge_time_mode"] == "strict_as_of":
        reason = "availability_unverified"
    elif ctx["annual_cutoff_year"] >= ctx["as_of_year"]:
        reason = "operational_only"
    return dict(**unscreened("insufficient_data"), status="time_unavailable", reason=reason,
                temporal_context=ctx, items=[], total=0, has_next=False)


def blocked(ctx):
    return dict(**unscreened("insufficient_data"), status="quality_blocked", data_quality=quality(True),
                temporal_context=ctx, items=[], total=0, has_next=False)


class DecisionService(PredictionServiceV2):
    @property
    def excluded(self):
        return exclusions(self.root)

    def query(self, payload):
        q = DecisionQuery.model_validate(payload)
        ctx = q.context()
        if ctx["knowledge_time_mode"] == "strict_as_of" or ctx["annual_cutoff_year"] < q.as_of_year:
            return unavailable(ctx)
        if q.as_of_year == ORIGIN and q.segment_id in self.excluded:
            return blocked(ctx)
        result = super().query(q)
        return dict(result, temporal_context=ctx, data_quality=quality(False),
                    status="ok" if result["total"] else "no_data")

    def _item(self, row, query, registry, lanes, flags):
        item = super()._item(row, query, None, lanes, flags)
        fallback = item["input_mode"] == "pci_fallback"
        item.update(decision_limits=limits(fallback), data_quality=quality(False))
        if not fallback:
            for key in SUBINDICES:
                item["model_predictions"][key].update(joint_lo=row[key+"_joint_lo"], joint_hi=row[key+"_joint_hi"])
        if registry is None:
            item.update(unscreened("not_evaluated", fallback))
        else:
            item.update(screen_forecast(item, registry, query.treatment_id))
        return item

    def screen(self, payload):
        q = ScreenQuery.model_validate(payload)
        # Bind to the verified server row. A caller cannot switch mode or inject replacement intervals.
        result = self.query(DecisionQuery(segment_id=q.segment_id, as_of_year=q.as_of_year,
                            knowledge_time_mode=q.knowledge_time_mode, as_of_date=q.as_of_date,
                            maintenance_stage=q.maintenance_stage, limit=1, evaluation_limit=0))
        if not result["items"]:
            return {**result, **unscreened("insufficient_data")}
        item = result["items"][0]
        context = item["structural_maintenance_context"]
        extra = q.structural_maintenance_context
        protected = context.keys() | item["observed_facts"].keys() | set(SUBINDICES) | {"pci", "pqi"}
        if extra.keys() & protected:
            raise ValueError("现场补充字段不得覆盖已有事实或养护阶段")
        context.update(extra)
        return dict(screen_forecast(item, self.registry, q.treatment_id), segment_id=q.segment_id,
                    treatment_id=q.treatment_id, input_mode=item["input_mode"], status="ok",
                    decision_limits=item["decision_limits"], temporal_context=result["temporal_context"],
                    data_quality=item["data_quality"])

    def envelope(self, segment_id=None, knowledge_time_mode="operational_forecast", as_of_date=None):
        ctx = temporal_context(ORIGIN, knowledge_time_mode, as_of_date)
        if knowledge_time_mode != "operational_forecast" or ctx["annual_cutoff_year"] < ORIGIN:
            return unavailable(ctx)
        if segment_id in self.excluded:
            return blocked(ctx)
        result = super().envelope(segment_id)
        result.update(temporal_context=ctx, data_quality=quality(False), status="ok" if result["items"] else "no_data")
        if segment_id and result["items"]:
            fallback = result["items"][0]["input_mode"] == "pci_fallback"
            result["decision_limits"] = limits(fallback)
            if fallback:
                for row in result["items"]:
                    for key in ("pqi_lt90_lower_bound", "pqi_lt90_upper_bound"):
                        row.pop(key, None)
        return result
