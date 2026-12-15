"""Privacy-preserving DeepSeek Query Enhancement with deterministic ontology fallback."""

from __future__ import annotations

from pathlib import Path
import re
from typing import Any, Literal, Mapping, Sequence

from pydantic import BaseModel, Field

from pavement_knowledge.llm.deepseek_client import (
    LLMUnavailableError,
    build_deepseek_chat_model,
    invoke_structured,
)
from pavement_knowledge.retrieval.query_parser import parse

_STAKE_MASK_RE = re.compile(r"K\s*\d+\s*\+\s*\d+(?:\.\d+)?", re.IGNORECASE)
_STD_CODES = (
    "JTG 5110-2023",
    "JTG 5142-2019",
    "JTG 5210-2018",
    "JTG 5220-2020",
    "JTG 5421-2018",
    "JTG/T 5142-01-2021",
    "JTG/T 5310-2026",
    "GD-ADMIN-MEASURES",
)


class QueryEnhancementResult(BaseModel):
    rewritten_queries: list[str] = Field(default_factory=list)
    expanded_terms: list[str] = Field(default_factory=list)
    detected_standard: str | None = None
    detected_pavement_type: Literal["asphalt", "cement", "composite"] | None = None
    rationale: str = Field(default="")


def sanitize_query_for_cloud(
    text: str,
    segment_id: str | None = None,
    case_id: str | None = None,
) -> str:
    masked = _STAKE_MASK_RE.sub("<桩号区间>", text or "")
    if segment_id:
        masked = masked.replace(segment_id, "<道路单元>")
    if case_id:
        masked = masked.replace(case_id, "<案例标识>")
    return masked.strip()


def enhance_user_query(
    root: Path,
    text: str,
    taxonomy: Sequence[Mapping[str, Any]],
    concepts: Mapping[str, Any],
    *,
    standard: str | None = None,
    segment_id: str | None = None,
    case_id: str | None = None,
    llm_client: Any = None,
) -> dict[str, Any]:
    """Expand and rewrite a user query using DeepSeek with controlled ontology fallback."""
    original = (text or "").strip()
    sanitized = sanitize_query_for_cloud(original, segment_id=segment_id, case_id=case_id)
    parsed = parse(original, [], list(taxonomy), dict(concepts))

    treatment_names = {item["id"]: item["standard_name"] for item in taxonomy}
    distress_names = {item["id"]: item["name_cn"] for item in concepts.get("distress_types", [])}
    extra_local = [
        item["standard_name"]
        for item in taxonomy
        if (base := str(item["standard_name"]).split("(")[0].split("（")[0].strip())
        and len(base) >= 3
        and base in original
    ]
    local_terms = list(
        dict.fromkeys(
            [
                *(treatment_names[t] for t in parsed["treatment_ids"] if t in treatment_names),
                *extra_local,
                *(distress_names[d] for d in parsed["distresses"] if d in distress_names),
                *parsed["indicators"],
            ]
        )
    )
    explicit_stds = re.findall(r"(?:JTG(?:/T)?|JTJ|GB(?:/T)?)\s*[A-Z]?\d+", original, re.IGNORECASE)
    detected_pavement: str | None = None
    if ("沥青" in original) and ("水泥" not in original):
        detected_pavement = "asphalt"
    elif ("水泥" in original) and ("沥青" not in original):
        detected_pavement = "cement"

    local_rewrites: list[str] = []
    if local_terms:
        joined = f"{original} {' '.join(local_terms)}".strip()
        if joined != original:
            local_rewrites.append(joined)

    llm = llm_client if llm_client is not None else build_deepseek_chat_model(
        root, temperature=0.0, timeout=15.0, max_tokens=500
    )
    if llm is None or not sanitized:
        return {
            "status": "local",
            "model": None,
            "original_query": original,
            "sanitized_query": sanitized,
            "rewritten_queries": local_rewrites,
            "expanded_terms": local_terms[:6],
            "detected_standard": standard,
            "detected_pavement_type": detected_pavement,
            "rationale": "已基于受控本体词典完成本地同义词与指标扩展。" if local_terms else "当前使用原始问题直接检索。",
        }

    controlled_vocab = sorted(
        {
            *(item["standard_name"] for item in taxonomy),
            *(item["name_cn"] for item in concepts.get("distress_types", [])),
            *(item["indicator_code"] for item in concepts.get("performance_indicators", [])),
        }
    )
    sys_prompt = (
        "你是高速公路路面养护知识检索的 Query 增强专家。\n"
        "请根据脱敏后的用户问题和受控本体术语，生成检索增强结果：\n"
        "1. rewritten_queries: 给出 1~3 个保留原意的专业公路养护检索改写问法或关键词组合（贴近 JTG 规范表名、指标与工艺术语，严禁编造具体数值阈值）；\n"
        "2. expanded_terms: 优先从 controlled_vocab 选择最多 6 个直接相关的补充检索词；\n"
        "3. detected_standard: 仅当问题明确提到单个规范编号（属于 known_standards）时填写，否则为 null；对比多本规范时必须为 null；\n"
        "4. detected_pavement_type: 仅当明确指向沥青或水泥路面时填写 asphalt / cement，否则 null；\n"
        "5. rationale: 用一句话中文简要说明做了哪些检索增强。"
    )
    try:
        res = invoke_structured(
            llm,
            QueryEnhancementResult,
            sys_prompt,
            {
                "question": sanitized,
                "local_matched_terms": local_terms,
                "known_standards": list(_STD_CODES),
                "controlled_vocab": controlled_vocab,
            },
        )
        rewritten = []
        for rq in res.rewritten_queries:
            cleaned = (rq or "").strip()
            if cleaned and cleaned != original and cleaned not in rewritten:
                rewritten.append(cleaned)
            if len(rewritten) == 3:
                break
        expanded = list(dict.fromkeys([*(t.strip() for t in res.expanded_terms if t and t.strip()), *local_terms]))[:6]
        det_std = standard
        if not det_std and len(explicit_stds) == 1 and res.detected_standard in _STD_CODES:
            det_std = res.detected_standard
        det_pav = detected_pavement or res.detected_pavement_type
        return {
            "status": "enhanced",
            "model": str(getattr(llm, "model_name", None) or getattr(llm, "model", "deepseek")),
            "original_query": original,
            "sanitized_query": sanitized,
            "rewritten_queries": rewritten or local_rewrites,
            "expanded_terms": expanded,
            "detected_standard": det_std,
            "detected_pavement_type": det_pav,
            "rationale": res.rationale or "已完成 DeepSeek 语义改写与工程术语扩展。",
        }
    except LLMUnavailableError as exc:
        return {
            "status": "local_fallback",
            "model": str(getattr(llm, "model_name", None) or getattr(llm, "model", "deepseek")),
            "fallback_reason": str(exc),
            "original_query": original,
            "sanitized_query": sanitized,
            "rewritten_queries": local_rewrites,
            "expanded_terms": local_terms[:6],
            "detected_standard": standard,
            "detected_pavement_type": detected_pavement,
            "rationale": "DeepSeek 暂不可用，已自动降级为本地本体词典扩展。",
        }
