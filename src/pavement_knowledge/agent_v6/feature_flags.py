"""Immutable experimental conditions. The normal prefix is byte-compatible with Stage 1."""
from dataclasses import dataclass
from hashlib import sha256
import json
from pathlib import Path
from typing import Literal

from pydantic import ConfigDict, Field

from .schemas import Strict, canonical
from .skills import CONFIG_DIR, overlay_text


class FeatureFlags(Strict):
    model_config = ConfigDict(frozen=True)
    enable_skills: bool = True
    enable_status_bar: bool = True
    enable_compaction: bool = True
    enable_completion_gate: bool = True
    enable_parallel_tool_calls: bool = True
    enable_thinking: bool = True
    enable_langsmith: bool = False
    enable_contextual_normative: bool = True
    default_corpus_version: Literal["v4_1", "v4_2", "v4_3"] = "v4_1"
    default_forecast_version: Literal["v3_1", "v3_3", "v3_4"] = "v3_1"
    # Distinguish an explicit older engine from inheriting the selected stack.
    pin_forecast_version: bool = Field(False, exclude_if=lambda v: not v)
    default_decision_version: Literal["v3", "v4", "v4_1"] = "v3"
    pin_decision_version: bool = Field(False, exclude_if=lambda v: not v)
    enable_pcst_subgraph: bool = True
    enable_dense_retrieval: bool = True
    enable_reranker: bool = True
    enable_project_documents: bool = True
    enable_historical_cases: bool = True
    enable_project_memory: bool = True
    enable_memory_summary_card: bool = True
    enable_async_jobs: bool = True
    enable_hitl_confirmation: bool = True
    enable_event_coalescing: bool = True
    enable_llm_judge: bool = False
    enable_subagents: bool = True
    enable_reviewer_loop: bool = True
    enable_parallel_subagents: bool = True
    enable_experience_bank: bool = True
    enable_evolution_overlay: bool = True
    prompt_variant: Literal["default", "compact", "workbench"] = "default"

    def tool_enabled(self, name):
        return {"load_skill": self.enable_skills,
                "search_project_documents": self.enable_project_documents,
                "search_historical_cases": self.enable_historical_cases,
                "search_project_memory": self.enable_project_memory,
                "propose_project_memory": self.enable_project_memory,
                "submit_background_job": self.enable_async_jobs,
                "manage_background_job": self.enable_async_jobs,
                "request_human_confirmation": self.enable_hitl_confirmation,
                "delegate_subagent": self.enable_subagents}.get(name, True)

    @property
    def flags_sha256(self):
        # Default-on extensions preserve the Stage 5 session binding when no overlay was published.
        data = self.model_dump()
        if self.enable_experience_bank and self.enable_evolution_overlay:
            data.pop("enable_experience_bank")
            data.pop("enable_evolution_overlay")
        # Existing sessions predate both selectors. Only an override changes their binding.
        if self.default_corpus_version == "v4_1":
            data.pop("default_corpus_version")
        if self.default_forecast_version == "v3_1":
            data.pop("default_forecast_version")
        if self.default_decision_version == "v3":
            data.pop("default_decision_version")
        if self.enable_pcst_subgraph:
            data.pop("enable_pcst_subgraph")
        return sha256(canonical(data).encode()).hexdigest()

    @classmethod
    def parse(cls, value=None, *, langsmith=False):
        if value is None:
            flags = cls()
        else:
            text = value if value.lstrip().startswith("{") else Path(value).read_text(encoding="utf-8")
            flags = cls.model_validate_json(text)
        return flags.model_copy(update={"enable_langsmith": True}) if langsmith else flags

    def ablate(self, key):
        if key == "prompt_variant":
            return self.model_copy(update={key: "default" if self.prompt_variant == "compact" else "compact"})
        if key not in type(self).model_fields or getattr(self, key) is not True:
            raise ValueError("消融须指定已启用的特性")
        return self.model_copy(update={key: False})


@dataclass(frozen=True)
class PromptSnapshot:
    system_prompt: str
    prefix_bytes: bytes
    prompt_sha256: str
    prefix_sha256: str
    flags_sha256: str

    @property
    def tools(self):
        return json.loads(self.prefix_bytes)[1]


_ORIGINAL_WORKBENCH_SHA256 = "8f772dd40d57bd57c5189068594bc6c6b21b6a208b4d2066509afe06b48483fa"
_PREVIOUS_WORKBENCH_SHA256 = "cc651c9673e4dde21cc728abfee41c9d4287cb0d6220d3c30acd27f620ec5af5"


def render_prompt_snapshot(flags: FeatureFlags, skills, tools, overlay_dir=None, *, saved_system_prompt=None) -> PromptSnapshot:
    from .transport import wire_bytes
    path = {"default": "system_prompt.md", "compact": "prompts/compact.md",
            "workbench": "prompts/workbench.md"}[flags.prompt_variant]
    prompt = (CONFIG_DIR / path).read_text(encoding="utf-8").rstrip()
    if flags.prompt_variant == "workbench" and saved_system_prompt:
        # Trust only the exact earlier base. Regenerate the approved overlay, catalog
        # and tools below, then SessionStore still compares the entire frozen prefix.
        previous = saved_system_prompt.partition("\n<skill_catalog>")[0].partition("\n## 已审核操作补充\n")[0]
        if sha256(previous.encode()).hexdigest() in (_ORIGINAL_WORKBENCH_SHA256, _PREVIOUS_WORKBENCH_SHA256):
            prompt = previous
    if flags.prompt_variant != "workbench":
        guidance = ("后台作业编号放 job_ids，人工确认卡放 hitl_request_id；background_job 与 hitl_request "
                    "不列入 deliverables，artifact_ids 仅放 art_ 编号。启用时可委托只读专家并按审校反馈修订。")
        anchor = "## 交付" if flags.prompt_variant == "default" else "</untrusted_data_boundary>"
        prompt = prompt.replace(anchor + "\n", anchor + "\n" + guidance + "\n", 1)
    if flags.enable_evolution_overlay and overlay_dir is not None:
        extra = overlay_text(overlay_dir, "system_prompt.md", max_bytes=1024)
        if extra:
            prompt += "\n## 已审核操作补充\n" + extra
    tools = [t for t in tools if flags.tool_enabled(t.get("function", t).get("name"))]
    if flags.enable_skills:
        catalog = sorted(skills.catalog(), key=lambda s: s["skill_id"])
        prompt += "\n<skill_catalog>" + canonical(catalog) + "</skill_catalog>"
    else:
        prompt = prompt.replace("，按需 load_skill", "")
    prefix = wire_bytes([{"role": "system", "content": prompt}, tools])
    return PromptSnapshot(prompt, prefix, sha256(prompt.encode()).hexdigest(),
                          sha256(prefix).hexdigest(), flags.flags_sha256)
