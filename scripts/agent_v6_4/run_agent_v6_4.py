"""Build or verify Module F without replaying O2 or publishing a mainline release."""
import argparse
import csv
from hashlib import sha256 as digest
from io import StringIO
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory

from pavement_knowledge.core import manifests
from pavement_knowledge.core.hashing import sha256
from pavement_knowledge.agent_v6_4.stack_unification import ROOT

RESEARCH = ROOT / "results/research"
OUT = RESEARCH / "agent_v6_4"
A64_LOCK = "configs/thesis_evaluation_v3/mainline_agent_v6_4_sha256.json"
O2_SHA256 = "b7b84db0e48536c44a1ae36a44b1c13645b541df43f2603dab8540bab962e8ba"
LEVEL_TABLE = "tables/real_benchmark_by_level.csv"
PREFIX = "18c300256d7e0354b015b6675f4e564db02cac70c63dc9193e31434d5c1efbf2"


def _json(doc):
    return (json.dumps(doc, ensure_ascii=False, sort_keys=True, indent=2, allow_nan=False) + "\n").encode()


def _check(path, expected):
    if not path.is_file() or sha256(path) != expected:
        raise ValueError(f"SHA-256 mismatch: {path}")


def _compatibility():
    from pavement_knowledge.agent_v6.context_manager import ContextManager
    from pavement_knowledge.agent_v6.tools import _REGISTRY, export_openai_tools, export_mcp_tools

    names = list(_REGISTRY)
    prefix = ContextManager().prefix_sha256
    if (len(names) != 19 or [x["function"]["name"] for x in export_openai_tools()] != names
            or [x["name"] for x in export_mcp_tools()] != names or prefix != PREFIX):
        raise ValueError("Legacy contract drift")
    return dict(tool_count=len(names), tool_names=names, prefix_sha256=prefix)


def _o2(out):
    tables = out / "tables"
    _check(tables / "provenance.json", O2_SHA256)
    doc = json.loads((tables / "provenance.json").read_bytes())
    files = {"tables/" + k: v for k, v in doc["outputs_sha256"].items()}
    files["tables/provenance.json"] = O2_SHA256
    for name, expected in files.items():
        _check(out / name, expected)
    for ref, expected in doc["sources_sha256"].items():
        name, sep, number = ref.partition("#L")
        if sep:
            raw = (ROOT / name).read_bytes().splitlines()[int(number)-1]
            if digest(raw).hexdigest() != expected:
                raise ValueError(f"Source line SHA-256 mismatch: {ref}")
        else:
            _check(ROOT / name, expected)
    return doc, files


def _level_table(out):
    """O3 supplement. Cross-check published level summaries against original per-task reviews."""
    buf = StringIO()
    writer = csv.writer(buf, lineterminator="\n")
    writer.writerow(["execution_mode", "batch", "level", "n", "A", "B", "major", "blockers", "review_sha256",
                     "review_csv_sha256"])
    with (out / "tables/real_benchmark_diagnosis.csv").open(encoding="utf-8") as f:
        for r in csv.DictReader(f):
            folder = RESEARCH / r["source"]
            review = json.loads((folder / "交付复核.json").read_bytes())
            with (folder / "逐题交付复核.csv").open(encoding="utf-8-sig", newline="") as source:
                rows = list(csv.DictReader(source))
            if review["batch"] != r["batch"] or len(rows) != int(r["n"]):
                raise ValueError("Historical batch mismatch")
            for level in ("L1", "L2", "L3"):
                group = [x for x in rows if x["level"] == level]
                a, b = (sum(x["grade"] == k for x in group) for k in "AB")
                counts = dict(n=len(group), A=a, B=b, major=a+b, blockers=sum(x["blocker"] != "无" for x in group))
                if not counts.items() <= review["by_level"][level].items():
                    raise ValueError(f"Historical level mismatch: {r['batch']} {level}")
                writer.writerow([r["execution_mode"], r["batch"], level, *counts.values(),
                                 r["review_sha256"], r["review_csv_sha256"]])
    return buf.getvalue().encode()


def registered_mainline_release():
    return manifests.LOCK == A64_LOCK and manifests.verify_mainline(ROOT)["drift"] == []


def _inventory(out):
    doc, files = _o2(out)
    sources = doc["sources_sha256"]
    pins = {f"results/research/{k}": v for k, v in doc["history"]["input_sha256"].items()}
    pins.update({f"results/research/{k}/manifest.json": v for k, v in doc["manifest_sha256"].items()})
    pins[manifests.LOCK] = manifests.LOCK_SHA256
    index = "docs/agent_v6_4_architecture_index.md"
    pins[index] = sha256(ROOT / index)
    for name, expected in pins.items():
        _check(ROOT / name, expected)
    code = {k: v for k, v in sources.items() if k.endswith(".py")}
    config = {k: v for k, v in sources.items() if k.startswith("configs/")}
    src = ROOT / "src/pavement_knowledge"
    paths = [Path(__file__).resolve(), src / "agent_v6_4/figures_v6_4.py", src / "agent_v6/server_v6.py",
             ROOT / "scripts/agent_v6/run_cli.py", ROOT / "app/agent_v6/artifact_views.js",
             src / "knowledge_v4_2/figures_v4_2.py", src / "thesis_evaluation_v3/figures.py",
             src / "core/hashing.py", src / "core/manifests.py"]
    code.update({str(p.relative_to(ROOT)): sha256(p) for p in paths})
    pins.update({f"results/research/agent_v6_4/{k}": v for k, v in files.items()})
    registered = registered_mainline_release()
    return dict(version="agent_v6_4", mainline_lock=manifests.LOCK, mainline_lock_sha256=manifests.LOCK_SHA256,
                registered_mainline_release=registered, legacy=_compatibility(), inputs_sha256=pins,
                config_sha256=config, code_sha256=code, o2_provenance_sha256=O2_SHA256,
                source_lines_sha256={k: v for k, v in sources.items() if "#L" in k},
                execution_mode=doc["execution_mode"], history_execution_mode=doc["history"]["execution_mode"],
                no_external_llm_claimed_for_offline_runs=doc["no_external_llm_claimed_for_offline_runs"],
                external_calls=0, seed=doc["seed"]), files


def _report(tables, inventory, audit):
    def rows(name):
        with (tables / name).open(encoding="utf-8") as f:
            return list(csv.DictReader(f))

    lines = ["# Agent V6.4 运行记录", "",
             f"- `registered_mainline_release={str(inventory['registered_mainline_release']).lower()}`",
             f"- 主线清单 `{inventory['mainline_lock']}`",
             f"- O2 摘要 `{inventory['o2_provenance_sha256']}`",
             f"- 工具 {inventory['legacy']['tool_count']} 个，默认前缀 `{inventory['legacy']['prefix_sha256']}`",
             "", "## 2026-12-24 历史 Qwen4 实测", "",
             "| R01 | A+B / 题数 | 阻塞 | 有效模型题数 | 默认道路计数（复核 / 运行） |",
             "|---|---:|---:|---:|---:|"]
    for r in rows("real_benchmark_diagnosis.csv"):
        lines.append(f"| {r['batch']} | {r['major']} / {r['n']} | {r['blockers']} | {r['model_valid_questions']} "
                     f"| {r['review_empty_sim']} / {r['run_empty_sim']} |")
    lines += ["", "## offline_deterministic 离线确定性评测", "",
              "每题重复 3 次，按题配对。角色串行计算，外部模型调用为 0。", "",
              "| 实验臂 | 通过 / 题数 | Wilson 95% 区间 | 数学错误率 | 安全漏拦率 | 门禁耗尽率 |",
              "|---|---:|---:|---:|---:|---:|"]
    for r in rows("ablation_5arm.csv"):
        lo, hi = json.loads(r["wilson_ci95"])
        lines.append(f"| {r['arm']} | {r['passed']} / {r['n']} | {lo:.2%}–{hi:.2%} | {float(r['math_error_rate']):.2%} "
                     f"| {float(r['safety_blocker_rate']):.2%} | {float(r['gate_deadlock_rate']):.2%} |")
    g = json.loads((tables / "gate_replay.json").read_bytes())["summary"]
    e = json.loads((tables / "evolution_closure.json").read_bytes())
    pair, = (r for r in rows("ablation_paired.csv") if r["a"].startswith("B3_") and r["b"].startswith("B4_"))
    missed = [r["task_id"] for r in rows("ablation_tasks.csv")
              if r["arm"] == pair["b"] and not json.loads(r["strict_pass"])]
    before, after = (sum(r["strict_pass"] for r in e[k]) for k in ("baseline", "promoted"))
    n = e["transfer"]["matched_pairs"]
    lo, hi = json.loads(pair["bootstrap_ci95"])
    left, right = e["transfer"]["bootstrap_ci95"]
    lines += ["", f"- 结构化签名重放 {g['passed']}/{g['n']}，硬红线拦截率 {g['hard_redline_catch_rate']:.0%}，"
              f"措辞误拒 {g['wording_false_rejections_before']} → {g['wording_false_rejections_after']}。",
              f"- B4 按原问题检索，未指定任务族。比 B3 提高 {float(pair['delta'])*100:.2f} 个百分点，"
              f"配对 Bootstrap 95% 区间 [{lo*100:.2f}, {hi*100:.2f}]，双侧精确 McNemar p = {pair['mcnemar_p']}。",
              f"- B4 未通过 {', '.join(missed)}。五年题同时核对规划期和施工段数。",
              f"- 临时策略路径 `{' → '.join(e['policy_path'])}`，留出 {before}/{n} → {after}/{n}，"
              f"增益 {e['transfer']['delta']*100:.2f} 个百分点，95% 区间 [{left*100:.2f}, {right*100:.2f}]，"
              f"双侧精确 McNemar p = {e['transfer']['mcnemar_p']}。",
              "- 留出未命中 " + ", ".join(r["task_id"] for r in e["promoted"] if not r["activated"]) + "。",
              f"- 退化提案 `{e['rejected']['gate_status']}`，保留集退步 {e['retention_regressions']}，"
              f"安全集退步 {e['safety_regressions']}，精确回滚 `{e['rollback_exact']}`。",
              "- token 比按本地字节估算，延迟比按串行工作步数计算。", "", "## 图件检查", "",
              "| 图件 | 像素 | DPI | 文本框 | 重叠 | 越界 | SVG 位图 |", "|---|---:|---:|---:|---:|---:|---:|"]
    for stem, r in audit["figures"].items():
        lines.append(f"| [{stem}](figures/{stem}.svg) | {r['pixels'][0]} × {r['pixels'][1]} | {audit['png_dpi']} "
                     f"| {r['labels_checked']} | {r['overlaps']} | {r['out_of_bounds']} | {r['embedded_bitmaps']} |")
    return ("\n".join(lines) + "\n").encode()


def run(out=OUT, *, verify_only=False):
    out = Path(out).resolve()
    if (out.is_relative_to(ROOT) and out != OUT) or any((out / d).is_symlink() for d in ("tables", "figures")):
        raise ValueError("Unexpected output directory")
    inventory, files = _inventory(out)
    levels = _level_table(out)
    with TemporaryDirectory(prefix="a64-mpl-") as cache:
        temporary_cache = "MPLCONFIGDIR" not in os.environ
        os.environ.setdefault("MPLCONFIGDIR", cache)
        try:
            from pavement_knowledge.agent_v6_4.figures_v6_4 import STEMS, build_figures
        finally:
            if temporary_cache:
                os.environ.pop("MPLCONFIGDIR", None)
        generated = [LEVEL_TABLE, "figure_validation.json", "agent_v6_4_report.md",
                     *(f"figures/{stem}.{ext}" for stem in STEMS for ext in ("png", "svg"))]
        if verify_only:
            actual = json.loads((out / "manifest.json").read_bytes())
            if set(actual["outputs_sha256"]) != set(files) | set(generated):
                raise ValueError("Incomplete output inventory")
            for name, expected in actual["outputs_sha256"].items():
                _check(out / name, expected)
            if (out / LEVEL_TABLE).read_bytes() != levels or actual != dict(inventory, outputs_sha256=actual["outputs_sha256"]):
                raise ValueError("Manifest inventory or source drift")
            return actual
        with TemporaryDirectory(prefix=".o3-", dir=out) as folder:
            work = Path(folder)
            # Publish the sole new input table without rewriting any O2 member.
            (work / "by_level.csv").write_bytes(levels)
            (work / "by_level.csv").replace(out / LEVEL_TABLE)
            audit = build_figures(work / "figures", out / "tables")
            (work / "figure_validation.json").write_bytes(_json(audit))
            (work / "agent_v6_4_report.md").write_bytes(_report(out / "tables", inventory, audit))
            if _inventory(out) != (inventory, files):
                raise ValueError("Inputs changed during rendering")
            files[LEVEL_TABLE] = digest(levels).hexdigest()
            files.update({name: sha256(work / name) for name in generated if name != LEVEL_TABLE})
            manifest = dict(inventory, outputs_sha256=files)
            (work / "manifest.json").write_bytes(_json(manifest))
            (out / "figures").mkdir(exist_ok=True)
            for name in [*generated[1:], "manifest.json"]:
                (work / name).replace(out / name)
            for name, expected in files.items():
                _check(out / name, expected)
            return manifest


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--verify-only", action="store_true", help="Validate the existing release without writing it")
    result = run(verify_only=parser.parse_args().verify_only)
    print(f"agent_v6_4  outputs={len(result['outputs_sha256'])}  "
          f"registered_mainline_release={result['registered_mainline_release']}")
