"""Immutable, project-bound libraries. Previews stay in memory until explicitly saved."""
import csv
import io
import json
from collections import OrderedDict
from pathlib import Path
import re
from tempfile import TemporaryDirectory
from threading import RLock
from typing import Literal
from uuid import uuid4

import pandas as pd
from pydantic import Field

from .regional_library import build
from .schemas import Contract, DecayModel, Strategy
from .workspace_manager import records


class Preview(Contract):
    expected_version: str
    horizon: Literal[1, 5] = 5
    route_id: str | None = None
    metric: Literal["PQI", "MQI"] | None = None
    strategy: Strategy | None = None
    decay_model: DecayModel | None = None
    investment_yuan: float | None = Field(None, gt=0, strict=True)


def _directory(manager, meta):
    if meta.data_source != "project_parquet":
        raise ValueError("项目库只用于已导入的地区项目。")
    path = manager.project_dir(meta.project_id) / "libraries"
    if path.is_symlink():
        raise ValueError("项目库目录必须在本项目内。")
    return path


def _version(meta, version):
    if meta.parameter_version != version:
        raise ValueError("项目参数已更新，请按新设置重新生成预览。")


def _summary(folder, meta):
    target = folder / "summary.json"
    if (folder.is_symlink() or target.is_symlink() or not target.is_file()
            or (folder / "units.parquet").is_symlink()):
        raise KeyError("未找到该项目库。")
    data = json.loads(target.read_text())
    if (data["project_id"] != meta.project_id or data["data_version"] != meta.data_version
            or data["id"] != folder.name):
        raise ValueError("该项目库不属于当前数据版本。")
    return data


def _page(summary, df, year=None, status=None, offset=0, limit=50):
    if year is not None:
        # Count unfulfilled demand in the backlog until its construction year.
        if year not in {y["year"] for y in summary["years"]}:
            raise ValueError("所选年份超出本版规划期。")
        if len(df):
            df = df[df.demand_year.le(year) & (df.status.ne("拟安排") | df.year.ge(year))].copy()
            future = df.status.eq("拟安排") & df.year.gt(year)
            df.loc[future, "status"] = "储备"
            df.loc[future, "scheduled_year"] = df.loc[future, "year"]
    if status and len(df):
        df = df[df.status.eq(status)]
    return dict(summary=summary, count=len(df), offset=offset, rows=records(df.iloc[offset:offset+limit]))


class Libraries:
    def __init__(self, manager):
        self.manager = manager
        self.previews = OrderedDict()
        self.reviews = OrderedDict()
        self.lock = RLock()

    def index(self, project):
        meta = self.manager.get_project(project)
        base = _directory(self.manager, meta)
        keys = ("id", "created_at", "horizon", "origin", "metric", "demand_count", "scheduled_sections",
                "route_id", "parameter_version", "spend_yuan", "strategy", "decay_model")
        items = [_summary(folder, meta) for folder in base.glob("lib_*")
                 if re.fullmatch(r"lib_[a-f0-9]{32}", folder.name)]
        return [{k: s.get(k) for k in keys} for s in sorted(items, key=lambda s: s["created_at"], reverse=True)]

    def preview(self, project, request):
        meta = self.manager.get_project(project)
        _version(meta, request.expected_version)
        summary, rows = build(self.manager, meta, request.horizon, request.route_id, metric=request.metric,
                              strategy=request.strategy, investment_yuan=request.investment_yuan,
                              decay_model=request.decay_model)
        _version(self.manager.get_project(project), request.expected_version)
        return self._stage(project, summary, rows)

    def remember_review(self, summary, rows):
        """Keep only the newest computed network in RAM. Do not evict the user's manual drafts."""
        with self.lock:
            self.reviews.clear()
            self.reviews[summary["selection_digest"]] = summary, rows

    def open_review(self, project, receipt):
        from .decision_loop_v1.tools import calculate
        meta = self.manager.get_project(project)
        data = receipt.result
        if receipt.project_id != project or receipt.input_data_version != meta.data_version:
            raise ValueError("本轮建议与当前项目数据版本不一致。")
        _version(meta, data["parameter_version"])
        key = data["selection_digest"]
        with self.lock:
            pair = self.reviews.get(key)
        if pair is None:
            params = {k:v for k,v in receipt.params.items() if k != "project_id"}
            pair = calculate(self.manager, meta, **params)
        summary, rows = pair
        if (summary["selection_digest"] != key or summary["project_id"] != project
                or summary["data_version"] != meta.data_version or summary["parameter_version"] != meta.parameter_version):
            raise ValueError("复算结果与原建议不一致，请按当前条件重新分析。")
        _version(self.manager.get_project(project), data["parameter_version"])
        return self._stage(project,summary,rows)

    def _stage(self, project, summary, rows):
        if summary.get("is_counterfactual") or summary.get("execution_mode") == "counterfactual":
            raise ValueError("反事实对照不能进入项目库。")
        key = "draft_" + uuid4().hex
        summary = summary | {"id":key}
        frame = pd.DataFrame(rows)
        with self.lock:
            self.previews[project, key] = summary, frame
            if len(self.previews) > 4:
                self.previews.popitem(last=False)
        return _page(summary, frame)

    def open_candidate(self, project, candidate):
        """Human-only handoff to the existing CSV / manual-save workflow."""
        from .decision_loop_v1.review import signature
        summary, rows = candidate.preview
        meta = self.manager.get_project(project)
        _version(meta, candidate.card.parameter_version)
        if (candidate.card.is_counterfactual or summary["project_id"] != project
                or summary["data_version"] != meta.data_version or summary["parameter_version"] != meta.parameter_version
                or signature(summary, rows) != candidate.card.selection_digest):
            raise ValueError("候选与本项目的已核验版本不符。")
        return self._stage(project, summary, rows)

    def read(self, project, key):
        meta = self.manager.get_project(project)
        base = _directory(self.manager, meta)
        if re.fullmatch(r"lib_[a-f0-9]{32}", key):
            summary = _summary(base/key, meta)
            return summary, pd.read_parquet(base/key/"units.parquet")
        with self.lock:
            pair = self.previews.get((project, key))
            if not pair or pair[0]["data_version"] != meta.data_version:
                raise KeyError("预览不存在或已过期，请重新生成。")
            return pair

    def page(self, project, key, **filters):
        return _page(*self.read(project, key), **filters)

    def save(self, project, key):
        with self.lock:
            if (project, key) not in self.previews:
                raise KeyError("预览不存在或已保存。")
            data, rows = self.read(project, key)
            meta = self.manager.get_project(project)
            _version(meta, data["parameter_version"])
            base = _directory(self.manager, meta)
            base.mkdir(exist_ok=True)
            summary = data | {"id": "lib_" + uuid4().hex}
            with TemporaryDirectory(dir=base) as tmp:
                path = Path(tmp)
                rows.to_parquet(path / "units.parquet", index=False)
                if summary.get("assessment_rule") and summary.get("decision_version") == "v4_1":
                    from ..decision_v4_1.assessment_v1 import save_evidence
                    save_evidence(path, summary)
                (path / "summary.json").write_text(json.dumps(summary, ensure_ascii=False, allow_nan=False))
                path.rename(base/summary["id"])
            del self.previews[project, key]
            return _page(summary, rows)


COLUMNS = dict(priority_rank="初筛优先级", year="列示年份", demand_year="首次需求年", basis_year="触发依据年", status="状态", category="需求类型",
               route_id="路线编码", route_name="路线名称", direction_code="方向", lane_code="车道",
               start_m="起点桩号（米）", end_m="终点桩号（米）", length_m="评定长度（米）", area_m2="面积（平方米）",
               area_estimated="项目宽度估算", area_source="面积依据", structure_category="结构类别", trigger="触发条件", pci="触发时 PCI",
               decision_unit="决策单元粒度", estimate_level="计量口径", distresses="记录病害",
               comparison_year="比选年", technical_count="技术备选类别数", comparable_count="同年可计价工法类别数",
               comparison_basis="比选依据年",comparison_category="比选时需求类别",pqi_source="PQI 起点来源",
               base_intact="基层完好", structural_strength_adequate="结构强度充足",
               traffic_load_class="交通荷载等级",preparation_review="表 4.4.3 需预处理病害",
               investigation_ids="附录 B 条件核对行", linked_ids="病害条件关联工法编号",
               unpriced_ids="可补录的其他类工法编号", distress_quantities="病害数量及单位",
               option_names="可计价备选工法", option_costs="对应估价（元）", comparison_gap="尚缺可计价方案数",
               technical_ids="技术备选编号", verification_ids="待补证工法编号",
               score="触发时目标指标", method="候选或拟用工法", estimate_year="估价适用年", estimate_yuan="不含进场费估价（元）",
               section="施工段", setup_yuan="本行计入进场费（元）", allocated_yuan="拟安排金额（元）",
               pv_yuan="费用现值（元）", carbon_t="施工三阶段排放（吨 CO₂e）", construction_kg_m2="碳因子（kg CO₂e/㎡）",
               carbon_source="碳因子出处", unit_price="工法单价（元/㎡）", life_years="参考寿命下限（年）",
               price_source="工法单价出处", price_proxy="工法单价说明", life_source="采用年限出处",
               recovery_source="恢复比例出处",
               improvement="改善量（分·公里·年）", user_saving_pv_yuan="通行节约扣干扰后现值（元）",
               traffic_year="交通年份", flow="日均交通量", heavy="日均重车量", service="交通服务改善（分·车公里）",
               heavy_service="其中重车服务改善（分·车公里）",
               net_benefit_yuan="净收益现值（元）", user_source="用户成本出处",
               before="当年无新增养护", after="当年实施后", pending="待核事项", gaps="工法待核字段",
               pretreatment="预处理", segment_id="单元编号", source_locator="原表位置")


def csv_cell(value):
    if isinstance(value, (list, tuple)) or hasattr(value, "tolist"):
        if len(value) and isinstance(value[0],dict):
            value = "、".join(f"{v['name']} {v['quantity']:g} {v['unit']}" for v in value)
        else:
            value = "、".join(map(str, value))
    if isinstance(value, str) and value.lstrip().startswith(("=", "+", "-", "@")):
        return "'" + value
    return value


def export(summary, frame):
    stream = io.StringIO(newline="")
    writer = csv.writer(stream)
    fields = {"need_path": "无新增养护需求", "pci_path": "PCI 基线", "baseline_path": "目标指标基线",
              "plan_path": "目标指标方案情景", "pci_plan_path": "PCI 方案情景"}
    paths = {(k, j): f"{y['year']} {title}" for j, y in enumerate(summary["years"]) for k, title in fields.items()}
    columns = COLUMNS
    if summary.get("decision_review"):
        columns = columns | {"original_method_id":"原试排工法编号","original_method":"原试排工法",
                             "original_year":"原试排年份","method_id":"本轮工法编号","decision_change":"自主调整"}
    writer.writerow(["项目", "起报年", "规划年数", "指标", "偏好", "折现率", "衰减模型", *columns.values(), *paths.values()])
    values = {title: frame[k].str[j] for (k, j), title in paths.items() if k in frame}
    data = frame.reindex(columns=list(columns)).assign(**values).astype(object)
    prefix = [csv_cell(summary["project_id"]), summary["origin"], summary["horizon"], summary["metric"],
              summary["strategy"], summary["parameters"]["planning"]["discount_rate"], summary.get("support",{}).get("model_name","马尔可夫链")]
    for row in data.where(data.notna(), None).itertuples(index=False, name=None):
        writer.writerow([*prefix, *map(csv_cell, row)])
    return stream.getvalue().encode("utf-8-sig")
