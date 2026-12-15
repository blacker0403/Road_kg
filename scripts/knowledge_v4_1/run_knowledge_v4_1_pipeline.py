"""Standalone Phase A replay. No services, index writes, model calls or baseline rebuilds."""
import argparse
from collections import Counter
from copy import deepcopy
import csv
from importlib.metadata import version
import json
from pathlib import Path
import sys

sys.dont_write_bytecode = True
sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

import pandas as pd
import pyarrow as pa
import pyarrow.parquet as pq

from pavement_knowledge.core.hashing import sha256
from pavement_knowledge.core.staging import parse_replay_args
from pavement_knowledge.core.manifests import release_path, verify_archived_manifests
from pavement_knowledge.core.io import encode, hashes, write_csv, write_json
from pavement_knowledge.knowledge_v4_1 import CONFIG, OUT, ROOT, load_config
from pavement_knowledge.knowledge_v4_1.combinatorial_voi import PackagePlanner
from pavement_knowledge.knowledge_v4_1.deontic_screening import Screening
from pavement_knowledge.knowledge_v4_1.network_adapter import NetworkAdapter
from pavement_knowledge.knowledge_v4_1.pcst_packer import graph_ablation
from pavement_knowledge.knowledge_v4_1.verbatim_audit_v4_1 import audit

UNEXPOSED = ROOT / "archive/legacy_data/benchmark/knowledge_v3_unexposed/manifest.json"


def protect():
    check = verify_archived_manifests(ROOT)
    if not check["all_intact"]:
        raise RuntimeError(check)
    other = {}
    for path in [UNEXPOSED, *(ROOT / "archive/legacy_results/research" / name / "manifest.json"
                              for name in ("knowledge_v3", "prediction_v3", "decision_v2", "agent_v3"))]:
        doc = json.loads(path.read_text())
        entries = doc if "inputs_sha256" not in doc else {
            **doc["inputs_sha256"], **doc.get("code_sha256", {}), **doc["outputs_sha256"]}
        drift = [k for k, v in entries.items() if sha256(release_path(ROOT, k) if "/" in k else path.parent / k) != v]
        if drift:
            raise RuntimeError(f"{path}: {drift}")
        other[str(path.relative_to(ROOT))] = dict(checked=len(entries), drift=drift)
    return dict(core=check, additional=other)


def inputs(cfg):
    release = ROOT / cfg["operational_benchmark"]["release"]
    v3 = ROOT / "archive/legacy_results/research/knowledge_v3/manifest.json"
    paths = {CONFIG, CONFIG.with_name("prior_screening.yaml"),
             ROOT / "data/operational_inputs/pcst_candidate_pools.json.gz",
             ROOT / "data/operational_inputs/normative_snapshot_v3/clauses_v3.jsonl",
             ROOT / "archive/legacy_results/research/knowledge_v3/active_rules_v3.json",
             ROOT / cfg["rules_path"], Path(__file__).resolve(), release / "manifest.json",
             release / "assessments.jsonl", ROOT / cfg["operational_benchmark"]["database"],
             ROOT / "ontology/rules/verified_standard_rules_v4.yaml", ROOT / "ontology/clause_edge_reviews_v4.jsonl",
             ROOT / "uv.lock", ROOT / "environments/agent/uv.lock", ROOT / "archive/legacy_configs/knowledge_v4/rule_layers.yaml",
             UNEXPOSED, v3, ROOT / "archive/legacy_src/pavement_knowledge/audits/manifest_guard.py",
             ROOT / "archive/legacy_src/pavement_knowledge/reasoning/rule_engine.py",
             ROOT / "tests/knowledge_v4_1/test_knowledge_v4_1.py"}
    paths.update(ROOT / cfg["pcst"][key] for key in ("questions", "regression_questions", "regression_reference"))
    paths.update(release_path(ROOT, k) for k in json.loads(v3.read_text())["inputs_sha256"])
    paths.update(release_path(ROOT, k) for k in json.loads(UNEXPOSED.read_text())["inputs_sha256"] if k.startswith("app/"))
    for folder in ("data/raw", "data/standard", "archive/legacy_results/research/knowledge_v4",
                   "archive/legacy_src/pavement_knowledge/knowledge_v3", "archive/legacy_src/pavement_knowledge/knowledge_v4",
                   "src/pavement_knowledge/core",
                   "src/pavement_knowledge/knowledge_v4_1"):
        paths.update(p for p in (ROOT / folder).rglob("*")
                     if p.is_file() and "__pycache__" not in p.parts and p.name != ".DS_Store"
                     and p != ROOT / "src/pavement_knowledge/core/manifests.py")  # mainline trust anchor
    return hashes(paths)


def boundaries(network, inclusive):
    strict = {u.segment_id for u in network if u.candidate}
    closed = {u.segment_id for u in inclusive if u.candidate}
    if (not strict <= closed or closed != {u.segment_id for u in network if u.candidate_inclusive}
            or any(u.segment_id != v.segment_id or u.facts != v.facts for u, v in zip(network, inclusive, strict=True))):
        raise ValueError("Inconsistent boundary replay")
    return dict(operational_units=len(network), strict_upper_open=len(strict), inclusive_boundary=len(closed),
                added=[dict(segment_id=u.segment_id, route_id=u.route_id, source_record_id=u.source_record_id,
                            pci=u.facts.get("pci"), facts=u.facts) for u in network if u.segment_id in closed - strict],
                removed=sorted(strict - closed), strict_states=dict(Counter(u.candidate_state for u in network)),
                inclusive_states=dict(Counter(u.candidate_state for u in inclusive)))


def matrix_row(unit, decision):
    d = decision
    return dict(segment_id=unit.segment_id, route_id=unit.route_id, source_record_id=unit.source_record_id,
                detail_id=unit.detail_id, direction_code=unit.direction_code, lane_code=unit.lane_code,
                start_m=unit.start_m, end_m=unit.end_m, highway_grade=unit.highway_grade,
                pavement_type=unit.pavement_type, candidate=unit.candidate, candidate_inclusive=unit.candidate_inclusive,
                candidate_state=unit.candidate_state, treatment_id=d.treatment_id, region=d.region,
                Bel_hard=d.Bel_hard, Pl_hard=d.Pl_hard, U_hard=d.U_hard, S_adv=d.S_adv, Bel_eff=d.Bel_eff,
                Bel=d.Bel, Pl=d.Pl, U=d.U, requires_pretreatment=d.requires_pretreatment,
                pretreatment_codes=encode(d.pretreatment_codes), l2_verified=d.l2_verified,
                min_verification_set=encode(d.min_verification_set), l2_missing=encode(d.l2_missing),
                advisory_deviations=encode(d.advisory_deviations), advisory_gaps=encode(d.advisory_gaps),
                obstacles=encode(d.obstacles), boundary_convention=unit.boundary_convention,
                pssi=unit.facts.get("pssi"), screening_inputs=encode(unit.facts))


def screening(network, engine, out):
    units, matrix, counts, all_counts = [], [], Counter(), Counter()
    path = out / "evidential_unit_matrix_v4_1"
    # Bound memory to one Arrow row group plus the candidate subset for optimisation.
    rows = []
    with path.with_suffix(".csv").open("w", newline="", encoding="utf-8") as stream:
        writer = parquet = None
        try:
            for unit in network:
                decisions = engine.screen_unit(unit)
                all_counts.update(d.region for d in decisions)
                if unit.candidate:
                    units.append(unit)
                    matrix.append(decisions)
                    counts.update(d.region for d in decisions)
                for decision in decisions:
                    row = matrix_row(unit, decision)
                    if writer is None:
                        writer = csv.DictWriter(stream, fieldnames=list(row))
                        writer.writeheader()
                    writer.writerow(row)
                    rows.append(row)
                if len(rows) >= 8192 or unit is network[-1]:
                    table = pa.Table.from_pylist(rows, schema=parquet.schema if parquet else None)
                    if parquet is None:
                        # Optional columns may be entirely absent in the first row group.
                        nullable = {key: pa.string() for key in (
                            "source_record_id", "detail_id", "direction_code", "lane_code")}
                        nullable["pssi"] = pa.float64()
                        schema = pa.schema([(f.name, nullable.get(f.name, f.type)) for f in table.schema])
                        table = table.cast(schema)
                        parquet = pq.ParquetWriter(path.with_suffix(".parquet"), table.schema, compression="zstd")
                    parquet.write_table(table)
                    rows.clear()
        finally:
            if parquet:
                parquet.close()
    if pq.ParquetFile(path.with_suffix(".parquet")).metadata.num_rows != sum(all_counts.values()):
        raise RuntimeError("Incomplete matrix")
    target = engine.config["voi"]["alternative_target"]
    stats = dict(operational_regions=dict(all_counts), candidate_regions=dict(counts),
                 pairs=sum(all_counts.values()), candidate_pairs=sum(counts.values()),
                 l2_ge_target=sum(sum(d.l2_verified for d in group) >= target for group in matrix),
                 l1_ge_target=sum(sum(d.region not in ("NEG", "BND_L1_MISSING") for d in group) >= target
                                  for group in matrix))
    return units, matrix, stats


def triage(network, engine, out):
    rows = []
    for u in network:
        queue = u.maintenance_triage
        review = queue == "rehab_review_queue" and u.input_mode == "full_5"
        rows.append(dict(segment_id=u.segment_id, route_id=u.route_id, direction_code=u.direction_code,
                         lane_code=u.lane_code, start_m=u.start_m, end_m=u.end_m,
                         source_record_id=u.source_record_id, detail_id=u.detail_id, input_mode=u.input_mode,
                         pci=u.facts.get("pci"), rqi=u.facts.get("rqi"), rdi=u.facts.get("rdi"),
                         maintenance_triage=queue, candidate=u.candidate,
                         full_5_inspection_required=u.input_mode == "pci_fallback" and queue != "routine_monitoring",
                         rehab_screening=engine.rehab_review(u) if review else []))
    write_csv(out / "network_triage_queues_v4_1.csv", rows)
    return dict(Counter(r["maintenance_triage"] for r in rows))


def sensitivity(units, engine):
    from statistics import fmean
    rows = []
    for weights in engine.config["weights"]:
        group = [d for u in units for d in engine.screen_unit(u, weights=weights)]
        for discount in engine.config["advisory_discount_lambda"]["grid"]:
            rows.append(dict(weights=weights, lambda_adv=discount, pairs=len(group),
                             mean_Bel_hard=fmean(d.Bel_hard for d in group), mean_U_hard=fmean(d.U_hard for d in group),
                             mean_Bel_eff=fmean(d.Bel_hard * (1-discount*(1-d.S_adv)) for d in group)))
    return rows


def generalizability(config):
    # Controlled examples only. Change the table, catalog and costs, never the engine.
    cfg = deepcopy(config)
    fixture = cfg["synthetic_validation"]
    catalog = cfg["treatment_catalog"]
    for old, new in fixture["catalog_rename"].items():
        catalog[new] = dict(catalog.pop(old), rule_treatment=old)
    cfg["test_packages"] = fixture["test_packages"]
    frame = pd.DataFrame(fixture["units"], columns=fixture["columns"])
    network = NetworkAdapter.from_dataframe(frame, cfg)
    engine = Screening(cfg)
    matrix = [engine.screen_unit(u) for u in network]
    budgets = fixture["budgets_yuan"]
    frontier, preview = PackagePlanner(network, matrix, cfg).frontier(budgets)
    results = [dict(segment_id=u.segment_id, route_id=u.route_id, grade=u.highway_grade, pavement_type=u.pavement_type,
                    length_m=u.length_m, candidate=u.candidate, facts=u.facts,
                    regions={d.treatment_id: d.region for d in group}) for u, group in zip(network, matrix, strict=True)]
    checks = dict(all_candidates=all(u.candidate for u in network),
                  mixed_lengths=len({u.length_m for u in network}) == len(network),
                  custom_catalog=all((tid in r["regions"]) == (r["pavement_type"] == catalog[tid]["pavement_type"])
                                     for r in results for tid in fixture["catalog_rename"].values()),
                  custom_costs=bool(preview) and all(o["package_id"] in cfg["test_packages"] for o in preview),
                  grade_specific=all(results[i]["regions"][tid] == region
                                     for i, tid, region in fixture["expected_regions"]))
    if not all(checks.values()):
        raise ValueError(checks)
    return dict(knowledge_kind="synthetic", checks=checks, passed=True, units=results, budgets=budgets,
                test_packages=cfg["test_packages"], frontier=frontier, workorders=preview)


def graph_summary(rows):
    summaries = []
    for split in sorted({r["split"] for r in rows}):
        for v in ("v3", "v4", "v4_1"):
            all_rows = [r for r in rows if r["split"] == split and r["version"] == v]
            group = [r for r in all_rows if r["required_count"]]
            chars = sum(r["used_chars"] for r in group)
            summaries.append(dict(split=split, version=v, n=len(group), controls=len(all_rows)-len(group),
                required=sum(r["required_count"] for r in group), D=sum(r["D_hits"] for r in group),
                E=sum(r["E_hits"] for r in group), delta=sum(r["delta_vs_E"] for r in group),
                lost=sum(len(r["lost_vs_E"]) for r in group), chars=chars,
                not_retrieved=sum(len(r["not_retrieved"]) for r in group),
                lost_to_budget=sum(len(r["lost_to_budget"]) for r in group),
                anchors_per_1k=1000*sum(r["anchors"] for r in group)/chars,
                required_per_1k=1000*sum(r["D_hits"] for r in group)/chars,
                max_chars=max(r["used_chars"] for r in all_rows), max_case_ratio=max(r["case_char_ratio"] for r in all_rows)))
    return summaries


def report(cfg, review, boundary, stats, frontier, summaries, synthetic, guard):
    p = cfg["voi"]
    graph = cfg["pcst"]
    lines = ["# Phase A 规范筛查、补测组合与证据打包", "",
        "## 数据与适用范围", "",
        f"只读关联 H2 运营评估、PQI 与配对 PCI 明细，共 {boundary['operational_units']:,} 个 2025 年运营单元，"
        f"生成 {stats['pairs']:,} 个单元与工法组合。按原桩号保存长度、车道、方向及两类来源 ID。"
        "2026 年决策规范用于回顾性研究。筛查输入中的公路等级沿用 H2 资料范围，养护阶段和默认封层模式来自配置。"
        "其余观测缺失时不插补。",
        f"按 JTG/T 5310—2026 表 5.3.2-1 的区间上端分别取开、闭，得到 {boundary['strict_upper_open']} 和 "
        f"{boundary['inclusive_boundary']} 个候选。SRI 或 PWI 的严格小于号保持不变。两者反向时保留冲突。"
        f"严格口径下有 {boundary['strict_states'].get('unknown', 0):,} 个单元缺少判定信息，全量矩阵保留其状态。"
        "补测以开区间候选为主，另列闭区间标记。水泥路面按表 5.3.2-2 选取候选。"]
    for r in boundary["added"]:
        lines.append(f"- 闭区间新增 `{r['segment_id']}`，PCI 为 {r['pci']}，来源 `{r['source_record_id']}`。")
    queues = stats["maintenance_triage"]
    lines += ["", "## 全网分流", "",
        f"严格预防候选 {queues['preventive_candidate']} 个，低于预防底线的修复复核 {queues['rehab_review_queue']} 个，"
        f"仅 PCI 且在 [85,90) 的五指标补测 {queues['fallback_low_pci_inspection_queue']} 个，"
        f"常规监测 {queues['routine_monitoring']:,} 个。修复队列的五指标单元按已审核的功能性和结构性修复规则逐条初筛，"
        "仅 PCI 单元先补测。缺失值不按低分处理，分流结果见 network_triage_queues_v4_1.csv。",
        "超粘磨耗层按 1 cm 借用高韧超薄规则，UHPP 与 HET-P 按开级配借用 OGFC-10 规则。"
        "这些是初筛类比，设计厚度仍须小于 2.5 cm。资料范围跨越该界限时须复核。",
        "", "## 规范效力与核验", "",
        f"{review['rules']} 条规则及配套引用共 {review['spans']} 个逐行锚点，失配 {review['mismatches']}。"
        "保留 v4 规则编号，预防筛查只使用目录中匹配路面类型与阶段的规则。非适用等级在矩阵中保留为 NEG。"
        "表中横线不生成阈值。JTG/T 5142-01—2021 表 5.3.2 的 RDI 脚注 a 只指一级公路。"
        "水泥路面仅覆盖附录 B-2 的轻度裂缝密封与抗滑不足刻槽两个研究入口。",
        "JTG 5142—2019 第 8、9 章的“应符合”为硬底线，2021 年第 5 章的“宜符合”为建议窗。"
        "按专业处治模式分开车辙判据。表 6.4.6 的 × 原文为“不推荐”，直接填充超过 30 mm 作为研究硬排除。"
        "封层模式标记先行修复。表 5.2.5 高速公路列注 a 的 60 ≤ RDI < 90 触发填补核查。"
        "RDI 不换算最大深度。两者同时触发时先复核深车辙修复，再评估填补。",
        "JTG/T 5521—2019 表 4.2.3 的强度、厚度与病害范围保持建议效力，L2 要求实测或核实全部操作数。"
        "表 5.8.2 就地热再生部分约束含量、针入度和矿料最大粒径。后者按设计级配允许值核对，节选未给固定厚度比。"
        "三级、四级就地热再生排除依据表 4.2.1-2。项目级结构强度另核，不把 PSSI 自动等同于各类罩面结构强度结论。",
        "", "### 指标与区域", "",
        "硬障碍成立时 Bel、Pl、U 均为零。其余组合 Pl_hard 为 1，Bel_hard 计入已通过硬谓词及已观测核心核查项的权重，"
        "U_hard 为两者之差。道路等级与路面类型的适用域各计一次。各工法共用相应筛查矩阵每一行都要求的观测项，"
        "例如高速沥青路面的 PCI、RQI、RDI。已有硬判据不重复计入，缺测降低支持度，不增加工法排除阈值。"
        "分层权重在各层内均分后按实际参与层归一。"
        f"主方案使用 `{cfg['default_weights']}`。L1 或 L2 必要核查未完成时至少保留 0.35 未决质量。"
        "核心建议或预处治项仅要求观测，偏离不作硬排除。",
        "S_adv 对已观测建议等权平均。有不同硬底线与建议目标时按两点线性插值并截在 [0,1]，否则按是否符合记 1 或 0。"
        "未观测项单列，全部缺失时暂不折扣。Bel_eff = Bel_hard × [1 − λ(1 − S_adv)]。"
        f"默认 λ 为 {cfg['advisory_discount_lambda']['default']}。权重与折扣网格见 sensitivity.csv。",
        "区域依次判定硬排除、L1 硬字段缺测、需预处治、建议偏离、尚待核验、已完成核验。"
        "L2 表示存活且 L1/L2 必要字段和核心核查项均有观测，建议偏离及处治前提仍独立保留。"
        "已发现重裂或坑槽时，未处治状态留待核实。",
        "", "|区域|运营组合|严格候选组合|", "|---|---:|---:|"]
    for key in ["POS_FULL", "POS_L1", "BND_ADVISORY", "POS_PRETREAT", "BND_L1_MISSING", "NEG"]:
        lines.append(f"|{key}|{stats['operational_regions'].get(key, 0):,}|{stats['candidate_regions'].get(key, 0):,}|")
    lines += ["", f"严格候选中，{stats['l1_ge_target']} 个单元至少有 {p['alternative_target']} 种工法通过 L1 初筛，"
              f"{stats['l2_ge_target']} 个达到同数量的 L2 核验。按工法 ID 计数，是 JTG 5110—2023 第 5.3.1 条的研究代理。",
              "", "## 路线进场与单元检测", "",
              "每条路线的每个检测包仅付一次进场费。二元单元检测变量受所属路线进场变量约束。"
              "枚举单元内有用组合，合并重复字段，硬判据操作数齐备才计入消除量。"
              "以 p 表示已测硬判据均通过的概率，单组合期望降幅为原 U_hard 减去 p 乘以复核后剩余不确定性。"
              "按字段独立情景计算，同字段跨工法共享通过事件，核心建议测得即完成观测。"
              f"目标为加权期望降幅加 {p['dual_l2_bonus']} 倍新增达标单元期望数。默认通过率 {p['default_pass_probability']}，"
              "价格及先验均为可替换的研究假设。检测包包含结果判读和相应记录核查，单靠仪器读数不能确认是否已处治。"
              "费用贪心每步选择边际综合目标与新增费用之比最高的可行检测包，已进场的路线与包不重复收费。历史贪心按单字段未除成本的边际降幅选取，"
              "并列时优先新增达标期望更高的字段，落地按同一包价和进场费扣款。双备选不代表工程批准。",
              "", "|预算（元）|方法|情景费用（元）|进场次|检测单元|期望 ΔU|新增达标期望|全通过情景新增|综合目标|",
              "|---:|---|---:|---:|---:|---:|---:|---:|---:|"]
    for r in frontier:
        lines.append(f"|{r['budget_yuan']:,}|{r['method']}|{r['spent_yuan']:,.0f}|{r['mobilisations']}|"
                     f"{r['tested_units']}|{r['delta_U_hard']:.3f}|{r['expected_dual_unlocks']:.2f}|"
                     f"{r['optimistic_dual_unlocks']}|{r['objective']:.3f}|")
    lines += ["", "## 证据打包配对回放", "",
              f"各版本同题、同请求、同 {graph['seed_limit']} 个词法种子上限、同 {graph['hops']} 跳。"
              "v3 沿用冻结图和原生顺序，v4 加入校正边及可由图访问的条文，v4_1 在同一 v4 候选池上求解有根连通背包。"
              "虚拟根连接直接检索卡，扩展条款须由审核边到达。二元选点与选边、单商品流守恒保证连通。"
              f"正文上限 {graph['char_budget']:,} 字符，历史案例不超过实际交付正文的 {graph['max_case_char_ratio']:.0%}。"
              "最大化配置的卡片收益减边成本，规则与条文有独立地址，重复来源按唯一地址计。"
              "D 启用推理及图扩展，E 只有事实、条款与案例。保留 E 已交付的每个唯一来源或缺失状态，"
              "逐题非挤出是显式约束，评分标签只用于求解后核验。"
              "密度按组内总量除以总字符数计算。来源锚点包括条款、规则、历史案例和原始记录，排除缺失提示和派生文本。",
              "", "|题集|版本|计分题|D 命中/必需组|E 命中|D−E|逐题损失组|最大字符|来源锚点/千字|必需组/千字|",
              "|---|---|---:|---:|---:|---:|---:|---:|---:|---:|"]
    for r in summaries:
        lines.append(f"|{r['split']}|{r['version']}|{r['n']}|{r['D']}/{r['required']}|{r['E']}|{r['delta']:+d}|"
                     f"{r['lost']}|{r['max_chars']}|{r['anchors_per_1k']:.3f}|{r['required_per_1k']:.3f}|")
    lines.append("")
    for r in summaries:
        if r["version"] == "v4_1":
            lines.append(f"- {r['split']} 有 {r['not_retrieved']} 个必需组在两跳候选池中缺失，"
                         f"另有 {r['lost_to_budget']} 个在打包时未选中。单题案例正文最高占比为 {r['max_case_ratio']:.2%}。")
    lines += ["", "无外部证据目标的合成控制题保留逐题记录，不进入召回率和密度。历史 −7 来自回归集。"
              "这些结果衡量候选证据交付，尚不能证明答案正确率或独立工程泛化效果。",
              "", "## 跨路网复用与完整性", "",
              f"使用同一个引擎验证 {len(synthetic['units'])} 个合成变长单元，覆盖高速及一至四级、沥青与水泥，"
              f"加入自定义工法映射和 {len(synthetic['test_packages'])} 种自定价检测包。该验证仅覆盖接口与逻辑迁移。",
              "", "外部表至少提供 `route_id`、`highway_grade`、`pavement_type`、`start_m`、`end_m`。"
              "同桩号多车道应给出方向、车道或唯一的 `segment_id`。用 `column_map` 映射观测列，"
              "`pci` 仅接收标准口径。用 `test_packages` 替换情景价格及字段集合。以下示例中 `df` 为用户数据表。",
              "", "```python",
              "from pavement_knowledge.knowledge_v4_1 import load_config",
              "from pavement_knowledge.knowledge_v4_1.network_adapter import NetworkAdapter",
              "from pavement_knowledge.knowledge_v4_1.deontic_screening import Screening",
              "from pavement_knowledge.knowledge_v4_1.combinatorial_voi import PackagePlanner",
              "", "cfg = load_config()", "network = NetworkAdapter.from_dataframe(df, cfg)",
              "engine = Screening(cfg)", "matrix = [engine.screen_unit(unit) for unit in network]",
              'frontier, orders = PackagePlanner(network, matrix, cfg).frontier(cfg["voi_budgets_yuan"])',
              "```", "",
              f"运行前后核对 {len(guard['core']['manifests'])} 份核心清单及额外封存清单，未发现漂移。"
              "运行指令、依赖版本、输入与产物 SHA-256 见 manifest.json。"]
    return "\n".join(lines) + "\n"


def main():
    args = parse_replay_args(argparse.ArgumentParser(description=__doc__))
    out = args.out / OUT.relative_to(ROOT)
    cfg = load_config()
    before, pinned = protect(), inputs(cfg)
    review = audit()
    if not review["passed"]:
        raise ValueError(review["failed"])
    engine = Screening(cfg)
    network = NetworkAdapter.load_operational_benchmark(ROOT, config=cfg)
    boundary = boundaries(network, NetworkAdapter.load_operational_benchmark(ROOT, "inclusive_boundary", cfg))
    synthetic = generalizability(cfg)
    out.mkdir(parents=True, exist_ok=True)
    write_json(out / "normative_audit_v4_1.json", review)
    write_json(out / "boundary_convention_comparison.json", boundary)
    write_json(out / "generalizability_multi_grade_validation.json", synthetic)
    units, matrix, stats = screening(network, engine, out)
    stats["maintenance_triage"] = triage(network, engine, out)
    print("Screening", stats, flush=True)
    write_csv(out / "sensitivity.csv", sensitivity(units, engine))
    frontier, orders = PackagePlanner(units, matrix, cfg).frontier(cfg["voi_budgets_yuan"])
    write_csv(out / "combinatorial_voi_frontier.csv", frontier)
    write_csv(out / "voi_workorder_preview.csv", orders)
    print("Test frontier", len(frontier), "solutions", flush=True)
    graph = graph_ablation(cfg)
    write_csv(out / "pcst_graph_ablation_v4_1.csv", graph)
    summaries = graph_summary(graph)
    print("Graph", summaries, flush=True)
    if before != protect() or pinned != inputs(cfg):
        raise RuntimeError("Input drift during Phase A")
    (out / "knowledge_v4_1_report.md").write_text(report(
        cfg, review, boundary, stats, frontier, summaries, synthetic, before), encoding="utf-8")
    files = {p.name: sha256(p) for p in sorted(out.iterdir())
             if p.is_file() and not p.name.startswith(".") and p.name != "manifest.json"}
    write_json(out / "manifest.json", dict(transform_version=cfg["transform_version"], inputs_sha256=pinned,
        outputs_sha256=files, protected=before, drift=[], cloud_calls=0, screening=stats, graph=summaries,
        environment=dict(python=sys.version.split()[0], **{k: version(k) for k in
                         ("duckdb", "numpy", "pandas", "pyarrow", "scipy", "pydantic", "PyYAML")}),
        command="PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=.:src PYTHONHASHSEED=42 OPENBLAS_NUM_THREADS=1 "
                "OMP_NUM_THREADS=1 MKL_NUM_THREADS=1 VECLIB_MAXIMUM_THREADS=1 NUMEXPR_NUM_THREADS=1 "
                "MPLCONFIGDIR=/private/tmp/roadkg-mpl environments/agent/.venv/bin/python -B "
                "scripts/knowledge_v4_1/run_knowledge_v4_1_pipeline.py --out $(mktemp -d /private/tmp/roadkg-a.XXXXXX)"))
    print(out, "protected inputs unchanged", flush=True)


if __name__ == "__main__":
    main()
