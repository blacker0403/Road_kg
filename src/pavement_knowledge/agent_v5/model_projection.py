"""Project user input and tool results into safe, bounded model messages."""
import json
import re
from unicodedata import normalize


class LLMError(RuntimeError):
    pass


class LLMBudgetExceeded(LLMError):
    pass


class PrivacyError(LLMError):
    pass


_RAW_FIELD = re.compile(
    r"""(?:raw_values_json|raw_text|raw_clause|source_locator|source_record_id|source_file|source_sheet|source_row)"""
    r"""["']?(?:\s*[:=]|\s+(?:[\[{]|[a-z0-9_./\\-]+))"""
    r"""|(?:[/\\]\S*|(?<=\S)(?<!导入)(?<!支持))\.(?:xlsx?|csv|duckdb|parquet)(?![a-z0-9_])""", re.I)
_RECORD = re.compile(
    r"""\{\s*["']?[\w.-]+["']?\s*:|\[\s*(?:\[|["'][^]]*,)|DataFrame\s*\(|<[\w:.-]+(?:\s+[^<>]*)?/?>"""
    r"""|(?:route_id|segment_id|inspection_id|evaluation_year|as_of_year|pci_standard_t)\s*:\s*\S""", re.I)
_STANDARD = re.compile(r"clause_number|第\s*[\dX一二三四五六七八九十百零〇]+\s*[章节条]|JTG|规范原文|条文原文|原文\s*:", re.I)
_ROW_ID = re.compile(r"(?:[A-Z][\w-]*\d[\w.-]*|K\d+\+\d+|上行|下行|[左右]幅|第?.{1,2}车道)", re.ASCII | re.I)
_COLUMN = re.compile(r"route_id|route_code|segment_id|unit_id|pci_standard_t|source_locator|路线编号|单元编号|起点桩号|终点桩号|桩号", re.I)
_SCORES = {"pci", "rqi", "rdi", "pbi", "sri", "pssi", "pqi"}


def _pasted_table(text):
    lines = [line.strip() for line in text.splitlines() if line.strip()]
    for delimiter in ("\t", "|", ",", ";"):
        widths = set()
        for line in lines:
            if delimiter not in line:
                continue
            cells = [v.strip(" \"'") for v in line.strip("|").split(delimiter)]
            if len(cells) < 2:
                continue
            if (len(cells) in widths or delimiter == "\t" or delimiter == "|" and
                    (len(cells) >= 3 or line.startswith("|") and line.endswith("|"))):
                return True
            widths.add(len(cells))
            numbers = sum(bool(re.fullmatch(r"[-+]?\d+(?:\.\d+)?%?", v)) for v in cells)
            identifiers = sum(bool(_ROW_ID.fullmatch(v)) for v in cells)
            if delimiter == "," and not numbers and cells[-1].endswith("?") and identifiers == len(cells)-1:
                continue  # A list of route codes followed by a question, without measurements.
            if (numbers + identifiers >= 2 or len(cells) >= 3 and numbers
                    or any(_COLUMN.fullmatch(v) for v in cells)):
                return True
    # Space-aligned inspection exports, including a single row without its header.
    for line in lines:
        # Keep a year or planning horizon with its unit. A route and a direction
        # followed by "2025 年" alone do not constitute a row of measurements.
        cells = re.sub(r"(?<=\d) +(?=年)", "", line).split()
        if len(cells) >= 4:
            numeric = sum(bool(re.fullmatch(r"\d+(?:\.\d+)?", v)) for v in cells)
            identifiers = sum(bool(_ROW_ID.fullmatch(v)) for v in cells)
            if (numeric == len(cells) or identifiers >= 2 and numeric
                    or numeric >= 2 and identifiers and not line.endswith("?")):
                return True
    return sum(len(re.split(r"\s{2,}", line)) >= 3 for line in lines) >= 2


def validate_text(message):
    if not isinstance(message, str) or len(message) > 6000:
        raise PrivacyError("仅可发送精简问题，请将工程表格或规范留在本地。")
    text = normalize("NFKC", message)
    fields = re.findall(r"""(?<![a-z0-9_])([a-z_][\w.-]*)["']?\s*[:=]\s*\S""", text.lower(), re.ASCII)
    score_question = text.rstrip().endswith("?") and set(fields) <= _SCORES
    if (_RAW_FIELD.search(text) or _RECORD.search(text) or _pasted_table(text)
            or len(re.findall(r"(?m)^\s*-?\s*[\w.-]+\s*:\s*\S", text)) >= 2
            or len(fields) >= 3 and not score_question or len(fields) >= 2 and ("\n" in text or "_id" in text.lower())
            or _STANDARD.search(text) and (len(text) > 120 or "\n" in text and len(text) > 60)):
        raise PrivacyError("疑似原始表格或条文，请先在本地提取摘要。")
    return message.strip()


def receipt_summary(receipt):
    """Project out selected scalars. Never forward raw rows, document text, paths or provenance files."""
    result = receipt.result
    fields = ("plan_id", "plan_a", "plan_b", "unit_count", "scope_unit_count", "candidate_count",
              "candidate_pool_size", "located_unit_count", "priced_unit_count", "l1_inspection_count",
              "option_count", "skid_priority_tilt", "safety_cap_ratio",
              "budget_yuan", "spend_yuan", "remaining_yuan", "n_sections", "n_candidates", "safety_covered",
              "tested_units", "spent_yuan", "cost_delta_yuan", "risk_delta_m2", "safety_delta", "solver_status",
              "minimum_feasible_budget_yuan", "row_count", "horizon_years", "weight_regime", "partial_l1")
    summary = {k: result[k] for k in fields if k in result and isinstance(result[k], (str, int, float))}
    for name in ("layer_counts", "ood_warnings", "input_modes"):
        if name in result:
            summary[name] = {k: v for k, v in result[name].items() if type(v) is int}
    for name in ("decisions", "annual", "forecasts", "rapid_decay", "rankings", "options", "cards"):
        if rows := result.get(name):
            keys = ("segment_id", "treatment_id", "region", "Bel_hard", "Pl_hard", "input_mode", "target_year", "scenario",
                    "pci_standard_q50", "pqi", "drop_points", "ood_warning_level", "p_top_k", "expected_rank",
                    "lcca_euac_yuan", "standard", "clause_number", "anchor_verified")
            summary[name] = [{k: v for k, v in row.items() if k in keys and
                              (v is None or type(v) in (bool, int, float) or isinstance(v, str) and len(v) <= 100)}
                             for row in rows[:2]]
    return dict(receipt_id=receipt.receipt_id, tool=receipt.tool_name, execution_mode=receipt.execution_mode,
                cached_reuse=receipt.cached_reuse, source_execution_mode=receipt.source_execution_mode,
                is_counterfactual=receipt.is_counterfactual, result=summary, missing_fields=receipt.missing_fields[:12])


def _decode(raw):
    clean = re.sub(r"<think>.*?</think>", "", raw, flags=re.S | re.I).strip()
    clean = re.sub(r"^```(?:json)?\s*|\s*```$", "", clean, flags=re.I)
    try:
        return json.loads(clean, strict=False)
    except json.JSONDecodeError:
        # Repair a wrapped JSON object or trailing commas locally. No second paid request.
        obj = clean[clean.index("{"):clean.rindex("}")+1]
        return json.loads(re.sub(r",\s*([}\]])", r"\1", obj), strict=False)
