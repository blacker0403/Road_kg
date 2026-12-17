"""Short domain explanations plus deterministic, receipt-bound engineering findings."""
from collections import Counter
from functools import lru_cache
import re
from unicodedata import normalize

from pavement_knowledge.knowledge_v4_1 import load_config

from . import EMPTY
from .data_onboarding import RANK_FIELDS
from .decision_loop_v1 import REVIEW, TOOLS as REVIEW_TOOLS
from .import_fields import label
from .planning_inputs import (ARCHIVE, COMPARE, FACTS, INSPECT, LCCA, LIBRARY, PREDICT, SCREEN, SEARCH, SMAA, SOLVE, VOI,
                      treatment_names)
from .schemas import TypedClaim
from .engineering_state import Reply
from .receipt_audit import OOD, has_ood, resolve_path

NOTE = "参考单价 ≠ 结算价，模型预测 ≠ 实测或因果收益，研究建议 ≠ 行政批复。"
LAYERS = dict(units="单元", historical_metrics="历年指标", distress_items="病害", structures="结构",
              traffic="交通", maintenance_records="养护记录")
REASONS = dict(previous_method_excluded="原工法受限", no_feasible_contiguous_window="无法形成连续施工窗口",
               no_eligible_ordinary_option="无合格普通路段工法", outside_segment_scope="已移出分析范围",
               not_selected_under_current_budget_and_constraints="当前预算与约束下未入选")
TESTS = dict(PKG_FWD="弯沉与结构强度复核", PKG_CORING="取芯与病害深度核查",
             PKG_LASER_SURFACE="路表病害与车辙复测", PKG_RAP_LAB="再生旧料试验")


def guidance(meta):
    parts = [f"项目 {meta.project_id} 的完整度为 {meta.completeness_tier}。"]
    if meta.project_id == EMPTY:
        parts.append("可直接讨论工法和规范。导入 CSV、XLSX 或 Parquet 时，请用中文匹配路线编码、检测年份和标准 PCI。"
                     "没有单元编号时，可用路线、方向和起终点桩号生成，有车道时一并区分。"
                     "同一 Excel 可勾选多张年度表，逐表核对年份和桩号单位后合并。建好项目后可在地区资料中补充报告和图片。")
    else:
        parts.append(f"已登记 {len(meta.route_ids)} 条路线。可先查工程事实和 L1 工法证据。")
    if meta.completeness_tier == "pci_only":
        parts.append("可做 PCI 单指标预测，PQI 留空。连片计价还需方向、车道、起终点、等级、路面类型、结构和面积。")
    elif meta.completeness_tier in ("no_fwd", "no_history"):
        parts.append("先做 L1 比选，按 VoI 安排弯沉与取芯复核。历史不足时标明迁移预测的外推风险。")
    if meta.missing_fields:
        parts.append("待补字段包括" + "、".join(map(label, meta.missing_fields)) + "。")
    return "".join(parts)


def discussion(state, turn):
    text = normalize("NFKC", turn.message).upper()
    if any(k in text for k in ("润色", "改写", "改成", "改为", "精简", "扩写")) and state.messages:
        text += " " + state.messages[-2]["content"].upper()
    topics = [
        (("微表处", "微表面"), "微表处利用改性乳化沥青与级配集料形成薄层，通过恢复表面纹理改善抗滑和封水性能。"
         "应区分表层磨耗与深层变形，先核实车辙成因、裂缝活动性和层间黏结。结构性病害需先处理病因。"),
        (("就地热再生", "HIR"), "就地热再生通过加热、翻松、补充再生材料、拌和与压实恢复旧面层性能。"
         "适用性取决于病害深度、旧料老化程度和下承层状况，宜结合钻芯与材料试验确定再生深度。"),
        (("车辙",), "车辙可能来自面层高温剪切流动、重复荷载下的压密，或基层与路基变形。"
         "先对照轮迹横断面与重车分布，再用钻芯分层厚度和弯沉资料判断变形来源，避免只修补表面。"),
        (("裂缝", "开裂"), "裂缝形态与位置是诊断起点。轮迹带网裂可提示疲劳损伤，规则横裂需核查温缩及基层反射。"
         "结合发展速率、排水、弯沉和芯样判断裂缝深度，再比较封缝、局部修复与结构处理。"),
        (("抗滑", "磨耗"), "抗滑衰减应从集料磨光、表面构造与排水条件分别排查。先复测湿态摩擦和纹理，再结合交通暴露与现场记录确定复核顺序。"),
        (("LCCA", "寿命周期", "全寿命"), "LCCA 在统一分析期和价格基期内折现初建、养护与更新费用，扣除期末残值，"
         "再按现值或等额年费用比较。需同时检验折现率、寿命和交通组织成本对排序的影响。"),
        (("SMAA", "可接受"), "SMAA-2 对允许的权重和不确定指标联合抽样，用各方案落入每个名次的频率表示排名可接受度。"
         "应同时报告期望名次与进入前列的概率，并检查权重分布和候选池改变后结论是否稳定。"),
        (("投资组合", "连片施工", "MILP"), "养护投资组合要同时考虑处治的风险覆盖、连续施工长度和进场费。"
         "单元排序给出优先程度，组合优化再决定哪些相邻单元可以一起施工。预算有结余时，应先核查工法与施工窗口。"),
        (("预测", "马尔可夫"), "次年模型给出单元 PCI 的预测分布。五年规划另用马尔可夫模型，按各路况等级的概率计算期望值，"
         "不从次年中位数接着推算。历史数据中有向好转移，因此期望值可能回升，不能据此判断路面自行恢复或养护有效。"),
        (("PCI", "RQI", "RDI", "PBI", "SRI", "PQI"),
         "PCI 反映路面损坏程度，RQI 反映行驶质量，SRI 反映抗滑性能。路面平整并不保证抗滑良好。"
         "RDI 和 PBI 分别反映车辙和跳车情况。计算 PQI 时需按公路等级和路面类型选用相应指标与权重，不能仅凭 PCI 推算其余指标。"),
        (("元/平方米", "元/平米", "元/M2", "每平方米", "面积单价"),
         "按面积计价可以比较不同长度和宽度路段的单位处治成本。面积单价乘以实际处治面积得到变动费用，"
         "进场费按连续施工段另计。缺面积时可以比较单价，段落总价仍需补齐工程量。"),
        (("规范", "JTG", "条款"), "先核对规范版本、道路等级和路面类型，再区分硬性条件、建议条件与可通过预处治消除的障碍。"
         "引用时应回查原文条款及适用范围，项目级检测留到设计复核。"),
    ]
    parts = [body for keys, body in topics if any(k in text for k in keys)]
    if not parts:
        return "我没能确定你想了解的内容。你想问这个助手的能力、养护原理，还是某段路的具体情况？"
    writing = any(k in text for k in ("写", "稿", "论文", "润色", "简报", "说明书"))
    return ("**技术说明（草稿）**\n" if writing else "**专业分析推断**\n") + "\n".join(parts[:3])


@lru_cache(maxsize=1)
def _packages():
    return load_config()["test_packages"]


def _screening(d, state, value):
    rows = [(i, row) for i, row in enumerate(d["decisions"]) if row["region"] != "NEG"
            and row["treatment_id"] not in state.excluded_treatments
            and (state.allowed_treatments is None or row["treatment_id"] in state.allowed_treatments)]
    rows.sort(key=lambda pair: (not pair[1].get("candidate"), pair[1]["region"] not in ("POS_L1", "POS_FULL")))
    if not rows:
        return "L1 当前条件下未找到可列为备选的工法，按障碍项核查预处治与 VoI 补测。"
    sid = rows[0][1]["segment_id"]
    options, needed = [], set()
    for i, row in rows:
        if row["segment_id"] != sid:
            continue
        label = treatment_names().get(row["treatment_id"], row["treatment_id"])
        needed.update(row.get("l2_missing", []))
        lo, hi = (value(f"decisions.{i}.{k}") for k in ("Bel_hard", "Pl_hard"))
        options.append(f"{label}（{row['region']}，[{lo:.3f}, {hi:.3f}]）")
        if len(options) == 3:
            break
    tests = [TESTS.get(k, k) for k, spec in _packages().items() if needed.intersection(spec["fields"])]
    gaps = "、".join(tests) or "适用条件与尚缺的现场资料"
    scope = (f"筛查范围共 {value('scope_unit_count')} 个运营单元，其中 {value('candidate_count')} 个为预防养护候选，"
             if "scope_unit_count" in d else "")
    return (scope + f"L1 初筛示例 {sid}，各工法硬条件 [Bel, Pl] 为" + "、".join(options) +
            f"。L2 可将{gaps}纳入 VoI 补测比选。"
            "BND_ADVISORY 表示建议条件有偏离，需单独论证。")


def _render_v3_2_evidence(d, value, msg):
    ev = d["v3_2_evidence"]
    transitions = ev.get("transitions") or []
    if not transitions:
        return None
    mentioned_pairs = {(int(a), int(b)) for a, b in re.findall(r"(20\d\d)\D{1,8}(20\d\d)", msg)}
    selected = [
        (i, row) for i, row in enumerate(transitions)
        if (row["as_of_year"], row["after_eval_year"]) in mentioned_pairs
    ]
    if not selected:
        selected = [
            (i, row) for i, row in enumerate(transitions)
            if row["evidence_class"] in (
                "same_lane_same_year_order_unknown", "same_lane_strict_order",
                "suspected_routine_patch", "conflict",
            ) or (row.get("target_delta_pci_standard") or 0) > 0
        ] or [(i, row) for i, row in enumerate(transitions)]
    parts = [f"{ev['segment_id']} 历史年度证据"]
    for i, row in selected[:4]:
        prefix = f"v3_2_evidence.transitions.{i}."
        y0 = value(prefix + "as_of_year")
        y1 = value(prefix + "after_eval_year")
        p0 = value(prefix + "pci_standard_t", "分")
        p1 = value(prefix + "target_pci_standard_t1", "分")
        cls = row["evidence_class"]
        if cls in ("same_lane_strict_order", "same_lane_same_year_order_unknown"):
            cnt = value(prefix + "candidate_count")
            nb_r = value(prefix + "neighbor_rises")
            nb_n = value(prefix + "neighbor_n")
            order_note = "同年无具体施工与检测月日，无法仅凭年份判定先后顺序" if cls == "same_lane_same_year_order_unknown" else "严格位于两次检测年之间"
            verb = "升至" if p1 > p0 else "降至" if p1 < p0 else "保持在"
            parts.append(
                f"{y0}→{y1} 年标准 PCI 由 {p0:.2f} {verb} {p1:.2f}，"
                f"匹配同车道候选事件 {row.get('event_ids') or '未编号'}（去重计数 {cnt}），"
                f"相邻 {nb_n} 个单元中有 {nb_r} 个同步回升；{order_note}"
            )
        elif cls == "suspected_routine_patch":
            clues = []
            if row.get("trans_crack_m_t") is not None and row.get("trans_patch_m_t1") is not None:
                clues.append(
                    f"横裂 {value(prefix + 'trans_crack_m_t', 'm'):.2f} m 次年未见正值且横裂条状修补为 {value(prefix + 'trans_patch_m_t1', 'm'):.2f} m"
                )
            if row.get("long_crack_m_t") is not None and row.get("long_patch_m_t1") is not None:
                clues.append(
                    f"纵裂 {value(prefix + 'long_crack_m_t', 'm'):.2f} m 次年未见正值且纵裂条状修补为 {value(prefix + 'long_patch_m_t1', 'm'):.2f} m"
                )
            hist_note = "养护历史栏均空白" if row.get("history_unprovided") else "未匹配到养护事件"
            verb = "升至" if p1 > p0 else "降至" if p1 < p0 else "保持在"
            parts.append(
                f"{y0}→{y1} 年标准 PCI 由 {p0:.2f} {verb} {p1:.2f}，{hist_note}，"
                + ("、".join(clues) + "，" if clues else "")
                + "仅归类为 suspected_routine_patch 间接修补线索，需日常工单或病害图像核实，不能仅凭分数回升认定养护"
            )
        elif cls == "conflict":
            parts.append(
                f"{y0}→{y1} 年标准 PCI 由 {p0:.2f} 变化至 {p1:.2f}，存在养护标注冲突（conflict），保留冲突标记不作强行归因"
            )
        else:
            sri_note = ""
            if row.get("sri_t") is not None and row.get("target_sri_t1") is not None:
                s0 = value(prefix + "sri_t", "分")
                s1 = value(prefix + "target_sri_t1", "分")
                s_verb = "降至" if s1 < s0 else "升至" if s1 > s0 else "保持在"
                sri_note = f"，同期 SRI 由 {s0:.2f} {s_verb} {s1:.2f}"
            diff_val = value(prefix + "pci_abs_delta", "分")
            cls_note = "未提供养护历史" if cls == "history_unprovided" else "未见对应养护记录"
            parts.append(
                f"{y0}→{y1} 年标准 PCI 由 {p0:.2f} 变为 {p1:.2f}（幅度 {diff_val:.2f} 分）{sri_note}，"
                f"{cls_note}（{cls}），证据不足以归因于确定施工或纯测量误差"
            )
    return "；".join(parts) + "。"


def _render_v3_2_forecast(d, value, is_intervention=False, target_year=None):
    v32 = d["v3_2_preview"]
    sid = v32["segment_id"]
    y0 = value("v3_2_preview.y0", "分")
    x0 = value("v3_2_preview.x0_mean", "分")
    x0_lo = value("v3_2_preview.x0_q05", "分")
    x0_hi = value("v3_2_preview.x0_q95", "分")
    origin_y = value("v3_2_preview.as_of_year")
    nat = v32["natural_path"]
    traj = "、".join(
        f"{value(f'v3_2_preview.natural_path.{i}.target_year')}年 {value(f'v3_2_preview.natural_path.{i}.x_mean', '分'):.2f}"
        for i in range(len(nat))
    )
    last_i = next((i for i, row in enumerate(nat) if row.get("target_year") == target_year), len(nat) - 1)
    end_y = value(f"v3_2_preview.natural_path.{last_i}.target_year")
    tau = value("v3_2_preview.tau_crit", "分")
    x_risk = value(f"v3_2_preview.natural_path.{last_i}.x_risk")
    y_lo = value(f"v3_2_preview.natural_path.{last_i}.y_q05", "分")
    y_hi = value(f"v3_2_preview.natural_path.{last_i}.y_q95", "分")
    y_risk = value(f"v3_2_preview.natural_path.{last_i}.y_risk")
    pqi_note = "该单元为 pci_fallback 模式，仅预测标准 PCI，PQI 留空。" if v32["input_mode"] == "pci_fallback" else "口径为标准 PCI。"
    if is_intervention and v32.get("intervention"):
        iv = v32["intervention"]
        tyear = value("v3_2_preview.intervention.treatment_year")
        n_proj = value("v3_2_preview.intervention.n_projects")
        mixed_p = value("v3_2_preview.intervention.mixed_projects")
        if iv["applied_rho"] is None:
            return (
                f"{sid} {origin_y} 年实测 PCI {y0:.2f}、潜在初值均值 {x0:.2f}。"
                f"指定 {tyear} 年实施 {iv['treatment_name']} 时，截至 {value('v3_2_preview.trained_through')} 年本地严格跨年工程数为 {n_proj} 项"
                f"（含混合回填候选 {mixed_p} 项），证据等级为 {iv['evidence_tier']}，不虚构恢复点值。"
                f"保留无养护自然潜态轨迹：{traj}（施工前轨迹逐年一致；检测前与检测后施工两套时序均回退自然路径），"
                f"{end_y} 年预计检测 P05–P95 区间 [{y_lo:.2f}, {y_hi:.2f}]，单次实测仍可能因观测波动高于上年。{pqi_note}"
            )
        rho = value("v3_2_preview.intervention.applied_rho")
        pre_traj = "、".join(
            f"{value(f'v3_2_preview.intervention.pre_inspection_path.{i}.target_year')}年 {value(f'v3_2_preview.intervention.pre_inspection_path.{i}.x_mean', '分'):.2f}"
            for i in range(len(iv["pre_inspection_path"]))
        )
        post_traj = "、".join(
            f"{value(f'v3_2_preview.intervention.post_inspection_path.{i}.target_year')}年 {value(f'v3_2_preview.intervention.post_inspection_path.{i}.x_mean', '分'):.2f}"
            for i in range(len(iv["post_inspection_path"]))
        )
        route_note = f"严格样本来源路线：{iv['routes']}（跨路线迁移需结合本地结构核验）。" if iv.get("routes") else ""
        support_note = ""
        if not iv.get("in_support") and iv.get("pci_min") is not None and iv.get("pci_max") is not None:
            pmin = value("v3_2_preview.intervention.pci_min", "分")
            pmax = value("v3_2_preview.intervention.pci_max", "分")
            support_note = f"注意：施工前预估 PCI 位于严格支持域 [{pmin:.2f}, {pmax:.2f}] 之外（域外外推）。"
        return (
            f"{sid} {origin_y} 年实测 PCI {y0:.2f}、潜在初值均值 {x0:.2f}。"
            f"指定 {tyear} 年实施 {iv['treatment_name']}（严格工程 {n_proj} 项，参考恢复率 {rho:.3f}，非因果效果）："
            f"施工前与无养护自然轨迹（{traj}）逐年一致；检测前施工潜态均值 {pre_traj}，检测后施工潜态均值 {post_traj}。"
            f"{route_note}{support_note}{pqi_note}"
        )
    legacy_note = ""
    if d.get("annual") and d.get("envelope"):
        old_med = value("annual.0.pci_standard_q50", "分")
        old_y0 = value("annual.0.target_year")
        env_idx = next((i for i, e in enumerate(d["envelope"]) if e.get("target_year") == end_y), len(d["envelope"]) - 1)
        old_end_y = value(f"envelope.{env_idx}.target_year")
        old_end = value(f"envelope.{env_idx}.pci_stabilized_ipcw", "分")
        legacy_note = f" 旧版归档对照（独立口径未拼接）：{old_y0} 年年度中位数 {old_med:.2f}，五年马尔可夫 {old_end_y} 年期望 {old_end:.2f}。"
    return (
        f"{sid} {origin_y} 年实测 PCI {y0:.2f}，经状态滤波的潜在初值均值 {x0:.2f}（P05–P95 区间 [{x0_lo:.2f}, {x0_hi:.2f}]）。"
        f"在 {v32['scenario']} 交通情景与无新增养护下，潜在 PCI 均值单调不升：{traj}；"
        f"{end_y} 年潜态低于 {tau:.1f} 分概率 {x_risk:.1%}。"
        f"共享观测层预计 {end_y} 年检测 PCI P05–P95 区间为 [{y_lo:.2f}, {y_hi:.2f}]（检测低于阈值概率 {y_risk:.1%}），"
        f"因此单次检测仍可能高于上年而不代表路面自行恢复。{pqi_note}{legacy_note}"
    )


def _finding(r, state, claims, message="", review_focus=None):
    d, name = r.result, r.tool_name

    def value(path, unit=None):
        v = resolve_path(d, path)
        claims.append(TypedClaim(receipt_id=r.receipt_id, result_path=path, value=v, unit=unit,
                                   execution_mode=r.execution_mode, is_counterfactual=r.is_counterfactual,
                                   evidence_refs=r.evidence_refs[:2]))
        return v

    if review_focus and name == REVIEW:
        from .decision_loop_v1.feedback import explain
        return explain(review_focus, d, value)
    kind, body = _finding_body(r, state, value, message)
    gaps = d.get("input_gaps", {})
    if name == SMAA:
        gaps = {k: ids for k, ids in gaps.items() if k in RANK_FIELDS}
    if gaps:
        priced = d.get("priced_unit_count") is not None
        completed = "priced_unit_count" if priced else "located_unit_count"
        label = "可计价" if priced else "具备排序基础字段"
        body += (f"范围共 {value('scope_unit_count')} 个单元，{label}的有 {value(completed)} 个。"
                 f"待补字段为{'、'.join(gaps)}，涉及单元见回执。")
    return kind, body


def _condition(d, value, message):
    year = value("as_of_year", "年")
    focus = d["scope"]
    scope = ("选定单元" if focus["segment_id"] else "选定路线" if focus["route_id"] else "全项目")
    if focus["region"]:
        scope = focus["region"] + ("内的" + scope if scope != "全项目" else "")
    if focus["direction_code"]:
        scope += "的" + focus["direction_code"]
    if not d["unit_count"]:
        years = "、".join(str(value(f"available_years.{i}")) for i in range(len(d["available_years"])))
        return f"{scope}在 {year} 年没有检测记录。项目已登记的检测年份有 {years}，请核对路线和年份。"
    if "readiness" in d:
        check = d["readiness"]
        full = check["pricing"] == d["unit_count"]
        status = ("排序与计价的基础字段齐全。" if full else
                  "部分单元可以进入排序与计价，尚不能覆盖全部单元。" if check["pricing"] else
                  "可先做需求排序和网级估算，施工条件待核。" if check["ranking"] else
                  "目前缺少排序基础字段，可先查看已有路况。")
        lines = [f"{year} 年{scope}共检查 {value('unit_count')} 个检测单元。{status}",
                 f"按同一行同时满足全部要求统计，具备初筛基础字段的有 {value('readiness.l1')} 条，"
                 f"具备排序基础字段的有 {value('readiness.ranking')} 条，"
                 f"同时具备计价基础字段的有 {value('readiness.pricing')} 条。"]
        if missing := check["missing"]:
            lines.append("待核字段包括" + "、".join(
                f"{info['label']}（缺 {value('readiness.missing.' + key + '.count')} 条）"
                for key, info in missing.items()) + "。原表位置示例见证据与声明。")
            if {"lane_code", "structure_category"} & missing.keys():
                lines.append("缺车道时按路线、方向和桩号区间分析，缺结构类别时保留未知。有工程量和可比工法时仍可做网级投资试算，施工前须核实。")
            if "area_m2" in missing:
                lines.append("检测面积也可用有效的起终点桩号和对应路面宽度计算。")
        if check["estimated_area_count"]:
            lines.append(f"其中 {value('readiness.estimated_area_count')} 条面积按桩号长度和项目宽度 "
                         f"{value('readiness.default_width_m', '米'):g} 米估算，计价前请核对实际宽度。")
        if year != max(d["available_years"]):
            lines.append("这是历史年度核查，项目试排使用最新检测年。")
        lines.append("本次只检查数据，尚未生成项目库。可先预览需求储备，实际入选还需核查工法适用性和预算。")
        return "".join(lines)
    if "MQI" in message.upper() and "PQI" not in message.upper():
        mqi = d["quality_rates"]["MQI"]
        if not mqi["confirmed"] and mqi["supplied"]:
            return (f"{year} 年{scope}有 {value('quality_rates.MQI.supplied')} 条数值型 MQI。"
                    "请在项目参数的优化目标中确认它与 PQI 处于同一评定单元和统计范围，再核算路率。")
        if not mqi["confirmed"] or not d["indicators"].get("MQI", {}).get("count"):
            return (f"{year} 年{scope}没有有效的数值型 MQI，无法核算 MQI 均值或优良路率。"
                    "请补充对应评定单元的公路技术状况指数。仅有等级、路面分项或路线均值不能代替该指标。")
        item = "excellent" if "优等" in message else "good"
        mean = value("indicators.MQI.mean", "分")
        text = f"{year} 年{scope}的 MQI 实测均值为 {mean:.2f} 分。"
        if mqi[item]["share"] is None:
            return text + "缺少对应的有效评定长度，无法计算路率。"
        share = value("quality_rates.MQI."+item+".share")
        title = "优等路率" if item == "excellent" else "优良路率"
        return text + f"按有效评定长度计算，{title}为 {share:.2%}。"
    scores = [f"{key} 均值为 {value(f'indicators.{key}.mean','分'):.2f} 分"
              for key in ("PQI", "PCI", "RQI", "RDI", "PBI", "SRI", "PWI", "PSSI")
              if d["indicators"].get(key, {}).get("count") and (key in ("PQI", "PCI", "RQI") or key in message.upper())]
    lines = [f"{year} 年{scope}覆盖 {value('route_count')} 条路线、{value('unit_count')} 个检测单元。"]
    if scores:
        lines.append(f"各指标按有实测值的单元等权计算，{'，'.join(scores)}。")
    if not d["indicators"].get("PCI", {}).get("count"):
        lines.append("该年缺少 PCI 实测，不使用之后的检测值补算当时路况。")
    for code, data in d.get("quality_rates", {}).items():
        if code == "MQI" and code not in message.upper():
            continue
        if not data["confirmed"] or code == "MQI" and not data["good"]["evaluated_m"]:
            lines.append("未具备同口径 MQI 和有效评定长度，无法核算 MQI 优良路率。")
            continue
        for name, title in (("good", "优良路率"), ("excellent", "优等路率")):
            if data[name]["percent"] is not None and (name == "good" or "优等" in message):
                share = value(f"quality_rates.{code}.{name}.share")
                lines.append(f"按有分值和长度的评定单元计算，{code} {title}为 {share:.2%}。")
    for code in ("PQI", "PCI"):
        if code in d["grades"]:
            prefix = "grades." + code
            lines.append(f"按原表 {code} 分级，{value(prefix+'.graded')} 条有效分级中，"
                         f"优良占 {value(prefix+'.good_share'):.1%}，次、差共 {value(prefix+'.poor')} 条，"
                         f"占 {value(prefix+'.poor_share'):.1%}。")
    missing = [k for k in ("PQI","RQI","RDI","PBI","PWI","SRI","PSSI") if k in message.upper()
               and not d["indicators"].get(k, {}).get("count")]
    if missing:
        lines.append("所选范围缺少 " + "、".join(missing) + " 有效实测值。")
    pqi, pci = d["grades"].get("PQI"), d["grades"].get("PCI")
    if pqi and pci and pqi["graded"] == pci["graded"] == d["unit_count"]:
        if pqi["good_share"] > .5 and pci["poor_share"] > pqi["poor_share"]:
            lines.append("路面综合状况以优、良为主，路面损坏状况的次差占比更高。")
    if pci and pci["poor"]:
        lines.append("建议先核查原表 PCI 为次、差的路段，再结合病害和结构检测判断养护需求。")
    if len(d["directions"]) > 1 and all(row["pci_mean"] is not None for row in d["directions"]):
        lines.append("分方向看，" + "，".join(
            f"{row['direction']}的损坏状况指数均值为 {value(f'directions.{i}.pci_mean', '分'):.2f} 分"
            for i, row in enumerate(d["directions"][:4])) + "。")
    seen = set()
    for i, item in enumerate(d["materials"]):
        if item["kind"] in seen:
            continue
        seen.add(item["kind"])
        terms = "（匹配到“" + "、".join(item["terms"][:3]) + "”）" if item["terms"] else ""
        measure = (f"关联范围内有 {value(f'materials.{i}.measured')} 条 {item['indicator']} 有效记录，"
                   f"平均 {value(f'materials.{i}.mean','分'):.2f} 分。" if item["measured"] else
                   f"关联范围缺少 {item['indicator']} 实测值。")
        lines.append(f"结合{item['topic']}资料{terms}，{measure}{item['review']}")
    if d["materials"]:
        lines.append("可在地区资料中逐份核对原文和低分位置。" if len(seen) == len(d["materials"]) else
                     "每类摘要列出一份资料，可在地区资料中逐份核对原文和低分位置。")
    elif "养护需求" in message or "地区资料" in message:
        lines.append("未找到适用于该范围和年份的地区资料。可补充巡查、养护、气候和交通资料后再核查。")
    return "".join(lines)


def _finding_body(r, state, value, message):
    d, name = r.result, r.tool_name
    if name in REVIEW_TOOLS:
        from .decision_loop_v1.findings import finding
        return finding(name, d, value)
    if name == LIBRARY:
        scope = d["route_id"] or "全项目"
        text = (f"{scope}以 {value('origin')} 年为起点，预览未来 {value('horizon')} 年的 {d['metric']} 目标方案。"
                f"首次触发需求 {value('demand_count')} 条，其中待核 {value('pending_count')} 条。")
        if "comparison" in d:
            text += (f"采用{d['support']['model_name']}。同一年度有至少两项可比工法的需求 {value('comparison.paired_units')} 条，"
                     f"比选缺口 {value('comparison.shortfall_units')} 条。")
        if d["investment_yuan"] is not None:
            text += f"本次试算总额 {value('investment_yuan', '元'):,.2f} 元，未改动项目设置。"
        text += d["solver_status"] + "。"
        if not d["selected_available"]:
            text += "".join(d["limitations"]) + "当前只列需求，不计入拟安排支出。"
        else:
            i, chosen = next((i, x) for i, x in enumerate(d["alternatives"]) if x["strategy"] == d["strategy"])
            def result(key, unit):
                return value(f"alternatives.{i}.{key}", unit)
            text += (f"{chosen['name']}拟安排 {value('scheduled_sections')} 个施工段，"
                     f"支出 {value('spend_yuan', '元'):,.2f} 元，养护费用现值 {result('pv_yuan', '元'):,.2f} 元。"
                     f"各组逐年合计的达标里程缺口为 {result('shortfall_km_year','公里·年'):.3f} 公里·年。")
            if chosen["improvement_per_wan"] is not None:
                text += f"每万元现值带来 {result('improvement_per_wan','分·公里·年/万元'):.3f} 分·公里·年的情景改善。"
            if chosen["sections"]:
                text += (f"材料生产、运输与施工合计 {result('carbon_t','吨'):.3f} 吨 CO₂e。"
                         if chosen["carbon_t"] is not None else "入选工法的碳因子不全，排放总量待核。")
                text += (f"规划期净收益现值 {result('net_benefit_yuan','元'):,.2f} 元。"
                         if chosen["net_benefit_yuan"] is not None else "通行节约或施工干扰费未齐，未计算净收益。")
            text += "".join(d["limitations"])
        return "养护项目库预览", text + "可在养护项目库查看年度缺口和明细，确认后另存版本。"
    if name == SEARCH:
        card = next((c for c in d["cards"] if c["anchor_verified"] and c.get("standard")
                     and c.get("review_status") in ("active", "approved")), None)
        if not card:
            return "规范要求", "本次没有可直接引用的已审核条文，需核对版本与适用范围。"
        return "规范要求", f"可回查《{card['standard']}》{card.get('clause_number') or ''}，原文位置见本地核验锚点。"
    if name == FACTS:
        if "readiness" in d:
            return "建库条件检查", _condition(d, value, message)
        if "indicators" in d:
            return "实测路况", _condition(d, value, message)
        if d.get("v3_2_evidence") and any(w in message for w in ("为什么", "为何", "原因", "修补", "横裂", "纵裂", "回升", "升到", "只升", "核查", "冲突")):
            if rendered := _render_v3_2_evidence(d, value, message):
                return "工程事实", rendered
        sizes = "、".join(f"{label} {value('layer_counts.'+k)}" for k, label in LAYERS.items())
        scope = d["units"][0]["segment_id"] + " " if len(d["units"]) == 1 else "当前抽查范围"
        return "工程事实", f"{scope}的记录数为{sizes}。空白养护记录保留为未知，表内统计不外推到全线。"
    inspection = ""
    if d.get("l1_inspection_count"):
        fields = "、".join(k.split("_")[0].upper() for k in d.get("l1_missing_by_field", {}))
        detail = f"，待补指标包括 {fields}" if fields else ""
        inspection = (f"L1 需五指标补检的单元共 {value('l1_inspection_count')} 个{detail}。"
                      "费用待核，未计入 L2 工法检测包。")
    if name == SCREEN:
        return "规范要求", _screening(d, state, value) + inspection
    if name == VOI:
        packages = "、".join(sorted({TESTS.get(o["package_id"], o["package_id"]) for o in d["workorders"]})) or "当前无入选检测包"
        return "研究情景假设", (f"L2 VoI 补测覆盖 {value('tested_units')} 个单元，费用 {value('spent_yuan','元'):,.2f} 元，"
                                f"检测包为 {packages}。检测费与通过率采用情景值。" + inspection)
    if name in (PREDICT, ARCHIVE):
        if d.get("model_source") == "regional_history":
            last = len(d["annual_observations"]) - 1
            return "实测路况", (f"{value('as_of_year')} 年有 {value('unit_count')} 个检测单元，"
                               f"实测 PCI 均值为 {value(f'annual_observations.{last}.pci_mean', '分'):.2f} 分。"
                               + d["projection_note"])
        if d.get("model_source") in ("regional_markov", "regional_curves"):
            points = [f"{value(f'envelope.{i}.target_year')} 年 {value(f'envelope.{i}.pci_stabilized_ipcw','分'):.2f}"
                      for i in range(len(d["envelope"]))]
            support = d["history_support"]
            answer = (f"{value('as_of_year')} 年实测 {value('unit_count')} 个单元，"
                      f"其中 {value('history_support.projected_units')} 个可用{d['model_name']}预测，"
                      f"本项目有 {value('history_support.measured_pairs')} 对相邻年实测，"
                      f"{value('history_support.interpolated_pairs')} 对年度转移含插值。"
                      f"无新增养护情景下，各年 PCI 期望均值为 {'、'.join(points)} 分。")
            if d["unit_count"] == 1 and not support["current_with_history"]:
                answer += "当前单元只有起报年同口径记录，预测采用项目样本外推。"
            if support["low_origins"] and support["lowest_band"]["training_pairs"]:
                answer += (f"项目最低分档有 {value('history_support.lowest_band.training_pairs')} 对训练样本，"
                           f"估计年损失比例为 {value('history_support.lowest_band.annual_loss'):.2%}。")
            if d.get("rapid_decay") and any(k in message for k in ("最快", "靠前", "排名", "排序", "哪些")):
                top = [f"{row['segment_id']} 下降 {value(f'rapid_decay.{i}.drop_points','分'):.2f} 分"
                       for i, row in enumerate(d["rapid_decay"][:3])]
                answer += "期末降幅靠前的单元有 " + "、".join(top) + "。"
            return "模型预测", answer + d["projection_note"]
        if d.get("comparison"):
            labels = {"low": "低增长", "medium": "中增长", "high": "高增长", "baseline": "基准"}
            points = []
            for i, row in enumerate(d["comparison"]):
                year = value(f"comparison.{i}.target_year", "年")
                score = value(f"comparison.{i}.pci_stabilized_ipcw", "分")
                points.append(f"{year} 年{labels.get(row['scenario'], row['scenario'])} {score:.2f} 分")
            return "模型预测", (f"按相同的 {value('unit_count')} 个运营单元等权计算，预测 PCI 均值为"
                            + "，".join(points) + "。")
        if d.get("v3_2_preview"):
            if name == PREDICT and r.params.get("overrides", {}).get("v3_2_intervention"):
                return "模型预测", _render_v3_2_forecast(d, value, is_intervention=True)
            if name == ARCHIVE and (
                len(d.get("annual", [])) == 1
                and any(w in message for w in ("不养护", "无养护", "自然", "五年", "5年", "变化", "潜在", "波动", "PCI"))
            ):
                return "模型预测", _render_v3_2_forecast(d, value, is_intervention=False, target_year=r.params.get("target_year"))
        rows = d.get("forecasts", d.get("annual", []))
        lines = [f"覆盖 {value('unit_count')} 个运营单元"]
        if d.get("rapid_decay"):
            top = [f"{x['segment_id']} 下降 {value(f'rapid_decay.{i}.drop_points','分'):.2f} 分"
                   for i, x in enumerate(d["rapid_decay"][:3])]
            lines.append(f"至 {value('rapid_decay.0.target_year')} 年，预计 PCI 降幅靠前的单元有" + "、".join(top))
        elif name == ARCHIVE and d.get("envelope"):
            lines.append(f"至 {value('envelope.0.target_year')} 年，指定情景未检出满足条件的正降幅")
        if rows:
            key = "annual.0." if name == ARCHIVE else "forecasts.0."
            row = rows[0]
            lines.append(f"次年预测示例为 {row['segment_id']}，{value(key+'target_year')} 年 PCI 中位数为 "
                         f"{value(key+'pci_standard_q50','分'):.2f}，共形区间 "
                         f"[{value(key+'pci_standard_conformal_lo'):.2f}, {value(key+'pci_standard_conformal_hi'):.2f}]")
        if "pqi" in r.missing_fields or any(row["input_mode"] == "pci_fallback" for row in rows):
            lines.append("pci_fallback 单元仅预测 PCI，PQI 留空")
        if name == PREDICT and state.horizon_years > 1:
            lines.append(d.get("projection_note", "本次仅支持次年推理，未将次年结果当作多年轨迹").rstrip("。"))
        return "模型预测", "，".join(lines) + "。"
    if name == SMAA:
        if not d["rankings"]:
            return "专业分析推断", "当前范围没有可排序的候选，未运行 SMAA 抽样，可复核范围及筛查条件。"
        return "专业分析推断", (f"SMAA 候选池 {value('candidate_pool_size')} 个单元，{d['rankings'][0]['segment_id']} "
                f"期望名次 {value('rankings.0.expected_rank'):.2f}，进入前 {value('rankings.0.top_k')} 名的"
                f"可接受概率为 {value('rankings.0.p_top_k'):.1%}。")
    if name == LCCA:
        if not d["options"]:
            return "研究情景假设", "当前没有可计价工法，先保留 L1 备选并核查 " + "、".join(r.missing_fields or ["工程量与价格"]) + "。"
        o = d["options"][0]
        return "研究情景假设", (f"LCCA 比较 {value('option_count')} 项，示例 {o['segment_id']} 的 {o['name']} "
                             f"等额年费用 {value('options.0.lcca_euac_yuan','元/年'):,.2f} 元，进场费另计。")
    if name == SOLVE:
        if not d.get("plan_id"):
            reason = {"solver_failed": "求解器未认证结果", "missing_inputs": "缺少试排输入，尚未判断可行性"}.get(
                d["solver_status"], "当前约束无法组成非空方案")
            return "专业分析推断", reason + "。" + "".join(d["relaxation_suggestions"])
        tilt = (f"抗滑权重增量为 {value('skid_priority_tilt'):g}，安全预留上限为预算的 {value('safety_cap_ratio'):.1%}。"
                if d.get("skid_priority_tilt") else "")
        return "研究情景假设", (f"{d['plan_id']} 预算 {value('budget_yuan','元'):,.2f} 元，路面支出 "
                f"{value('spend_yuan','元'):,.2f} 元，余 {value('remaining_yuan','元'):,.2f} 元，"
                f"入选 {value('n_candidates')} 个候选、{value('n_sections')} 个施工段，"
                f"覆盖 {value('safety_covered')} 个安全复核单元。{tilt}L1 备选与 VoI 补测分别见施工段和现场检测台账。")
    if name == COMPARE:
        reasons = Counter(d["cancellation_reasons"].values())
        why = "、".join(f"{REASONS.get(k, k)} {n} 个" for k, n in reasons.items()) or "无取消单元"
        return "专业分析推断", (f"差异 {d['plan_a']} → {d['plan_b']}，路面支出由 {value('before.cost_yuan','元'):,.2f} 元"
                f"变为 {value('after.cost_yuan','元'):,.2f} 元，新增 {len(d['added_units'])}、取消 {len(d['removed_units'])} 个单元。"
                f"取消原因按单元归类为{why}。")
    if name == INSPECT:
        if d["ledger"].startswith("06_") and d["rows"] and "方案值" in d["rows"][0]:
            amounts = [f"{row['指标']} {value(f'rows.{i}.方案值','元'):,.2f} 元" for i, row in enumerate(d["rows"][:3])]
            return "研究情景假设", d["plan_id"] + " " + "，".join(amounts) + "。专项和补测另计。"
        return "研究情景假设", f"{d['plan_id']} 台账 {d['ledger']} 匹配 {value('row_count')} 行。"
    raise ValueError("No renderer for registered operation")


def render_answer(state, meta, turn):
    lines, claims = [], []
    if turn.intent == "chat":
        lines.append(discussion(state, turn))
    elif turn.intent == "onboard":
        lines.append(guidance(meta))
    for r in turn.receipts:
        kind, body = _finding(r, state, claims, turn.message, getattr(turn,"review_focus",None))
        scenario = " · 反事实" if r.is_counterfactual else ""
        reuse = " · 缓存复用" if r.cached_reuse else ""
        lines.append(f"**{kind}** [{r.receipt_id}] {r.execution_mode}{reuse}{scenario}  {body}")
        if caveat := r.uncertainty.get("causal_availability"):
            lines.append(caveat)
    if any(has_ood(r.result) for r in turn.receipts):
        lines.append(f"**模型预测** {OOD}，该路线与输入模式缺少历史支持，外推结果需用本地检测复核。")
    if any(r.tool_name in (SOLVE, SMAA, LCCA, VOI, SCREEN) for r in turn.receipts):
        lines.append(NOTE)
    lines.extend(turn.diagnostics)
    if not lines:
        lines.append("请给出路面试排预算或补充分析范围。" if turn.intent == "portfolio" else guidance(meta))
    return Reply(answer="\n\n".join(lines), claims=claims)
