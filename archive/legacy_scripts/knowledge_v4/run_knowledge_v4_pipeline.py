"""Reproduce Phase 1 locally from the verified excerpt and frozen H2 release."""
from collections import Counter
import csv
from pathlib import Path
from statistics import mean
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from pavement_knowledge.knowledge_v3 import encode
from pavement_knowledge.knowledge_v3.experiments import DB, guard, sha256, write_csv, write_json
from pavement_knowledge.knowledge_v4 import H2, OUT
from pavement_knowledge.knowledge_v4.evidential_screening import (
    CONFIG, MODES, STRENGTH, Screening, compute_field_voi, empirical_priors, operational_units, registry_v4, walkthrough,
)
from pavement_knowledge.knowledge_v4.graph_ablation import graph_ablation
from pavement_knowledge.knowledge_v4.verbatim_audit import audit


def summarize(units, matrix, limit):
    pairs = [d for group in matrix for d in group]
    pssi = [u.facts["pssi"] for u in units if u.facts["pssi"] is not None]
    regions = Counter(d.region for d in pairs)
    return dict(units=len(units), pairs=len(pairs), pssi_observed=len(pssi), pssi_below=sum(x < limit for x in pssi),
                distress_units=sum(any(x["measured_value"] > 0 for x in u.distress) for u in units),
                regions={k: regions[k] for k in ("NEG", "BND", "POS_L1", "POS_FULL")},
                units_pos_l1=sum(any(d.region == "POS_L1" for d in group) for group in matrix),
                ge2_l1=sum(sum(d.region in ("POS_L1", "POS_FULL") for d in group) >= 2 for group in matrix),
                ge2_l2=sum(sum(d.l2_verified for d in group) >= 2 for group in matrix),
                mean_U=mean(d.U for d in pairs), mean_Bel=mean(d.Bel for d in pairs))


def screening(engine, units):
    summaries, rankings = [], []
    priors = empirical_priors(units, engine)
    with (OUT / "evidential_unit_matrix.csv").open("w", newline="") as stream:
        writer = csv.writer(stream)
        writer.writerow(["segment_id", "source_record_id", "detail_id", "candidate", "treatment_id", "pssi",
                         "observed_facts", "distress", "structural_strength_adequate", "region", "Bel", "Pl", "U",
                         "obstacles", "min_verification_set", "advisory", "advisory_gaps", "l2_verified", "tier_Bel", "tier_U",
                         "strict_region", "strict_Bel", "strict_Pl", "strict_U", "strict_obstacles", "strict_min_verification_set",
                         "strict_l2_verified", "strict_tier_Bel", "strict_tier_U"])
        matrices = {(m, w): [] for m in MODES for w in CONFIG["weights"]}
        for unit in units:
            data = {m: engine.inputs(unit.facts, m) for m in MODES}
            for (mode, weights), matrix in matrices.items():
                matrix.append([engine._evaluate(t, data[mode], weights) for t in engine.rules])
            scenarios = [matrices[m, w][-1] for m in MODES for w in ("equal", "tier")]
            for tid, d, tier, strict, st in zip(engine.rules, *scenarios, strict=True):
                writer.writerow([unit.segment_id, unit.source_record_id, unit.detail_id, unit.candidate, tid,
                    unit.facts["pssi"], encode(unit.facts), encode(unit.distress), data[MODES[0]].get(STRENGTH),
                    d.region, d.Bel, d.Pl, d.U, encode(d.obstacles), encode(d.min_verification_set), encode(d.advisory),
                    encode(d.advisory_gaps), d.l2_verified, tier.Bel, tier.U, strict.region, strict.Bel, strict.Pl, strict.U,
                    encode(strict.obstacles), encode(strict.min_verification_set), strict.l2_verified, st.Bel, st.U])
    for (mode, weights), matrix in matrices.items():
        for cohort in ("candidates", "operational"):
            index = [i for i, u in enumerate(units) if cohort == "operational" or u.candidate]
            group = [matrix[i] for i in index]
            labels = dict(cohort=cohort, mode=mode, weights=weights)
            summaries.append(labels | summarize([units[i] for i in index], group, engine.pssi_limit))
            rankings.extend(labels | row for row in compute_field_voi(group, priors))
    return summaries, rankings


def report(a, graph, summaries, rankings, cases):
    lines = ["# Knowledge v4 ｜ 预防养护证据核验与补测优先级", "",
        "## 原文和图谱", "",
        f"核对 {a['rules']} 条规则和 {a['approved_edges']} 条边，失配 {len(a['failed'])} 项。"
        f"原版 {len(a['legacy_nonverbatim'])} 条摘录为概括，v4 改用逐行引文。旧版两条边及 HIR_MATERIAL_COND 的结构强度误引均未通过负对照。",
        f"另有 {len(a['legacy_curated_nonverbatim'])} 条旧边的关系说明为人工概括。审计核对原签核、两端条文与行号，单列非逐字说明，不把它们当作引文。",
        "JTG/T 5142-01—2021 第 4.1.2 条讲选择原则。第 5.1.5 条引用 JTG/T 5521，"
        "按就地热再生主题定位到 2019 版第 4.2.3 条及表（PDF 第 23 页）。"
        "该表为“宜”，PSSI ≥80、原厚度 ≥再生深度+30 mm、针入度 ≥20（0.1 mm）、含量 ≥3.8% 和病害范围单列为建议。"
        "第 5.8.2 条的“应”及其表（PDF 第 30–31 页）另支持再生厚度范围内 RAP 两项材料限制。"
        "第 5.4.2 条指数沿用 H2 研究界值。既有直接罩面标高限制在表 5.6.2 缺逐字依据，未用于预防筛查。", "",
        "21 题仅修订 KU3_011。两版本均用修订题面和金标，固定 v3 BM25 前三种子、两跳和规则判分。"
        "3 道空间题不参与图谱评分，2 道合成控制单列。以下为 16 道规范回归题，已接触题不能证明独立泛化。", "",
        "|版本|组别|证据组宏召回|完整通过|KU3_011 召回|", "|---|---|---:|---:|---:|"]
    for r in graph:
        if r["row_type"] == "summary" and r["cohort"] == "paired_normative":
            hit = next(x for x in graph if x.get("query_id") == "KU3_011" and x["arm"] == r["arm"]
                       and x["version"] == r["version"])
            lines.append(f"|{r['version']}|{r['arm']}|{r['recall']:.2%}|{r['complete_pass']:.2%}|{hit['recall']:.2%}|")
    lines += ["", "## 实测筛查", "",
        "按 H2 的 2025 年 PQI 来源记录与配对 PCI 明细逐一关联。实测重裂、坑槽保留数量与单位，"
        "有病害时处治状态待核，已检查且未记录相应病害时该障碍记为无。RDI 不折算最大车辙深度，重度变形仍待核。",
        "PSSI 是 L1 实测。直接模式以 ≥80 代理罩面 L2 结构强度通过，<80 代理不通过，这是跨工法敏感性假设。"
        "严格模式仅接受专项核验，实测 PSSI 仍用于再生建议。缺失值不插补。", "",
        "|样本|模式|单元|PSSI 实测／低于80|NEG|BND|POS_L1|POS_FULL|至少两种过L1／过L2的单元|平均 U 等权／分层|",
        "|---|---|---:|---:|---:|---:|---:|---:|---:|---:|"]
    for r in summaries:
        if r["weights"] != "equal":
            continue
        tier = next(x for x in summaries if x["weights"] == "tier" and x["mode"] == r["mode"] and x["cohort"] == r["cohort"])
        counts = "|".join(map(str, r["regions"].values()))
        lines.append(f"|{r['cohort']}|{r['mode']}|{r['units']}|{r['pssi_observed']}／{r['pssi_below']}|{counts}|"
                     f"{r['ge2_l1']}／{r['ge2_l2']}|{r['mean_U']:.4f}／{tier['mean_U']:.4f}|")
    lines += ["", "四区按单元×工法计数。命中排除或必要条件被反证时 Bel、Pl、U 均为 0。否则 Pl=1，"
        "Bel 为已满足的必要谓词与已排除的障碍谓词权重占比，U=Pl−Bel。等权每项 1，分层按 0.50/0.35/0.15 在各层内均分并归一。"
        "RDI≥90 或封层前填补按一个分支计，分支未决或 L1 缺失归 BND。仅剩 L2/L3 缺项归 POS_L1，必要项全通过为 POS_FULL。"
        "建议独立列示，不计入必要条件分母。", "", "## 单字段信息价值", "",
        "每单元共享一次补测。ΔU 为各存活工法的 p×通过时消除的权重+(1−p)×原 U 之和。"
        "新增数按原先不足两种、补测后达到两种的单元计，允许 L3 待核。以工法 ID 计数，"
        "用作 JTG 5110—2023 第 5.3.1 条每类需求至少两个备选方案的研究代理。"
        "经验先验取全网可判记录的通过比例，强度借用 PSSI，病害状态存在单侧可观测偏差。"
        "没有可判样本时使用 0.5，CSV 中标记 neutral_fallback。乐观情形取 1。", "",
        "|候选直接模式|权重|首位字段|通过先验|总 ΔU|预计新增达两种单元|", "|---|---|---|---:|---:|---:|"]
    for r in rankings:
        if r["cohort"] == "candidates" and r["mode"] == MODES[0] and r["rank"] == 1:
            lines.append(f"|{r['prior']}|{r['weights']}|{r['field']}|{r['pass_rate']:.3f}|{r['delta_U']:.2f}|{r['gain_ge2_units']:.1f}|")
    first = [r for r in rankings if r["cohort"] == "candidates" and r["mode"] == MODES[0]
             and r["weights"] == "equal" and r["prior"] == "optimistic"]
    best = next(r for r in first if r["rank_ge2"] == 1)
    lines += ["", f"若目标是让更多候选达到两种备选，优先核查 {best['field']}。全部通过时新增 "
              f"{best['optimistic_crossings']} 个单元。等权下重度变形与拟处治厚度的 ΔU 并列，按新增单元数打破平局。"
              "仅供建议核验的缺项在 CSV 单列，必要条件 ΔU 为零。", "","## 五例反事实", "", "按诊断选取真实候选。以下是假设 JTG 3450—2019 测试与配套复核通过时的变化，"
              "具体方法、PDF 页码、假设值和各步区间见 counterfactual_5units.json。", "",
              "|单元|诊断|工法|U 变化|", "|---|---|---|---|"]
    for c in cases:
        path = " → ".join(f"{x['U']:.3f}" for x in [c["baseline"], *c["steps"]])
        lines.append(f"|{c['segment_id']}|{c['profile']}|{c['treatment_id']}|{path}|")
    return "\n".join(lines) + "\n"


def main():
    OUT.mkdir(parents=True, exist_ok=True)
    before, db_hash = guard(), sha256(DB)
    a = audit()
    write_json(OUT / "normative_audit_v4.json", a)
    if not a["passed"]:
        raise ValueError(a["failed"])
    reg = registry_v4()
    graph = graph_ablation(reg)
    write_csv(OUT / "graph_ablation_v4.csv", graph)
    engine, units = Screening(reg), operational_units()
    summaries, ranking = screening(engine, units)
    cases = walkthrough(units, engine)
    write_csv(OUT / "voi_field_ranking.csv", ranking)
    write_json(OUT / "counterfactual_5units.json", cases)
    (OUT / "knowledge_v4_report.md").write_text(report(a, graph, summaries, ranking, cases))
    if before != guard() or db_hash != sha256(DB):
        raise RuntimeError("Protected inputs changed")
    write_json(OUT / "evidential_screening_summary.json", dict(
        metadata=dict(scope="H2 回顾性研究筛查，反事实仅为假设，不作工程放行或结算依据。", h2=H2.name,
                      pssi_limit=engine.pssi_limit, weights=CONFIG["weights"], db_sha256=db_hash,
                      protected_manifests=before, treatments=list(engine.rules)), summaries=summaries))
    print(OUT, summaries[0], "protected manifests intact:", len(before["manifests"]))


if __name__ == "__main__":
    main()
