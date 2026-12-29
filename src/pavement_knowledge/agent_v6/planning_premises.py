"""Apply reviewed, version-bound project assumptions to a copy of a planning input.

A memory decision does not rewrite project parameters or invalidate the current
session. A rollback therefore takes effect on the next calculation, too.
"""
from __future__ import annotations

from dataclasses import dataclass, field
import re

from ..agent_v5.schemas import HighwayGrade
from .planning_text import (
    _CALENDAR_SPAN, _CALENDAR_YEAR, _ROUTE_CODE, _planning_scope, _route_dictionary, plan_controls,
)
from .project_memory import Budget, Note, premise_grade


def application_hint(record, state):
    """Describe the effect before a local reviewer approves a draft."""
    if record.status not in {"confirmed", "proposed"}:
        return ""
    if (record.data_version, record.parameter_version) != (state.data_version, state.parameter_version):
        return "项目已升版，请在当前版本重新核定。"
    if isinstance(record.payload, Budget):
        return "仅用于对应年度、范围和年限的试排。本轮明确指定的金额优先。"
    if premise_grade(record.payload):
        return "按所列范围和有效期补充试排等级，保留原表实测和冲突标记。"
    if record.kind == "custom_unit_price":
        return "复核只保留报价依据。带入项目参数并保存后才用于计价。"
    if isinstance(record.payload, Note):
        return "文字备注仅供查阅。要用于试排，请在项目参数中核定公路技术等级或预算。"
    return ""



def parameter_preview(meta, state, event_id, catalog):
    """Populate the regular parameter editor, never persist in a review transaction."""
    from ..agent_v5.schemas import ProjectParameters, TreatmentRate
    from .project_memory import UnitPrice
    event = next((e for e in state.records if e.event_id == event_id and e.status == "confirmed"), None)
    if (event is None or event.backend != "workspace" or
            (event.project_id, event.data_version, event.parameter_version) !=
            (meta.project_id, meta.data_version, meta.parameter_version) or
            any(event_id in c.event_ids for c in state.detect_conflicts())):
        raise ValueError("仅可带入本项目当前版本中已确认、无冲突的条件。")
    if not meta.years or meta.parameters is None:
        raise ValueError("请先在当前项目核对基年和参数，再登记试排条件。")
    first = max(meta.years) + 1
    params = meta.parameters.model_copy(deep=True)
    p, scope = event.payload, event.scope_summary
    if isinstance(p, Budget):
        index = p.fiscal_year - first
        if (scope.model_dump(exclude_none=True) or (p.horizon_years != 1 and (index != 0 or p.horizon_years != 5))
                or not 0 <= index < 5 or not event.valid(p.fiscal_year)
                or not event.valid(p.fiscal_year + p.horizon_years-1)):
            raise ValueError("仅可带入全项目的五年总预算或规划期内指定年度上限，其他条件保留在试排中。")
        if p.horizon_years == 5:
            params.planning.total_yuan = p.budget_yuan
            if p.annual_caps_yuan is not None:
                params.planning.annual_yuan = list(p.annual_caps_yuan)
        else:
            if not index:
                if not p.budget_yuan:
                    raise ValueError("年度单列预算须为正数。零上限请在分年预算中填写。")
                params.budget_yuan = p.budget_yuan
            params.planning.annual_yuan[index] = p.budget_yuan
    elif isinstance(p, UnitPrice):
        key = p.treatment_id
        if (scope.model_dump(exclude_none=True) or event.valid_from_year or event.valid_until_year
                or key not in catalog or p.unit_price_yuan_m2 <= 0 or key in params.planning.scenarios):
            raise ValueError("仅全项目、无时限的有效工法报价可带入。请核对情景覆盖与工法范围。")
        setup = params.rates[key].setup_yuan if key in params.rates else catalog[key]["setup_yuan"]
        params.rates[key] = TreatmentRate(price_lo=p.unit_price_yuan_m2, price_mid=p.unit_price_yuan_m2,
                                         price_hi=p.unit_price_yuan_m2, setup_yuan=setup, source="人工复核后带入")
    elif grade := premise_grade(p):
        if (any((scope.direction, scope.lane, scope.section, scope.segment_id)) or
                (scope.start_m is None) != (scope.end_m is None) or event.valid_from_year or event.valid_until_year
                or scope.route and scope.route not in meta.route_ids or scope.start_m is not None and not scope.route):
            raise ValueError("请按路线或单一路线的完整桩号区间核定。限时、分车道条件不扩展为全线。")
        entries = {(g.route_id, g.start_m, g.end_m): g for g in params.highway_grades}
        for route in ([scope.route] if scope.route else meta.route_ids):
            key = route, scope.start_m, scope.end_m
            entries[key] = HighwayGrade(route_id=route, highway_grade=grade, start_m=scope.start_m,
                                        end_m=scope.end_m, grade_source="engineer_confirmed")
        params.highway_grades = list(entries.values())
    else:
        raise ValueError("文字备注和其他复核记录仅供查阅，请在项目参数中单独修改计算条件。")
    return ProjectParameters.model_validate(params.model_dump())



def _draft_scope(text, routes, *, grading):
    """Never widen an ambiguous route or partial interval to the project."""
    ids, aliases = _route_dictionary(routes, text)
    codes = {re.sub(r"\s", "", m[1]).upper() for m in _ROUTE_CODE.finditer(text)}
    selected = set()
    for code in codes:
        matching = {ids[code]} if code in ids else aliases.get(code, set())
        if len(matching) != 1:
            return None
        selected.update(matching)
    if not selected:
        if grading:
            if len(ids) != 1 and not any(word in text for word in ("全网", "全部路线", "全路网")):
                return None
            selected = set(ids.values())
        else:
            try:
                named = _planning_scope(text, routes).get("route")
            except ValueError:
                return None
            if named:
                selected.add(named)
    if len(selected) > 1 and selected != set(ids.values()):
        return None
    scope = {"route": next(iter(selected))} if len(selected) == 1 else {}
    stakes = re.findall(r"[Kk]\s*(\d+)\s*\+\s*(\d{1,3}(?:\.\d+)?)(?![\d.])", text)
    if stakes or "桩号" in text or "区间" in text or re.search(r"[Kk]\s*\d", text):
        if len(stakes) != 2 or not scope:
            return None
        start, end = [int(km)*1000 + float(m) for km, m in stakes]
        if end <= start:
            return None
        scope.update(start_m=start, end_m=end)
    return scope


def draft_from_request(text, routes, origin):
    """Translate an explicit offline registration into one of the existing typed drafts."""
    fallback = dict(kind="engineering_note", payload=dict(topic="工程备注", note=text[:240]))
    dates = {int(m[1]) for m in _CALENDAR_YEAR.finditer(text)}
    grade = re.search(r"(?:技术等级|公路等级|均按|全部按|按)\s*(?:为|是|按|[：:=])?\s*(高速公路|[一二三四]级公路)", text)
    if not grade and "预算" not in text and "全年" not in text:
        return fallback
    scope = _draft_scope(text, routes, grading=bool(grade))
    if scope is None:
        return fallback
    if grade:
        from ..decision_v4_1.rolling_unified_planner import normalize_grade_code
        if len(dates) > 1 or _CALENDAR_SPAN.search(text):
            return fallback
        period = dict(valid_from_year=min(dates), valid_until_year=min(dates)) if dates else {}
        return dict(kind="confirmed_field_definition", scope_summary=scope, **period, payload=dict(
            field_name="highway_grade", canonical_meaning=normalize_grade_code(grade[1]), score_version="v1", unit="grade"))

    try:
        args = plan_controls(text, origin=origin)
    except ValueError:
        return fallback
    years = args.get("library_years", 1)
    if not 1 <= years <= 5:
        return fallback
    span = _CALENDAR_SPAN.search(text)
    if span:
        fiscal = int(span[1])
    elif dates and (years == 1 or not origin):
        fiscal = min(dates)
    elif origin:
        fiscal = origin + 1
    else:
        return fallback
    caps = args.get("annual_caps_yuan")
    if caps is None and args.get("annual_budget_yuan") is not None:
        caps = [args["annual_budget_yuan"]] * years
    amount = args.get("budget_yuan")
    if amount is None and caps and None not in caps:
        amount = sum(caps)
    if amount is None or fiscal + years - 1 > 2200:
        return fallback
    payload = dict(budget_yuan=amount, fiscal_year=fiscal, horizon_years=years)
    if caps and (years > 1 or caps[0] != amount):
        payload["annual_caps_yuan"] = caps
    return dict(kind="annual_budget_cap", scope_summary=scope, payload=payload)


def _covers(scope, selection):
    """A regional funding limit may not be applied to a wider planning job."""
    for key, value in scope.model_dump(exclude_none=True).items():
        actual = selection.get(key)
        if actual is None:
            return False
        if key == "start_m":
            if actual < value:
                return False
        elif key == "end_m":
            if actual > value:
                return False
        elif actual != value:
            return False
    return True


@dataclass
class PlanningPremises:
    horizon: int
    grades: list[HighwayGrade] = field(default_factory=list)
    annual: dict[int, float] = field(default_factory=dict)
    project_caps: tuple = ()
    total: float | None = None
    knowledge_version: str | None = None
    used_annual: set[int] = field(default_factory=set)
    used_total: bool = False

    def plan_args(self, args, scope):
        controls = dict(args)
        if controls.get("funding_basis") == "minimum":
            return controls
        if self.total is not None and not {"budget_yuan", "total_budget_yuan"}.intersection(args):
            controls["budget_yuan"] = self.total
            self.used_total = True
        if self.annual and not {"annual_caps_yuan", "annual_budget_yuan"}.intersection(args):
            caps = [self.project_caps[i] if i < len(self.project_caps) else None for i in range(self.horizon)]
            for i, value in self.annual.items():
                caps[i] = value
                self.used_annual.add(i)
            controls["annual_caps_yuan"] = caps
            if self.horizon == 1 and controls.get("budget_yuan") is None:
                controls["budget_yuan"] = caps[0]
        return controls

    def apply_grades(self, frame):
        if not self.grades or "route_id" not in frame:
            return frame
        from ..agent_v5.highway_grades import apply_highway_grades
        return apply_highway_grades(frame, self.grades)

    def apply_to_seed(self, units):
        if not self.grades:
            return
        from ..decision_v4_1.rolling_unified_planner import normalize_grade_code
        for unit in units:
            if unit.grade_source in ("invalid", "conflict"):
                continue
            if normalize_grade_code(unit.highway_grade) != "unknown" and unit.grade_source != "route_inferred_l1":
                continue
            for entry in self.grades:
                if (entry.route_id == unit.route_id and (entry.start_m is None
                        or entry.start_m <= unit.start_m < unit.end_m <= entry.end_m)):
                    unit.highway_grade, unit.grade_source = entry.highway_grade, entry.grade_source

    def annotate(self, metrics):
        if not (self.grades or self.used_annual or self.used_total):
            return
        metrics["planning_knowledge_version"] = self.knowledge_version
        if self.used_total:
            metrics["budget_source"] = "project_memory"
        if self.used_annual and "annual_cap_sources" in metrics:
            metrics["annual_cap_sources"] = [
                "project_memory" if i in self.used_annual else source
                for i, source in enumerate(metrics["annual_cap_sources"])]


def resolve_premises(memory, meta, scope, origin, horizon):
    result = PlanningPremises(horizon)
    if memory is None:
        return result
    state = memory.state()
    if (memory.tenant != ("workspace", meta.project_id)
            or memory.versions != (meta.data_version, meta.parameter_version or "not_provided")):
        raise ValueError("stale_version_conflict")
    result.knowledge_version = state.knowledge_version
    if meta.parameters:
        result.project_caps = tuple(meta.parameters.planning.annual_yuan)
    conflicting = {mid for c in state.detect_conflicts() for mid in c.event_ids}
    grades = {}
    for event in state.records:
        if (event.status != "confirmed" or event.event_id in conflicting
                or (event.data_version, event.parameter_version) != memory.versions):
            continue
        s, payload = event.scope_summary, event.payload
        if isinstance(payload, Budget) and _covers(s, scope):
            index = payload.fiscal_year - origin - 1
            if payload.horizon_years == 1 and 0 <= index < horizon and event.valid(payload.fiscal_year):
                result.annual[index] = payload.budget_yuan
            elif (index == 0 and payload.horizon_years == horizon
                  and event.valid(origin+1) and event.valid(origin+horizon)):
                result.total = payload.budget_yuan
            if payload.annual_caps_yuan:
                for offset, cap in enumerate(payload.annual_caps_yuan):
                    if (cap is not None and 0 <= index + offset < horizon
                            and event.valid(payload.fiscal_year + offset)):
                        result.annual[index + offset] = cap
        grade = premise_grade(payload)
        if (not grade or not event.valid(origin+1) or not event.valid(origin+horizon)
                or (s.start_m is None) != (s.end_m is None) or s.start_m is not None and s.start_m < 0
                or s.lane or s.direction or s.segment_id or s.section):
            continue
        for route in meta.route_ids:
            if s.route not in (None, route) or scope.get("route") not in (None, route):
                continue
            key = (route, s.start_m, s.end_m)
            if s.route or key not in grades:
                grades[key] = HighwayGrade(route_id=route, start_m=s.start_m, end_m=s.end_m,
                                           highway_grade=grade, grade_source="engineer_confirmed")
    result.grades = sorted(grades.values(), key=lambda g: g.start_m is not None)
    return result
