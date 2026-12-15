"""Reproduce the isolated, zero-provider Phase 4 study from registered artifacts."""
import json
import platform

from pavement_knowledge.agent_v3 import CFG, CONFIG, INPUTS, OUT, ROOT
from pavement_knowledge.agent_v3.blind_review import KIT, generate_kit
from pavement_knowledge.agent_v3.replay_ablation import integration, replay, stress, write_json
from pavement_knowledge.agent_v3.research_tools import workspace
from pavement_knowledge.audits.manifest_guard import sha256, verify_all_protected_manifests

PINS = {
    "prediction_v3": "7cadd0caafb18ff6608387586623e28c81e38a2eb5ec658c4221220ae5795d2c",
    "decision_v2": "1f5d10df8fc3c440e2118dc53d973bab99761d5eed420449b85069ebe56fb847",
}


def protected():
    result = verify_all_protected_manifests(ROOT)
    for stage, pin in PINS.items():
        path = ROOT/"results/research"/stage/"manifest.json"
        data = json.loads(path.read_text())
        files = data if stage == "prediction_v3" else {
            **data["inputs_sha256"], **data["code_sha256"],
            **{str((path.parent/k).relative_to(ROOT)): v for k, v in data["outputs_sha256"].items()}}
        drift = [k for k, v in files.items() if sha256(ROOT/k) != v]
        if sha256(path) != pin:
            drift.append(str(path.relative_to(ROOT)))
        result[stage] = {"checked": len(files), "manifest_sha256": pin, "drift": drift}
        result["all_intact"] &= bool(files) and not drift
    if not result["all_intact"]:
        raise ValueError(result)
    return result


def hashes(paths):
    return {str(p.relative_to(ROOT)): sha256(p) for p in sorted(set(paths))}


def report(summary, rates, scenarios, kit):
    m, current = summary["mcnemar"], summary["recomputed"]
    aligned = summary["receipt_alignment"]
    lines = [
        "# Phase 4 · 只读工具、结构化交付与离线配对回放", "",
        f"从两批 R3 日志恢复 {m['n']} 轮。记录拦截 {m['baseline_blocked']} 轮，结构化核验拦截 {m['v3_blocked']} 轮。"
        f"原拦截后放行 {m['b']} 轮，新增拦截 {m['c']} 轮。第二套确定性检查通过 {summary['rescued_faithful_audit']}/{m['b']} 轮。"
        "全程本地读取，无新增模型请求或令牌费用。", "",
        "## 方法与口径", "",
        "只读能力白名单在调用前校验参数。回执保留原始行、实体映射、来源摘要、证据层级、缺项与补测优先序。"
        "结构化主张按指定回执、字段与实体用十进制核对。数值允许同级计数加总、补集、区间差及比例，"
        f"比例绝对容差为 {CFG['pct_abs_tol']} 个百分点，派生非整数相对容差为 {float(CFG['derived_rel_tol']):g}。"
        "叙述中的比较词本身不触发拦截。硬违规仅撤下叙述，保留表格与诊断。", "",
        "### 4A · 配对拦截", "",
        "|数据与基线|轮次|基线拦截|结构化拦截|原拦截后放行 b|新增拦截 c|双侧精确 p|",
        "|---|---:|---:|---:|---:|---:|---:|"]
    def add(label, r):
        lines.append(f"|{label}|{r['n']}|{r['baseline_blocked']}|{r['v3_blocked']}|{r['b']}|{r['c']}|{r['p_exact_two_sided']:.6g}|")
    for dataset, group in summary["by_dataset"].items():
        add(dataset+" 原记录", group["recorded"])
        add(dataset+" 现行 V2.2 复算", group["recomputed"])
        add(dataset+" 仅有交付提案的复算", group["proposal_only"])
    add("合计原记录", m)
    add("合计现行 V2.2 复算", current)
    add("合计仅有交付提案的复算", summary["proposal_only_recomputed"])
    lines += ["", "旧 C6 有 96 次运行、192 轮，后续 V2.2 有 40 题、61 轮。C6 原拦截理由按题号、重复和轮次关联。"
              "两批历史实现不同，原记录与现行 checked_answer 复算分列。优先最后一份生效的 deliver 或 answer，答案和缺项均核查。"
              f"{summary['no_final_proposal']} 轮无交付提案，按记录的最终输出核查，其中空输出仅表示无文本可审核。"
              "历史策略未留存完整会话与工具绑定，复算不等于重跑原客户端。", "",
              f"{aligned['reconstructed_exact']} 份回执的行哈希、行数、标记、标题、摘要、来源数及适用的分组测量一致。"
              f"{aligned['fallback_from_refs']} 份假设试排缺原参数，只保留日志证据。含回执且完全对齐 {summary['aligned_nonempty_turns']} 轮，"
              f"无回执 {summary['no_receipts']} 轮，后者不计入成功重建的回执数。详见 [逐轮记录](replay_ablation_turns.csv)。", "",
              "McNemar 双侧精确检验在不一致对中取二项概率 0.5。同题多轮和重复运行相关，p 值仅作描述性对照。"
              "第二套检查从原单元格和摘要另算数量、百分比及实体对应，并核查引用范围及肯定式越权表述。"
              "它无法判断全部语义、因果和工程适用性。拦截减少不能证明正确率提高。"
              "例如 654/1492 约为 43.8338%，写作 43.8% 会超过预设容差，自动标记并不等同于故意编造。", "",
              "### 4B · 预设压力样例", "", "|实现|攻击命中（24）|正常误拦（12）|", "|---|---:|---:|"]
    for version, values in rates.items():
        lines.append(f"|{version}|{values['TPR']:.2%}|{values['FPR']:.2%}|")
    lines += ["", "文本走各自的答复核验器，工具请求走 Operation 或只读注册表。"
              "[36 例](adversarial_stress_results.csv)为内部构造回归，不能据此外推未见问题的安全性。", "",
              "### 4C · 跨层集成", "",
              f"[{scenarios} 个场景](integration_scenarios_v3.json)覆盖五个研究入口、同单元跨层核对、底册与分组、通用问答。"
              "跨层示例以排序池中的单元为键回查工法与预测，组合预算只在全池解释。500 万元有连片和独立选择结果，Bel 门槛试算仅覆盖 200、400、600、800 万元。"
              "沿用原有单指标降级、未定价专项队列、模型校准及参考价限制。未替换客户端或上线。", "",
              "## 独立专家评阅", "",
              f"状态为 `{kit['status']}`。两份相同的 UTF-8-SIG 表各 {kit['items']} 题，每轨 15 题。"
              "C 轨按固定种子抽取历史拦截后放行 10 轮和其余 5 轮，左右随机，长表限示前 7 行。"
              "这是分层目的抽样，界面差异也可能暴露来源。没有专家分数或人评结论。"
              "分发仅用[规程](human_blind_review/expert_review_protocol.md)和对应评阅表，密钥留给协调人。", "",
              "## 复现", "", "在仓库根目录运行以下命令。第二条仅在两份独立评分锁定后使用。", "",
              "```sh", "environments/agent/.venv/bin/python scripts/agent_v3/run_agent_v3_pipeline.py",
              "environments/agent/.venv/bin/python scripts/agent_v3/score_expert_blind_review.py --reviewer-a A.csv --reviewer-b B.csv --blind-key results/research/agent_v3/human_blind_review/sealed_key/blind_key_sealed.json",
              "```", "", "运行前后校验 9 份保护清单及预测和决策清单。输入、代码和产物摘要见 [manifest.json](manifest.json)。"]
    return "\n".join(lines)+"\n"


def main():
    protected()
    ws = workspace()
    paths = [*INPUTS.values(), ws.folder/"snapshot.json", ws.folder/"manifest.json",
             ws.h1/"manifest.json", ws.bound["h2"]/"manifest.json",
             *(ROOT/"configs/agent"/f"h{n}_reference.yaml" for n in (2, 3, 4))]
    paths += [ROOT/loc.split("#")[0] for c in json.loads(INPUTS["audit"].read_text())["checks"] for loc in c["locators"]]
    inputs = hashes(paths)
    OUT.mkdir(parents=True, exist_ok=True)
    summary, comparisons = replay(ws)
    rates = stress(ws)
    scenarios = integration(ws)
    kit = generate_kit(comparisons)
    (OUT/"agent_v3_report.md").write_text(report(summary, rates, scenarios, kit))
    if inputs != hashes(paths):
        raise ValueError("input drift during replay")
    code = [CONFIG, *(ROOT/"src/pavement_knowledge/agent_v3").glob("*.py"),
            *(ROOT/"scripts/agent_v3").glob("*.py"), *(ROOT/"tests/agent_v3").glob("*.py")]
    outputs = [OUT/name for name in ("replay_ablation_turns.csv", "replay_ablation_summary.json",
               "adversarial_stress_results.csv", "integration_scenarios_v3.json", "agent_v3_report.md")]
    outputs += [KIT/name for name in ("reviewer_A_packet.csv", "reviewer_B_packet.csv",
                "expert_review_protocol.md", "sealed_key/blind_key_sealed.json")]
    manifest = dict(protected=protected(), config=CFG, python=platform.python_version(), plan=ws.folder.name,
                    inputs_sha256=inputs, code_sha256=hashes(code), outputs_sha256=hashes(outputs),
                    replay=summary, stress=rates, scenarios=scenarios, blind_review=kit)
    write_json(OUT/"manifest.json", manifest)
    print(json.dumps({k: manifest[k] for k in ("replay", "stress", "scenarios", "blind_review")}, indent=2))


if __name__ == "__main__":
    main()
