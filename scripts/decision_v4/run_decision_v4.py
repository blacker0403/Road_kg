"""Build the Decision v4 snapshot from verified D1/D2 results and the active mainline seal."""
import json
import os
from pathlib import Path
from shutil import copyfile
import subprocess
import sys
from tempfile import TemporaryDirectory
from time import perf_counter

import duckdb
import pandas as pd

from pavement_knowledge.core import manifests
from pavement_knowledge.core.hashing import sha256
from pavement_knowledge.decision_v4 import CONFIG, OUT, ROOT, SOURCE, load_config
from pavement_knowledge.decision_v4.dynamic_sectional_milp import (
    D2, LCCA_LIVE, LCCA_SOURCE, PINNED_SOURCES, materialize, verify_d1, verify_stage_file, write_json,
)
from pavement_knowledge.decision_v4.ledgers_v4 import TAGS, export_ledgers, reference_plans
from pavement_knowledge.decision_v4.selector_v4 import RELEASE, load_snapshot
from pavement_knowledge.decision_v4.upstream_v4_adapter import checked
from pavement_knowledge.prediction_v3_3.model_selector import ANNUAL, ROUTES

D4_LOCK = "configs/thesis_evaluation_v3/mainline_decision_v4_sha256.json"


def replay_d1(cfg):
    """The D1 writer inventories its entire package. Recreate its exact pre-D2 layout off-tree."""
    if OUT.exists() and any(OUT.iterdir()):
        raise ValueError("Refusing to replace existing D1 evidence")
    verify_stage_file(LCCA_SOURCE, "aea53e1358a618c46ac0afb3d69cd837bb1e84c56b264c294ce9bf24f288d0d5")
    with TemporaryDirectory() as temp:
        root = Path(temp)
        pkg = root/"src/pavement_knowledge"
        for path in ("configs/decision_v4", "tests/decision_v4", "src/pavement_knowledge/decision_v4",
                     "src/pavement_knowledge/decision_v3", "results/research/decision_v4"):
            (root/path).mkdir(parents=True)
        for name in ("data", "databases", "archive", "ontology"):
            (root/name).symlink_to(ROOT/name)
        for folder in ("configs", "results/research", "src/pavement_knowledge"):
            for src in (ROOT/folder).iterdir():
                target = root/folder/src.name
                if not target.exists():
                    target.symlink_to(src)
        for src in (SOURCE.parent/"decision_v3").glob("*.py"):
            copyfile(src, pkg/"decision_v3"/src.name)
        for name in ("__init__.py", "upstream_v4_adapter.py", "copula_smaa_v4.py", "lcca_v4.py"):
            src = PINNED_SOURCES/"lcca_v4.py.snapshot" if name == "lcca_v4.py" else SOURCE/name
            copyfile(src, pkg/"decision_v4"/name)
        for name in ("test_d4_upstream_and_smaa.py", "test_d4_lcca.py"):
            copyfile(ROOT/"tests/decision_v4"/name, root/"tests/decision_v4"/name)
        copyfile(CONFIG/"treatment_lcca_v4.yaml", root/"configs/decision_v4/treatment_lcca_v4.yaml")
        prefix = (CONFIG/"decision_v4.yaml").read_bytes().partition(b"\nd2:\n")[0]
        (root/"configs/decision_v4/decision_v4.yaml").write_bytes(prefix)
        subprocess.run([sys.executable, "-B", "-m", "pavement_knowledge.decision_v4.lcca_v4"], cwd=root,
                       env=os.environ | {"PYTHONPATH": ".:src", "PYTHONDONTWRITEBYTECODE": "1"}, check=True)
        stage = root/"results/research/decision_v4/d1"
        checked(stage/"provenance.json", cfg["d2"]["d1_provenance_sha256"])
        OUT.mkdir(parents=True, exist_ok=True)
        for src in stage.iterdir():
            copyfile(src, OUT/src.name)


def verify_d2(cfg, d1, *, replayed=False):
    release = RELEASE/"manifest.json"
    if not replayed and release.is_file():
        pinned = json.loads(release.read_text())["outputs_sha256"]["d2/provenance.json"]
        checked(D2/"provenance.json", pinned)
    doc = json.loads((D2/"provenance.json").read_text())
    dynamic = "src/pavement_knowledge/decision_v4/dynamic_sectional_milp.py"
    live = "7b4cc27a3d1518a78d861baa6f006494f33ad39a4db4688d09150d851a296fc8"
    checked(ROOT/dynamic, live)
    # A new D2 build inventories the live LCCA entrypoint. D1 always pins the original.
    inherited = d1["code_sha256"].copy()
    if doc["code_sha256"].get(LCCA_SOURCE) == LCCA_LIVE:
        inherited[LCCA_SOURCE] = LCCA_LIVE
    if (doc["version"] != "decision_v4/D2" or doc["settings"] != cfg["d2"]
            or doc["d1_provenance_sha256"] != sha256(OUT/"provenance.json")
            or doc["d1_outputs_sha256"] != d1["outputs_sha256"] or doc["d1_config_sha256"] != d1["config_sha256"]
            or doc["inputs_sha256"] != d1["inputs_sha256"] or not inherited.items() <= doc["code_sha256"].items()
            or set(doc["config_sha256"]) != set(d1["config_sha256"])
            or set(doc["outputs_sha256"]) != {p.name for p in D2.iterdir() if p.is_file() and p.name != "provenance.json"}):
        raise ValueError("D2 provenance mismatch")
    for key in ("code_sha256", "inputs_sha256", "config_sha256", "outputs_sha256"):
        for name, expected in doc[key].items():
            if key == "code_sha256" and name == dynamic and expected != live:
                checked(PINNED_SOURCES/"dynamic_sectional_milp.py.snapshot", expected)
            elif key == "outputs_sha256":
                checked(D2/name, expected)
            else:
                verify_stage_file(name, expected)
    return doc


def stages(cfg):
    if not OUT.exists() or not any(OUT.iterdir()):
        replay_d1(cfg)
    d1 = verify_d1(cfg)
    missing = not D2.exists() or not any(D2.iterdir())
    if missing:
        materialize()
    d2 = verify_d2(cfg, d1, replayed=missing)
    return d1, d2


def report(path, counts, audit, d2, annual_kpi, registered):
    tables = []

    def table(columns, rows):
        cells = [columns, ["---"]*len(columns), *rows]
        tables.append("\n".join("| "+" | ".join(map(str, r))+" |" for r in cells))

    table(["Decision v4", "值"], [("registered_mainline_release", str(registered).lower()),
          ("mainline_lock", manifests.LOCK), ("mainline_lock_sha256", manifests.LOCK_SHA256),
          ("normative_review_status", ROUTES[ANNUAL]["normative_review_status"]),
          *TAGS.items(), ("D1 SHA-256", sha256(OUT/"provenance.json")), ("D2 SHA-256", sha256(D2/"provenance.json"))])
    table(["工程复核表", "行数"], counts.items())
    table(["图件", "像素", "DPI", "文本框", "重叠", "越界", "内嵌位图"],
          [(k, " × ".join(map(str, v["pixels"])), audit["png_dpi"], v["labels_checked"], v["overlaps"],
            v["out_of_bounds"], v["embedded_bitmaps"]) for k, v in audit["figures"].items()])
    groups = json.loads((OUT/"smaa_v4_vs_v3.json").read_text())["regimes"]
    table(["权重", "Top-50 交集", "Spearman", "v3 平均熵", "v4 平均熵"],
          [(k, r["top_50_overlap"], round(r["spearman_expected_rank"], 6),
            round(r["mean_entropy_v3"], 6), round(r["mean_entropy_v4"], 6)) for k, r in groups.items()])
    grid = pd.read_csv(D2/"dynamic_frontier.csv")
    table(["年数", "连接策略", "预算（元）", "支出（元）", "区间", "单元", "候选", "增益（m²·年）", "相对 gap"],
          [(r.horizon, r.gap_mode, int(r.budget_yuan), r.spend, r.sections, r.n_units, r.n_candidates,
            round(r.gain, 3), f"{r.mip_gap:.6g}") for r in grid.itertuples()])
    plans = reference_plans(load_config())
    annual = []
    for r in grid[grid.plan_id.isin(plans.values())].itertuples():
        annual.extend((r.horizon, 2026+i, cap, amount) for i, (cap, amount) in enumerate(
            zip(json.loads(r.annual_caps), json.loads(r.annual_spend), strict=True)))
    table(["参考方案年数", "年度", "年度上限（元）", "管养支出（元）"], annual)
    table(["比较", "胜", "平", "负"], [(name, int((d>1e-6).sum()), int((abs(d)<=1e-6).sum()), int((d< -1e-6).sum()))
          for name, d in ((f, pd.read_csv(D2/(f+".csv")).gain_delta) for f in ("baseline_comparison", "matched_spend_v4"))])
    k = pd.read_csv(D2/"jtg5110_kpi_2026_2030.csv")
    k = pd.concat([annual_kpi, k], ignore_index=True)
    table(["参考方案", "年份", "分母", "单元", "优等率下界 %", "优等率上界 %", "PQI 下界", "PQI 上界"],
          [(r.plan_id, r.year, r.scope, r.units, round(r.excellent_pct_lo, 4), round(r.excellent_pct_hi, 4),
            round(r.mean_pqi_lo, 4), round(r.mean_pqi_hi, 4)) for r in k[k.plan_id.isin(plans.values())].itertuples()])
    table(["策略", "最坏后悔（元）", "CVaR 90%（元）", "PoR（元）"],
          [(r.strategy, round(r.worst_regret_yuan, 2), round(r.cvar_regret_yuan, 2), round(r.por_yuan, 2))
           for r in pd.read_csv(D2/"robust_comparison.csv").itertuples()])
    table(["补测包", "EVPI（元）", "EVSI（元）", "净值（元）", "D-S VoI"],
          [(r.package_id, round(r.evpi_yuan, 2), round(r.evsi_yuan, 2), round(r.net_value_yuan, 2), round(r.ds_voi, 4))
           for r in pd.read_csv(D2/"evpi_evsi_packages.csv").itertuples()])
    table(["求解层", "次数", "限时", "累计秒", "最大相对 gap"],
          [(k, r["solves"], r["limited"], round(r["total_seconds"], 6), f"{r['max_gap']:.8g}") for k, r in d2["tiers"].items()])
    path.write_text("\n\n".join(tables)+"\n", encoding="utf-8")


def main():
    tic = perf_counter()
    cfg = load_config()
    d1, d2 = stages(cfg)
    with TemporaryDirectory() as cache, TemporaryDirectory(dir=RELEASE) as folder:
        os.environ.setdefault("MPLCONFIGDIR", cache)
        from pavement_knowledge.decision_v4.figures_v4 import build_figures
        work = Path(folder)
        counts, annual_kpi = export_ledgers(work/"ledgers")
        audit = build_figures(work/"figures")
        write_json(work/"figure_validation.json", audit)
        registered = manifests.LOCK == D4_LOCK and manifests.verify_mainline(ROOT)["drift"] == []
        report(work/"decision_v4_report.md", counts, audit, d2, annual_kpi, registered)
        files = {p.relative_to(work).as_posix(): sha256(p) for p in work.rglob("*") if p.is_file()}
        outputs = files.copy()
        for stage, doc in ((OUT, d1), (D2, d2)):
            outputs.update({f"{stage.name}/{name}": value for name, value in doc["outputs_sha256"].items()})
            outputs[f"{stage.name}/provenance.json"] = sha256(stage/"provenance.json")
        code = [*SOURCE.glob("*.py"), *PINNED_SOURCES.glob("*.snapshot"), Path(__file__).resolve(), *(ROOT/"tests/decision_v4").glob("test_d4_*.py"),
                *(SOURCE.parent/"agent_v6"/(n+".py") for n in ("domain_adapter", "transport", "schemas", "project_memory", "context_manager")),
                SOURCE.parent/"prediction_v3_3/model_selector.py", SOURCE.parent/"decision_v3/engineering_ledger_exporter.py",
                SOURCE.parent/"knowledge_v4_2/figures_v4_2.py", SOURCE.parent/"thesis_evaluation_v3/figures.py"]
        with duckdb.connect(str(ROOT/cfg["local"]["database"]), read_only=True) as db:
            route_sections = dict(db.execute("SELECT route_id, project_name FROM routes").fetchall())
        manifest = dict(**TAGS, route_sections=route_sections, version="decision_v4", decision_release_version="v4",
            mainline_lock=manifests.LOCK, mainline_lock_sha256=manifests.LOCK_SHA256, registered_mainline_release=registered,
            as_of_year=cfg["d2"]["start_year"]-1, normative_review_status=ROUTES[ANNUAL]["normative_review_status"],
            annual_kpi=annual_kpi.to_dict("records"), reference_plans=reference_plans(cfg),
            risk_reference_budget_yuan=cfg["d2"]["robust_budget_yuan"],
            d1_config_verification="original bytes preceding the appended d2 block", d1_config_sha256=d1["config_sha256"],
            config_sha256=d2["config_sha256"], inputs_sha256=d2["inputs_sha256"] | {manifests.LOCK: manifests.LOCK_SHA256},
            code_sha256=d2["code_sha256"] | {str(p.relative_to(ROOT)): sha256(p) for p in code},
            outputs_sha256=outputs, ledgers=counts, figure_validation_sha256=files["figure_validation.json"])
        write_json(work/"manifest.json", manifest)
        for name in [*files, "manifest.json"]:
            (RELEASE/name).parent.mkdir(parents=True, exist_ok=True)
            (work/name).replace(RELEASE/name)
    for year in (1, 5):
        print(load_snapshot(year).metrics)
    print(counts, f"registered_mainline_release={registered}", "seconds", perf_counter()-tic)


if __name__ == "__main__":
    main()
