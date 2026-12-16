"""Offline end-to-end acceptance suite for prediction_v3_2 integration in Agent V5.2."""
import argparse
from contextlib import closing
from hashlib import sha256 as _sha256
import json
from pathlib import Path
import sqlite3
import tempfile

from fastapi.testclient import TestClient
import pandas as pd

from pavement_knowledge.agent_v5 import EMPTY, ROAD, ROOT
from pavement_knowledge.agent_v5.server_v5 import create_agent_v5_app
from pavement_knowledge.core.hashing import sha256
from pavement_knowledge.core.staging import parse_replay_args, staging_root
from pavement_knowledge.core.manifests import release_path, verify_archived_manifests

OUT = ROOT / "results/research/prediction_v3_2/v5_acceptance"
EXTRA_MANIFEST = ROOT / "archive/legacy_data/benchmark/knowledge_v3_unexposed/manifest.json"
API = "/api/v5"


def _ledger_fingerprint(path: Path) -> dict:
    if not path.is_file():
        return {"exists": False, "rows": 0, "rows_sha256": None, "file_sha256": None, "size": 0}
    with closing(sqlite3.connect(path.as_uri() + "?mode=ro&immutable=1", uri=True)) as db:
        has_calls = bool(db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='calls'").fetchone())
        if not has_calls:
            rows_data = []
        else:
            rows_data = db.execute("SELECT rowid, * FROM calls ORDER BY rowid").fetchall()
    rows_digest = _sha256(json.dumps(rows_data, ensure_ascii=False, sort_keys=True, default=str).encode("utf-8")).hexdigest()
    return {
        "exists": True,
        "rows": len(rows_data),
        "rows_sha256": rows_digest,
        "file_sha256": sha256(path),
        "size": path.stat().st_size,
    }


def _check_protected_manifests() -> dict:
    core = verify_archived_manifests(ROOT)
    extra = json.loads(EXTRA_MANIFEST.read_text())
    entries = {**extra["inputs_sha256"], **extra["outputs_sha256"]}
    extra_drift = []
    for name, digest in entries.items():
        path = release_path(ROOT, name)
        if sha256(path) != digest:
            extra_drift.append(name)
    assert core["all_intact"] and not extra_drift, f"Protected manifest drift: core={core}, extra_drift={extra_drift}"
    return {"core_all_intact": core["all_intact"], "core_manifests": len(core["manifests"]), "unexposed_checked": len(entries), "unexposed_drift": extra_drift}


def run_acceptance(stage: Path) -> dict:
    out = staging_root(stage) / OUT.relative_to(ROOT)
    out.mkdir(parents=True, exist_ok=True)
    protected_before = _check_protected_manifests()
    eval_ledger = ROOT / "databases/agent_v5/llm_usage_v5.sqlite3"
    inter_ledger = ROOT / "databases/agent_v5/interactive_llm_usage_v5.sqlite3"
    before_ledgers = (_ledger_fingerprint(eval_ledger), _ledger_fingerprint(inter_ledger))

    with tempfile.TemporaryDirectory(prefix="roadkg-v5-accept-", dir="/private/tmp") as tmp:
        tmp_dir = Path(tmp)
        app = create_agent_v5_app(
            db_dir=tmp_dir / "db",
            projects_root=tmp_dir / "projects",
            ledger_path=tmp_dir / "usage.sqlite3",
            mode="offline", enable_tracing=False,
        )
        with TestClient(app) as client:
            sid_gy = client.post(f"{API}/sessions", json={"project_id": ROAD}).json()["session_id"]

            def ask(sid: str, msg: str) -> dict:
                resp = client.post(f"{API}/sessions/{sid}/chat", json={"message": msg, "mode": "offline"})
                assert resp.status_code == 200, resp.text
                return resp.json()

            # Case 1: Guangyun natural 5-yr decay
            c1 = ask(sid_gy, "G80_GUANGYUN_DOWN_B_83200_83300 如果未来五年不养护，PCI 怎么变化？")
            v32_gy = client.get(
                f"{API}/projects/{ROAD}/forecast_v3_2",
                params={"segment_id": "G80_GUANGYUN_DOWN_B_83200_83300", "scenario": "medium"},
            ).json()

            # Case 2: Guangyun 2027 Novachip intervention (same session)
            c2 = ask(sid_gy, "假设 2027 年做 Novachip，与不养护相比如何？")
            v32_gy_novachip = client.get(
                f"{API}/projects/{ROAD}/forecast_v3_2",
                params={
                    "segment_id": "G80_GUANGYUN_DOWN_B_83200_83300",
                    "scenario": "medium",
                    "treatment_id": "TRT_NOVACHIP",
                    "treatment_year": 2027,
                    "timing": "pre_inspection",
                },
            ).json()

            # Case 3: Guangyun historical jumps 2020->2021 and 2024->2025 (same session)
            c3 = ask(sid_gy, "2020 到 2021 年为什么升到 100？2024 到 2025 年为什么只升了 0.43？")

            # Case 4: Yunluo G2518 suspected routine patch clue via stake query
            sid_yl = client.post(f"{API}/sessions", json={"project_id": ROAD}).json()["session_id"]
            c4 = ask(sid_yl, "请核查 G2518 云罗下行 D 车道 K316+300—K316+400 2022 到 2023 年为什么回升？")

            # Case 5: Missing maintenance history / no record found
            sid_miss = client.post(f"{API}/sessions", json={"project_id": ROAD}).json()["session_id"]
            c5 = ask(sid_miss, "请核查 G2518_YUNLUO_DOWN_B_344400_344500 2020 到 2021 年为什么变化？")

            # Case 6: Conflict unit
            sid_conf = client.post(f"{API}/sessions", json={"project_id": ROAD}).json()["session_id"]
            c6 = ask(sid_conf, "请核查 S14_XINYANG_EAST_UP_A_593000_593100 2021 到 2022 年为什么变化？")

            # Case 7: PCI-only (pci_fallback) unit
            sid_fb = client.post(f"{API}/sessions", json={"project_id": ROAD}).json()["session_id"]
            c7 = ask(sid_fb, "G2518_YUNLUO_DOWN_D_307683_307800 如果未来五年不养护，PCI 怎么变化？")

            # Case 8: External imported project without 5-year history
            ext_df = pd.DataFrame([
                dict(route_id="EXT-1", segment_id=f"E{i}", direction_code="UP", lane_code="A",
                     start_m=100 * i, end_m=100 * (i + 1), as_of_year=2025,
                     highway_grade="expressway", pavement_type="asphalt",
                     structure_category="subgrade", width_m=3.75,
                     pci_standard_t=91.0 - 0.5 * i, rqi_t=90.0, rdi_t=92.0, sri_t=85.0, pbi_t=98.0,
                     service_age_years=4 + i, natural_traffic_veh_per_day=8000.0)
                for i in range(6)
            ])
            up = client.post(
                f"{API}/projects/upload",
                files={"file": ("ext.csv", ext_df.to_csv(index=False).encode("utf-8-sig"), "text/csv")},
            ).json()
            client.post(
                f"{API}/projects/ext_demo/confirm_mapping",
                json={"staging_token": up["staging_token"], "mapping": up["proposal"]["mapping"]},
            )
            ext_annual = client.get(f"{API}/projects/ext_demo/forecast", params={"segment_id": "E0"}).json()
            ext_v32 = client.get(f"{API}/projects/ext_demo/forecast_v3_2", params={"segment_id": "E0"}).json()

    after_ledgers = (_ledger_fingerprint(eval_ledger), _ledger_fingerprint(inter_ledger))
    assert before_ledgers == after_ledgers, f"Ledger changed: {before_ledgers} -> {after_ledgers}"
    protected_after = _check_protected_manifests()
    assert protected_before == protected_after, "Protected state changed during acceptance"

    # A verified clarification is not a completed diagnostic. Check the actual
    # trajectories, evidence categories and fallback data in the tool receipts.
    def result(turn):
        receipt, = turn["receipts"]
        return receipt["result"]

    def has_evidence(turn, category):
        return any(row["evidence_class"] == category for row in result(turn)["v3_2_evidence"]["transitions"])

    natural = result(c1)["v3_2_preview"]
    intervention = result(c2)["v3_2_preview"]["intervention"]
    fallback = result(c7)["v3_2_preview"]
    checks = [
        len(natural["natural_path"]) == 5 and natural["natural_path"] == v32_gy["natural_path"],
        intervention == v32_gy_novachip["intervention"] and intervention["applied_rho"] is None,
        has_evidence(c3, "same_lane_same_year_order_unknown"),
        has_evidence(c4, "suspected_routine_patch"),
        has_evidence(c5, "no_record_found"),
        has_evidence(c6, "conflict"),
        fallback["input_mode"] == "pci_fallback" and fallback["pqi"] is None,
    ]
    cases = [
        ("case1_guangyun_natural_5yr", c1),
        ("case2_guangyun_novachip_2027", c2),
        ("case3_guangyun_history_jumps", c3),
        ("case4_yunluo_suspected_patch", c4),
        ("case5_no_record_found", c5),
        ("case6_conflict_evidence", c6),
        ("case7_pci_fallback_unit", c7),
    ]
    summary_rows = []
    for (name, turn), matched in zip(cases, checks, strict=True):
        summary_rows.append(dict(
            case_id=name,
            intent=turn["intent"],
            verification_ok=turn["verification"]["ok"] and matched,
            errors="|".join(turn["verification"]["errors"]),
            tool_names="|".join(c["tool"] for c in turn["tool_calls"]),
            claim_count=len(turn["claims"]),
            llm_calls=len(turn["llm_usage"]),
            answer_preview=turn["answer"][:160],
        ))
    summary_rows.append(dict(
        case_id="case8_external_project_isolation",
        intent="workbench_api",
        verification_ok=(ext_annual["execution_mode"] == "live_inference" and ext_v32["status"] == "unavailable"),
        errors="",
        tool_names="forecast|forecast_v3_2",
        claim_count=0,
        llm_calls=0,
        answer_preview=ext_v32["notice"],
    ))
    pd.DataFrame(summary_rows).to_csv(out / "acceptance_summary.csv", index=False)

    payload = {
        "ledgers_before": before_ledgers,
        "ledgers_after": after_ledgers,
        "protected_manifests": protected_after,
        "cases": {name: turn for name, turn in cases},
        "workbench_endpoints": {
            "guangyun_natural": v32_gy,
            "guangyun_novachip_2027": v32_gy_novachip,
            "external_annual": ext_annual,
            "external_v32": ext_v32,
        },
    }
    (out / "cases_receipts.json").write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n")
    return payload


def main():
    args = parse_replay_args(argparse.ArgumentParser(description=__doc__))
    run_acceptance(args.out)
    summary = pd.read_csv(args.out / OUT.relative_to(ROOT) / "acceptance_summary.csv")
    if len(summary) != 8 or not summary.verification_ok.all() or summary.llm_calls.ne(0).any():
        raise RuntimeError("Agent V5.2 offline acceptance failed")
    print(summary[["case_id", "verification_ok", "tool_names", "claim_count", "llm_calls"]].to_string(index=False))


if __name__ == "__main__":
    main()
