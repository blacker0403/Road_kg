"""Build Phase C in isolation, verify every byte, then publish version-local files."""
import argparse
from importlib.metadata import version
import json
from pathlib import Path
import platform
import shutil
from tempfile import TemporaryDirectory

import numpy as np
import pandas as pd

from pavement_knowledge.core.hashing import sha256
from pavement_knowledge.core.staging import parse_replay_args
from pavement_knowledge.decision_v3 import METHOD, OUT, ROOT, UNIT, load_catalog, load_config
from pavement_knowledge.decision_v3.engineering_ledger_exporter import export_ledgers, verify_standards
from pavement_knowledge.decision_v3.experiments import OPT, REPLAY, budget_grid, frozen_replay, sensitivities
from pavement_knowledge.decision_v3.external_network import generalizability
from pavement_knowledge.decision_v3.integrity import code_hashes, verify_inputs
from pavement_knowledge.decision_v3.lcca_catalog import AREA, LEGACY, OBJECTIVES, RISK, SCORE, eligible, price_options
from pavement_knowledge.decision_v3.network_decision_adapter import local_network
from pavement_knowledge.decision_v3.smaa_full_archive import replay_appendix_d, run_smaa


def write_json(path, data):
    def convert(v):
        if isinstance(v, np.generic):
            return v.item()
        raise TypeError(type(v))

    path.write_text(json.dumps(data, ensure_ascii=False, indent=2, sort_keys=True, default=convert,
                               allow_nan=False)+"\n", encoding="utf-8")


def csv(path, frame):
    frame.to_csv(path, index=False, float_format="%.15g", lineterminator="\n")


def parquet(path, frame, index=False):
    frame.to_parquet(path, index=index, engine="pyarrow", compression="zstd")


def objective_audit(options):
    o = options[~options.is_transition]
    metrics = [LEGACY, *OBJECTIVES, "lcca_pvc_yuan", "lcca_euac_yuan", SCORE]
    groups = o.groupby(UNIT)[metrics]
    spread = groups.max()-groups.min()
    spread["n_methods"] = groups.size()
    multi = spread[spread.n_methods > 1]
    if (multi[LEGACY] > 1e-8).any():
        raise ValueError("Legacy objective changed across methods")
    return spread.reset_index(), {k: int((multi[k] > 1e-8).sum()) for k in metrics}


def summarize(cfg, network, ranks, frontier, duel, eps, sens, safety, legacy, details, ledger, varying, external, tight):
    primary = ranks.primary(cfg)
    b, mode = cfg["ledger_budget_yuan"], cfg["ledger_gap_mode"]
    pool = network.select()
    clean = network.select(scenario="Scenario-Block-Clean")
    x = frontier[(frontier.budget_yuan == b) & (frontier.gap_mode == mode)].iloc[0]
    d = details[(details.budget_yuan == b) & (details.gap_mode == mode)]
    history = legacy[legacy.budget_yuan.eq(b)]
    all_gaps = pd.concat([table.filter(regex="^(mip_gap|priority_gap|legacy_objective_gap)$")
                          for table in (duel, eps, sens, safety, tight)], ignore_index=True)
    valid = eps[eps.feasible]
    at_spend = tight[(tight.budget_yuan == b) & (tight.gap_mode == mode)].iloc[0]
    methods = {k: dict(units=len(g), candidates=int((~g.is_transition).sum()), sections=g.section_id.nunique(),
                       share=len(g)/len(d)) for k, g in d.groupby(METHOD)}
    checks = dict(matrix_marginals=all(np.allclose(m.sum(axis=0), 1) and np.allclose(m.sum(axis=1), 1)
                                      for m in ranks.matrices.values()),
                  no_non_exempt_fragments=bool(frontier.non_exempt_isolated_100m.eq(0).all()),
                  no_short_sections=bool(duel.non_exempt_short_sections.eq(0).all()),
                  mip_gap_within_limit=bool(all_gaps.max().max() <= 1e-4),
                  complete_grid=len(frontier) == len(cfg["budget_grid_yuan"])*len(cfg["gap_modes"]),
                  epsilon_floors=bool(((valid[RISK]+1e-6 >= valid.risk_floor)
                                       & (valid.evid_urgency_m2+1e-6 >= valid.urgency_floor)).all()),
                  matched_commitments=bool(duel.groupby(["budget_yuan", "gap_mode"]).priority_keys.nunique().eq(1).all()),
                  reserve_cap=bool((safety.priority_commitment_yuan <= safety.priority_cap_yuan+1e-6).all()),
                  budget=bool((duel.total_cost_yuan <= duel.budget_yuan+1e-6).all()),
                  route_cap=bool((sens.max_route_spend_yuan <= sens.route_cap_yuan+1e-6).all()),
                  matched_spend=bool((tight.total_cost_yuan <= tight.greedy_spend_yuan+1e-6).all()
                                     and (tight[SCORE]+tight[SCORE].abs()*cfg["mip_rel_gap"]+1e-6
                                          >= tight.greedy_score).all()),
                  external=all(external["checks"].values()))
    if not all(checks.values()):
        raise RuntimeError(checks)
    return dict(checks=checks, n_operational=len(network.network), n_strict=len(pool.candidates),
                n_inclusive=len(network.select("inclusive_boundary").candidates), n_pending=len(clean.pending),
                n_clean=len(clean.candidates), anomaly_blocks=len(network.anomaly_blocks),
                n_safety=int(pool.candidates.safety_recheck.sum()), n_structures=int(pool.candidates.is_special.sum()),
                n_contested_pairs=len(ranks.pairs), stability=primary.stability.value_counts().to_dict(),
                entropy_mean_nats=primary.rank_entropy_nats.mean(), max_mip_gap=all_gaps.max().max(),
                epsilon_cells=len(eps), epsilon_feasible=len(valid), epsilon_distinct_nondominated=len(
                    valid[valid.nondominated_on_grid].drop_duplicates(["budget_yuan", "gap_mode", *OBJECTIVES])),
                strict_wins=int((frontier[SCORE] > frontier.best_greedy_score+1e-6).sum()),
                ties=int((abs(frontier[SCORE]-frontier.best_greedy_score) <= 1e-6).sum()),
                wins_at_greedy_spend=int((tight[SCORE] > tight.greedy_score+1e-6).sum()),
                ties_at_greedy_spend=int((abs(tight[SCORE]-tight.greedy_score) <= 1e-6).sum()),
                matched_spend_wins=tight.loc[tight[SCORE] > tight.greedy_score+1e-6,
                    ["gap_mode", "budget_yuan", "reference_strategy", "greedy_spend_yuan", "total_cost_yuan",
                     "greedy_score", SCORE, "gain_at_greedy_spend_pct"]].to_dict("records"),
                matched_spend_reference={k: at_spend[k] for k in ("reference_strategy", "greedy_spend_yuan",
                    "total_cost_yuan", "greedy_score", SCORE, "gain_at_greedy_spend_pct")},
                positive_method_shares={k.removeprefix("share_"): {
                    "optimized": int(frontier[k].gt(0).sum()), "legacy": int(duel.loc[duel.strategy.eq(REPLAY), k].gt(0).sum())
                } for k in frontier if k.startswith("share_")},
                variations_within_unit=varying, ledger=ledger, methods=methods,
                historical_fragments=history.set_index("strategy")[["isolated_100m", "exempt_isolated_100m",
                                                                   "non_exempt_isolated_100m"]].to_dict("index"),
                reference={k: x[k] for k in ["budget_yuan", "gap_mode", "total_cost_yuan", "var_cost_yuan",
                    "setup_yuan", "n_units", "n_candidates", "n_transitions", "n_sections", "n_exempt_sections",
                    "isolated_100m", "non_exempt_isolated_100m", "safety_covered", "priority_commitment_yuan",
                    "lcca_pvc_yuan", "lcca_euac_yuan", *OBJECTIVES, SCORE, "gain_vs_best_greedy_pct"]})


def report(cfg, catalog, summary, frontier, safety, sens, external):
    x, s = summary["reference"], summary
    b, mode = x["budget_yuan"], x["gap_mode"]
    tight = s["matched_spend_reference"]
    mode_label = "允许连接过渡段" if mode == "allow_gap_bridging" else "纯候选"
    old = s["historical_fragments"]["S3_robust_mckp_milp"]
    old_c = s["historical_fragments"]["S3_corridor_cluster_milp"]
    weights = cfg["objective"]
    main = safety[(safety.gap_mode == mode) & (safety.safety_cap_ratio == cfg["safety"]["safety_budget_cap_ratio"])]
    free = safety[(safety.gap_mode == mode) & (safety.policy == cfg["safety"]["ablation"])]
    sens = sens[sens.gap_mode == mode]
    lines = [
        "# Phase C　路面养护连片投资方案与工程核验",
        "",
        f"以 {b/10000:g} 万元为展示档，{mode_label}方案把 {x['n_candidates']} 个需求单元与 {x['n_transitions']} 个"
        f"过渡单元组成 **{x['n_sections']} 个施工段**。参考支出 {x['total_cost_yuan']:,.2f} 元，"
        f"其中可变费用 {x['var_cost_yuan']:,.2f} 元、进场费 {x['setup_yuan']:,.2f} 元。"
        f"按相同成本、长度和优先承诺比较，综合目标较两种贪心中的较高值变化 {x['gain_vs_best_greedy_pct']:+.3f}%。",
        "",
        f"按较优贪心的实际支出设置更严格的上限后，展示档增益为 {tight['gain_at_greedy_spend_pct']:+.3f}%。"
        f"全部 {len(frontier)} 档中有 {s['wins_at_greedy_spend']} 档在此条件下仍有严格改善。",
        "",
        "金额按检测面积试算，未核准工程量、实际结算价、施工窗口与行政审批。恢复系数、进场费、"
        "最小施工长度、附属费、再生抵扣及专项核验费为可替换情景。预测和曲线差值不识别因果效果。"
        "2026 年决策规范用于回顾性研究。所有原始来源留在本地，未替换登记服务。",
        "",
        "## 数据范围与队列",
        "",
        f"按稳定单元、路线、方向、车道、起终点、评分与明细来源核对 {s['n_operational']:,} 个运营单元。"
        f"开上界 {s['n_strict']} 个候选，闭上界 {s['n_inclusive']} 个。隔离记录本身不参与预测或计价。"
        f"Scenario-Block-Clean 按异常记录所在的 {s['anomaly_blocks']} 个空间块另转 {s['n_pending']} 个候选复测，"
        f"保留 {s['n_clean']} 个。隔离后按实际比较池重做排序与优化。",
        "",
        f"{s['n_safety']} 个安全复核信号源自 H2 抗滑或坑槽检查。按 JTG/T 5310—2026 §6.3.1 设置优先情景，"
        "不把复核信号当作已证实的严重隐患。第一步在预留上限内最大化抗滑工法覆盖的复核单元数，"
        "同数量时综合抗滑缺口与费用。相邻配套单元、过渡段和进场费全部占用额度。第二步固定已承诺的工法，"
        "以完整路面预算重算实际起点，避免重复计费。未优先锁定的安全项还可在一般竞争中入选。"
        f"展示档优先承诺 {x['priority_commitment_yuan']:,.2f} 元，最终覆盖 {x['safety_covered']} 个。"
        f"无连续抗滑选项的普通路基信号转日常点状处治核查。未覆盖原因见 [安全台账](ledgers/02_safety_preemption_ledger.csv)。",
        "",
        f"{s['n_structures']} 个桥隧或结构边界单元均列[专项核验](ledgers/03_bridge_tunnel_special_ledger.csv)，"
        f"其中与桥梁、隧道相交的单元分别为 {s['ledger']['structure_counts'].get('bridge', 0)}、"
        f"{s['ledger']['structure_counts'].get('tunnel', 0)} 个，部分相交的有 {s['ledger']['structure_crossings']} 个。"
        "台账并列 H3 原标签、年度主要构造物与区间叠置结果，跨界按整单元计一次核验费。"
        f"另列预留 {s['ledger']['structure_reserve_yuan']:,.2f} 元。桥面荷载、隧道净空及排水依据 JTG 5142—2019 "
        "§12.1.4–5，§9.1.5 与 §9.2.1 用于罩面条件。两队列有交集。专项费和 "
        f"现场补测 {s['ledger']['voi_cost_yuan']:,.2f} 元均在路面预算之外。先覆盖入选段及其过渡单元，就地热再生另列 JTG/T 5521—2019 表 5.8.2 旧料试验。剩余额度按 Phase A MILP 候补清单分配，路线与检测包组合只收一次进场费。",
        "",
        "## SMAA-2 与方法区分",
        "",
        f"[附录 D 表 D.4.4](appendix_d_replay.json)逐行比对算例分项、显示精度 MRI 与顺序。"
        f"推广排序按 {cfg['smaa_samples']:,} 次、种子 {cfg['seed']} 比较有序、有界和均匀权重。"
        "按现状、预测风险、交通、路龄、证据五项加权。现状按算例分界线逆向计分，路龄按等级设计年限封顶后归一。"
        "交通为方向断面代理，缺测在路线观测范围内均匀抽样，无变异或无支持取中性分。"
        "风险为逆向 Copula PQI、GPD PCI 缺口的极差分与校准越界概率分的平均。两组发布分位按共同百分位"
        "分段线性插值，区间外取端点。仅有 PCI 时剔除 PQI 项。证据取正区最大 Bel_eff。"
        "同分在每次抽样中随机分配名次，三组使用相同指标与破同分抽样。",
        "",
        f"主组 [B 矩阵](smaa_rank_acceptability_matrix.parquet) 行列和均为 1。"
        f"平均秩熵 {s['entropy_mean_nats']:.4f} nat。主组前 {cfg['top_k']} 争议单元 "
        f"{s['stability'].get('CONTESTED', 0)} 个，三组共 {s['n_contested_pairs']:,} 对。"
        "中心权重为获第一名时的条件均值，另列进入前 K 时的条件均值。零次命中的条件均值留空。",
        "",
        "## 八年费用与性能路径",
        "",
        "取起报实测为第 0 年，第 1–5 年直接使用中增长稳定 IPCW 自然衰减 PCI，"
        "余年按起报至末端年均净降幅外推，未处治 PCI 各年不回升。其他分项在首年后按配置逐年下降。"
        "工法 m 每周期即时恢复未处治缺口的 ρₘ 比例，线性衰减至周期末。内部更新年采用更新前后均值进行梯形积分。"
        "期间按参考寿命整年更新，期末不再购置。主分析取寿命下端，另算上端。"
        "寿命和价格溯源于《养护措施费用》原表，普通微表处使用超级微表代理，另做取消代理试算。"
        "共 7 个可计价工法。超粘磨耗层、UHPP 与 HET-P 的进场费、长度和无观测恢复参数沿用 Novachip 研究情景。HET-P 的 6 年以上按下界 6 年计。普通微表处的 PCI 恢复率 0.365 由超级微表处代理，HET-P 为 0.902，取自 [v3.2 截至 2024 年的观测估计](../prediction_v3_2/treatment_support.csv)，另对两项区间上下界做 recovery_ci 敏感性试算。",
        "",
        "按 JTG 5421—2018 附录 C.2、JTG/T 5142-01—2021 附录 A，复用 "
        "core.economics.compare_life / evaluate 在同一未处治路径与折现基准下计算现值、残值、年费用和"
        "四项标准化效益。设绕行条件相同、差异化使用者费与日常养护增量为零。每次更新另计进场费，无进场残值。"
        "变动费为面积乘主体、前置及附属费率之和并扣除情景再生抵扣。"
        f"展示档 PVC {x['lcca_pvc_yuan']:,.2f} 元，EUAC {x['lcca_euac_yuan']:,.2f} 元/年。",
        "",
        "性能面积 G = Aᵢ × Σⱼ wⱼ ∫(Yᵢₘⱼ − Yᵢ₀ⱼ)dt / 100，单位 ㎡·年。按 JTG 5210—2018 表 7.4.3 合成增量，"
        "跳车指数保持不变。仅 PCI 行保留风险与计价，PQI 增益缺测且不记分。风险 R = Aᵢ × "
        "[0.5 pᵢ ρₘ,PCI + 0.3 dₛ ρₘ,SRI + 0.2 d꜀ ρₘ,PCI]，dₛ、d꜀ 分别是 SRI 及 PCI q10 "
        "相对情景目标 90 的缺口除以 20 后截至 [0,1]，缺项按可用权重归一。紧迫度 E = Aᵢ × E[MRIᵢ] × Bel_effᵢₘ / 100。",
        "",
        f"主目标为最大化 Σ({weights['risk_weight']} R + {weights['area_weight']} G/{cfg['horizon_years']} + "
        f"{weights['urgency_weight']} E) − {weights['euac_penalty_m2_per_yuan']} × 总 EUAC，"
        "折算系数为研究偏好。过渡单元承担全部成本，不计需求收益。v2 的 Aᵢpᵢ 对 m 为常数。"
        "例如两工法的风险项相差 Aᵢ[ (0.5pᵢ + 0.2d꜀)ΔρPCI + 0.3dₛΔρSRI ]，一般不为零。"
        f"同一单元内风险、性能面积、证据紧迫度存在工法差异的单元分别为 "
        f"{s['variations_within_unit'][RISK]}、{s['variations_within_unit'][AREA]}、"
        f"{s['variations_within_unit']['evid_urgency_m2']}，旧目标为 {s['variations_within_unit'][LEGACY]}。"
        "各工法份额对参数有依赖，不能据此推断真实工法优劣。",
        "",
        "| 主选工法 | 单元 | 其中候选 | 施工段 | 单元占比 |", "|---|---:|---:|---:|---:|",
    ]
    for key, r in s["methods"].items():
        lines.append(f"| {catalog['treatments'][key]['name']} | {r['units']} | {r['candidates']} | "
                     f"{r['sections']} | {r['share']:.2%} |")
    lines.extend(["", "下表按相同预算、候选、工法与施工约束，比较两种目标下工法入选的组合数。"
                  "这里的旧目标使用本期风险概率，冻结 v2 原方案另见[历史重放](frozen_v2_replay.csv)。",
                  "", "| 工法 | 本期目标 | 旧目标重放 | 预算与模式组合数 |", "|---|---:|---:|---:|"])
    for key, counts in s["positive_method_shares"].items():
        lines.append(f"| {catalog['treatments'][key]['name']} | {counts['optimized']} | "
                     f"{counts['legacy']} | {len(frontier)} |")
    lines += [
        "", "## 施工段与预算对照", "",
        "按同路线、方向和车道的桩号构造前驱。每单元最多选一项，起点 z = max(0, xᵢ − xₚ)。"
        "只有在同工法的最短前向窗口可累计到下限时才允许起点，末端单元仍可被前方起点覆盖。"
        "就地热再生不计抗滑恢复，不允许短段豁免。其余目录允许豁免时，仅适用于两端有实体阻隔且全走廊短于该工法下限的口袋段。走廊按构造物实有起终点计算，"
        "计入两端跨界单元中的路基余长。跨界单元自身仅作专项核验。候选稀疏、证据不足、"
        "缺失路段和异常掩码均不能制造豁免。连接仅限同车道两端均被选中且工法相同的实有过渡单元。"
        "预算和路线份额约束都包括可变费与每个起点的进场费。长度下限按 JTG 5421—2018 §5.3 的设计思想设置，"
        "具体米数为研究情景。",
        "",
        f"冻结 v2 稳健单元法在展示档有 {old['isolated_100m']} 个孤立百米，按本次物理口径剔除 "
        f"{old['exempt_isolated_100m']} 个后为 {old['non_exempt_isolated_100m']} 个。原 v2 连片法对应 "
        f"{old_c['isolated_100m']} 个，剔除后为 {old_c['non_exempt_isolated_100m']} 个。"
        f"本期展示档仍有 {x['isolated_100m']} 个物理豁免孤立百米，非豁免 {x['non_exempt_isolated_100m']} 个。"
        "孤立指标按实际 100 米且两端均无相邻入选单元计算。另按工法逐段检查全部变长单元。",
        "",
        "两种贪心共用同一优先承诺、可行工法、上限费用、施工下限、路线份额与综合目标。"
        "连片贪心按可行窗口边际收益/边际费用选取，单元贪心按分摊实际起点变化后的单元效率定种子，"
        "再取可行扩展。两者均重算合并节省。旧目标另在同一约束上重放，并在等暴露下最小化支出。"
        "冻结历史数据仅用于碎片与工法份额核对，优化增益的分母统一用同档较优贪心综合目标。",
        "",
        f"共 {len(frontier)} 个组合，严格胜出 {s['strict_wins']} 个、并列 {s['ties']} 个。"
        f"已记录的最大求解间隙 {s['max_mip_gap']:.3g}。不同预算可能得到相同的饱和方案，不能作为独立重复试验。",
        "",
        f"另将 MILP 的支出上限收紧到同档较优贪心的实际支出，保持原有优先承诺。"
        f"[等支出上限复算](matched_spend_audit.csv)严格胜出 {s['wins_at_greedy_spend']} 个，"
        f"并列 {s['ties_at_greedy_spend']} 个。展示档较优贪心为 {tight['reference_strategy']}，"
        f"支出 {tight['greedy_spend_yuan']:,.2f} 元、综合目标 {tight['greedy_score']:.3f}。"
        f"收紧后的 MILP 支出 {tight['total_cost_yuan']:,.2f} 元、综合目标 {tight[SCORE]:.3f}，"
        f"变化 {tight['gain_at_greedy_spend_pct']:+.3f}%。",
        "",
        "|等支出上限下严格改善的模式|预算万元|较优贪心支出元|MILP 支出元|较优贪心目标|MILP 目标|增益|",
        "|---|---:|---:|---:|---:|---:|---:|",
    ]
    for r in s["matched_spend_wins"]:
        label = "纯候选" if r["gap_mode"] == "pure_candidates" else "允许连接"
        lines.append(f"|{label}|{r['budget_yuan']/1e4:g}|{r['greedy_spend_yuan']:,.2f}|{r['total_cost_yuan']:,.2f}|"
                     f"{r['greedy_score']:.3f}|{r[SCORE]:.3f}|{r['gain_at_greedy_spend_pct']:+.3f}%|")
    lines += [
        "", "下表恢复各档原预算上限。目标增益包括更充分使用预算带来的部分。", "",
        "|方式|预算万元|支出万元|候选|过渡|段数|非豁免孤立百米|综合目标|较优贪心增益|",
        "|---|---:|---:|---:|---:|---:|---:|---:|---:|",
    ]
    for r in frontier.itertuples():
        label = "纯候选" if r.gap_mode == "pure_candidates" else "允许连接"
        lines.append(f"|{label}|{r.budget_yuan/1e4:g}|{r.total_cost_yuan/1e4:.3f}|{r.n_candidates}|"
                     f"{r.n_transitions}|{r.n_sections}|{r.non_exempt_isolated_100m}|{r.net_benefit_m2:.3f}|"
                     f"{r.gain_vs_best_greedy_pct:+.3f}%|")
    lines += ["", "## 优先策略和敏感性", "",
              "下表为展示模式各预算的安全覆盖与一般竞争结果。优先额度约束的是第一步承诺，普通竞争可继续覆盖复核单元。",
              "", "|预算万元|优先承诺万元|优先策略覆盖|一般竞争覆盖|优先策略综合目标|一般竞争综合目标|",
              "|---:|---:|---:|---:|---:|---:|"]
    for a, f in zip(main.itertuples(), free.itertuples()):
        lines.append(f"|{a.budget_yuan/1e4:g}|{a.priority_commitment_yuan/1e4:.3f}|{a.safety_covered}|"
                     f"{f.safety_covered}|{a.net_benefit_m2:.2f}|{f.net_benefit_m2:.2f}|")
    lines += ["", "展示档敏感性采用单因素切换，区域与信念门槛交叉。主组纳入 POS_FULL、POS_L1、BND_ADVISORY 和可计价的 POS_PRETREAT，另以严格正域前两类作对照，"
              "硬排除项始终禁用。完整可回查方案见 [敏感性表](scenario_sensitivity.csv)。", "",
              "|因素|设定|候选|过渡|支出万元|综合目标|", "|---|---|---:|---:|---:|---:|"]
    for r in sens.itertuples():
        setting = r.setting + (f" / {r.bel_eff_threshold:.2f}" if r.group == "evidence" else "")
        lines.append(f"|{r.group}|{setting}|{r.n_candidates}|{r.n_transitions}|"
                     f"{r.total_cost_yuan/1e4:.3f}|{r.net_benefit_m2:.2f}|")
    lines += ["", f"以风险和紧迫度各自可达最大值的配置比例作下限，最大化性能面积。"
              f"[ε 网格](epsilon_pareto_grid.csv) 共 {s['epsilon_cells']} 格，{s['epsilon_feasible']} 格可行。"
              f"按预算和模式去重后有 {s['epsilon_distinct_nondominated']} 个网格内非支配向量。"
              "不可行格保留，不将离散采样解释为连续前沿。", "",
              "## 交付与外部验证", "",
              "六张台账位于 [ledgers](ledgers/)。按 JTG 5110—2023 §5.3.1 比选，"
              "同段备选取全段 L1 交集，优先施工长度适配、可计价且年费用较低的工法。"
              f"展示档中 {s['ledger']['backups'].get('同段可试算', 0)} 段备选可计价，"
              f"{s['ledger']['backups'].get('待询价', 0)} 段备选待询价。"
              "邻道按路线和方向内车道编码顺序及正长度桩号交集提示，selected 优先于 candidate，none 表示未发现相邻入选或候选。备选只用于比选。质量表逐条保留 JTG 5220—2020 本地转录稿的条文或实测表行、列值及表注。"
              "微表处采用表 5.3.2，就地热再生采用表 5.5.2，超薄罩面类比表 5.2.2，需复核材料、层次和道路等级。"
              "碎石封层表 5.4.2 仅在相应工法排入时使用。广东办法的管理要求只作本地背景，未据此自动签发。",
              "", f"[合成路网](generalizability_external_network.json) 使用 {len(external['routes'])} 条新路线、"
              f"{len(external['grades'])} 类等级、{external['n_units']} 个变长单元和自定义费率。"
              "仅验证接口与计算行为。真实外部预测精度、工法效果和施工可行性仍需独立验证。",
              "", "### 外部数据接入", "",
              "将路网、证据、年度预测和可选的多年包络传给 `DecisionNetworkAdapter`，各表可为 DataFrame 或 "
              "Parquet 路径。[合成示例](../../../src/pavement_knowledge/decision_v3/external_network.py)展示完整调用。"
              "一行路网对应唯一 segment_id，须提供路线、方向、车道、起终点米桩、等级、构造物与当前 PCI。"
              "有检测面积时直接使用，否则可提供 width_m；两者都缺失时列入缺量清单。"
              "缺少安全标记时不推断隐患，只有已筛选的候选表可以省略 candidate。"
              "完整路网应保留非候选和实体阻隔，跨界位置可提供 obstruction_start_m 与 obstruction_end_m。",
              "",
              "证据按 segment_id 与 treatment_id 唯一，需要 region、Bel_eff 和适用的预处治编码。"
              "年度预测按单元唯一，需提供 as_of_year、pci_standard_prob_lt90_cdf 及可用的分位数。"
              "多年表按单元、情景、horizon 唯一。缺少实测支撑时，不把年际截断视为资料已可用的证明。"
              "跨网应用须重新指定工法目录、特殊构造物映射、空间掩码及补测包，不能直接照搬本地工程参数。",
              "", "命令、版本、原始输入及交付物摘要见 [manifest.json](manifest.json)。"]
    return "\n".join(lines)+"\n"


def build(out, cfg, catalog):
    out.mkdir(parents=True, exist_ok=True)
    anchors = verify_standards(cfg)
    write_json(out/"standard_anchors.json", anchors)
    write_json(out/"appendix_d_replay.json", replay_appendix_d(cfg))
    network = local_network(cfg)
    pool = network.select()
    ranks = run_smaa(pool.candidates, cfg)
    csv(out/"smaa_unit_rankings.csv", ranks.rankings)
    csv(out/"smaa_contested_pairs.csv", ranks.pairs)
    for regime, matrix in ranks.matrices.items():
        suffix = "" if regime == cfg["primary_regime"] else "_"+regime
        parquet(out/("smaa_rank_acceptability_matrix"+suffix+".parquet"), matrix, index=True)
    primary = ranks.primary(cfg)
    rank_cache = {("strict_upper_open", "Scenario-Full"): primary}
    clean = network.select(scenario="Scenario-Block-Clean")
    cols = [UNIT, "route_id", "direction", "lane", "start_m", "end_m", "source_record_id", "detail_id",
            "highway_grade", "structure", "special_kind", "spatial_block_id", "safety_recheck", "ood_warning_level"]
    csv(out/"pending_field_reinspection_queue.csv", clean.pending[cols+["queue", "reason"]])
    inclusive = network.select("inclusive_boundary").candidates
    csv(out/"network_candidates.csv", inclusive[cols+["candidate", "candidate_inclusive", "corridor_id",
        "corridor_start_m", "corridor_end_m", "corridor_length_m", "physical_pocket", "predecessor_id",
        "successor_id", "area_m2", "area_source"]])
    legacy = frozen_replay(network, cfg, catalog)
    csv(out/"frozen_v2_replay.csv", legacy)
    duel, eps, safety, sens, details, tight = [], [], [], [], [], []
    for mode in cfg["gap_modes"]:
        current = network.select(gap_mode=mode)
        options, excluded = price_options(current, primary, cfg, catalog)
        permitted = eligible(options, cfg)
        matches, cells, policies, detail, snapshot, strict_cost = budget_grid(permitted, cfg, mode)
        tight.extend(strict_cost)
        duel.extend(matches)
        eps.extend(cells)
        safety.extend(policies)
        details.append(detail)
        sens.extend(sensitivities(network, current, primary, options, cfg, catalog, mode, rank_cache))
        if mode == cfg["ledger_gap_mode"]:
            delivery = current, permitted, snapshot
        if mode == "allow_gap_bridging":
            variations, varying = objective_audit(permitted)
            csv(out/"within_unit_objective_spread.csv", variations)
            parquet(out/"unit_treatment_lcca.parquet", options)
            csv(out/"excluded_options.csv", excluded)
        print(f"{mode}: {len(matches)} paired strategies, {len(cells)} epsilon cells", flush=True)
    duel, eps, safety, sens, tight = map(pd.DataFrame, (duel, eps, safety, sens, tight))
    details = pd.concat(details, ignore_index=True)
    frontier = duel[duel.strategy.eq(OPT)].merge(
        tight[["gap_mode", "budget_yuan", "greedy_spend_yuan", "gain_at_greedy_spend_pct"]],
        on=["gap_mode", "budget_yuan"], validate="1:1")
    csv(out/"pareto_budget_frontier.csv", frontier)
    csv(out/"matched_baseline_duel.csv", duel)
    csv(out/"matched_spend_audit.csv", tight)
    csv(out/"epsilon_pareto_grid.csv", eps)
    csv(out/"safety_policy_sensitivity.csv", safety)
    csv(out/"scenario_sensitivity.csv", sens)
    parquet(out/"frontier_selected_options.parquet", details)
    ledger = export_ledgers(out, *delivery, frontier, network.network.route_id.unique(), cfg, catalog)
    external = generalizability(cfg, catalog)
    write_json(out/"generalizability_external_network.json", external)
    summary = summarize(cfg, network, ranks, frontier, duel, eps, sens, safety, legacy, details, ledger, varying, external, tight)
    write_json(out/"acceptance.json", summary)
    (out/"decision_v3_report.md").write_text(report(cfg, catalog, summary, frontier, safety, sens, external))
    return {str(p.relative_to(out)): sha256(p) for p in sorted(out.rglob("*")) if p.is_file()}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--verify-replay", action="store_true", help="Build twice and require identical files")
    args = parse_replay_args(parser)
    out = args.out / OUT.relative_to(ROOT)
    cfg, catalog = load_config(), load_catalog()
    audit, code = verify_inputs(cfg, catalog), code_hashes()
    repeat = args.verify_replay
    with TemporaryDirectory(prefix="road_kg_dv3_build_") as temp:
        directories = [Path(temp)/str(i) for i in range(2 if repeat else 1)]
        results = [build(path, cfg, catalog) for path in directories]
        if results[0] != results[-1]:
            diff = [p for p in results[0].keys() | results[-1].keys() if results[0].get(p) != results[-1].get(p)]
            raise RuntimeError(f"Non-reproducible outputs: {sorted(diff)}")
        if verify_inputs(cfg, catalog) != audit or code_hashes() != code:
            raise RuntimeError("Input or implementation changed during the run")
        for folder, files in zip(directories, results):
            manifest = dict(phase="C", version=cfg["version"], metadata=cfg["metadata"], external_calls=0,
                seed=cfg["seed"], samples=cfg["smaa_samples"], drift=[], protected=audit,
                code_sha256=code, outputs_sha256=files,
                byte_reproducibility=dict(verified=repeat, independent_builds=len(results)),
                environment={"python": platform.python_version(),
                             **{pkg: version(pkg) for pkg in ("pandas", "numpy", "scipy", "pyarrow", "duckdb",
                                                              "openpyxl", "PyYAML")}},
                command="PYTHONHASHSEED=42 environments/agent/.venv/bin/python -B -W error::FutureWarning "
                        "scripts/decision_v3/run_decision_v3_pipeline.py --out $(mktemp -d /private/tmp/roadkg-c.XXXXXX)"+(" --verify-replay" if repeat else ""))
            write_json(folder/"manifest.json", manifest)
        digest = sha256(directories[0]/"manifest.json")
        if sha256(directories[-1]/"manifest.json") != digest:
            raise RuntimeError("Manifest differs between builds")
        for name in [*results[0], "manifest.json"]:
            dest = out/name
            dest.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(directories[0]/name, dest)
            if sha256(dest) != sha256(directories[0]/name):
                raise RuntimeError(f"Delivery mismatch: {name}")
    print(f"Phase C: {len(results[0])} files, manifest {digest}, replay={repeat}")


if __name__ == "__main__":
    main()
