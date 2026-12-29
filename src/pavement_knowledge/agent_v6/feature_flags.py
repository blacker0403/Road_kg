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
    default_forecast_version: Literal["v3_1", "v3_3", "v3_4", "v3_5", "v3_6"] = "v3_1"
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
_V65_WORKBENCH_SHA256 = "8a2f758f88020f0ace1aad376cb5011cbc65e42be07d54ea89a749acd3b16aec"
_PRE_PLAN_B_V34_SHA256 = {
    True: "d76835b513db342229bffac2afc63cf7354d605c1e52377209dd94ed83bbc78d",
    False: "f2abde92499cbeed9d7f07c181da3b74562317c74929093aa71bb156986e9b12",
}
_FORECAST_V34_GUIDANCE = (
    "## 当前预测引擎（方案一通用自适应 v3.4 · Plan B）\n"
    "- 支持 PCI/RQI/RDI/SRI/PBI/PQI。地区项目配对充足时，1 年主预测为无养护自然衰减。"
    "本地自适应三态分布估计回升概率和往年习惯参考，以交通、环境、结构、病害、路龄等可用协变量"
    "驱动 IPCW 逆概率纠偏损失模型。Copula 估计联合风险，CQR 校准区间（L3 多年跨年校准，L2 双年空间分块）。\n"
    "- jump_diagnostics 分四项说明纠偏权重与有效样本量、隐性养护候选及回升概率、"
    "无养护与往年习惯均值差、小幅回升测量噪声。评分回升不能确认施工或证明因果净效应。\n"
    "- 地区 2–5 年将大幅回升配对删失，按评分段做 IPCW 纠偏，采用路龄锚定修正 S 曲线，"
    "缺路龄时分层使用 Markov（马尔可夫）或负指数。多年度养护决策对照无养护路径与实施年跃升、从新基线再衰减的方案路径。\n"
    "- L1 单年冷启动默认持平初筛，显式启用迁移才借用跨路网先验并加宽区间。L0 内置路网沿用冻结快照，首年为年度观测预警。"
    "核实档位和缓存时调用 inspect_project_inventory 读取 forecast_readiness。"
    "调用 run_performance_forecast 时默认省略 decay_model，按实际回执说明路由。"
)

_PLAN_V41_GUIDANCE = (
    "## 本次规划的年限和资金\n"
    "- 年度、一年期、全年或只编起报年次年的项目库，使用 library_years=1。检测基期与实施年度分开。"
    "多年规划按明示年限或起止年计算，逐年列出资金上限。\n"
    "- budget_yuan 表示全期总额，annual_budget_yuan 表示明确的每年上限，单位均为元。"
    "只给总额时省略年度上限。五年共 5000 万、每年 1000 万时分别填 50000000 和 10000000。"
    "按回执核对规划期、总额和年度看板。\n"
    "- 项目技术等级可在项目参数中按路线、桩号确认。预填只供 L1 初筛，须列出 L2 缺项。"
    "登记等级用 confirmed_field_definition，field_name=highway_grade，canonical_meaning 填 expressway 或 class_1 至 class_4，"
    "score_version=v1，unit=grade。在 scope_summary 中写明路线及可选的起讫米数。"
    "年度资金用 annual_budget_cap，fiscal_year 填实施年，horizon_years=1。"
    "遵守有效期，已确认的相同前提无需重复申请，普通文字备注请引导至项目参数核定。"
)


_FORECAST_V35_GUIDANCE = (
    "## 一年期三引擎推演 v3.5\n"
    "调用 run_performance_forecast，次年预测用 horizon_years=1，默认 Hybrid-F0。"
    "按 triad_comparison 对照 B3 和 B4，按需选 hybrid_f0、b3_linear 或 b4_lgbm。"
    "仅在明确指定处治情景且 C2 样本充足时传 scenario_treatment，观测关联不能证明因果效果。"
    "PBI 沿用基期，PQI 缺项仅报上下界。p_deg 为自然情景 PCI 下降超过 0.5 分的概率。"
    "多年或样本不足时按 v3.4 实际返回的模型和数据成熟度报告。"
)


_ENGINEERING_GUIDANCE = (
    "## 养护工程核对\n"
    "- 查实测先核实项目年份。未指明年份时取最新实测年，历史分年统计除外。筛选无结果不代表项目为空。"
    "路线编码数和管养分段数分别引用，路线名只用回执原名。未返回分段名称或原格时，引导查看本机分线统计和冲突复核单。\n"
    "- PQI 优良路率按 80 分、优等路率按 90 分分别统计，项目另定分界须注明。"
    "按可评里程加权，年度均值优先引用 mean_pqi_exact。不可用分·公里·年除以单元数。"
    "未评里程、质量隔离和水泥核查单列。同桩核对使用同版同年无养护路径，不将施工后分数与自然衰减混用。\n"
    "- 全部评定单元、拟实施单元、连续施工段和本次预览行数分开报告。多年项目库分年列名义支出、上限和路况。"
    "折现现值不作年度支付额。标线清扫按本轮勾选和回执计价，预处理未计价须说明。资料中的相关工法价格只供核对。"
    "只核旧成果时用原编号查询或引导使用“预测与方案同桩核对”，不重排。\n"
    "- 反求按所指定的路率、均分和适用年份核对。仅 funding_status=minimum_verified 可称已验证最低投入。"
    "限时可行解同时说明未证明最优。梯度治差列各年阈值、里程、施工段和费用。"
    "缺测、上界、不可行和真实零分开说明。工具回执被截断时明确可查范围，完整年度以本机方案看板为准。"
)


def render_prompt_snapshot(flags: FeatureFlags, skills, tools, overlay_dir=None, *, saved_system_prompt=None,
                           legacy_forecast_schema=False) -> PromptSnapshot:
    from .transport import wire_bytes
    path = {"default": "system_prompt.md", "compact": "prompts/compact.md",
            "workbench": "prompts/workbench.md"}[flags.prompt_variant]
    prompt = (CONFIG_DIR / path).read_text(encoding="utf-8").rstrip()
    resumed_legacy_base = False
    if flags.prompt_variant == "workbench" and saved_system_prompt:
        # Trust only the exact earlier base. Regenerate the approved overlay, catalog
        # and tools below, then SessionStore still compares the entire frozen prefix.
        previous = saved_system_prompt.partition("\n<skill_catalog>")[0].partition("\n## 已审核操作补充\n")[0]
        digest = sha256(previous.encode()).hexdigest()
        if (digest in (_ORIGINAL_WORKBENCH_SHA256, _PREVIOUS_WORKBENCH_SHA256, _V65_WORKBENCH_SHA256)
                or flags.default_forecast_version == "v3_4" and digest == _PRE_PLAN_B_V34_SHA256[flags.enable_skills]):
            prompt = previous
            resumed_legacy_base = True
    if flags.prompt_variant == "workbench" and not resumed_legacy_base:
        if flags.default_forecast_version == "v3_4" and not legacy_forecast_schema:
            prompt += "\n\n" + _FORECAST_V34_GUIDANCE
        if flags.default_decision_version == "v4_1":
            # Existing workbench sessions froze precisely this earlier base (with
            # or without the v3.4 guidance). The final catalog and tools are still
            # reconstructed and checked against the session's entire prefix.
            prior = prompt if flags.enable_skills else prompt.replace("，按需 load_skill", "")
            if not saved_system_prompt or previous != prior:
                prompt += "\n\n" + _PLAN_V41_GUIDANCE
                phase_one = prompt if flags.enable_skills else prompt.replace("，按需 load_skill", "")
                if not saved_system_prompt or previous != phase_one:
                    prompt += "\n\n" + _ENGINEERING_GUIDANCE
    if flags.prompt_variant != "workbench":
        guidance = ("后台作业编号放 job_ids，人工确认卡放 hitl_request_id；background_job 与 hitl_request "
                    "不列入 deliverables，artifact_ids 仅放 art_ 编号。启用时可委托只读专家并按审校反馈修订。")
        anchor = "## 交付" if flags.prompt_variant == "default" else "</untrusted_data_boundary>"
        prompt = prompt.replace(anchor + "\n", anchor + "\n" + guidance + "\n", 1)
    if flags.default_forecast_version == "v3_6":
        prompt += ("\n\n## 统一预测 v3.6\n"
                   "使用 run_performance_forecast，次年传 horizon_years=1，按数据自动选模。"
                   "次年 PQI 的 obs 为检测复核区间，nat 为自然衰减敏感性区间。概率未经独立校准。"
                   "高跳变时对照 B1_persistence。多期规划采用自然分项中位数，区间不参与优化。")
    if flags.default_forecast_version == "v3_5":
        prompt += "\n\n" + _FORECAST_V35_GUIDANCE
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
