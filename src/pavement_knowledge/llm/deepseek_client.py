"""DeepSeek / OpenAI-compatible LangChain LLM client with strict LangSmith suppression."""

from __future__ import annotations

import json
import os
from pathlib import Path
import re
from typing import Any, TypeVar

from langchain_core.messages import HumanMessage, SystemMessage
from langchain_openai import ChatOpenAI
from pydantic import BaseModel, SecretStr, ValidationError

from pavement_knowledge.config import load_llm_settings

T = TypeVar("T", bound=BaseModel)

_THINK_RE = re.compile(r"<think>.*?</think>", re.DOTALL | re.IGNORECASE)
_FENCE_RE = re.compile(r"^```(?:json)?\s*|\s*```$", re.DOTALL | re.IGNORECASE)


class LLMUnavailableError(RuntimeError):
    pass


def disable_langsmith_tracing() -> None:
    """Force LangSmith tracing off unless explicitly allowed via PK_ALLOW_LANGSMITH=true."""
    if os.getenv("PK_ALLOW_LANGSMITH", "").strip().lower() == "true":
        return
    os.environ["LANGSMITH_TRACING"] = "false"
    os.environ["LANGCHAIN_TRACING_V2"] = "false"


def strip_think_tags(text: str) -> str:
    return _THINK_RE.sub("", text or "").strip()


def _extract_json_text(raw: str) -> str:
    cleaned = strip_think_tags(raw)
    cleaned = _FENCE_RE.sub("", cleaned).strip()
    start_obj = cleaned.find("{")
    end_obj = cleaned.rfind("}")
    if start_obj != -1 and end_obj > start_obj:
        return cleaned[start_obj : end_obj + 1]
    return cleaned


def build_deepseek_chat_model(
    root: Path,
    *,
    temperature: float = 0.0,
    timeout: float = 30.0,
    max_tokens: int = 1500,
    model_override: str | None = None,
) -> ChatOpenAI | None:
    """Return a configured ChatOpenAI client for DeepSeek, or None if unconfigured."""
    disable_langsmith_tracing()
    cfg = load_llm_settings(root)
    base_url = cfg.get("base_url")
    api_key = cfg.get("api_key")
    model_name = model_override or cfg.get("model")
    if not (base_url and api_key and model_name):
        return None
    normalized_base = base_url.rstrip("/")
    if not normalized_base.endswith("/v1"):
        normalized_base = normalized_base + "/v1"
    return ChatOpenAI(
        base_url=normalized_base,
        api_key=SecretStr(api_key),
        model=model_name,
        temperature=temperature,
        timeout=timeout,
        max_retries=1,
        max_tokens=max_tokens,
    )


def invoke_structured(
    model: ChatOpenAI,
    schema_cls: type[T],
    system_prompt: str,
    user_payload: Any,
) -> T:
    """Invoke ChatOpenAI and validate JSON output against a Pydantic schema."""
    disable_langsmith_tracing()
    schema_hint = json.dumps(schema_cls.model_json_schema(), ensure_ascii=False)
    sys_msg = (
        f"{system_prompt}\n\n"
        "请严格仅输出一个符合以下 JSON Schema 的合法 JSON 对象，不要包含额外解释或 Markdown 围栏：\n"
        f"{schema_hint}"
    )
    user_str = (
        user_payload
        if isinstance(user_str_raw := user_payload, str)
        else json.dumps(user_str_raw, ensure_ascii=False)
    )
    messages = [SystemMessage(content=sys_msg), HumanMessage(content=user_str)]

    last_err: Exception | None = None
    for attempt in range(2):
        try:
            if attempt == 0:
                bound = model.bind(response_format={"type": "json_object"})
            else:
                bound = model
            resp = bound.invoke(messages)
            content = resp.content if isinstance(resp.content, str) else json.dumps(resp.content, ensure_ascii=False)
            json_text = _extract_json_text(content)
            return schema_cls.model_validate_json(json_text)
        except (ValidationError, ValueError, TypeError, OSError) as exc:
            last_err = exc
        except Exception as exc:
            # Surface HTTP / API errors cleanly as LLMUnavailableError
            raise LLMUnavailableError(f"{type(exc).__name__}:{exc}") from None
    raise LLMUnavailableError(f"structured_parse_failed:{last_err}")


def check_deepseek_connection(root: Path) -> dict[str, Any]:
    """Probe the configured DeepSeek endpoint and model without logging secrets."""
    disable_langsmith_tracing()
    cfg = load_llm_settings(root)
    if not (cfg.get("base_url") and cfg.get("api_key") and cfg.get("model")):
        return {"ok": False, "reason": "not_configured", "model": cfg.get("model"), "base_url": cfg.get("base_url")}
    model = build_deepseek_chat_model(root, max_tokens=32, timeout=15.0)
    assert model is not None
    try:
        resp = model.invoke([HumanMessage(content="Reply with OK")])
        text = strip_think_tags(str(resp.content))
        return {
            "ok": True,
            "model": cfg["model"],
            "base_url": cfg["base_url"],
            "sample": text[:40],
        }
    except Exception as exc:
        return {
            "ok": False,
            "model": cfg["model"],
            "base_url": cfg["base_url"],
            "error": f"{type(exc).__name__}:{exc}",
        }
