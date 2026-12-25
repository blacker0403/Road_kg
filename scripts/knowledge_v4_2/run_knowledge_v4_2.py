"""Build the isolated K4.2 tables, figures, blank review kit and scoped SHA-256 manifest."""
import argparse
import json
import os
from pathlib import Path
from shutil import copyfile
from tempfile import TemporaryDirectory

from pavement_knowledge.core.hashing import sha256
from pavement_knowledge.core.io import ROOT, read_jsonl, write_csv, write_json
from pavement_knowledge.core.manifests import LOCK, mainline_lock
from pavement_knowledge.core.rules_eval import POOL_PATH
from pavement_knowledge.knowledge_v4_2 import CONFIG, KNOWLEDGE_KIND
from pavement_knowledge.knowledge_v4_2 import blind_review_v4_2 as blind
from pavement_knowledge.knowledge_v4_2 import empirical_profile, normative_corpus, pcst_ablation
from pavement_knowledge.knowledge_v4_2.empirical_voi import EmpiricalBayesPssiPrior, run_exp_k2_plus
from pavement_knowledge.knowledge_v4_2.holistic_view import load_holistic_view
from pavement_knowledge.knowledge_v4_2.mechanism_screening import (
    MechanismScreening, run_exp_k1_plus, verify_evidential_axioms,
)

OUT = ROOT / "results/research/knowledge_v4_2"
PRIOR = OUT.parent / "knowledge_v4_1"
K3A, K3B = pcst_ablation.STEM, "exp_k3b_corpus_retrieval"
QUERIES = CONFIG.with_name("corpus_completeness_queries.json")
INDEX = ROOT / "docs/knowledge_v4_2_architecture_index.md"
SEED = 42
# The R1 audit is deterministic. Exp-K3b timings are bound to its own CSV and current inputs.
INDEX_CODE = ROOT / "src/pavement_knowledge/agent_v6/knowledge_index.py"
RETRIEVAL_CODE = ROOT / "src/pavement_knowledge/knowledge_v4_2/corpus_retrieval_eval.py"
PINS = {
    normative_corpus.AUDIT: "ae9aca69fe77939d7c7943bfbc35854cba34b720334286cc2a5bb1a74cc45f7c",
    OUT / f"{K3A}.json": "ccab31a99cfeacdbd00007a1c07373fe7f636b4b5549ae368a99da3689b4bc8e",
    ROOT / empirical_profile.INVENTORY: "d1570fbce5d8ecd542c36e5de2782531d967c5f6826adb3a65507b5fb59b3806",
    INDEX_CODE: "5fc30a50468d0a7c0a3e884ce8180c84a155e81efe427a078bd7c7bf57e41b1b",
}


def _read(path):
    return json.loads(path.read_text(encoding="utf-8"))


def _check(pins):
    changed = [str(p.relative_to(ROOT)) for p, expected in pins.items()
               if not p.is_file() or p.is_symlink() or sha256(p) != expected]
    if changed:
        raise ValueError(f"Upstream drift: {changed}")


def _hashes(paths):
    return {str(p.relative_to(ROOT)): sha256(p) for p in sorted(set(paths))}


def _upstream():
    """Check only consumed inputs against their owning seals, independent of the legacy review kit."""
    lock = mainline_lock(ROOT)
    manifest = PRIOR / "manifest.json"
    _check({manifest: lock["artifacts"][str(manifest.relative_to(ROOT))]})
    prior = _read(manifest)
    pins = {PRIOR / k: v for k, v in prior["outputs_sha256"].items()}
    pins.update({ROOT / k: v for k, v in prior["inputs_sha256"].items()
                 if k.startswith(("databases/pavement_knowledge.duckdb", "data/standard/", "ontology/",
                                  "data/operational_inputs/h2/"))})
    common = ("src/pavement_knowledge/knowledge_v4_1/", "configs/knowledge_v4_1/",
              "data/operational_inputs/h2/", "data/operational_inputs/normative_snapshot_v3/clauses_v3.jsonl",
              "data/operational_inputs/pcst_candidate_pools.json.gz", "src/pavement_knowledge/core/",
              "src/pavement_knowledge/thesis_evaluation_v3/figures.py",
              "src/pavement_knowledge/thesis_evaluation_v3/blind_analysis.py",
              "src/pavement_knowledge/research_v3_ui/audit.py")
    pins.update({ROOT / k: v for k, v in lock["active"].items() if k.startswith(common)})
    _check(pins | PINS)
    audit = _read(normative_corpus.AUDIT)
    corpus = normative_corpus.CORPUS
    live = normative_corpus.audit_corpus(read_jsonl(corpus))
    if (live | {"sha256": sha256(corpus)}) != audit:
        raise ValueError("Corpus audit receipt differs from live anchors")
    k3a = _read(OUT / f"{K3A}.json")
    _check({POOL_PATH: k3a["pool_sha256"], OUT / f"{K3A}.csv": k3a["csv_sha256"]})
    paths = {ROOT / LOCK, manifest, corpus, OUT / f"{K3A}.csv", *pins, *PINS,
             *(ROOT / k for k in audit["inputs_sha256"]), *(ROOT / k for k in empirical_profile.INPUTS),
             *CONFIG.parent.glob("*.*"), ROOT / "pyproject.toml", ROOT / "uv.lock"}
    code = {p for p in paths if p.suffix == ".py"} | {ROOT / "src/pavement_knowledge/core/manifests.py"}
    for directory in ("src/pavement_knowledge", "scripts", "tests"):
        code.update((ROOT / directory / "knowledge_v4_2").glob("*.py"))
    return paths - code, code, audit, k3a


def _retrieval(skip_mps, stage, audit):
    name = f"{K3B}.json"
    if skip_mps:
        receipt = OUT / name
        # A new standalone MPS release precedes the pipeline manifest. Keep the
        # prior output pin when replaying a receipt for the same code and corpus.
        if (OUT / "manifest.json").is_file():
            prior = _read(OUT / "manifest.json")
            if (prior["corpus_sha256"] == audit["sha256"] and
                    prior["code_sha256"].get(str(RETRIEVAL_CODE.relative_to(ROOT))) == sha256(RETRIEVAL_CODE)):
                _check({receipt: prior["outputs_sha256"][name]})
        k3b = _read(receipt)
        _check({OUT / f"{K3B}.csv": k3b["csv_sha256"]})
        copyfile(receipt, stage / name)
    else:
        from pavement_knowledge.knowledge_v4_2.corpus_retrieval_eval import write_results
        k3b = write_results(stage)
    corpora = k3b["corpora"]
    if (not k3b["mps_available"] or k3b["quarantine_leakage_count"] or k3b["queries_sha256"] != sha256(QUERIES)
            or k3b.get("index_code_sha256") != sha256(INDEX_CODE)
            or k3b.get("runner_sha256") != sha256(RETRIEVAL_CODE)
            or (k3b["queries"], k3b["quarantine_probes"]) != (24, 4)
            or (k3b["encoder"]["model"], k3b["reranker"]["model"]) != ("bge-m3", "bge-reranker-v2-m3")
            or (corpora["v4_1"]["corpus_size"], corpora["v4_2_approved"]["corpus_size"],
                corpora["v4_2"]["corpus_size"]) != (2468, 2816, 3091)
            or corpora["v4_1"].get("include_verbatim_verified_pending") is not False
            or corpora["v4_2_approved"].get("include_verbatim_verified_pending") is not False
            or corpora["v4_2"].get("include_verbatim_verified_pending") is not True
            or corpora["v4_2_approved"]["approved"] != audit["approved"]
            or corpora["v4_2_approved"]["pending_searchable"] != 0
            or corpora["v4_2"]["approved"] != audit["approved"]
            or corpora["v4_2"]["pending_searchable"] != audit["by_retrieval_tier"][normative_corpus.PENDING]
            or any((r["device"], r["dtype"], r["fallbacks"]) != ("mps", "torch.float16", 0)
                   for r in (k3b["encoder"], k3b["reranker"]))
            or corpora["v4_1"]["corpus_sha256"] != audit["inputs_sha256"][str(normative_corpus.LEGACY)]
            or corpora["v4_2_approved"]["corpus_sha256"] != audit["sha256"]
            or corpora["v4_2"]["corpus_sha256"] != audit["sha256"]
            or len({corpora[k]["cache_key_sha256"] for k in ("v4_1", "v4_2_approved", "v4_2")}) != 3):
        raise ValueError("Exp-K3b receipt incompatible with the current benchmark")
    return k3b


def _csv(path, rows):
    fields = dict.fromkeys(k for row in rows for k in row)
    write_csv(path, [fields | {k: list(v) if isinstance(v, tuple) else v for k, v in r.items()} for r in rows])


def _experiments(stage, units, engine, prior):
    k1 = run_exp_k1_plus(units, engine)
    k1["axioms"] = verify_evidential_axioms(units, engine, seed=SEED)
    if not k1["axioms"]["passed"]:
        raise ValueError(k1["axioms"]["violations"])
    for name in ("preventive", "rehab"):
        _csv(stage / f"exp_k1_plus_{name}.csv", k1.pop(name))
    _csv(stage / "exp_k1_plus_sensitivity.csv", k1["sensitivity"])
    write_json(stage / "exp_k1_plus.json", k1)
    k2 = run_exp_k2_plus(units, engine, prior=prior)
    k2["calibration"] = prior.evaluate_2025()
    for name in ("frontier", "rho_sensitivity", "optional_packages", "budget_shift", "orders"):
        _csv(stage / f"exp_k2_plus_{name}.csv", k2[name])
    del k2["orders"]
    write_json(stage / "exp_k2_plus.json", k2)
    return k1, k2


def _report(profile, k1, k2, k3a, k3b, kit, audit):
    lines = ["# Knowledge v4.2 · 技术数表", ""]

    def table(head, rows):
        lines.extend(["| " + " | ".join(head) + " |", "|" + "---|" * len(head)])
        for row in rows:
            cells = ("—" if v is None else f"{v:.6f}" if isinstance(v, float) else str(v) for v in row)
            lines.append("| " + " | ".join(cells) + " |")
        lines.append("")

    p11, p13 = (profile["archive"][k] for k in ("P11", "P13"))
    table(["样本", "病害记录", "修补记录", "修补占比", "PCI 修补口径 − 标准口径均差", "正差单元"],
          [(k, d["distress_records"], d["patch_records"], d["patch_share"], d["patch_gap_mean"],
            d["positive_gap_units"]) for k, d in profile["patch"].items()])
    table(["冲突类型", "记录数"], sorted(profile["conflicts"].items()))
    table(["2019 / 2021 工法路况项 · 2026 网级回溯", "满足", "不满足", "缺测", "冲突"],
          [(k, d["yes"], d["no"], d["unknown"], d["conflict"]) for k, d in sorted(profile["spec"].items())])
    table(["路线", "交通年", "自然车次/日·方向均值", "累计 ESAL/设计·低", "中", "高", "情景类别区间"],
          [(r["route_name"], r["traffic_year"], r["natural_traffic_veh_per_day"],
            *(r[f"service_load_ratio_{s}"] for s in ("lo", "mid", "hi")), "–".join(r["traffic_load_class_interval"]))
           for r in profile["esal"]])
    table(["P11 · 测试题", "方法", "Micro F1", "五态 Macro F1", "FP", "FN"],
          [(p11["test_queries"], m, p11[m]["micro_f1"], p11[m]["state_macro_f1"],
            p11[m]["accepted_fp"], p11[m]["accepted_fn"]) for m in ("E1-2", "E1-4", "E1-5")])
    table(["P13 · E3-5 代理标签", "测试题", "有效正例题", "nDCG@10", "工程组 R@10", "严格历史返回"],
          [(k, p13[k]["queries"], p13[k]["valid_positive_queries"], p13[k]["ndcg_10"],
            p13[k]["group_recall_10"], p13["strict_as_of_returned_count"])
           for k in ("unit_subcase", "parent_corridor_case")])
    table(["K1+", "单元", "工法对", "L2 待核项变化"],
          [(k, s["units"], s["pairs"], s.get("changed_missing")) for k, s in k1["summary"].items()])
    table(["K1+", "核验项", "触发工法对", "非否决且仍待核工法对"],
          [(k, field, count, s["active_pending_pairs"][field]) for k, s in k1["summary"].items()
           for field, count in s["triggered_pairs"].items() if field != "has_non_patch_distress"])
    table(["K1+ 预处理", "触发工法对"],
          [("JTG 5421-2018 §5.5.3", k1["summary"]["preventive"]["triggered_pairs"]["has_non_patch_distress"])])
    table(["公理", "检查", "违规"], [(k, k1["axioms"]["checks"][k], v) for k, v in k1["axioms"]["violations"].items()])
    names = ("v4.1_uniform_p05", "constant_global_rate", "v4.2_empirical_bayes_physical",
             "cost_aware_greedy", "single_field_greedy")
    utility = {(r["budget_yuan"], r["method"]): r["primary_objective"] for r in k2["frontier"]}
    table(["K2+ · 预算/元 · EB 同尺度效用", "均匀先验", "全局常数", "EB + 物理", "成本贪心", "单字段贪心"],
          [(b, *(utility[b, m] for m in names)) for b in sorted({b for b, _ in utility})])
    cal = k2["calibration"]
    table(["PSSI ≥", "方法", "2025 留出", "Brier", "Log-loss", "ECE"],
          [(t, m, cal["heldout_rows"], d[m]["brier"], d[m]["log_loss"], d[m]["ece"])
           for t, d in cal["thresholds"].items() for m in ("naive_p05", "constant_global_rate", "beta_only", "empirical_bayes")])
    table(["K3a", "题数", "必需组", *pcst_ablation.METHODS],
          [(s, r["questions"], r["required_count"], *(r["methods"][m]["hits"] for m in pcst_ablation.METHODS))
           for s, r in k3a["splits"].items()])
    table(["K3b", "模式", "语料数", "R@1", "R@3", "R@5", "R@10", "MRR@10", "nDCG@3", "泄漏"],
          [(v, m, k3b["corpora"][v]["corpus_size"], *(d[f"recall_at_{k}"] for k in (1, 3, 5, 10)),
            d["mrr_at_10"], d["ndcg_at_3"], d["quarantine_leakage_count"])
           for v in ("v4_1", "v4_2_approved", "v4_2") for m, d in k3b["metrics"][v].items()])
    table(["检索层级", "条款数"], sorted(audit["by_retrieval_tier"].items()))
    table(["抽样种子", "已审核条款", "规则", "边", "扩展", "错配", "盲评对", "空白格", "评分格"],
          [(SEED, *(audit[k] for k in ("approved", "rules", "edges", "anchors", "mismatches")),
            kit["pairs"], kit["blank_score_cells"], kit["score_cells"])])
    return "\n".join(lines)


def run(*, skip_mps):
    OUT.mkdir(parents=True, exist_ok=True)
    if OUT.resolve() != OUT or blind.PACK.is_symlink() or (OUT / "figures").is_symlink():
        raise ValueError("The isolated output directories must be local")
    if not normative_corpus.CORPUS.exists() and not normative_corpus.AUDIT.exists():
        normative_corpus.build_normative_corpus()
    if not any((OUT / f"{K3A}.{ext}").exists() for ext in ("json", "csv")):
        pcst_ablation.write_results()
    inputs, code, audit, k3a = _upstream()
    reused = [normative_corpus.AUDIT, OUT / f"{K3A}.csv", OUT / f"{K3A}.json"]
    if skip_mps:
        reused.extend([OUT / f"{K3B}.csv", OUT / f"{K3B}.json"])
    inputs.update(reused)
    inputs_sha, code_sha, index_sha = _hashes(inputs), _hashes(code), _hashes([INDEX])
    if len(INDEX.read_text(encoding="utf-8").splitlines()) > 120:
        raise ValueError("Architecture index exceeds 120 lines")
    with TemporaryDirectory(dir=OUT, prefix=".build-") as tmp:
        stage = Path(tmp)
        copyfile(OUT / f"{K3A}.json", stage / f"{K3A}.json")
        k3b = _retrieval(skip_mps, stage, audit)
        print("Verified upstream releases, normative corpus and K3 receipts", flush=True)
        units = load_holistic_view()
        profile = empirical_profile.write_profiles(units, stage)
        write_json(stage / "empirical_profile_summary.json", {k: v for k, v in profile.items() if k != "archive"})
        engine, prior = MechanismScreening(), EmpiricalBayesPssiPrior().fit()
        print(f"Profiling complete. K1+ and K2+ on {len(units)} units", flush=True)
        k1, k2 = _experiments(stage, units, engine, prior)
        os.environ.setdefault("MPLCONFIGDIR", str(stage / ".mpl"))
        from pavement_knowledge.knowledge_v4_2.figures_v4_2 import write_figures
        figures = write_figures(stage)
        pack = blind.active_pack()
        kit = blind.generate_blind_pack(units, pack, engine=engine, prior=prior, sample_seed=SEED)
        if kit["blank_score_cells"] != kit["score_cells"] or kit["pairs"] != 36:
            raise ValueError("Invalid blank workbook")
        (stage / "knowledge_v4_2_report.md").write_text(_report(profile, k1, k2, k3a, k3b, kit, audit),
                                                       encoding="utf-8")
        _check({ROOT / k: v for k, v in (inputs_sha | code_sha | index_sha).items()})
        staged = [*stage.glob("*.*"), *(stage / "figures").glob("*.*")]
        outputs = {p.name: sha256(p) for p in reused}
        for source in staged:
            if not source.is_file() or source.name in outputs:
                continue
            name = str(source.relative_to(stage))
            target = OUT / name
            target.parent.mkdir(parents=True, exist_ok=True)
            source.replace(target)
            outputs[name] = sha256(target)
        for name in (*blind.PUBLIC, blind.REGISTRATION):
            outputs[f"{pack.name}/{name}"] = sha256(pack / name)
        # The generation receipt commits to the secret bytes without reopening the coordinator file.
        outputs[f"{pack.name}/{blind.KEY}"] = kit["sealed_key_sha256"]
        manifest = dict(transform_version="knowledge_v4_2", seed=SEED, skip_mps=skip_mps,
                        inputs_sha256=inputs_sha, code_sha256=code_sha, outputs_sha256=outputs,
                        architecture_index_sha256=index_sha, corpus_sha256=audit["sha256"],
                        reused=[p.name for p in reused], figures=figures, blind_pack=kit,
                        scenario_kind=KNOWLEDGE_KIND, cloud_calls=0, drift=[],
                        upstream_checks=dict(scope="consumed inputs, v4.1 release and verified Step 2 receipts",
                            mainline_lock=LOCK, v41_outputs=len(_read(PRIOR / "manifest.json")["outputs_sha256"]),
                            archive_files=len(profile["archive"]["files_sha256"]),
                            archive_mismatches=profile["archive"]["mismatches"], corpus_mismatches=audit["mismatches"],
                            registered_mainline_release=LOCK.endswith("mainline_knowledge_v4_2_sha256.json"),
                            before_after_sha256_match=True))
        write_json(stage / "manifest.json", manifest)
        (stage / "manifest.json").replace(OUT / "manifest.json")
    return manifest


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--skip-mps", action="store_true", help="Reuse the verified real Exp-K3b files")
    release = run(skip_mps=cli.parse_args().skip_mps)
    print(f"Verified {len(release['outputs_sha256'])} artifacts, {release['blind_pack']['blank_score_cells']} blank ratings")
