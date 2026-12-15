"""Engineering review ledgers. No signature, acceptance result or dispatch instruction."""
from datetime import datetime
from io import BytesIO
import json
from xml.etree import ElementTree as ET
from zipfile import ZipFile, ZipInfo, ZIP_DEFLATED

import numpy as np
import pandas as pd
from openpyxl import Workbook, load_workbook
from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
from openpyxl.utils import get_column_letter

from pavement_knowledge.core.hashing import sha256
from pavement_knowledge.knowledge_v4_1 import load_config as knowledge_config

from . import LANE, METHOD, ROOT, UNIT
from .lcca_catalog import AREA, RISK, SCORE
from .tiered_queues import StructureSpecialQueue


ANCHORS = {
    "design": ["设计单元应由性质相似且空间连续的评价单元合并而成", "设计单元长度宜满足养护施工最小长度的要求",
               "路面使用性能衰变模型应根据技术方案的不同分别制定", "应计算车辆绕行产生的道路使用者费用",
               "应采用费用现值指标(PVC)对养护方案的经济效益进行评价"],
    "decisions": ["应测算分析期内不同的养护资金投入对应的养护预期效益", "严重影响结构服役安全或车辆行驶安全的项目",
                  "逐年通过排序法选择", "公式 D. 3.2-1:", "公式 D. 3.2-2:", "表 D.4.4 养护排序指数计算结果"],
    "economics": ["应按式 A.1.5 计算分析期末的路面残值", "当量平均年度费用(EUAC)",
                  "绘制路面性能变化曲线,计算路面性能曲线下面积", "公式 A.2.3:"],
    "structures": ["功能性罩面应采用机械化作业方式", "需要改善抗滑等使用性能的沥青路面",
                   "应通过桥梁荷载验算", "应计算隧道净空", "应做好与桥隧已有排水设施的衔接"],
    "alternatives": ["每类养护需求单元的备选方案不应少于2个"],
    "quality": ["路面加铺、罩面前应按规范和设计要求对下承层病害进行处治",
                "表 5.2.2 加铺或铣刨重铺沥青混凝土面层实测项目", "表 5.3.2 微表处和稀浆封层实测项目",
                "表 5.4.2 碎石封层实测项目", "表 5.5.2 就地热再生实测项目"],
    "index": ["表7.4.3 PQI各分项指标权重", "应二者取一"],
    "regional": ["建立养护项目库，制定年度养护计划", "交通组织、质量安全、进度管理和工程验收等工作"],
}


def verify_standards(cfg):
    rows = []
    for key, anchors in ANCHORS.items():
        path = ROOT/cfg["local"]["standards"][key]
        lines = path.read_text().splitlines()
        digest = sha256(path)
        for anchor in anchors:
            line = next((i for i, s in enumerate(lines, 1) if anchor in s), None)
            if line is None:
                raise ValueError(f"Unverified standard text: {key} / {anchor}")
            rows.append(dict(source=path.name, sha256=digest, line=line, verbatim=anchor))
    return rows


def stake(m):
    km, metres = divmod(round(float(m), 6), 1000)
    return f"K{int(km)}+{metres:010.6f}".rstrip("0").rstrip(".")


def _json(values):
    return json.dumps(list(values), ensure_ascii=False, separators=(",", ":"))


def design_sections(selected, pool, options, catalog, cfg):
    if selected.empty:
        return pd.DataFrame(columns=["section_id", *LANE, "start_m", "end_m", "station_range", "length_m",
            "area_m2", "n_candidates", "n_transitions", "primary_treatment_id", "treatment_name",
            "backup_l1_treatment_id", "backup_status", "pretreatment_codes", "var_cost_yuan", "setup_yuan",
            "total_cost_yuan", "lcca_pvc_yuan", "lcca_euac_yuan", AREA, RISK, "Bel_eff", "ood_warning_level",
            "length_exempt", "adjacent_lane_status", "segment_ids"])
    positive = pool.evidence.loc[pool.evidence.region.isin(cfg["epistemic"]["eligible_regions"])]
    alternatives = positive.groupby(UNIT)[METHOD].agg(set)
    by_key = options.set_index([UNIT, METHOD])
    lanes = pool.units.set_index(UNIT)
    picked = set(selected[UNIT])
    records = []
    for section, g in selected.groupby("section_id", sort=False):
        g = g.sort_values("start_m")
        first = g.iloc[0]
        method = first[METHOD]
        if (not first.is_start or g.is_start.sum() != 1 or g[METHOD].nunique() != 1
                or g[LANE].drop_duplicates().shape[0] != 1
                or not np.allclose(g.start_m.to_numpy()[1:], g.end_m.to_numpy()[:-1], rtol=0, atol=1e-7)):
            raise ValueError("Invalid design section")
        common = set.intersection(*alternatives.loc[g[UNIT]]) - {method}
        length = g.length_m.sum()
        choices = []
        for other in sorted(common):
            spec = catalog["treatments"].get(other, catalog.get("unpriced", {}).get(other, {}))
            minimum = spec.get("min_length_m")
            complete = all((sid, other) in by_key.index for sid in g[UNIT])
            fit = minimum is not None and (length >= minimum or
                  (spec.get("pocket_exempt_allowed", False) and first.physical_pocket
                   and first.corridor_length_m < minimum))
            euac = (sum(by_key.at[(sid, other), "lcca_euac_yuan"] for sid in g[UNIT])
                    + by_key.at[(first[UNIT], other), "setup_euac_yuan"]) if complete else None
            choices.append((not fit, not complete, euac, other))
        if choices:
            length_check, unpriced, backup_euac, backup = min(choices)
            status = "复核施工长度" if length_check else "待询价" if unpriced else "同段可试算"
        else:
            backup, backup_euac, status = None, None, "缺全段共同备选，需分段复核"
        main = g.var_cost_yuan.sum()
        setup = g.charged_setup_yuan.sum()
        needs = sorted({code for codes in g.pretreatment_codes for code in json.loads(codes)})
        adjacent = lanes[lanes.route_id.eq(first.route_id) & lanes.direction.eq(first.direction)
                         & (lanes.lane_position-lanes.at[first[UNIT], "lane_position"]).abs().eq(1)
                         & lanes.start_m.lt(g.end_m.iloc[-1]) & lanes.end_m.gt(first.start_m)]
        adjacent_status = ("selected" if picked.intersection(adjacent.index) else
                           "candidate" if (~adjacent.is_transition).any() else "none")
        records.append(dict(section_id=section, adjacent_lane_status=adjacent_status, **{k: first[k] for k in LANE},
            start_m=first.start_m, end_m=g.end_m.iloc[-1],
            station_range=f"{stake(first.start_m)} ~ {stake(g.end_m.iloc[-1])}", length_m=length,
            area_m2=g.area_m2.sum(), n_candidates=(~g.is_transition).sum(), n_transitions=g.is_transition.sum(),
            primary_treatment_id=method, treatment_name=first["name"], backup_l1_treatment_id=backup,
            backup_status=status, backup_euac_yuan=backup_euac, common_backup_count=len(common),
            highway_grade="、".join(sorted(g.highway_grade.unique())), pretreatment_codes=_json(needs),
            cost_basis=first.cost_basis, price_ref=first.price_ref, price_proxy=first.price_proxy,
            main_cost_yuan=g.main_cost_yuan.sum(), pretreatment_yuan=g.pretreatment_yuan.sum(),
            ancillary_yuan=g.ancillary_yuan.sum(), green_credit_yuan=g.green_credit_yuan.sum(),
            var_cost_yuan=main, setup_yuan=setup, total_cost_yuan=main+setup,
            lcca_pvc_yuan=g.lcca_pvc_yuan.sum()+first.setup_pvc_yuan,
            lcca_euac_yuan=g.lcca_euac_yuan.sum()+first.setup_euac_yuan,
            delta_area_pqi_m2_yr=g.loc[~g.is_transition, AREA].sum(min_count=1),
            delta_risk_m2=g.loc[~g.is_transition, RISK].sum(), Bel_eff=g.Bel_eff.min(),
            ood_warning_level="、".join(sorted(g.ood_warning_level.unique())), min_length_m=first.min_length_m,
            corridor_start_m=first.corridor_start_m, corridor_end_m=first.corridor_end_m,
            corridor_length_m=first.corridor_length_m, length_exempt=first.length_exempt,
            priority_units=(g.safety_recheck & g.priority_commitment).sum(),
            segment_ids=_json(g[UNIT]), source_record_ids=_json(g.source_record_id), detail_ids=_json(g.detail_id),
            review="L1 比选，待 L2 核验与 L3 设计"))
    return pd.DataFrame(records)


def quality_items(cfg, table):
    """Extract complete original rows, grade columns, footnotes and appearance checks from the pinned text."""
    path = ROOT/cfg["local"]["standards"]["quality"]
    lines = path.read_text().splitlines()
    prefix = table.rsplit(".", 1)[0]
    begin = next(i for i, s in enumerate(lines) if s.startswith(f"## {prefix} "))
    end = next(i for i in range(begin+1, len(lines)) if lines[i].startswith("## 5.")
               and not lines[i].startswith("## "+prefix+"."))
    category = "基本要求"
    items, headers = [], []
    for i in range(begin+1, end):
        raw = lines[i]
        line = raw.removeprefix("## ")
        if line.startswith(prefix+".1 "):
            continue
        if line.startswith(prefix+".2 "):
            category = "实测项目"
            continue
        if line.startswith(prefix+".3 "):
            category = "外观质量"
            continue
        if raw.startswith(("| 项次", "表格说明")):
            headers.append(raw)
        if not raw or raw.startswith(("表格", "表 ", "| ---", "| 项次")):
            continue
        item, method, criteria = category, "", ""
        if raw.startswith("|"):
            cells = [s.strip() for s in raw.strip("|").split("|")]
            item = " ".join(c for c in cells[1:3] if c)
            criteria = " | ".join(cells[3:-1])
            method = cells[-1]
        elif category == "实测项目":
            category = item = "表注"
        items.append(dict(standard=path.name, source_line=i+1, table=table, category=category,
                          inspection_item=item, original_headings=_json(headers) if method else "",
                          limits_original_columns=criteria, inspection_method=method,
                          verbatim=raw, status="待设计复核及现场检验"))
    if not any(i["inspection_method"] for i in items) or not any(i["category"] == "外观质量" for i in items):
        raise ValueError(f"Incomplete quality table: {table}")
    return items


def checklist(sections, cfg, catalog):
    rows, cache = [], {}
    for s in sections.itertuples():
        spec = catalog["treatments"][s.primary_treatment_id]
        table = spec["quality_table"]
        if table not in cache:
            cache[table] = quality_items(cfg, table)
        for item in cache[table]:
            rows.append(dict(section_id=s.section_id, route_id=s.route_id, station_range=s.station_range,
                             highway_grade=s.highway_grade, treatment_id=s.primary_treatment_id,
                             scope=spec["quality_scope"], **item))
    return pd.DataFrame(rows) if rows else pd.DataFrame(columns=["section_id", METHOD, "table", "source_line",
                                                               "inspection_item", "verbatim", "status"])


def field_orders(voi, pool, selected, cfg):
    """Fund section requirements before buying additional Phase A packages."""
    budget = cfg["voi_budget_yuan"]
    packages = cfg.get("test_packages") or knowledge_config()["test_packages"]
    v = voi.loc[voi.method.eq("milp") & voi.budget_yuan.eq(budget)]
    if (v.empty and not voi.empty) or v.duplicated([UNIT, "package_id"]).any():
        raise ValueError("Missing or duplicate Phase A test package")
    keys = [UNIT, "route_id", "start_m", "end_m", "source_record_id"]
    units = pool.units[[*keys, "direction", "lane", "safety_recheck", "is_special", "is_transition"]]
    if len(v.merge(units[keys], on=keys, validate="m:1")) != len(v):
        raise ValueError("VoI source or unit mismatch")
    plan = selected[[UNIT, METHOD, "section_id", "l2_missing"]]
    units = units.merge(plan, on=UNIT, how="left", validate="1:1").set_index(UNIT)
    units = units[~units.is_transition | units.section_id.notna()]
    mandatory = []
    for row in plan.sort_values(["section_id", UNIT]).itertuples():
        fields = set(json.loads(row.l2_missing))
        needs = set(cfg.get("mandatory_test_packages", {}).get(row.treatment_id, []))
        needs.update(k for k, spec in packages.items() if fields.intersection(spec["fields"]))
        mandatory.extend((row.segment_id, k) for k in sorted(needs))
    reserve = v[~v[UNIT].isin(selected[UNIT])]
    mobile, rows, remaining = set(), [], budget
    for tier, choices in (("selected_section_mandatory", mandatory),
                          ("reserve_candidate_voi", zip(reserve[UNIT], reserve.package_id))):
        for sid, package in choices:
            spec = packages[package]
            key = (units.at[sid, "route_id"], package)
            setup = 0 if key in mobile else spec["mobilisation_cost_yuan"]
            cost = setup + spec["unit_cost_yuan"]
            funded = cost <= remaining
            if funded:
                remaining -= cost
                mobile.add(key)
            elif tier == "reserve_candidate_voi":
                continue
            rows.append(dict(segment_id=sid, workorder_tier=tier, package_id=package, method_ref=spec["method_ref"],
                             fields=_json(spec["fields"]), first_on_route=funded and setup > 0,
                             unit_cost_yuan=spec["unit_cost_yuan"], mobilisation_cost_yuan=setup,
                             total_cost_yuan=cost if funded else np.nan,
                             workorder_status="已列补测，待核验" if funded else "必测缺口，待追加预算"))
        if any(pd.isna(row["total_cost_yuan"]) for row in rows):
            break
    orders = pd.DataFrame(rows, columns=[UNIT, "workorder_tier", "package_id", "method_ref", "fields",
                                         "first_on_route", "unit_cost_yuan", "mobilisation_cost_yuan",
                                         "total_cost_yuan", "workorder_status"])
    x = units.reset_index().merge(orders, how="left", on=UNIT, validate="1:m")
    x["workorder_status"] = x.workorder_status.fillna("该预算档未分配检测包，待补测")
    x["method"] = x.workorder_tier.map({"selected_section_mandatory": "mandatory", "reserve_candidate_voi": "milp"})
    x["budget_yuan"], x["knowledge_kind"] = budget, "research_scenario"
    covered = {sid: {f for fields in group.fields for f in json.loads(fields)}
               for sid, group in x[x.total_cost_yuan.notna()].groupby(UNIT)}
    x["additional_l2_fields"] = [_json(sorted(set(json.loads(v))-covered.get(s, set()))) if pd.notna(v) else None
                                 for s, v in zip(x[UNIT], x.l2_missing)]
    return x.sort_values(["workorder_tier", "section_id", *LANE, "start_m", "package_id"],
                         ascending=[False, True, True, True, True, True, True]).reset_index(drop=True)


def _save_workbook(book, path, cached):
    """Normalize OOXML timestamps, and populate formula caches for non-calculating viewers."""
    stamp = datetime(2000, 1, 1)
    book.properties.creator = book.properties.lastModifiedBy = "Road_kg"
    book.properties.created = book.properties.modified = stamp
    buf = BytesIO()
    book.save(buf)
    sheet_ns = "{http://schemas.openxmlformats.org/spreadsheetml/2006/main}"
    with ZipFile(buf) as source, ZipFile(path, "w") as dest:
        for name in sorted(source.namelist()):
            data = source.read(name)
            if name == "docProps/core.xml":
                root = ET.fromstring(data)
                root.find("{http://purl.org/dc/terms/}modified").text = stamp.isoformat()+"Z"
                data = ET.tostring(root, encoding="utf-8")
            if name in cached:
                root = ET.fromstring(data)
                for cell in root.iter(sheet_ns+"c"):
                    if cell.get("r") in cached[name]:
                        cell.find(sheet_ns+"v").text = str(cached[name][cell.get("r")])
                data = ET.tostring(root, encoding="utf-8")
            dest.writestr(ZipInfo(name, stamp.timetuple()[:6]), data, compress_type=ZIP_DEFLATED)
    saved = load_workbook(path, data_only=True)
    for i, sheet in enumerate(saved, 1):
        for address, value in cached.get(f"xl/worksheets/sheet{i}.xml", {}).items():
            if not np.isclose(sheet[address].value, value, rtol=0, atol=1e-5):
                raise ValueError(f"Workbook cache mismatch: {sheet.title} {address}")
    saved.close()


def executive_book(path, cfg, sections, safety, special, orders, frontier, routes):
    book = Workbook()
    book.remove(book.active)
    cached = {}
    money, integer, ratio = '#,##0.00;[Red](#,##0.00);0.00', '#,##0', '0.000%'
    navy, teal, ink, orange = "193550", "10665D", "20374C", "9E4E11"

    def table(name, title, note, labels, widths, rows, formats, *, total=False):
        sheet = book.create_sheet(name)
        sheet.sheet_view.showGridLines = False
        sheet.sheet_properties.pageSetUpPr.fitToPage = True
        sheet.page_setup.orientation = "landscape"
        sheet.page_setup.fitToWidth, sheet.page_setup.fitToHeight = 1, 1
        sheet.sheet_properties.tabColor = navy if len(book.sheetnames) == 1 else teal
        sheet.column_dimensions["A"].width = 3
        sheet["B2"], sheet["B3"] = title, note
        sheet["B2"].font = Font(name="PingFang SC", size=16, bold=True, color=navy)
        sheet["B3"].font = Font(name="PingFang SC", size=10, color="45637A")
        sheet.row_dimensions[2].height, sheet.row_dimensions[3].height = 29, 22
        for j, (label, width) in enumerate(zip(labels, widths), 2):
            sheet.column_dimensions[get_column_letter(j)].width = width
            c = sheet.cell(5, j, label)
            c.font = Font(name="PingFang SC", bold=True, color="FFFFFF", size=10)
            c.fill = PatternFill("solid", fgColor=navy)
            c.alignment = Alignment(horizontal="center", vertical="center")
            sheet.cell(4, j).border = Border(top=Side(style="thin", color="71A8A2"))
        sheet.row_dimensions[4].height, sheet.row_dimensions[5].height = 7, 26
        for i, values in enumerate(rows, 6):
            sheet.row_dimensions[i].height = 22
            for j, (value, fmt) in enumerate(zip(values, formats), 2):
                c = sheet.cell(i, j, value)
                c.font = Font(name="PingFang SC", size=10, color=ink)
                c.alignment = Alignment(vertical="center", horizontal="right" if fmt else "left", indent=1)
                c.number_format = fmt or "General"
                if i % 2 == 0:
                    c.fill = PatternFill("solid", fgColor="EFF5F8")
        if total and rows:
            i = 6+len(rows)
            sheet.cell(i, 2, "合计")
            for j in range(2, 2+len(labels)):
                c = sheet.cell(i, j)
                if j > 2:
                    col = get_column_letter(j)
                    c.value = f"=SUM({col}6:{col}{i-1})"
                    c.number_format = formats[j-2]
                    cached.setdefault(f"xl/worksheets/sheet{len(book.sheetnames)}.xml", {})[c.coordinate] = (
                        round(sum(row[j-2] for row in rows), 8))
                c.fill = PatternFill("solid", fgColor="D9ECE7")
                c.font = Font(name="PingFang SC", bold=True, color=teal)
                c.alignment = Alignment(vertical="center", indent=1, horizontal="right" if j > 2 else "left")
            sheet.row_dimensions[i].height = 25
        if len(rows) > 15:
            sheet.freeze_panes = "D6"
            sheet.auto_filter.ref = f"B5:{get_column_letter(len(labels)+1)}{len(rows)+5}"
        return sheet

    spend = sections.total_cost_yuan.sum()
    b = cfg["ledger_budget_yuan"]
    price_label = {"lo": "下限", "mid": "中点", "hi": "上限"}[cfg["cost_basis"]]
    mode = "允许连接过渡段" if cfg["ledger_gap_mode"] == "allow_gap_bridging" else "纯候选"
    summary = [
        ("路面工程预算", b, "元", f"研究情景，按参考单价{price_label}计费"),
        ("路面工程支出", spend, "元", "含主体、前置、附属和每个施工段一次进场"),
        ("剩余预算", b-spend, "元", "仅计路面工程，专项与补测分别列支"),
        ("连续施工段", len(sections), "段", f"其中 {sections.length_exempt.sum()} 段位于物理短走廊"),
        ("施工长度", sections.length_m.sum()/1000, "车道公里", "按方向、车道及实有桩号累计"),
        ("入选需求单元", sections.n_candidates.sum(), "个", f"另含 {sections.n_transitions.sum()} 个过渡单元，收益不重复计入"),
        ("优先承诺支出", 0. if safety.empty else safety.priority_commitment_yuan.iloc[0], "元", "已含在路面工程支出内，按完整优先施工段计"),
        ("覆盖安全复核单元", safety.covered.sum(), "个", f"共 {len(safety)} 个，余 {len(safety)-safety.covered.sum()} 个见安全台账"),
        ("专项核验预留", special.reserve_yuan.sum(), "元", f"{len(special)} 个桥隧及结构待核单元，另计"),
        ("现场检测包费用", orders.total_cost_yuan.sum(), "元", "入选段含过渡单元优先，剩余额度用于候补检测"),
        ("全寿命费用现值", sections.lcca_pvc_yuan.sum(), "元", "采用相同分析期、更新及残值口径"),
        ("等额年费用", sections.lcca_euac_yuan.sum(), "元/年", "含进场及更新周期的进场费用"),
        ("性能面积增益", sections[AREA].sum(), "㎡·年", "加权分值曲线增量除以满分，再乘参考面积"),
    ]
    cover = table("预算总览", "路面养护投资与施工段安排",
                  f"{mode}    分析期 {cfg['horizon_years']} 年    折现率 {cfg['discount_rate']:.0%}    参考情景供工程复核",
                  ["指标", "方案值", "单位", "计算范围"], [25, 22, 16, 58], summary, [None, money, None, None])
    for i in range(6, len(summary)+6):
        cover.cell(i, 4).alignment = Alignment(horizontal="center", vertical="center")
    for i in (9, 11, 13):
        cover.cell(i, 3).number_format = integer
    for i in (7, 8, 14, 15):
        cover.cell(i, 3).font = Font(name="PingFang SC", size=11, bold=True, color=teal if i < 14 else orange)
    cover["C8"] = "=C6-C7"
    cached["xl/worksheets/sheet1.xml"] = {"C8": b-spend}
    route_rows = []
    for route in sorted(routes):
        g = sections[sections.route_id.eq(route)]
        route_rows.append([route, len(g), g.n_candidates.sum(), g.n_transitions.sum(), g.length_m.sum(),
                           g.var_cost_yuan.sum(), g.setup_yuan.sum(), g.total_cost_yuan.sum(),
                           safety.loc[safety.route_id.eq(route), "covered"].sum(),
                           special.loc[special.route_id.eq(route), "reserve_yuan"].sum(),
                           orders.loc[orders.route_id.eq(route), "total_cost_yuan"].sum()])
    table("路线分配", "各路线资金与工程量", "金额单位为元。专项核验与检测包单独核算，同一单元可能同时列入两张核查表。",
          ["路线", "施工段", "候选数", "过渡数", "长度（米）", "可变费用", "进场费", "路面合计", "安全覆盖", "专项预留", "检测包"],
          [25, 11, 11, 11, 15, 18, 16, 18, 12, 16, 16], route_rows,
          [None, integer, integer, integer, money, money, money, money, integer, money, money], total=True)
    mixes = [[name, len(g), g.n_candidates.sum(), g.n_transitions.sum(), g.length_m.sum(), g.total_cost_yuan.sum(),
              g.lcca_euac_yuan.sum(), g[AREA].sum()] for name, g in sections.groupby("treatment_name")]
    table("工法组成", "主选工法及全寿命费用", "年度费用按折现现金流折算。性能增益为参数情景，未计入过渡段收益。",
          ["工法", "施工段", "候选数", "过渡数", "长度（米）", "路面费用（元）", "年费用（元）", "增益（㎡·年）"],
          [24, 11, 11, 11, 15, 20, 20, 18], mixes, [None, integer, integer, integer, money, money, money, money],
          total=True)
    curves = [["允许连接" if r.gap_mode == "allow_gap_bridging" else "纯候选", r.budget_yuan, r.total_cost_yuan,
               r.total_cost_yuan/r.budget_yuan, r.n_sections, r.n_candidates, r.n_transitions, r.safety_covered,
               r.delta_risk_m2, r.delta_area_pqi_m2_yr, r.gain_vs_best_greedy_pct/100,
               r.gain_at_greedy_spend_pct/100] for r in frontier.itertuples()]
    table("预算对照", "两种连片方式的预算对照", "均与同档较优贪心比较。等支出增益将优化上限收紧到该贪心的实际支出，保留相同安全承诺。",
          ["方式", "预算（元）", "支出（元）", "使用率", "施工段", "候选数", "过渡数", "安全覆盖", "风险（㎡）", "增益（㎡·年）", "同预算增益", "等支出增益"],
          [16, 19, 19, 13, 11, 11, 11, 12, 16, 18, 16, 16], curves,
          [None, money, money, ratio, integer, integer, integer, integer, money, money, ratio, ratio])
    _save_workbook(book, path, cached)


def export_ledgers(out, pool, options, snapshot, frontier, routes, cfg, catalog, *, voi=None):
    q, plan, selected = snapshot
    sections = design_sections(selected, pool, options, catalog, cfg)
    safety = q.ledger(pool.candidates, plan)
    special = StructureSpecialQueue(cfg).schedule(pool.candidates)
    if voi is None:
        voi = pd.read_csv(ROOT/cfg["local"]["phase_a"]/"voi_workorder_preview.csv")
    orders = field_orders(voi, pool, selected, cfg)
    quality = checklist(sections, cfg, catalog)
    if (not np.isclose(sections.total_cost_yuan.sum(), plan.spend, rtol=0, atol=1e-5)
            or set(sections.section_id) != set(quality.section_id)):
        raise ValueError("Incomplete section ledger")
    folder = out/"ledgers"
    folder.mkdir(exist_ok=True)
    frames = {"01_design_section_schedule": sections, "02_safety_preemption_ledger": safety,
              "03_bridge_tunnel_special_ledger": special, "04_field_testing_workorder": orders,
              "05_acceptance_quality_checklist": quality}
    for name, frame in frames.items():
        frame.to_csv(folder/(name+".csv"), index=False, encoding="utf-8-sig", float_format="%.12g")
    executive_book(folder/"06_budget_route_summary.xlsx", cfg, sections, safety, special, orders, frontier, routes)
    return dict(rows={name: len(df) for name, df in frames.items()},
                structure_reserve_yuan=special.reserve_yuan.sum(), voi_cost_yuan=orders.total_cost_yuan.sum(),
                structure_counts=special.special_kind.value_counts().to_dict(),
                structure_crossings=int(special.special_overlap_m.lt(special.length_m).sum()),
                backups=sections.backup_status.value_counts().to_dict(), pending_safety=safety.loc[
                    ~safety.covered, "warning_reason"].value_counts().to_dict())
