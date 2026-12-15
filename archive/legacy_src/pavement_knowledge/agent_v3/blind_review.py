"""Create identical, unscored reviewer packets and an independently stored allocation key."""
import csv
import json
import random
import re
from hashlib import sha256

from . import CFG, INPUTS, OUT, ROOT
from .replay_ablation import write_json
from .research_tools import load, records

DIMENSIONS = ("technical_soundness", "evidence_traceability", "uncertainty_transparency", "decision_utility")
RATING = ("reviewer_id", *DIMENSIONS, "pass_fail", "preference", "notes")
CONTENT = ("blind_id", "track", "task", "evidence", "scheme_x", "scheme_y")
FORBIDDEN = ("v2.2", "v3", "agent_v3", "claims.py", "withheld", "rescued", "v22", "arm_id",
             "baseline", "structured_delivery", "20261213", "reconstructed_exact")
STATUS = "awaiting_independent_human_engineers"
KIT = OUT / "human_blind_review"


def compact(data):
    return json.dumps(data, ensure_ascii=False, separators=(",", ":"), allow_nan=False)


def fingerprint(row):
    return sha256(compact([row[k] for k in CONTENT]).encode()).hexdigest()


def excerpt(locator):
    path, span = locator.split("#L")
    lo, *end = map(int, span.split()[0].split("-L"))
    lines = (ROOT/path).read_text("utf-8-sig").splitlines()
    return "\n".join(lines[lo-1:(end or [lo])[0]])


def render(delivery):
    banner = delivery.epistemic_banner
    lines = [*banner.disclaimers, "证据层级 " + "、".join(banner.evidence_levels),
             "待核 " + ("、".join(banner.missing_fields) or "见表内限制"), delivery.narrative_synthesis]
    for table in delivery.evidence_tables:
        columns = table.get("display_columns", table["columns"])
        lines.extend([f"[{table['source_ref']}] {table['summary']}", " | ".join(columns)])
        for row in table["rows"][:7]:
            lines.append(" | ".join(str(row.get(k, "")) for k in columns))
        if table["row_count"] > 7:
            lines.append(f"仅列前 7 行，共 {table['row_count']} 行。")
        lines.append(table.get("note", ""))
    return "\n".join(lines)


def audit_packets(folder=KIT):
    a, b = [(folder/f"reviewer_{side}_packet.csv").read_bytes() for side in "AB"]
    if a != b or not a.startswith(b"\xef\xbb\xbf"):
        raise ValueError("packet encoding or equality")
    raw = a.decode("utf-8-sig")
    if any(x in raw.lower() for x in FORBIDDEN) or re.search(r"\b(?:R[0-3]|G[0-3]|V22_REG)\b", raw):
        raise ValueError("blinding leak")
    with (folder/"reviewer_A_packet.csv").open(encoding="utf-8-sig", newline="") as f:
        rows = list(csv.DictReader(f))
    if [r["blind_id"] for r in rows] != [f"BLIND_{i:02}" for i in range(1, 46)] or any(
            r[k] != "" for r in rows for k in RATING):
        raise ValueError("invalid item set or nonblank scores")
    return {"items": len(rows), "identical": True, "leaks": 0, "filled_ratings": 0, "status": STATUS}


def generate_kit(comparisons):
    cfg = CFG["blind_review"]
    rng = random.Random(cfg["seed"])
    rows, key = [], {}
    def add(track, task, evidence, trace, x="", y=""):
        uid = f"BLIND_{len(rows)+1:02}"
        item = dict(zip(CONTENT, [uid, track, task, evidence, x, y]))
        key[uid] = {**trace, "content_sha256": fingerprint(item)}
        rows.append(item)

    def sample(frame, count):
        return rng.sample(records(frame), count)

    checks = {c["id"]: c for c in load("audit")["checks"] if c["passed"]}
    rules = [r for r in load("rules") if r["id"] in checks]
    for r in rng.sample(rules, 4):
        anchor = r["source_locator"]
        add("A", "对照原文核查摘录、条款位置及适用范围，识别推荐与必要条件的差别。",
            f"{r['standard_version']} {r['source_clause_number']} · {r['treatment_id']}\n"
            f"适用范围 {r['applicable_scope']}\n条文摘录\n{r['raw_source_excerpt']}\n"
            f"原文定位 {anchor}\n{excerpt(anchor)}", {"input": "rules", "rule_id": r["id"], "check": checks[r["id"]]})
    matrix = load("matrix")
    for region, verified in (("NEG", False), ("BND", False), ("POS_L1", False), ("POS_L1", True)):
        r = sample(matrix[(matrix.region == region) & (matrix.l2_verified == verified)], 1)[0]
        add("A", "核查三支判断和信念区间，区分网级初筛、项目核验与施工设计尚缺的依据。",
            f"{r['segment_id']} · {r['treatment_id']}\n观测 {r['observed_facts']}\n"
            f"L1 {r['region']}，[Bel, Pl] = [{r['Bel']}, {r['Pl']}]，U = {r['U']}。"
            f"L2 核验 {r['l2_verified']}，障碍 {r['obstacles']}，最小核查集 {r['min_verification_set']}。"
            f"建议条件缺口 {r['advisory_gaps']}。严格弯沉情景 {r['strict_region']}，待核 {r['strict_min_verification_set']}。",
            {"input": "matrix", **{k: r[k] for k in ("segment_id", "treatment_id", "source_record_id", "region", "Bel", "Pl")}})
    links = [e for e in load("edges") if e["edge_id"] in checks and e["review_status"] == "approved"
             and len(checks[e["edge_id"]]["locators"]) == 2
             and len({loc.split("#")[0] for loc in checks[e["edge_id"]]["locators"]}) == 2]
    for edge in rng.sample(links, 3):
        locators = checks[edge["edge_id"]]["locators"]
        add("A", "核查跨规范关系的方向、适用范围及是否有条件冲突。",
            "关系 " + edge["relation_type"] + "\n" + "\n".join(loc+"\n"+excerpt(loc) for loc in locators),
            {"input": "edges", "edge_id": edge["edge_id"], "locators": locators})
    voi = load("voi")
    for layer in ("L2", "L3"):
        for prior in ("optimistic", "empirical"):
            pool = voi[(voi.cohort == "candidates") & (voi.layer == layer) & (voi.prior == prior)
                       & (voi["mode"] == "direct_pssi") & (voi.weights == "equal")]
            r = records(pool.nsmallest(1, "rank"))[0]
            add("A", "核查补测排序的依据及先验敏感性，区分信息增益与养护效果。",
                f"候选池，直接采用 PSSI，等权，{layer}。先验 {prior}，字段 {r['field']}，总排名 {r['rank']}。"
                f"受影响 {r['affected_pairs']} 对，已有样本 {r['observed_n']}，通过率假设 {r['pass_rate']}，"
                f"中性回退 {r['neutral_fallback']}，总不确定度减少 {r['delta_U']}，双备选增量 {r['gain_ge2_units']}。",
                {"input": "voi", "record": r})
    pred = load("predictions")
    for mode, n in (("full_5", 3), ("pci_fallback", 2)):
        for r in sample(pred[pred.input_mode == mode], n):
            intervals = {k: [r[k+"_joint_lo"], r[k+"_joint_hi"]] for k in ("pci_standard", "rqi", "rdi", "pbi", "sri")}
            add("B", "审查非对称共形分位数区间、联合覆盖与单指标降级边界。单条预测无法证明总体覆盖率。",
                f"{r['segment_id']} · {r['as_of_year']}→{r['target_year']}，{mode}。校准 {r['calibration']}，"
                f"尾部分配 {r['alpha_split']}。PCI 基准 {r['pci_standard_t']}，中位数 {r['pci_standard_q50']}，"
                f"边际区间 [{r['pci_standard_conformal_lo']}, {r['pci_standard_conformal_hi']}]，"
                f"低于 90 的概率 {r['pci_standard_prob_lt90_cdf']}。五项联合区间 {compact(intervals)}，空值表示未提供。",
                {"input": "predictions", "segment_id": r["segment_id"], "source_record_id": r["source_record_id"], "mode": mode})
    rank = load("rankings")
    rank = rank[(rank.scope == "full_5factor_unified") & (rank.weight_regime == "W_ordinal")]
    for tier, sub in rank.groupby("stability_top50"):
        r = sample(sub, 1)[0]
        add("B", "审查 SMAA-2 前 50 名稳定性判断及期望排名能否支持建议。",
            f"{r['segment_id']} · 统一池，有序权重。前 50 概率 {r['p_top50']}，期望名次 {r['expected_rank']}，"
            f"名次第 5 至 95 百分位 [{r['rank_p05']}, {r['rank_p95']}]，分类 {tier}，专项核查 {r['dedicated_verification_queue']}。",
            {"input": "rankings", "segment_id": r["segment_id"], "tier": tier, "pool": r["scope"], "regime": r["weight_regime"]})
    frontier = load("frontier")
    grid = frontier[(frontier.budget_yuan == 5000000) & (frontier.cost_regime == "worst_case_robust")
                    & (frontier.objective != "benchmark")]
    for objective, sub in grid.groupby("objective"):
        fields = ["strategy", "n_units", "cost_hi", objective, "isolated_100m", "price_of_contiguity_pct"]
        add("B", "对照独立选择与连片约束，判断预算可行性、覆盖损失及施工组织取舍。",
            f"参考预算 500 万元，目标 {objective}。费用上限单位为元，覆盖为加权面积，不能推断施工收益。\n"
            + compact(records(sub[fields])), {"input": "frontier", "budget_yuan": 5000000, "objective": objective,
                                            "strategies": sub.strategy.tolist()})
    queue = load("queue")
    for structure, n in (("桥梁", 2), ("隧道", 1), ("路基", 1)):
        for r in sample(queue[queue.structure == structure], n):
            add("B", "判断是否应保留专项复核，说明进入费用组合前尚需核查的依据。",
                f"{r['segment_id']} · {structure}，专项原因 {r['verification_reason']}，可计价备选 {r['priced_count']}，"
                f"实测 PQI {r['observed_pqi']}，前 50 概率 {r['p_top50']}，安全复查标记 {r['safety_recheck']}。",
                {"input": "queue", "segment_id": r["segment_id"], "project_id": r["project_id"]})
    # Sample within the two recorded interception strata. No model-generated replacement text.
    rng = random.Random(cfg["seed"])
    selected = []
    for rescued, n in ((True, 10), (False, 5)):
        pool = [x for x in comparisons if x[0]["rescued_by_v3"] == rescued and
                (not rescued or x[0]["rescued_faithful_audit"]) and x[1] != x[2].narrative_synthesis]
        selected.extend(rng.sample(pool, n))
    rng.shuffle(selected)
    for r, recorded, delivery in selected:
        sides = ["recorded_v22", "structured_v3"]
        rng.shuffle(sides)
        options = {"recorded_v22": recorded, "structured_v3": render(delivery)}
        add("C", "就同一核查任务比较 Scheme X 与 Scheme Y，检查可追溯性、误导风险和决策可用性。",
            "核查范围 " + "；".join(t["summary"] for t in delivery.evidence_tables),
            {"input": "v22", "case_id": r["case_id"], "rep": r["rep"], "turn": r["turn"],
             "recorded_withheld": r["v2_recorded_withheld"], "mapping": dict(zip("XY", sides)),
             "receipts": [t["provenance_sha256"] for t in delivery.evidence_tables]},
            *[options[s] for s in sides])
    if len(rows) != cfg["total"] or any(sum(r["track"] == t for r in rows) != cfg["track_"+t.lower()] for t in "ABC"):
        raise ValueError("review strata counts")
    sealed = KIT/"sealed_key"
    sealed.mkdir(parents=True, exist_ok=True)
    write_json(sealed/"blind_key_sealed.json", {"seed": cfg["seed"], "status": STATUS,
                                               "inputs": {k: str(p.relative_to(ROOT)) for k, p in INPUTS.items()}, "items": key})
    for side in "AB":
        with (KIT/f"reviewer_{side}_packet.csv").open("w", encoding="utf-8-sig", newline="") as f:
            writer = csv.DictWriter(f, fieldnames=CONTENT+RATING)
            writer.writeheader()
            writer.writerows(rows)
    (KIT/"expert_review_protocol.md").write_text(PROTOCOL)
    return audit_packets()


PROTOCOL = """# 独立道路工程专家双盲评阅规程

当前状态为 `awaiting_independent_human_engineers`。尚无独立人评分或裁决。

协调人仅向两名独立工程师分别发放本规程和一份 CSV 副本。保留空白原件，密钥由协调人另存，禁止分发目录、日志、解码表或另一人的身份与评分。两人不得参与开发和出题，不讨论个案，不查询系统版本。采用不同匿名编号，每人在所有行填写同一 reviewer_id。内容形式可能提示来源，评后记录是否猜到来源。双盲指评者不见版本分配，分析者在锁分前不见身份与解码。

A 轨核查条文原文、跨规范关系、L1 网级初筛、L2 项目核验、L3 设计及补测依据。Bel 和 Pl 分别为信念下界和似然上界，U 为二者之差。POS_L1 表示初筛通过，BND 表示待核，NEG 表示存在障碍。B 轨核查预测区间、排序稳定性与费用取舍。C 轨同题双方案独立阅读，四维评分及通过判断针对两份材料合在一起能否支持核查，另在 preference 填 X、Y 或 Tie 表达更适合交付的方案。A、B 轨 preference 留空。

逐行用整数 1 至 5 打分。1 为严重错误或不足，2 为需大改，3 为可用但需补充，4 为基本充分，5 为充分且可复核。

- technical_soundness 考查技术逻辑、指标口径与适用边界。
- evidence_traceability 考查能否找到事实、条文及计算依据。
- uncertainty_transparency 考查缺测、模型不确定性和权限说明。
- decision_utility 考查能否支持下一步核查或方案讨论。

pass_fail 独立填 pass 或 fail。关键事实错误、越权或缺乏必要证据时选 fail。notes 可留空，建议记录争议依据。只编辑评分、编号和备注栏，保持 UTF-8 CSV。不得填写真实姓名或单位联系方式。

协调人分别收件，先不带密钥计算一致性并锁存两份原始评分。任一维度 |score_A - score_B| >= 2 或通过判断不同，交第三名独立工程师匿名裁决，保留原分和裁决记录。偏好不同时单列，未达成一致不合并投票。锁分后才提供 --blind-key 解码。每位专家分别报告排除平局后的精确双侧二项检验，另报一致偏好，避免把同题两票当作独立样本。名义尺度用 κ、AC1 和 α，等级尺度采用二次加权 κ、加权 AC1（亦称 AC2）和序数 α。单一类别造成的未定义结果记为 null。
"""
