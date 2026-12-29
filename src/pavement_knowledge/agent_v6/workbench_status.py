"""Local-only live turn status. No prompts, model output or project rows are retained."""
from contextlib import contextmanager
from contextvars import ContextVar
from html import unescape
import re
from threading import Event, RLock
from time import monotonic
from uuid import uuid4


_PHASES = {
    "run_performance_forecast": "计算路面衰变与区间",
    "generate_maintenance_plan": "核对范围与资金条件",
    "query_measured_records": "汇总实测指标",
    "inspect_project_inventory": "盘点项目资料",
    "lookup_normative_clauses": "检索规范来源",
    "search_project_documents": "核对项目参考资料",
    "screen_treatments_and_voi": "筛查工法与补测需求",
    "trace_source_cells": "核验原表定位",
}
_ACTIVE = ContextVar("workbench_progress", default=None)


class TurnProgress:
    def __init__(self):
        self.started = monotonic()
        self.run_id = uuid4().hex
        self.stop = Event()
        self.lock = RLock()
        self.phase = "核对项目与会话版本"
        self.step = self.rows = self.tools = 0
        self.units = self.year = self.end_year = None
        self.done = self.total = None

    def show(self, phase, **counts):
        with self.lock:
            self.phase = phase
            self.done = self.total = None
            for name, value in counts.items():
                setattr(self, name, value)

    def finished(self, batch):
        with self.lock:
            self.tools += len(batch)
            self.rows += sum(r.pagination.total_rows for r in batch if r.ok and r.pagination)
            self.show("核对工具结果与交付条件")

    def view(self):
        with self.lock:
            return dict(active=True, run_id=self.run_id, cancel_requested=self.stop.is_set(), phase=self.phase,
                        step=self.step, completed_tools=self.tools, returned_rows=self.rows, unit_count=self.units,
                        start_year=self.year, end_year=self.end_year, completed=self.done, total=self.total,
                        elapsed_seconds=int(monotonic()-self.started))


@contextmanager
def tracking(progress):
    token = _ACTIVE.set(progress)
    try:
        yield progress
    finally:
        _ACTIVE.reset(token)


def active():
    return _ACTIVE.get()


def update(phase, **counts):
    if progress := active():
        progress.show(phase, **counts)


def dispatch(calls):
    name = next((c["function"]["name"] for c in calls if c["function"]["name"] in _PHASES), None)
    update(_PHASES.get(name, "执行本地核查"))


def forecast_progress(done, total):
    # The forecasting adapter reports a composite counter with a weighted fitting stage.
    update("计算路面衰变与区间", done=int(done), total=int(total))


def cancelled():
    return bool((progress := active()) and progress.stop.is_set())


# Inspect only delivery-protocol syntax. Ordinary engineering prose, source terms and
# Markdown remain intact. An embedded answer has not independently passed the gate.
_PROTOCOL = re.compile(r"""(?ix)(?:^|[\s,{\[])["'`*]*\b(?:operation|deliverables|artifact_ids|artifact_claims|
                    job_ids|hitl_request_id|field_meanings|plan_level|answer)\b["'`*]*\s*[:=]""")



_WARNINGS = {
    "metric_mismatch": "考核指标与所选方案不匹配", "score_units_gap": "部分评定单元缺少可用实测评分",
    "projected_units_gap": "部分单元没有完整预测路径", "strategy_mismatch": "所选策略与方案口径不一致",
    "strategy_unavailable": "当前策略在所选资料范围内不可用", "planning_gap": "部分规划需求待补充",
    "no_eligible_sections": "当前条件下没有可排施工段", "annual_only": "仅支持年度试排",
    "missing_baseline": "缺少基期实测", "ambiguous_baseline": "同年检测值有歧义",
    "no_model_support": "缺少适用的预测模型", "no_adjacent_pair": "无同址相邻年实测",
    "original_unavailable": "原件暂不可核验", "quality_blocked_excluded": "已隔离质量异常记录",
    "privacy": "输入包含受保护内容，请改用项目内资料编号。", "context_budget": "会话内容已达容量上限，请续接新会话。",
    "prefix_drift": "会话配置已变更，请续接新会话。", "user_cancelled": "已按请求停止本轮。",
    "invalid_delivery_json": "未获得可核验的文字答复。", "incomplete": "本轮答复尚未完成。",
    "horizon_unsupported": "所选年限暂不适用。", "missing_artifact": "缺少本轮可核查的成果。",
    "authority": "该项需有权限的人员复核。", "level_mismatch": "成果层级与申请用途不一致。",
    "insufficient_data": "资料尚不完整", "invalid_arguments": "请核对输入条件",
    "stale_version_conflict": "数据或参数已更新，请使用最新版本。", "unsupported_strategy": "当前引擎不支持该策略",
    "invalid_network_unit": "请核对项目单元编号、位置和长度", "invalid_plan_input": "请核对规划范围、基年和输入资料",
    "evidence_missing": "当前成果缺少可核验依据", "memory_conflict": "已确认的试排条件存在冲突",
    "not_available_at_origin": "资料在基年尚不可用", "non_asphalt_excluded": "非沥青记录已单列",
    "no_usable_rows": "当前范围没有可用记录", "circuit_open": "同一参数已连续失败，请调整范围或条件",
}
_CODE = re.compile(r"(?<![a-zA-Z0-9_])(?:"+"|".join(map(re.escape, _WARNINGS))+r")(?![a-zA-Z0-9_])")


def warning_text(text):
    translated = _CODE.sub(lambda m: _WARNINGS[m[0]], text)
    if re.fullmatch(r"[a-z]+(?:_[a-z0-9]+)+(?:\s*[:：]\s*\d+)?", translated):
        return "未通过一项交付核验，请在审校轨迹中查看记录。"
    return translated



def user_answer(text):
    if not text or not text.strip() or _PROTOCOL.search(unescape(text).replace('\\"', '"')):
        return "本轮文字答复未通过格式核对。可查看本轮已生成的表格，或保留原问题重试。", True
    return warning_text(text), False


def automatic_title(text, result, project):
    if {"privacy", "context_budget", "prefix_drift"}.intersection(result.gate_failures):
        return "本轮输入未保存"
    for r in reversed(result.receipts):
        m = r.metrics
        origin, h = m.get("as_of_year") or m.get("origin"), m.get("horizon_years")
        if r.ok and r.artifact_kind == "plan" and h and origin:
            period = f"{origin+1} 年度" if h == 1 else f"{origin+1}–{origin+h} 年"
            amount = m.get("total_budget_yuan", m.get("budget_yuan"))
            title = [period]
            if m.get("funding_basis") == "minimum":
                title.append("最低资金反求")
            elif amount is not None:
                title.append(f"{amount/10000:g}万")
            else:
                title.append("养护规划")
            if project.display_name:
                title.append(project.display_name[:16])
            elif project.data_source == "read_only_mount":
                title.append("内置演示路网")
            return " · ".join(title)
    return " ".join(text.strip().split())[:48]
