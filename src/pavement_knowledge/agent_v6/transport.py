"""Native chat messages. Only the explicitly selected intranet transport opens a socket."""
from __future__ import annotations

from copy import deepcopy
from functools import lru_cache
from hashlib import sha256
from html import unescape
from http.client import HTTPException
import json
from math import isfinite
from pathlib import Path
import re
from time import monotonic
from typing import Protocol, get_args
from unicodedata import normalize

from ..agent_v5.orchestration_v5_4.privacy import PRIVATE_KEYS, _CREDENTIAL, _PATH, _PII, _RAW, private_payload
from ..agent_v5.orchestration_v5_5 import private_qwen as qwen
from ..agent_v5.orchestration_v5_5.private_qwen import Endpoint, InferenceError, MODEL, PrivateQwen, database
from .guardrails import KNOWLEDGE_TIERS, continue_forecast, horizon_in, requested, view_only
from .observability import CallUsage
from .schemas import (ARTIFACT_REF, TREATMENT_CODE, FieldSlice, Metric, ProjectParametersSummary, SupplementalTablesSummary,
                      ToolReceipt, real_request, split_handoff, split_host_cards)


def wire_bytes(value) -> bytes:
    """Use the same serialization for requests, the prefix digest and saved messages."""
    return json.dumps(value, ensure_ascii=False, allow_nan=False, separators=(",", ":")).encode("utf-8")


class ModelTransport(Protocol):
    def check_egress(self, messages: list[dict]) -> None: ...

    def complete(self, messages: list[dict], tools: list[dict]) -> dict: ...


_LOCAL = {"source_record_id", "source_locator", "source_file", "source_id", "source_sheet", "source_row",
          "file", "file_path", "storage_path", "relative_path", "sheet", "sheet_name", "cell", "column",
          "header", "headers", "raw_value", "raw_values_json", "raw_text", "raw_clause", "verbatim_text",
          "excerpt", "safe_snippet", "row_json", "fact_ids", "fact_id", "row_key", "detail_id", "derived_chunk"}
_LOCAL |= {key + "s" for key in _LOCAL}
_PRIVATE_FIELDS = PRIVATE_KEYS | _LOCAL
_ROAD_KEYS = {"route", "route_id", "route_display_name", "section", "year", "evaluation_year", "as_of_year",
              "segment_id", "direction", "lane", "start_m", "end_m", "start_stake_m", "end_stake_m",
              "路线", "路线编码", "路段", "检测年", "年份", "车道", "桩号", "起讫桩号", "起点桩号", "终点桩号"}
_SCORES = {"pqi", "pci", "pci_standard", "标准pci", "rqi", "rdi", "sri", "pbi", "pwi", "pssi", "mqi"}


def _measurement_keys(fields):
    keys = {normalize("NFKC", k).casefold().removesuffix("_t") for k in fields}
    scores = keys & _SCORES
    return len(scores) > 1 or bool(keys & _ROAD_KEYS and (scores or {"metric", "value"} <= keys))


def _measurement_table(value, *, is_table=None):
    """Preserve row context for document classifiers, including split columnar JSON."""
    def matches(fields, rows):
        return is_table(fields, rows) if is_table else _measurement_keys(fields)

    if isinstance(value, dict):
        if matches(value, (value,)):
            return True
        # A list of indicator names alone is a valid request or verification set.
        for key in ("data", "rows", "values", "records"):
            if not (rows := value.get(key)):
                continue
            for k in ("columns", "headers", "fields"):
                names = value.get(k)
                if (isinstance(names, list) and all(isinstance(v, str) for v in names)
                        and matches(names, rows if isinstance(rows, list) else (rows,))):
                    return True
        return any(_measurement_table(v, is_table=is_table) for v in value.values())
    if isinstance(value, list):
        if (len(value) > 1 and isinstance(value[0], list) and isinstance(value[1], list)
                and all(isinstance(v, str) for v in value[0]) and matches(value[0], value[1:])):
            return True
        return any(_measurement_table(v, is_table=is_table) for v in value)
    return False


_LOCAL_PATH = re.compile(
    r"(?:^|[\s'\"(\[（：:])(?:/(?:opt|etc|tmp|var|usr|home|Users|private|data|mnt|Volumes)/[^\s'\"<>]+"
    r"|[A-Za-z]:\\[^\s'\"<>]+"
    r"|(?:/[A-Za-z0-9._-]+){2,}\.(?:md|txt|csv|xlsx|xls|pdf|docx|json|jsonl|sqlite3?|db|parquet|py|yaml|yml|log))",
    re.I,
)


def _members(pairs):
    # Keep overwritten values visible to the scanner even in a duplicate-key fragment.
    obj = dict(pairs)
    return obj if len(obj) == len(pairs) else [obj, *({k: v} for k, v in pairs)]


def _fragments(text):
    """Scan independent fragments, including JSON quoted inside prose and escaped documents."""
    if "&" in text and (decoded := unescape(text)) != text:
        yield from _fragments(decoded)
    decoder = json.JSONDecoder(object_pairs_hook=_members)
    starts = '[{"' if "\\" in text else "[{"
    i = 0
    while i < len(text):
        if text[i] in starts:
            try:
                value, end = decoder.raw_decode(text, i)
            except json.JSONDecodeError:
                pass
            else:
                if not isinstance(value, str):
                    yield value
                    i = end
                    continue
                # A prose quote might end at the first key of an object. Always
                # inspect brackets inside that span as well as decoded escapes.
                if "\\" in text[i:end]:
                    yield value
        i += 1


def _private_ingress(value):
    """Shared data boundary for writes, restored wire messages and untrusted public text."""
    if private_payload(value) or _measurement_table(value):
        return True
    if isinstance(value, dict):
        return any(normalize("NFKC", k).casefold() in _PRIVATE_FIELDS or _private_ingress(k)
                   or _private_ingress(v) for k, v in value.items())
    if isinstance(value, (tuple, list)):
        return any(_private_ingress(v) for v in value)
    if isinstance(value, str):
        return bool(_LOCAL_PATH.search(normalize("NFKC", value)) or _pasted_table(value, scan_json=False)
                    or any(_private_ingress(part) for part in _fragments(value)))
    return False


_MEASURE_NUMBER = re.compile(r"[+-]?(?:\d+(?:\.\d+)?|\.\d+)(?:e[+-]?\d+)?%?", re.I)
_ROAD_CODE = re.compile(r"(?:[A-Z]+\d+|K\d+\+\d+(?:\.\d+)?)", re.I)


def _pasted_table(text, *, scan_json=True):
    if scan_json and any(_measurement_table(value) for value in _fragments(text)):
        return True
    lines = text.splitlines()
    if len(lines) < 2:
        return False
    header, previous = None, None
    for line in lines:
        line = normalize("NFKC", line).strip()
        if not line or re.fullmatch(r"[:\-\s|]+", line):
            continue
        explicit = bool(re.search(r"[,|;\t]", line))
        cells = [s.strip(" \"'") for s in re.split(r"[,|;\t]" if explicit else r"\s+", line.strip("| "))]
        if len(cells) < 2:
            header, previous = None, None
            continue
        # Headerless rows must consist entirely of repeated numeric/code columns.
        shape = tuple("n" if _MEASURE_NUMBER.fullmatch(c) else "id" if _ROAD_CODE.fullmatch(c) else None
                      for c in cells)
        if all(shape) and "n" in shape and shape == previous:
            return True
        previous = shape
        if header:
            width, scores, delimited = header
            if delimited and explicit and "n" in shape:
                return True
            # A space-separated sentence with two indicator names is not a header.
            if len(cells) == width and any(shape) and all(
                    shape[i] == "n" or cells[i].casefold() in {"", "-", "--", "na", "n/a", "null"}
                    for i in scores):
                return True
        names = [c.casefold().removesuffix("_t") for c in cells]
        short = all(re.fullmatch(r"[\w.%()/+-]{1,32}", h) for h in names)
        if (_measurement_keys(names) and (explicit or short)
                or explicit and short and _SCORES.intersection(names)):
            header = len(names), {i for i, h in enumerate(names) if h in _SCORES or h == "value"}, explicit
    return False


# A leaf is scalar, a tuple denotes a list of leaves, and a mapping names its
# only public descendants. Dynamic keys are reserved for per-version summaries.
def _fields(names):
    return dict.fromkeys(names.split())


_COUNTS = _fields("observed observed_zero missing_not_tested not_provided blank conflict not_available_at_origin "
                  "non_asphalt_excluded quality_blocked_excluded unavailable missing invalid")
# Measurement summaries are partial views. A count is an integer, a moment or
# length may be null, and no numeric slot can be used to transport free text.
_LENGTH = object()
_STATS = (dict.fromkeys(("count", "total", "observed", "missing", "missing_count", "raw_observed_count",
                         "quality_blocked_excluded", "length_covered_count"), int)
          | dict.fromkeys(("mean", "min", "max", "median", "weighted_mean"), float)
          | dict.fromkeys(("effective_length_m", "effective_length_km", "total_length_km"), _LENGTH)
          | {"state_counts": dict.fromkeys(_COUNTS, int)})
_PAVEMENT_STATS = dict.fromkeys(("asphalt", "cement", "unknown", "all"),
    {k: _STATS[k] for k in ("count", "mean", "median", "weighted_mean", "effective_length_km")})
_INDICATORS = get_args(Metric)
_LOC = _fields("route section direction lane start_m end_m segment_id source_year")
_GENERAL = _fields("as_of_year total_segments non_asphalt_excluded quality_blocked_excluded")
_PROJECT_PARAMETERS = dict.fromkeys(ProjectParametersSummary.model_fields) | {"custom_rate_methods": ()}
_SUPPLEMENTAL_TABLES = dict.fromkeys(SupplementalTablesSummary.model_fields) | {"roles_present": ()}
_PLAN = _fields("algorithm available_sections budget_yuan decay_model demand_count effective_budget_yuan "
                "forecast_backed horizon_years issue library_years metric model monitored_count plan_level "
                "price_basis priority_rule requested_budget_yuan requested_horizon scheduled_sections selected_available "
                "solver_status spend_yuan strategy total_yuan requested_metric requested_strategy weight_regime")
_QUANTILES = _fields("p25 p50 p75")
_WORKFLOW = {
    "background_job": _fields("job_id job_type status progress cancelled_at_progress exit_reason "
                              "stale_for_active_scope as_of_year budget_yuan count active result_kind row_count "
                              "valid_values forecastable_segments horizon_years plan_level candidate_count scenario_count "
                              "verified_count l1_only_count strategy_mismatch_count memory_conflict_count"),
    "hitl_request": _fields("request_id kind status approved timeout fallback_policy replayed expires_at"),
}
_METRICS = {
    **_WORKFLOW,
    "preflight_audit": _fields("verified_count"),
    "scenario_plan": _fields("horizon_years plan_level scenario_count l1_only_count strategy_mismatch_count memory_conflict_count"),
    "project_memory": _fields("knowledge_version confirmed_count proposed_count conflict_count stale_count as_of_year"),
    "historical_cases": _fields("cohort_total parent_corridor_count unit_subcase_count delta_available_count "
        "right_censored_ratio as_of_year excluded_route_count excluded_block_count is_causal_effect_claimed "
        "is_confirmed_contract_assumed historical_adoption_not_normative_applicability")
        | dict(grade_counts=_fields("A B C D"), pre_pci_quantiles=_QUANTILES,
               observed_pci_delta_quantiles=_QUANTILES, observed_pqi_delta_quantiles=_QUANTILES),
    "inventory": _GENERAL | _fields("data_version parameter_version project_non_asphalt_excluded raw_observed_count "
        "record_count scoped_exclusions") | dict(state_counts=_COUNTS, years=(), versions=(), directions=(),
                                                lanes=(), routes=(), sections=(), project_parameters_summary=_PROJECT_PARAMETERS,
                                                supplemental_tables=_SUPPLEMENTAL_TABLES),
    "measured_query": _STATS | dict(record_count=int, group_by=(), as_of_year=int, metrics=(),
                                   pavement_type=None, by_pavement_type=_PAVEMENT_STATS, by_score_version={"*": _STATS},
                                   by_metric={"*": _STATS | dict(by_score_version={"*": _STATS},
                                                                  by_pavement_type=_PAVEMENT_STATS)}),
    "normative_refs": _fields("verified_anchors as_of_year reranked_count"),
    "project_documents": _fields("eligible_count as_of_year max_doc_year list_only availability_unknown_excluded reranked_count"),
    "cell_trace": _fields("verified_count") | dict(as_of_year=int),
    "readiness": _GENERAL | _fields("adjacent_pairs baseline_segments") | dict(
        levels=_fields("L1 L2 L3"), missing=(), parameter_status=_fields("budget_available width_m project_unit_prices"),
        project_parameters_summary=_PROJECT_PARAMETERS),
    "forecast": _GENERAL | _fields("availability decay_model forecastable_segments horizon_years missing_baseline_segments "
                                 "model valid_values traffic_scenarios"),
    "plan": _GENERAL | _PLAN | dict(counts=_fields("储备 待核 拟安排"), support=_fields("projected_units score_units")),
    "screening": _GENERAL | _fields("candidate_count treatment_id voi_budget_yuan voi_objective spent_yuan") | dict(
        triage=_fields("rehab_review_queue preventive_candidate verify_baseline routine_monitoring")),
    "comparison": _fields("scenario_count"),

    None: _fields("skill_id reference"),
}
_PACKAGES = _fields("package package_id segment_id objective cost_yuan spent_yuan")
_ITEMS = {
    "forecast": _fields("year pci pci_min pci_max"),
    "screening": _fields("treatment_id region Bel Pl") | dict(min_verification_set=()),
    "plan": _fields("year method method_id treatment_id cost_yuan estimate_yuan category status benefit score"),
}
_DELTA = _GENERAL | _PLAN | _fields("valid_values forecastable_segments candidate_count spent_yuan voi_objective")
_GRADE_VALUE = object()  # A numeric threshold or an enumerated list of eligible systems.
_CONDITION = _fields("field operator unit deontic_level pretreatment_code resolved_by threshold l2_core_required") | dict(
    value=(), value_from=_fields("field offset"), supersedes_codes=(),
    grade_values=dict.fromkeys("expressway class_1 class_2 class_3 class_4".split(), _GRADE_VALUE),
    when=_fields("highway_grade treatment_application_mode"))
_RULE = _fields("rule_id source_clause_id treatment_id deontic_level rule_modality effective_year") | dict(
    referenced_indicators=(), conditions_ast=dict(logic=None, conditions=(_CONDITION,)))
_EDGE = _fields("edge_id from_clause_id relation_type to_id")
_PREVIEW = {
    **_WORKFLOW,
    "preflight_audit": _fields("verified metric"),
    "scenario_plan": _fields("scenario level priority_rank status L2 L3"),
    "project_memory": _fields("event_id status kind knowledge_kind knowledge_version valid_from_year "
        "valid_until_year stale conflict") | dict(premise=_fields(
            "treatment_id unit_price_yuan_m2 budget_yuan horizon_years fiscal_year metric min_score "
            "highway_grade canonical_meaning unit score_version reason_code")),
    "project_documents": _fields("doc_id kind source_year available_year availability_status locator ocr "
        "scope_match topic_guidance knowledge_kind") | dict(matched_terms=(), retrieval_channels=()),
    "historical_cases": _fields("case_id case_level treatment_id decision_cutoff_year after_eval_year "
        "pre_structure_category pre_pci_band observed_pci_delta case_quality_grade truncation_status"),
    "inventory": _fields("rows selected record_count total_segments") | dict(years=(), routes=(), state_counts=_COUNTS),
    "measured_query": _STATS | _fields("route section direction lane year segment_id state metric score_version pavement_type"),
    "cell_trace": _fields("index verified status mismatch_reason count"),
    "normative_refs": _fields("standard_code clause_id clause_number clause_title review_status anchor_verified valid_from kind "
        "effective_year parent_clause_id prev_clause_id next_clause_id")
        | dict(tags=(), table_headers=(), related_edges=(_EDGE,), matched_rules=(_RULE,), retrieval_channels=(),
               neighbors=(_fields("clause_id clause_number anchor_verified"),)),
    "readiness": _LOC | _fields("adjacent_pairs baseline_available reason"),
    "forecast": _LOC | _fields("as_of_year knowledge_kind adjacent_pairs reason") | dict(yearly=(_ITEMS["forecast"],)),
    "plan": _LOC | _fields("L2 L3 allocated_yuan area_m2 category comparable_count comparison_year condition_ranking "
        "construction_section demand_year estimate_yuan level method method_id priority_rank status technical_count year")
        | dict(options=(_ITEMS["plan"],), pending=(), orders=(_PACKAGES,), selected_packages=(_PACKAGES,)),
    "screening": _LOC | _fields("L1 L2 L3 candidate_state") | dict(
        indicator_sources=dict.fromkeys("PCI PQI RQI RDI SRI PBI PWI PSSI".split(), {"state": None}),
        missing_indicators=(), conflicting_indicators=(), voi_ranking=(_PACKAGES,),
        treatments=(_ITEMS["screening"],), selected_packages=(_PACKAGES,)),
    "comparison": _fields("baseline alternative note parameter delta_parameter") | dict(
        changed_constraints=(), delta=_DELTA, sensitivity=_DELTA),
    None: _fields("text"),
}
for _report in ("subagent_report", "review_report"):
    _METRICS[_report] = _fields("subagent_id role status outcome verdict same_family_warning") | dict(qualifiers=())
    _PREVIEW[_report] = _fields("subagent_id role status outcome report_artifact_id") | dict(
        missing_evidence=(), verified_facts=(_fields("artifact_id knowledge_kind qualifier row_count"),),
        review_verdict=_fields("verdict same_family_warning") | dict(checked_artifact_ids=(),
            findings=(_fields("finding_id severity category evidence_ref fix_condition"),)))

for _kind, _items in _ITEMS.items():
    _PREVIEW[_kind]["field_slice"] = dict(field=None, offset=None, total=None, items=(_items,))

_ISSUES = set("metrics_summary_truncated tool_budget_exceeded branch_incomplete stale_job_result job_not_deliverable cancelled_job_result memory_conflict stale_project_memory budget_exceeded rejected_treatment "
              "dense_model_unavailable reranker_unavailable availability_unknown_excluded standard_quarantined "
              "small_sample_cohort lineage_unavailable quality_blocked_excluded missing_baseline ambiguous_baseline not_available_at_origin "
              "no_model_support no_adjacent_pair original_unavailable annual_only metric_mismatch strategy_mismatch "
              "projected_units_gap score_units_gap strategy_unavailable planning_gap no_eligible_sections".split())


def receipt_fields(receipt):
    kind = receipt.artifact_kind
    metrics = _METRICS.get(kind, {})
    if kind == "measured_query":
        # Materialize the wildcard only for supported indicators. Version labels
        # below each indicator still use the original per-version projection.
        metrics = metrics | {"by_metric": dict.fromkeys(_INDICATORS, metrics["by_metric"]["*"])}
        if receipt.metrics.get("pavement_type") not in ("asphalt", "cement", "all"):
            metrics.pop("pavement_type")
        names = receipt.metrics.get("metrics")
        if (not isinstance(names, list) or not 1 <= len(names) <= len(_INDICATORS)
                or any(m not in _INDICATORS for m in names) or len(set(names)) != len(names)):
            metrics.pop("metrics")
        if "as_of_year" in receipt.metrics:
            year = receipt.metrics["as_of_year"]
            if type(year) is not int or not 1900 <= year <= 2200:
                metrics.pop("as_of_year")
    if kind == "inventory" and "supplemental_tables" in receipt.metrics:
        try:
            SupplementalTablesSummary.model_validate(receipt.metrics["supplemental_tables"])
        except ValueError:
            # The runtime and independent wire verifier both use this allowlist. A forged
            # role or a prose-valued count invalidates the entire optional summary.
            metrics = {k: v for k, v in metrics.items() if k != "supplemental_tables"}
    preview = _PREVIEW.get(kind, {})
    if (kind == "measured_query" and not receipt.metrics.get("group_by")) or (
            kind is None and receipt.tool_name != "load_skill"):
        preview = {}
    return metrics, preview | _fields("artifact_row_index _omitted_fields")


def _project(value, fields):
    if fields is _GRADE_VALUE:
        if isinstance(value, list):
            return [v for v in value if isinstance(v, str) and re.fullmatch(r"[a-z][a-z0-9_]{0,48}", v)]
        return value if type(value) in (float, int) else None
    if isinstance(fields, tuple):
        return [_project(v, fields[0] if fields else None) for v in value] if isinstance(value, list) else []
    if isinstance(fields, dict):
        if not isinstance(value, dict):
            return {}
        result = {}
        for k, v in value.items():
            if k not in fields and ("*" not in fields or not isinstance(k, str) or k.casefold() in _PRIVATE_FIELDS):
                continue
            slot = fields.get(k, fields.get("*"))
            if slot is int and (type(v) is not int or v < 0):
                continue
            if (slot is float or slot is _LENGTH) and v is not None:
                if (type(v) not in (float, int) or type(v) is float and not isfinite(v)
                        or slot is _LENGTH and v < 0):
                    continue
            result[k] = _project(v, slot)
        return result
    return None if isinstance(value, (dict, list)) else value


@lru_cache(maxsize=1)
def _published_labels():
    """An approved column label or heading is metadata. Arbitrary input strings are not."""
    from ..agent_v5.domain_search import _rows
    labels = set()
    for row in _rows("clauses"):
        if row["review_status"] == "approved":
            labels.add(row["section_title"])
            labels.update(h for h in row["table_headers"] if len(h) <= 36 and "\n" not in h)
    return labels


# String-valued leaves are opt-in. Numeric slots cannot carry prose disguised as a value.
_KNOWLEDGE_CODES = {
    "roles_present": "traffic|structure|section",
    "doc_id": r"[a-f0-9]{64}", "case_id": r"case_[a-f0-9]{16}", "event_id": r"mem_[a-f0-9]{32}",
    "knowledge_version": r"kv_[0-9]{4,}", "treatment_id": TREATMENT_CODE,
    "standard_code": r"(?:JTG|GB|DB[0-9]*)(?:/T)? ?[A-Z0-9.-]{3,24}|SYNTH",
    "clause_number": r"[附录表图条第章节A-Za-z0-9.()（） -]{1,40}", "valid_from": r"[0-9]{4}-[0-9]{2}-[0-9]{2}",
    "review_status": "approved", "relation_type": "CONFLICTS_WITH|EXCLUDES|REQUIRES|DEFINES|REFERENCES",
    "retrieval_channels": "exact|bm25|fts5|dense", "knowledge_kind": "project_document|project_memory",
    "scope_match": "segment|region|route|project", "availability_status": "known|unknown", "case_quality_grade": "[A-D]",
    "case_level": "parent_corridor_case|unit_subcase", "pre_pci_band": r"\[[0-9]{1,3},[0-9]{1,3}[)\]]",
    "pre_structure_category": "bridge|tunnel|subgrade|unknown", "truncation_status": r"[a-z][a-z_]{0,63}",
    "status": "proposed|confirmed|rejected|archived|superseded", "metric": "PCI|PQI|RQI|RDI|SRI",
    "canonical_meaning": "start_m|end_m|route_id|section|direction|lane|segment_id|year|as_of_year|"
                         "pci_standard_t|pci|pqi|rqi|rdi|sri|pbi|pwi|pssi",
    "score_version": r"[vV]?[0-9]{1,4}(?:[.][0-9]{1,3}){0,2}|[A-Z]", "reason_code": r"[a-z][a-z_]{0,39}",
    "unit": r"m|km|cm|mm|%|pct|0[.]1mm|index_0_100", "operator": ">=|<=|=|<|>|between_upper_open|in",
    "logic": "all|any", "kind": "climate|traffic|maintenance|inspection|standard|planning|other|"
        "normative_clause|custom_unit_price|annual_budget_cap|performance_target|confirmed_field_definition|"
        "rejected_treatment|engineering_note",
}
for _key in ("clause_id", "source_clause_id", "from_clause_id", "to_id", "parent_clause_id", "prev_clause_id",
             "next_clause_id"):
    _KNOWLEDGE_CODES[_key] = r"CLS_[A-Za-z0-9_]{1,100}"
for _key in ("rule_id", "edge_id", "deontic_level", "rule_modality", "referenced_indicators", "field",
             "pretreatment_code", "resolved_by", "highway_grade", "treatment_application_mode", "supersedes_codes",
             "tags", "threshold", "value", "expressway", "class_1", "class_2", "class_3", "class_4"):
    _KNOWLEDGE_CODES[_key] = r"[A-Za-z][A-Za-z0-9_]{0,100}"


def public_knowledge_value(key, value):
    if not isinstance(value, str):
        return value is None or type(value) in (bool, float, int)
    if key in {"clause_title", "table_headers"}:
        return value in _published_labels()
    if key == "topic_guidance":
        from ..agent_v5.regional_materials import TOPICS
        return any(v[-1] == value for v in TOPICS.values())
    if key in {"locator", "matched_terms"}:
        from .knowledge_index import _LOCATOR, _DOMAIN_WORDS
        return value in _DOMAIN_WORDS if key == "matched_terms" else value == "目录" or bool(_LOCATOR.fullmatch(value))
    return key in _KNOWLEDGE_CODES and bool(re.fullmatch(_KNOWLEDGE_CODES[key], value))


def _knowledge_values(value, key=""):
    if isinstance(value, dict):
        return {k: _knowledge_values(v, k) for k, v in value.items()
                if isinstance(v, (dict, list)) or public_knowledge_value(k, v)}
    if isinstance(value, list):
        return [_knowledge_values(v, key) for v in value if isinstance(v, dict) or public_knowledge_value(key, v)]
    return value


def knowledge_cursor(args):
    # Filters, arbitrary sort keys and character offsets can refer to local-only
    # text. Never forward them as part of a model-visible cursor.
    if (not args or not isinstance(args.get("artifact_id"), str)
            or not re.fullmatch(r"art_[a-f0-9]{16}", args["artifact_id"])
            or not set(args) <= {"artifact_id", "offset", "limit", "field_offset"}
            or any(type(v) is not int or v < 0 for k, v in args.items() if k != "artifact_id")):
        return None
    return args


def _workflow_view(row, kind):
    from .async_jobs import KINDS
    from .hitl_queue import HitlKind
    from typing import get_args
    codes = {"kind": get_args(HitlKind), "job_type": KINDS, "result_kind": KINDS.values(),
             "status": ("queued", "running", "completed", "failed", "cancelled", "interrupted_recoverable",
                        "pending", "approved", "expired", "rejected", "input_received"),
             "plan_level": ("L1", "L2", "L3"),
             "fallback_policy": ("hold_l1_only", "pause_dependent_steps"),
             "exit_reason": ("scope_conflict", "user_cancelled", "worker_cancelled", "owner_lost")}
    view = {}
    for key, value in row.items():
        if key not in _WORKFLOW[kind] or value is None:
            continue
        if key in codes:
            if isinstance(value, str) and value in codes[key]:
                view[key] = value
        elif key in ("job_id", "request_id"):
            prefix = "job" if key == "job_id" else "hitl"
            if isinstance(value, str) and re.fullmatch(prefix + r"_[a-f0-9]{32}", value):
                view[key] = value
        elif type(value) in (int, float, bool):
            view[key] = value
    return view


def _safe_document_snippet(value, secret=None):
    from .knowledge_index import scrub_project_document_excerpt
    return (isinstance(value, str) and 0 < len(value) <= 320 and not (secret and secret in value)
            and scrub_project_document_excerpt(value) == value
            and not _private_ingress(value) and not _host_private(value))


def sanitize_receipt_for_egress(receipt: ToolReceipt, *, allow_intranet_document_excerpts: bool = False,
                                secret=None) -> ToolReceipt:
    """Idempotent public view. The local artifact retains the original records and locators."""
    metrics, preview = receipt_fields(receipt)
    rows = [_project(row, preview) for row in receipt.preview]
    for index, row in enumerate(rows, receipt.pagination.offset if receipt.pagination else 0):
        if receipt.artifact_kind == "cell_trace":
            row.setdefault("index", index)
        if "field_slice" in row:
            part = FieldSlice.model_validate(row["field_slice"])
            if part.field != {"screening": "treatments", "plan": "options", "forecast": "yearly"}.get(receipt.artifact_kind):
                raise ValueError("明细分片与成果类型不匹配")
    data = receipt.model_dump(mode="json")
    data.update(metrics=_project(receipt.metrics, metrics), preview=[r for r in rows if r], provenance=[],
                issues=[dict(code=i.code, message=i.code) for i in receipt.issues if i.code in _ISSUES])
    if "project_parameters_summary" in data["metrics"]:
        try:
            ProjectParametersSummary.model_validate(data["metrics"]["project_parameters_summary"])
        except ValueError:
            # A forged scalar or list member cannot smuggle prose through an allowed field.
            del data["metrics"]["project_parameters_summary"]
    if receipt.artifact_kind in _WORKFLOW:
        kind = receipt.artifact_kind
        if receipt.tool_name not in {"submit_background_job", "manage_background_job", "request_human_confirmation"}:
            raise ValueError("未注册的作业或确认工具")
        if (kind == "hitl_request" or not receipt.ok or receipt.tool_name != "manage_background_job"
                or not re.fullmatch(r"art_[0-9a-f]{16}", receipt.artifact_id or "")
                or receipt.metrics.get("status") != "completed" or receipt.metrics.get("stale_for_active_scope")):
            data["artifact_id"] = None
        data.update(summary=f"{kind} · {receipt.status}", pagination=None,
                    metrics=_workflow_view(receipt.metrics, kind),
                    preview=[view for r in receipt.preview if (view := _workflow_view(r, kind))])
        if data["error"]:
            code = data["error"]["code"]
            code = code if code in _ISSUES else "tool_error"
            data["error"] = dict(code=code, message=code, retryable=False)
    if receipt.artifact_kind in KNOWLEDGE_TIERS:
        rows = _knowledge_values(rows)
        # The ordinary preview allowlist (also used for filters and auditing)
        # never grants access to prose. This capability is restricted to one tier.
        if (allow_intranet_document_excerpts is True and receipt.artifact_kind == "project_documents"
                and not receipt.metrics.get("list_only")):
            for original, row in zip(receipt.preview, rows, strict=True):
                snippet = original.get("safe_snippet")
                if _safe_document_snippet(snippet, secret):
                    row["safe_snippet"] = snippet
        data["preview"] = [r for r in rows if r]
        data["metrics"] = _knowledge_values(data["metrics"])
        data["summary"] = f"{receipt.artifact_kind} · {receipt.status}"
        if page := data["pagination"]:
            page["next_args"] = knowledge_cursor(page["next_args"])
    return ToolReceipt.model_validate(data)


# Host identifiers only. User request bodies never go through this mask.
_HOST_ID = re.compile(r"(?<![A-Za-z0-9_])(?:(?:art|grp|case|sub_(?:evidence|normative|review))_[a-f0-9]{16}|"
                      r"(?:mem|evt|job|hitl)_[a-f0-9]{32}|call_[A-Za-z0-9_-]{16,64}|"
                      r"[a-f0-9]{24}|[a-f0-9]{32}|[a-f0-9]{64})(?![A-Za-z0-9_])")


def _host_private(value):
    if isinstance(value, dict):
        return any(not isinstance(k, str) or normalize("NFKC", k).casefold() in PRIVATE_KEYS
                   or _host_private(k) or _host_private(v) for k, v in value.items())
    if isinstance(value, (list, tuple)):
        return any(_host_private(v) for v in value)
    if isinstance(value, str):
        text = _HOST_ID.sub("HOST_ID", value)
        return bool(private_payload(text) or _LOCAL_PATH.search(text)
                    or any(_private_ingress(obj) for obj in _fragments(unescape(text))))
    return private_payload(value)


_TRACE_LOCATORS = frozenset({"fact_id", "fact_ids", "row_key", "row_keys"})
_HOST_TAG = re.compile(r"<\s*/?\s*(?:pending_events|agent_status|project_memory|experience_hints|handoff|"
                       r"user_request|delivery_check|review_feedback|system)\b", re.I)


def _assistant_pii(text, strict):
    text = _HOST_ID.sub("ID", text)
    for match in _PII.finditer(text):
        # A contiguous fractional part of a decimal statistic is not a phone token.
        i = match.start()
        if (not strict and i >= 2 and text[i-1] == "." and text[i-2].isdecimal()
                and len(match[0]) == 11 and match[0].isdecimal()):
            continue
        return True
    return False


def private_write_arguments(value):
    """Check memory/confirmation input. Only schema-bound references may look like phones."""
    if isinstance(value, str):
        try:
            value = json.loads(value, object_pairs_hook=qwen._unique)
        except json.JSONDecodeError:
            return _private_ingress(value)
    if not isinstance(value, dict):
        return _private_ingress(value)
    args = dict(value)
    for key in ("source_artifact_ids", "evidence_artifact_ids"):
        ids = args.get(key)
        if isinstance(ids, list) and all(isinstance(v, str) and ARTIFACT_REF.fullmatch(v) for v in ids):
            del args[key]
    for key, prefix in (("memory_event_id", "mem_"), ("request_id", "hitl_")):
        ref = args.get(key)
        if isinstance(ref, str) and ref.startswith(prefix) and _HOST_ID.fullmatch(ref):
            del args[key]
    return _private_ingress(args)


def _private_trace_arguments(raw, secret):
    """Only the native locator names are public. Values retain the untrusted-input boundary."""
    try:
        args = json.loads(raw, object_pairs_hook=qwen._unique)
    except (TypeError, ValueError, RecursionError):
        return True
    if not isinstance(args, dict):
        return True
    for key in _TRACE_LOCATORS.intersection(args):
        values = args.pop(key)
        if values is None:
            continue
        locators = values if isinstance(values, list) else [values]
        for value in locators:
            if (not isinstance(value, str) or _private_assistant_strict(value, secret)
                    or not _HOST_ID.fullmatch(value) and _private_ingress(value)):
                return True
        if len(locators) > 1 and _pasted_table("\n".join(locators), scan_json=False):
            return True
    if _private_assistant_strict(args, secret):
        return True
    if isinstance(args.get("artifact_id"), str) and ARTIFACT_REF.fullmatch(args["artifact_id"]):
        del args["artifact_id"]
    return _private_ingress(args)


def _private_assistant(value, secret, *, strict=False):
    """Interpret the protocol only at the message root, never inside quoted JSON."""
    calls = value.get("tool_calls") if isinstance(value, dict) else None
    if isinstance(calls, list):
        screened = []
        for call in calls:
            fn = call.get("function") if isinstance(call, dict) else None
            if isinstance(fn, dict) and fn.get("name") == "trace_source_cells" and call.get("type") == "function":
                if _private_trace_arguments(fn.get("arguments"), secret):
                    return True
                call = dict(call, function={k: v for k, v in fn.items() if k != "arguments"})
            screened.append(call)
        value = dict(value, tool_calls=screened)
    return _assistant_payload(value, secret, strict=strict)


def _assistant_payload(value, secret, *, strict=False):
    """Model summaries may use tables and citations. Secrets and source fields stay local."""
    if isinstance(value, dict):
        return any(not isinstance(k, str) or normalize("NFKC", k).casefold() in _PRIVATE_FIELDS
                   or strict and k == "missing_evidence" and _private_ingress(v)
                   or _assistant_payload(k, secret, strict=strict)
                   or _assistant_payload(v, secret, strict=strict) for k, v in value.items())
    if isinstance(value, (list, tuple)):
        return any(_assistant_payload(item, secret, strict=strict) for item in value)
    if type(value) is int:
        return bool(_PII.search(str(value)))
    if not isinstance(value, str):
        return False
    text = normalize("NFKC", unescape(value) if strict else value)
    if ((secret and (secret in value or secret in text)) or _assistant_pii(text, strict)
            or _HOST_TAG.search(text)
            or any(p.search(text) for p in (_CREDENTIAL, _PATH, _RAW))):
        return True
    if strict:
        fields = re.findall(r"""(?<![a-z0-9_])([a-z][a-z0-9_]*)['"]?\s*[:=]""", text.casefold())
        if _PRIVATE_FIELDS.intersection(fields) or _pasted_table(text, scan_json=False):
            return True
    return bool(_LOCAL_PATH.search(text) or any(
        strict and _measurement_table(obj) or _assistant_payload(obj, secret, strict=strict)
        for obj in _fragments(value)))


def _private_assistant_strict(value, secret):
    """Model prose may cite clauses. Check actual source fields and tables at every JSON boundary."""
    return _measurement_table(value) or _private_assistant(value, secret, strict=True)


def _private_delegation(value, secret=None):
    """Only an independent reviewer's candidate answer originated as assistant prose."""
    try:
        if isinstance(value, str):
            try:
                value = json.loads(value, object_pairs_hook=qwen._unique)
            except json.JSONDecodeError:
                # Malformed arguments still face the full untrusted-input boundary.
                return _private_ingress(value) or _private_assistant_strict(value, secret)
        if not isinstance(value, dict):
            return _private_ingress(value)
        args = deepcopy(value)
        branches = args.get("branches") or [args]
        for branch in branches if isinstance(branches, list) else ():
            if not isinstance(branch, dict) or branch.get("role") != "delivery_reviewer":
                continue
            candidate = branch.get("candidate_delivery")
            if isinstance(candidate, dict) and isinstance(candidate.get("answer"), str):
                if _private_assistant_strict(candidate.pop("answer"), secret):
                    return True
        return _private_ingress(args)
    except (RecursionError, ValueError):
        return True


def private_tool_arguments(reply, secret=None):
    """Screen trace locators and writes before any copy enters the durable assistant log."""
    calls = reply.get("tool_calls")
    for call in calls if isinstance(calls, list) else ():
        fn = call.get("function") if isinstance(call, dict) else None
        if isinstance(fn, dict) and fn.get("name") == "trace_source_cells":
            try:
                if _private_trace_arguments(fn.get("arguments"), secret):
                    return True
            except RecursionError:
                return True
        if isinstance(fn, dict) and fn.get("name") in {"propose_project_memory", "request_human_confirmation", "delegate_subagent"}:
            try:
                args = fn.get("arguments")
                if (_private_delegation(args, secret) if fn["name"] == "delegate_subagent"
                        else private_write_arguments(args)):
                    return True
            except (RecursionError, ValueError):
                return True
    return False


SPECIALIST_INTRO = "你是道路养护只读专家 {role}。"


def _check_egress(messages, secret=None, *, allow_intranet_document_excerpts: bool = False,
                  live_document_ids=None):
    """Apply the same projection at the wire boundary, including restored conversations."""
    if secret and secret.encode() in wire_bytes(messages):
        raise InferenceError("privacy")
    live = None
    for position, msg in enumerate(messages):
        content = msg.get("content") or ""
        if msg["role"] == "user":
            try:
                card, memory, request = split_host_cards(content)
                if memory and (position > int(messages[0]["role"] == "system") or _host_private(memory)):
                    raise InferenceError("privacy")
                body, _, status = request.partition("</user_request>")
                value = [unescape(body.removeprefix("<user_request>")), _HOST_ID.sub("ID", unescape(status))]
                decisions = card.pop("decisions", [])
                reviewer = (position == 1 and messages[0]["role"] == "system"
                            and messages[0]["content"].startswith(SPECIALIST_INTRO.format(role="delivery_reviewer"))
                            and content.startswith("<user_request>") and content.endswith("</user_request>"))
                private = _private_delegation(value[0], secret) if reviewer else _private_ingress(value[0])
                if (private or _host_private(value[1])
                        or _private_assistant(decisions, secret) or _host_private(card)):
                    raise InferenceError("privacy")
            except (ValueError, RecursionError):
                raise InferenceError("privacy") from None
            if secret and any(secret in text for text in value):
                raise InferenceError("privacy")
        elif msg["role"] == "tool":
            try:
                value, end = json.JSONDecoder(object_pairs_hook=qwen._unique).raw_decode(content)
                if not isinstance(value, dict) or _host_private(content[end:]) or _host_private(value):
                    raise InferenceError("privacy")
                if value != {"ok": True}:
                    receipt = ToolReceipt.model_validate(value)
                    for row in receipt.preview:
                        if "safe_snippet" not in row:
                            continue
                        if (allow_intranet_document_excerpts is not True
                                or receipt.artifact_kind != "project_documents" or receipt.metrics.get("list_only")
                                or not _safe_document_snippet(row["safe_snippet"], secret)):
                            raise InferenceError("privacy")
                        if live_document_ids is not None:
                            if live is None:
                                live = live_document_ids()
                            if not isinstance(row.get("doc_id"), str) or row["doc_id"] not in live:
                                raise InferenceError("privacy")
                    if sanitize_receipt_for_egress(receipt, secret=secret,
                            allow_intranet_document_excerpts=allow_intranet_document_excerpts) != receipt:
                        raise InferenceError("privacy")
            except (ValueError, RecursionError):
                raise InferenceError("privacy") from None
        elif msg["role"] == "assistant":
            try:
                if _private_assistant(msg, secret) or private_tool_arguments(msg, secret):
                    raise InferenceError("privacy")
            except RecursionError:
                raise InferenceError("privacy") from None
            continue
        else:
            continue
        if secret and secret.encode() in wire_bytes(value):
            raise InferenceError("privacy")


def _assistant(choice):
    message, finish = choice["message"], choice["finish_reason"]
    calls = message.get("tool_calls") or []
    if finish != ("tool_calls" if calls else "stop"):
        raise InferenceError("incomplete")
    if (message.get("role") != "assistant" or not isinstance(calls, list)
            or any(message.get(k) is not None and not isinstance(message[k], str)
                   for k in ("content", "reasoning_content"))
            or not (calls or (message.get("content") or "").strip())):
        raise InferenceError("invalid")
    ids = set()
    for call in calls:
        fn = call["function"]
        if (call["type"] != "function" or not isinstance(call["id"], str) or not call["id"]
                or call["id"] in ids or not isinstance(fn["name"], str)
                or not isinstance(fn["arguments"], str)):
            raise InferenceError("invalid")
        ids.add(call["id"])
    return {k: v for k, v in message.items() if k in ("role", "content", "reasoning_content", "tool_calls")}


class IntranetQwenTransport(PrivateQwen):
    """One atomic reservation per physical request, including timeouts and invalid replies."""

    def __init__(self, state_dir, *, session_id="cli", max_calls=12, surge=False, thinking=True, endpoint=None,
                 flags=None, ledger_scope="agent-v6-stage1", allow_intranet_document_excerpts: bool = False,
                 max_tokens: int = 12288):
        if type(max_tokens) is not int or not 1 <= max_tokens <= 32768:
            raise ValueError("max_tokens 须为 1 到 32768 之间的整数")
        self.max_tokens = max_tokens
        if type(allow_intranet_document_excerpts) is not bool:
            raise ValueError("内网资料摘录开关须为布尔值")
        self.allow_intranet_document_excerpts = allow_intranet_document_excerpts
        self.live_document_ids = self.document_view = None
        super().__init__(Path(state_dir) / "v6_qwen.sqlite3", endpoint or Endpoint.load(surge=surge),
                         max_calls=max_calls, scope=ledger_scope)
        self.session_hash = sha256(session_id.encode()).hexdigest()
        self.thinking = flags.enable_thinking if flags else thinking
        self.parallel_tool_calls = flags.enable_parallel_tool_calls if flags else True
        self.last_usage = CallUsage(model=MODEL)
        self.turn_index = None
        self.physical_calls = 0

    def check_egress(self, messages):
        _check_egress(messages, self.endpoint.secret,
                      allow_intranet_document_excerpts=self.allow_intranet_document_excerpts,
                      live_document_ids=self.live_document_ids)
        if self.document_view and self.document_view(messages) != messages:
            raise InferenceError("privacy")

    def complete(self, messages, tools):
        self.last_usage = CallUsage(model=MODEL)
        self.check_egress(messages)
        body = wire_bytes(dict(model=MODEL, stream=False, temperature=0, max_tokens=self.max_tokens,
                               thinking={"type": "enabled" if self.thinking else "disabled"},
                               reasoning_effort="medium" if self.thinking else "none",
                               chat_template_kwargs={"preserve_reasoning": True},
                               tools=tools, tool_choice="auto", parallel_tool_calls=self.parallel_tool_calls, messages=messages))
        if self.endpoint.secret.encode() in body:
            raise InferenceError("privacy")
        turn = self.turn_index or sum(m["role"] == "user" and not (m.get("content") or "").startswith("<delivery_check>")
                                     for m in messages)
        # V5's _send expects a single fixed finish reason. Native ReAct permits either
        # stop or tool_calls, so select it from the validated assistant message.
        seq = self._reserve(self.session_hash, turn, body)
        self.physical_calls += 1
        started = monotonic()
        outcome, usage = "interrupted", {}
        code = digest = returned = finish = None
        try:
            code, data = qwen._exchange(self.endpoint, body)
            if code != 200:
                raise InferenceError(f"http_{code}")
            if len(data) > 2_000_000:
                raise InferenceError("oversize")
            digest = sha256(data).hexdigest()
            response = json.loads(data, object_pairs_hook=qwen._unique)
            if response["model"] != MODEL:
                raise InferenceError("wrong_model")
            returned = MODEL
            if isinstance(response.get("usage"), dict):
                usage = response["usage"]
            choice, = response["choices"]
            message = _assistant(choice)
            if self.endpoint.secret.encode() in wire_bytes(message):
                raise InferenceError("invalid")
            finish, outcome = choice["finish_reason"], "ok"
            return message
        except InferenceError as exc:
            outcome = str(exc)
            raise
        except (OSError, HTTPException, ValueError, KeyError, TypeError, AttributeError, RecursionError) as exc:
            outcome = "transport" if isinstance(exc, (OSError, HTTPException)) else "invalid"
            raise InferenceError(outcome) from None
        finally:
            self.last_usage = CallUsage.from_native(usage, MODEL, finish or outcome, (monotonic()-started)*1000)
            counts = [v if type(v := usage.get(k)) is int and 0 <= v <= 10_000_000 else None
                      for k in ("prompt_tokens", "completion_tokens", "total_tokens")]
            with database(self.path) as db:
                db.execute("""UPDATE calls SET outcome=?,code=?,returned=?,finish=?,prompt_tokens=?,
                           completion_tokens=?,total_tokens=?,latency_ms=?,response_hash=?
                           WHERE seq=? AND outcome='reserved'""",
                           (outcome, code, returned, finish, *counts, (monotonic() - started) * 1000, digest, seq))


class DeepSeekTransport:
    """Optional, host-supplied native chat client. No default endpoint or credentials."""
    allow_intranet_document_excerpts = False

    def __init__(self, client=None, *, secret=None):
        self.client = client
        self._secret = secret or getattr(client, "secret", None) or getattr(client, "api_key", None)
        if hasattr(self._secret, "get_secret_value"):
            self._secret = self._secret.get_secret_value()

    def check_egress(self, messages):
        _check_egress(messages, self._secret, allow_intranet_document_excerpts=False)

    def complete(self, messages, tools):
        if self.client is None:
            raise InferenceError("deepseek_unconfigured")
        self.check_egress(messages)
        return self.client(messages, tools)


class OfflineMockTransport:
    """Replay scripted assistant messages or run a deterministic local S01 demonstration."""
    allow_intranet_document_excerpts = False

    def __init__(self, script=None, *, private=False, flags=None):
        self.script = _demo if script is None else script if callable(script) else iter(script)
        self.requests: list[dict] = []
        self.private = private
        self.thinking = flags.enable_thinking if flags else True
        self.parallel_tool_calls = flags.enable_parallel_tool_calls if flags else True
        self.last_usage = CallUsage(model="offline", estimated=True)

    def check_egress(self, messages):
        if self.private:
            return _check_egress(messages, allow_intranet_document_excerpts=False)

        def local_fields(pairs):
            # Local replay may contain raw cell evidence, but never an intranet-only excerpt.
            if any(key == "safe_snippet" for key, _ in pairs):
                raise InferenceError("privacy")
            return qwen._unique(pairs)

        decoder = json.JSONDecoder(object_pairs_hook=local_fields)
        for message in messages:
            if message.get("role") == "tool":
                try:
                    decoder.raw_decode(message["content"])
                except (ValueError, RecursionError):
                    raise InferenceError("privacy") from None

    def complete(self, messages, tools):
        start = monotonic()
        self.check_egress(messages)
        self.requests.append(deepcopy(dict(messages=messages, tools=tools, thinking=self.thinking,
                                           parallel_tool_calls=self.parallel_tool_calls)))
        prompt = (len(wire_bytes([tools, messages])) + 1) // 2
        self.last_usage = CallUsage(model="offline", estimated=True, prompt_tokens=prompt, total_tokens=prompt)
        try:
            reply = self.script(messages, tools) if callable(self.script) else next(self.script)
        except StopIteration:
            raise InferenceError("offline_exhausted") from None
        message = {"role": "assistant", **deepcopy(reply)}
        if not self.thinking:
            message.pop("reasoning_content", None)
        completion = (len(wire_bytes(message)) + 1) // 2
        self.last_usage = CallUsage(model="offline", estimated=True, prompt_tokens=prompt,
            completion_tokens=completion, total_tokens=prompt+completion, latency_ms=(monotonic()-start)*1000,
            finish_reason="tool_calls" if message.get("tool_calls") else "stop")
        return message


def _demo(messages, tools):
    start = max(i for i, msg in enumerate(messages) if real_request(msg))
    request = split_handoff(messages[start]["content"])[1].partition("</user_request>")[0]
    receipts, current = [], []
    for index, msg in enumerate(messages):
        if msg["role"] != "tool":
            continue
        try:
            item, _ = json.JSONDecoder().raw_decode(msg["content"])
        except ValueError:
            continue
        if isinstance(item, dict) and "tool_name" in item:
            receipts.append(item)
            if index > start:
                current.append(item)

    def call(*specs):
        turn_id = sha256(wire_bytes(messages[start])).hexdigest()[:10]
        return dict(content=None, tool_calls=[
            dict(id=f"offline_{turn_id}_{len(current)}_{n}", type="function",
                 function=dict(name=name, arguments=wire_bytes(args).decode()))
            for n, (name, args) in enumerate(specs)
        ])

    forecast = next((r for r in reversed(receipts) if r.get("artifact_kind") == "forecast"
                     and r.get("artifact_id") and r.get("ok")), None)
    needs = requested(request)
    years = horizon_in(request)
    if not current:
        if "盘点" in request and not needs:
            return call(("inspect_project_inventory", {}))
        if forecast and view_only(request):
            return call(("inspect_artifact", {"artifact_id": forecast["artifact_id"]}))
        if "plan" in needs:
            plan = ("generate_maintenance_plan", {"library_years": years} if years else {})
            if "forecast" in needs:
                return call(("run_performance_forecast", {"horizon_years": years or 5}), plan)
            return call(plan)
        if forecast and continue_forecast(request) and any(t in request for t in ("全路段", "全部路段", "所有路段", "全线")):
            years = years or forecast["metrics"]["horizon_years"]
            return call(("run_performance_forecast", {"scope": {"all_segments": True}, "horizon_years": years}))
        if forecast and any(t in request for t in ("核验", "原格", "完成", "原表", "溯源", "到底")):
            aid = forecast["artifact_id"]
            return call(("inspect_artifact", {"artifact_id": aid}),
                        ("trace_source_cells", {"artifact_id": aid, "row_indices": [0]}))
        if forecast and any(t in request for t in ("查", "看", "成果", "打开")):
            return call(("inspect_artifact", {"artifact_id": forecast["artifact_id"]}))
        if "forecast" in needs:
            return call(("assess_planning_readiness", {}))
        if "就绪" in request or "适用性" in request:
            return call(("assess_planning_readiness", {}))
        if "实测" in request:
            return call(("query_measured_records", {}))
        return call(("inspect_project_inventory", {}))
    if current[-1]["tool_name"] == "assess_planning_readiness" and "forecast" in needs:
        return call(("run_performance_forecast", {"horizon_years": years or 5}))

    lines, plan_level = [], None
    for entry in current:
        if not entry.get("ok"):
            lines.append(f"{entry['tool_name']} 未取得结果。")
            continue
        metrics, kind = entry.get("metrics", {}), entry.get("artifact_kind")
        if kind == "inventory" and "state_counts" in metrics:
            counts = metrics["state_counts"]
            years = "、".join(map(str, metrics.get("years", [])))
            lines.append(f"检测年份 {years or '待核'}，覆盖 {metrics['total_segments']} 段。"
                         f"实测零 {counts['observed_zero']} 条，未检测 {counts['missing_not_tested']} 条，"
                         f"未提供 {counts['not_provided']} 条，冲突 {counts['conflict']} 条，"
                         f"排除非沥青 {counts['non_asphalt_excluded']} 条。")
        elif kind == "readiness" and "adjacent_pairs" in metrics:
            lines.append(f"同址相邻年配对 {metrics['adjacent_pairs']} 组。")
            if any(r.get("artifact_kind") == "forecast" for r in current):
                continue
            lines.append("仅核对了前置条件，本轮未生成预测。")
        elif kind == "forecast" and "forecastable_segments" in metrics:
            lines.append(f"预测覆盖 {metrics['forecastable_segments']}/{metrics['total_segments']} 段，"
                         f"共 {metrics['valid_values']} 个预测值，缺基期 {metrics['missing_baseline_segments']} 段。")
        elif entry["tool_name"] == "generate_maintenance_plan" and metrics.get("plan_level"):
            plan_level = metrics["plan_level"]
            lines.append("仅提供 L1 需求初筛清单。" if plan_level == "L1" else f"{plan_level} 方案可查。")
            lines.extend(issue["message"] for issue in entry["issues"])
        elif kind == "cell_trace" and entry.get("preview"):
            cell = entry["preview"][0]
            lines.append(f"原格 {cell.get('cell') or '位置待核'} "
                         + ("核验通过。" if cell.get("verified") else "尚未核实。"))
        else:
            lines.append(entry.get("summary") or entry["tool_name"])
        if entry.get("artifact_id"):
            lines.append(entry["artifact_id"])
    answer = " ".join(lines)
    if plan_level:
        answer = wire_bytes(dict(answer=answer, plan_level=plan_level, deliverables=needs)).decode()
    return {"content": answer}
