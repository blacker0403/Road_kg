"""Two source-bound case generators. Only the private key receives source identifiers and assignments."""
from dataclasses import replace
import hmac
from itertools import product
import json

import numpy as np
import pandas as pd

from pavement_knowledge.decision_v3 import load_catalog, load_config
from pavement_knowledge.decision_v3.engineering_ledger_exporter import stake
from pavement_knowledge.knowledge_v4.evidential_screening import LAYER, Screening as Prior, compute_field_voi
from pavement_knowledge.knowledge_v4_1.combinatorial_voi import PackagePlanner
from pavement_knowledge.knowledge_v4_1.deontic_screening import Screening
from pavement_knowledge.knowledge_v4_1.network_adapter import NetworkAdapter
from . import A, C, ROOT, unique_index
from .decision_stats import CANDIDATES, KEYS, OPTIONS, historical

PAIR, LABEL = "配对编号", "匿名方案"
STAGE = {"l1_preliminary": "L1 网级初筛", "l2_verified": "L2 项目核验", "l3_design": "L3 设计复核"}
REGION = {"NEG": "排除", "BND": "边界待查", "POS_L1": "初筛保留", "POS_FULL": "筛查条件齐备",
          "POS_PRETREAT": "先处治再评", "BND_ADVISORY": "推荐条件偏离", "BND_L1_MISSING": "初筛资料缺失"}
FIELDS = dict(pci="PCI", rqi="RQI", rdi="RDI", sri="SRI", pbi="PBI", pqi="PQI", pssi="PSSI",
    rut_depth_mm="车辙深度 mm", structural_strength_adequate="结构强度充足",
    untreated_severe_crack_or_pothole="未处治重裂或坑槽", untreated_heavy_deformation="未处治重变形",
    original_asphalt_thickness_mm="原沥青厚度 mm", recycling_depth_mm="再生深度 mm",
    distress_within_recycling_depth="病害在再生深度内", treatment_thickness_cm="处治厚度 cm",
    aged_asphalt_penetration_01mm="旧沥青针入度 0.1 mm", aged_asphalt_content_pct="旧沥青含量 %",
    rap_max_particle_size_ok="回收料粒径符合设计", rut_filled_before_sealing="封层前填补车辙",
    PRE_MICRO_RUT_FILL="微表处填辙", PRE_MILL_OR_RUT_REPAIR="铣刨或修复车辙",
    PRE_DISTRESS_REPAIR="修复病害", PRE_DEFORMATION_REPAIR="修复变形")
PACKS = dict(PKG_FWD="弯沉与承载复核", PKG_LASER_SURFACE="路表与车辙复测", PKG_CORING="钻芯核验",
             PKG_RAP_LAB="再生料试验")


def token(seed, domain, identity):
    return hmac.digest(seed, f"{domain}\0{identity}".encode(), "sha256")


def pair_order(seed, track, pair, settings):
    reverse = token(seed, track+"/orientation", pair)[0] & 1
    systems = settings["systems"][::-1] if reverse else settings["systems"]
    return dict(zip(settings["labels"], systems, strict=True))


def _labels(fields):
    return "、".join(FIELDS.get(x, x) for x in sorted(set(fields))) or "—"


def _facts(data):
    def value(x):
        if type(x) is bool:
            return "是" if x else "否"
        return f"{x:g}"
    return "，".join(f"{FIELDS[k]} {value(x)}" for k, x in data.items() if k in FIELDS) or "无"


def _cases(seed, cfg):
    path = A/"evidential_unit_matrix_v4_1.parquet"
    frame = pd.read_parquet(path, filters=[("candidate", "=", True)]).drop_duplicates("segment_id")
    # A missing PSSI is deliberately retained for the HIR verification exercise.
    available = frame[frame.pssi.isna() & frame.end_m.sub(frame.start_m).eq(cfg["unit_length_m"])].copy()
    available["draw"] = available.segment_id.map(lambda k: token(seed, "A/sample", k))
    available = available.sort_values("draw")
    available["round"] = available.groupby("route_id").cumcount()
    sampled = available.sort_values(["round", "draw"]).head(cfg["units"])
    strata = list(product(cfg["stages"], cfg["modes"], cfg["structural_deficiency"]))
    if len(sampled) != cfg["units"] or cfg["units"] % len(strata):
        raise ValueError("Insufficient distinct observations or unbalanced scenario allocation")
    cells = sorted(enumerate(strata*(len(sampled)//len(strata))), key=lambda x: token(seed, "A/stratum", x[0]))
    for idx, (row, (_, cell)) in enumerate(zip(sampled.itertuples(), cells, strict=True), 1):
        yield f"A{idx:03}", row, cell


def _screening_details(identity, engine, methods, names, decisions):
    line, details = [], []
    for tid, d in zip(methods, decisions, strict=True):
        rules = engine.rules[tid]
        refs = list(dict.fromkeys(f"{r['standard_version']} {r['source_clause_number']}" for r in rules))
        deviations = [x["field"] for x in getattr(d, "advisory_deviations", [])]
        deviations += [k for k, ok in getattr(d, "advisory", {}).items() if ok is False]
        title = REGION[d.region]
        line.append(f"{names[tid]} · {title} / L2{'通过' if d.l2_verified else '未通过'}")
        details.append(dict(identity, 工法=names[tid], 筛查结论=title, 项目核验="通过" if d.l2_verified else "未通过",
            排除触发项=_labels(o["field"] for o in d.obstacles), 推荐偏离=_labels(deviations),
            预处治=_labels(getattr(d, "pretreatment_codes", [])), 待核实=_labels(d.min_verification_set),
            推荐缺项=_labels(d.advisory_gaps), 依据="\n".join(refs)))
    return "\n".join(line), details


def _workorder(unit, decisions, cfg, settings, prior):
    catalog = settings["test_packages"]
    budget = cfg["survey_budget_yuan"]
    packages = []
    if prior:
        scores = compute_field_voi([decisions], {})
        first = next((r for r in scores if r["prior"] == "empirical" and r["delta_U"] > 0), None)
        if first:
            field = first["field"]
            matches = [k for k, v in catalog.items() if field in v["fields"]]
            if not matches:
                return f"复核{_labels([field])}，目录缺价"
            packages = [min(matches, key=lambda k: catalog[k]["unit_cost_yuan"]+catalog[k]["mobilisation_cost_yuan"])]
    else:
        # Conditional on the source demand unit being supplied for review, even when L1 is masked.
        _, rows = PackagePlanner([replace(unit, candidate=True)], [decisions], settings).solve(budget)
        packages = [r["package_id"] for r in rows]
    cost = sum(catalog[p]["mobilisation_cost_yuan"]+catalog[p]["unit_cost_yuan"] for p in packages)
    if not packages:
        return "未安排目录内补测"
    return "、".join(PACKS.get(p, p) for p in sorted(packages))+f"\n合计 {cost:,} 元"


def track_a(seed, cfg):
    prior, current = Prior(), Screening()
    names = {k: v["name"] for k, v in load_catalog()["treatments"].items()}
    methods = cfg["treatment_ids"]
    main, details, pairs = [], [], {}
    for pair, row, (stage, mode, deficit) in _cases(seed, cfg):
        facts = json.loads(row.screening_inputs)
        if mode == "pci_fallback":
            for field in cfg["masked_auxiliaries"]:
                facts.pop(field, None)
        assumed = dict(cfg["supplement"][stage], structural_strength_adequate=not deficit)
        if set(assumed) & facts.keys():
            raise ValueError("A scenario cannot overwrite an observed value")
        data = facts | assumed
        record = dict(segment_id=row.segment_id, route_id=row.route_id, start_m=row.start_m, end_m=row.end_m)
        unit = NetworkAdapter.from_dataframe(pd.DataFrame([record | data]), config=current.config)[0]
        grade = cfg["grade_labels"].get(unit.highway_grade, unit.highway_grade)
        surface = cfg["pavement_labels"].get(unit.pavement_type, unit.pavement_type)
        mapping = pair_order(seed, "A", pair, cfg)
        pairs[pair] = dict(mapping=mapping, segment_id=row.segment_id, source_record_id=row.source_record_id,
                           stage=stage, mode=mode, structural_deficiency=deficit)
        for label, system in mapping.items():
            identity = {PAIR: pair, LABEL: label}
            old = system == "knowledge_v4"
            engine = prior if old else current
            inputs = {k: v for k, v in data.items() if k in LAYER} if old else data
            results = [engine.screen(tid, inputs) for tid in methods]
            text, rows = _screening_details(identity, engine, methods, names, results)
            order = _workorder(unit, results, cfg, current.config, old)
            details.extend(rows)
            main.append(dict(identity, 评审任务=STAGE[stage], 资料模式=mode,
                结构假设="强度不足" if deficit else "强度充足", 已知资料=f"{grade} · {surface}\n"+_facts(facts),
                假设补充条件=_facts(cfg["supplement"][stage]), 筛查结果=text, 补测建议=order))
    return main, details, pairs


def _plans(budget, prior, selected, options, mode):
    old = pd.DataFrame(json.loads(prior.at[budget, "selected_keys"]), columns=KEYS)
    old = old.merge(options, on=KEYS, how="left", validate="1:1")
    if old.route_id.isna().any() or not np.isclose(old.main_cost_yuan.sum(), prior.at[budget, "main_only_hi_yuan"],
                                                 rtol=0, atol=1e-6):
        raise ValueError("Unreconciled historical work items")
    old = old.assign(section_id=old.segment_id, bill=old.main_cost_yuan)
    new = selected[selected.budget_yuan.eq(budget) & selected.gap_mode.eq(mode)].copy()
    new["bill"] = new.var_cost_yuan+new.charged_setup_yuan
    if new.empty or old.bill.sum() > budget or new.bill.sum() > budget:
        raise ValueError("No matched budget")
    return dict(decision_v2=old, decision_v3=new)


DISTRESS = {"distress_alligator_structural_count_t": "龟裂或块裂", "distress_long_trans_count_t": "纵横裂",
            "distress_deformation_count_t": "变形", "distress_surface_defect_count_t": "表面缺陷"}


def _condition_summary(group, observed):
    """Keep traffic at its archived year and spatial grain. Never sum a shared section volume."""
    obs = observed.loc[group.segment_id]
    for field, key in [("source_record_id", "source_record_id"), ("distress_source_record_id", "detail_id"),
                       ("pci_standard_t", "pci_standard_t"), ("sri_t", "sri_t")]:
        np.testing.assert_array_equal(obs[field], group[key])
    counts = obs[list(DISTRESS)].sum(min_count=len(obs))
    distress = "、".join(f"{title} {int(counts[k])}" for k, title in DISTRESS.items() if counts[k] > 0)
    flows = []
    for r in obs.drop_duplicates("traffic_source_record_id").itertuples():
        if pd.isna(r.traffic_source_record_id):
            flows.append("未提供")
        elif (r.traffic_source_granularity != "toll_section_direction" or r.traffic_has_quality_flag
              or r.traffic_year > r.as_of_year):
            flows.append("粒度、年份或质量待核")
        else:
            flows.append(f"{r.traffic_year} 年  {r.natural_traffic_veh_per_day:,.0f} / {r.heavy_vehicle_veh_per_day:,.0f}")
    return dict(段内最低值=f"PCI {obs.pci_standard_t.min():.2f}  RDI {obs.rdi_t.min():.2f}  SRI {obs.sri_t.min():.2f}",
                病害正值条目="记录不全" if counts.isna().any() else distress or "四类均为 0 条",
                收费区间方向交通量="\n".join(flows))


def _schedule(identity, plan, catalog, initial, observed):
    details = []
    for _, group in plan.sort_values(["direction", "lane", "start_m"]).groupby("section_id", sort=False):
        g = group.sort_values("start_m")
        row = g.iloc[0]
        if (len(g[["direction", "lane", "treatment_id"]].drop_duplicates()) != 1
                or not np.array_equal(g.start_m.to_numpy()[1:], g.end_m.to_numpy()[:-1])):
            raise ValueError("Noncontiguous archived section")
        method = catalog[row.treatment_id]
        structures = observed.structure_category.loc[g.segment_id].dropna()
        features = set(structures)-{"subgrade"}
        quality = method["quality_table"]
        details.append(dict(identity, 方向车道=f"{row.direction} · {row.lane}",
            起讫桩号=f"{stake(row.start_m)} 至 {stake(g.end_m.iloc[-1])}",
            长度米=float(g.length_m.sum()), 工法=method["name"], 试算元=float(g.bill.sum()),
            安全复核数=int(g.safety_recheck.sum()), 构造物="、".join(sorted(features)) or "无专项标记",
            过渡数=int(g.is_transition.sum()), **_condition_summary(g, observed),
            走廊与工法下限米=f"{row.corridor_length_m:g} / {row.min_length_m:g}",
            参考寿命年="–".join(map(str, method["life_years"])),
            价格注记=row.price_proxy or "目录参考价",
            参考交验表="表"+quality, 年费用元="未列" if initial else round(float(
                g.lcca_euac_yuan.sum()+g.loc[g.is_start, "setup_euac_yuan"].sum()), 2)))
    if not details:
        details.append(dict(identity, 方向车道="—", 起讫桩号="本路线未安排", 长度米=0, 工法="—", 试算元=0,
                            安全复核数=0, 构造物="—", 过渡数=0, 段内最低值="—", 病害正值条目="—",
                            收费区间方向交通量="—", 走廊与工法下限米="—", 参考寿命年="—", 价格注记="—",
                            参考交验表="—", 年费用元="—"))
    return details


def track_b(seed, cfg, strategy):
    catalog = load_catalog()["treatments"]
    mode = load_config()["ledger_gap_mode"]
    network = unique_index(pd.read_csv(CANDIDATES), "segment_id")
    columns = ["segment_id", "source_record_id", "distress_source_record_id", "as_of_year", "structure_category",
               "pci_standard_t", "rdi_t", "sri_t", *DISTRESS, "traffic_source_record_id", "traffic_year",
               "traffic_source_granularity", "traffic_has_quality_flag", "natural_traffic_veh_per_day",
               "heavy_vehicle_veh_per_day"]
    observed = unique_index(pd.read_parquet(ROOT/load_config()["local"]["observations"], columns=columns), "segment_id")
    names = pd.read_parquet(ROOT/"data/processed/routes.parquet").set_index("route_id").display_name
    routes = sorted(network.route_id.unique())
    prior = historical(strategy)
    options = pd.read_parquet(OPTIONS)
    chosen = pd.read_parquet(C/"frontier_selected_options.parquet")
    plans = {b: _plans(b, prior, chosen, options, mode) for b in cfg["budgets_yuan"]}
    main, details, pairs = [], [], {}
    cells = sorted(product(routes, plans), key=lambda x: token(seed, "B/cell", x))
    for idx, (route, budget) in enumerate(cells, 1):
        pair = f"B{idx:03}"
        mapping = pair_order(seed, "B", pair, cfg)
        pairs[pair] = dict(mapping=mapping, route_id=route, budget_yuan=budget)
        candidates = network[network.route_id.eq(route) & network.candidate]
        for label, system in mapping.items():
            plan = plans[budget][system]
            part = plan[plan.route_id.eq(route)]
            old = system == "decision_v2"
            identity = {PAIR: pair, LABEL: label}
            rows = _schedule(identity, part, catalog, old, observed)
            details.extend(rows)
            works = "、".join(f"{k} {v:g} m" for k, v in part.groupby("name").length_m.sum().items())
            main.append(dict(identity, 路线=names.at[route], 全网预算万元=budget/10000,
                本路线试算元=float(part.bill.sum()), 费用口径="主体上限" if old else "含前置、附属与进场",
                作业条目=int(part.section_id.nunique()), 工法与长度=works or "本路线未安排",
                安全信号入选=f"{int(part.safety_recheck.sum())} / {int(candidates.safety_recheck.sum())}",
                桥隧入选数=int(candidates.reindex(part.segment_id).structure.isin(["bridge", "tunnel"]).sum()),
                桩号索引=f"详表 {pair} · {label}"))
    return main, details, pairs
