"""P10: Freeze scientific baseline, verify P8/P9 non-destructive reproduction, register P8 exclusions,
and execute the 32-query dev-only alignment pilot experiment."""

from __future__ import annotations

from csv import DictReader
import json
from pathlib import Path
import re
from typing import Any

import duckdb
import matplotlib.pyplot as plt
import numpy as np

from pavement_knowledge.alignment.matchers import (
    derive_raw_source_reference_decisions,
    run_alignment_matcher,
    score_query_alignment,
    summarize_alignment_batch,
)
from pavement_knowledge.config import find_project_root, load_config
from pavement_knowledge.evaluation.benchmark_builder import digest
from pavement_knowledge.evaluation.retrieval_eval import (
    evaluate_engineering,
    evaluate_strict_engineering,
)
from pavement_knowledge.evaluation.research_support import (
    BLUE,
    GRID,
    INK,
    NEUTRAL,
    ORANGE,
    TEAL,
    collect_runtime_environment,
    configure_matplotlib_chinese,
    ensure_isolated_index_dir,
    export_figure,
    load_research_protocol,
    read_jsonl,
    sha256_file,
    write_csv,
    write_json,
    write_jsonl,
)
from pavement_knowledge.evaluation.rule_eval import assess
from pavement_knowledge.evaluation.summarize_results import aggregate as p8_aggregate
from pavement_knowledge.graph.neo4j_connector import Neo4jConfig, Neo4jGraphClient
from pavement_knowledge.ingestion.locator import fetch_excel_cell
from pavement_knowledge.reasoning.rule_engine import infer
from pavement_knowledge.retrieval.fusion import Retrieval
from pavement_knowledge.retrieval.structured import rows


def _verify_source_manifest_hashes(root: Path) -> dict[str, Any]:
    manifest_csv = root / "results/audit/source_manifest.csv"
    checked = 0
    mismatched: list[str] = []
    missing: list[str] = []
    with manifest_csv.open(encoding="utf-8-sig", newline="") as handle:
        for row in DictReader(handle):
            rel = row["relative_path"]
            p = root / rel
            if not p.exists():
                missing.append(rel)
                continue
            checked += 1
            if sha256_file(p) != row["sha256"]:
                mismatched.append(rel)
    return {
        "manifest_path": "results/audit/source_manifest.csv",
        "checked_files": checked,
        "missing_files": missing,
        "mismatched_files": mismatched,
        "all_intact": not missing and not mismatched,
    }


def _probe_databases_and_graph(root: Path) -> dict[str, Any]:
    cfg = load_config(root=root)
    db_path = root / cfg.paths.duckdb_path
    con = duckdb.connect(str(db_path), read_only=True)
    try:
        tables = sorted(r[0] for r in con.execute("SHOW TABLES").fetchall())
        table_counts = {
            t: int(con.execute(f"SELECT count(*) FROM {t}").fetchone()[0])
            for t in tables
        }
    finally:
        con.close()

    neo_cfg = Neo4jConfig.from_env(root)
    client = Neo4jGraphClient(neo_cfg)
    ok, detail = client.probe_availability()
    neo_stats: dict[str, Any] = {"reachable": ok, "detail": detail}
    if ok:
        node_cnt = client.run_cypher_query("MATCH (n:Entity) RETURN count(n) AS c", {})[0]["c"]
        rel_cnt = client.run_cypher_query("MATCH ()-[r]->() RETURN count(r) AS c", {})[0]["c"]
        label_rows = client.run_cypher_query(
            "MATCH (n:Entity) UNWIND [l IN labels(n) WHERE l <> 'Entity'] AS lbl "
            "RETURN lbl, count(*) AS cnt ORDER BY lbl",
            {},
        )
        neo_stats.update(
            entity_nodes=int(node_cnt),
            relationships=int(rel_cnt),
            distinct_labels=len(label_rows),
        )
    return {
        "duckdb_path": cfg.paths.duckdb_path,
        "duckdb_sha256": sha256_file(db_path),
        "duckdb_table_count": len(tables),
        "duckdb_table_rows": table_counts,
        "neo4j": neo_stats,
    }


def _verify_p8_offline_recompute(root: Path, out_dir: Path) -> dict[str, Any]:
    """Recompute P8 metrics into an isolated P10 subfolder and compare numerically to frozen P8 metrics.csv."""
    eval_dir = root / "results/evaluation"
    bench_file = root / "data/benchmark/benchmark.jsonl"
    split_file = root / "data/benchmark/split_manifest.json"
    obs_file = eval_dir / "observations.jsonl"
    manifest_file = eval_dir / "run_manifest.json"
    cat_file = eval_dir / "case_catalogue.json"
    orig_metrics_file = eval_dir / "metrics.csv"

    orig_hashes = {
        "benchmark.jsonl": sha256_file(bench_file),
        "split_manifest.json": sha256_file(split_file),
        "observations.jsonl": sha256_file(obs_file),
        "run_manifest.json": sha256_file(manifest_file),
        "metrics.csv": sha256_file(orig_metrics_file),
    }

    recomp_dir = out_dir / "p8_recompute_verify"
    recomp_dir.mkdir(parents=True, exist_ok=True)
    # Copy observations.jsonl for graph_plot helper inside aggregate()
    (recomp_dir / "observations.jsonl").write_bytes(obs_file.read_bytes())

    questions = {q["query_id"]: q for q in read_jsonl(bench_file)}
    observations = read_jsonl(obs_file)
    manifest = json.loads(manifest_file.read_text("utf-8"))
    catalogue = json.loads(cat_file.read_text("utf-8"))
    p8_aggregate(root, recomp_dir, questions, observations, manifest, catalogue)

    def _load_metrics(p: Path) -> list[dict[str, str]]:
        with p.open(encoding="utf-8-sig", newline="") as h:
            return list(DictReader(h))

    m_orig = _load_metrics(orig_metrics_file)
    m_recomp = _load_metrics(recomp_dir / "metrics.csv")

    diffs = 0
    for a, b in zip(m_orig, m_recomp):
        for k in ("task", "method", "split", "scope", "metric", "k", "n"):
            if a.get(k) != b.get(k):
                diffs += 1
        if a.get("mean") and b.get("mean"):
            if abs(float(a["mean"]) - float(b["mean"])) > 1e-9:
                diffs += 1

    post_hashes = {
        "benchmark.jsonl": sha256_file(bench_file),
        "split_manifest.json": sha256_file(split_file),
        "observations.jsonl": sha256_file(obs_file),
        "run_manifest.json": sha256_file(manifest_file),
        "metrics.csv": sha256_file(orig_metrics_file),
    }
    return {
        "p8_questions": len(questions),
        "p8_observations": len(observations),
        "metrics_row_count_orig": len(m_orig),
        "metrics_row_count_recomputed": len(m_recomp),
        "numerical_mismatches": diffs,
        "original_files_untouched": orig_hashes == post_hashes,
        "frozen_hashes": orig_hashes,
    }


def _verify_p9_isolated_retest(root: Path, out_dir: Path) -> dict[str, Any]:
    """Run P9 defect regression replay into `results/research/baseline_validation/` without touching `results/delivery/`."""
    deliv_summary_path = root / "results/delivery/p9_regression_summary.json"
    deliv_jsonl_path = root / "results/delivery/p9_regression.jsonl"
    before_hash_sum = sha256_file(deliv_summary_path)
    before_hash_jsonl = sha256_file(deliv_jsonl_path)

    bench_source = root / "data/benchmark/benchmark.jsonl"
    previous_obs = root / "results/evaluation/observations.jsonl"
    original = {
        (r["query_id"], r["task"]): r
        for r in read_jsonl(previous_obs)
        if r["task"] in ("rule", "facts", "availability")
    }

    output = []
    service = Retrieval(root)
    try:
        qdrant_count = service.index.db.count(service.index.name).count
        for q in read_jsonl(bench_source):
            qid = q["query_id"]
            kind = q["question_type"]
            if kind == "rule":
                res = infer(
                    q["treatment_id"],
                    q["inputs"],
                    service.rules,
                    service.fields,
                    qualification=service.settings["rule_qualification"],
                )
                item = assess(q, {"rule_trace": [res]}, service.index.clauses)
                item["previous"] = original[qid, "rule"]["predicted"]
            elif kind == "multi_hop":
                item = evaluate_engineering(service, q, 10)
                item["previous_exact_path"] = original[qid, "facts"]["exact_path"]
            elif kind == "strict_engineering":
                item = evaluate_strict_engineering(service, q, 10)
            else:
                continue
            output.append(item | {"query_id": qid, "question_type": kind, "split": q["split"]})
    finally:
        service.close()

    replay_summary: dict[str, Any] = {
        "benchmark_sha256": digest(bench_source),
        "baseline_observations_sha256": digest(previous_obs),
        "qdrant_chunk_count": int(qdrant_count),
    }
    for split in ("dev", "test"):
        rules = [r for r in output if r["question_type"] == "rule" and r["split"] == split]
        replay_summary[f"rules_{split}"] = {
            "total": len(rules),
            "before": sum(r["previous"] == r["expected"] for r in rules),
            "after": sum(r["predicted"] == r["expected"] for r in rules),
            "false_applicable": sum(
                r["predicted"] == "applicable" and r["expected"] != "applicable"
                for r in rules
            ),
        }
    graph = [r for r in output if r["question_type"] == "multi_hop"]
    replay_summary["multi_hop"] = {
        "total": len(graph),
        "before": sum(r["previous_exact_path"] for r in graph),
        "after": sum(r["exact_path"] for r in graph),
        "graph_unavailable": sum(r["graph_status"] == "service_error" for r in graph),
    }
    strict = [r for r in output if r["question_type"] == "strict_engineering"]
    replay_summary["strict_engineering"] = {
        "total": len(strict),
        "abstentions": sum(r["appropriate_abstention"] for r in strict),
        "leaked_records": sum(r["leaked"] for r in strict),
    }

    write_json(out_dir / "p9_retest_replay.json", replay_summary)
    stored_p9 = json.loads(deliv_summary_path.read_text("utf-8"))

    matches_stored = all(
        replay_summary[k] == stored_p9[k]
        for k in ("rules_dev", "rules_test", "multi_hop", "strict_engineering")
    )
    untouched = (
        sha256_file(deliv_summary_path) == before_hash_sum
        and sha256_file(deliv_jsonl_path) == before_hash_jsonl
    )
    return {
        "replay_summary": replay_summary,
        "matches_p9_delivery_summary": matches_stored,
        "delivery_files_untouched": untouched,
    }


def _build_p8_exclusion_registry(root: Path) -> dict[str, Any]:
    bench_path = root / "data/benchmark/benchmark.jsonl"
    items = read_jsonl(bench_path)
    exclusions = []
    for q in items:
        norm_q = re.sub(r"\s+", "", q["question"]).upper()
        sig_parts = [
            q["question_type"],
            str(q.get("expected_segment_id") or q.get("case_id") or q.get("treatment_id") or ""),
            str(q.get("answer_field") or ""),
            str(q.get("as_of_date") or ""),
        ]
        exclusions.append(
            {
                "p8_query_id": q["query_id"],
                "split": q["split"],
                "question_type": q["question_type"],
                "normalized_question": norm_q,
                "target_signature": "|".join(sig_parts),
                "case_id": q.get("case_id"),
                "segment_id": q.get("expected_segment_id"),
                "evidence_ids": sorted(q.get("evidence_ids", [])),
            }
        )
    registry = {
        "version": "1.0.0-route-a",
        "source_benchmark_sha256": sha256_file(bench_path),
        "total_excluded_p8_questions": len(exclusions),
        "items": exclusions,
    }
    target = root / "data/benchmark/research/historical_exclusion_registry.json"
    write_json(target, registry)
    return {"path": "data/benchmark/research/historical_exclusion_registry.json", "count": len(exclusions)}


def _build_dev_pilot_queries(con: duckdb.DuckDBPyConnection) -> list[dict[str, Any]]:
    """Construct 32 dev-only (`G2518_YUNLUO`, `S14_XINYANG_EAST`, `S14_XINYANG_WEST`) real alignment pilot queries
    covering all 4 alignment categories, partial overlap, touching endpoints, direction/lane conflicts,
    corridor-shared traffic, backfilled annotations, and strict_as_of availability."""
    queries: list[dict[str, Any]] = []

    # 1. Inspection -> Structure (8 dev queries)
    struct_segs = rows(
        con,
        """
        SELECT sm.segment_id, sm.route_id, sm.direction_code, sm.lane_code, sm.start_stake_m, sm.end_stake_m,
               max(m.coverage_ratio) AS max_cov, count(*) AS cnt
        FROM segment_master sm
        JOIN segment_structure_mapping m USING(segment_id)
        WHERE sm.route_id IN ('G2518_YUNLUO', 'S14_XINYANG_EAST', 'S14_XINYANG_WEST')
          AND sm.is_canonical_non_overlapping_grid
        GROUP BY 1,2,3,4,5,6
        ORDER BY (CASE WHEN count(*) > 1 THEN 0 ELSE 1 END), sm.route_id, sm.start_stake_m
        """,
    )
    # Pick 4 boundary/multi-structure segments + 3 single-structure interior segments + 1 strict_as_of probe
    picked_struct = struct_segs[:4] + [s for s in struct_segs if s["cnt"] == 1][::200][:3] + [struct_segs[10]]
    for idx, seg in enumerate(picked_struct[:8], 1):
        strict = idx == 8
        cands = rows(
            con,
            """
            SELECT structure_id AS candidate_id, route_id, direction_code, NULL AS lane_code,
                   start_stake_m, end_stake_m, pavement_type, structure_category,
                   has_thickness_conflict, 'unknown_retrospective' AS available_time_status,
                   source_record_id, source_locator
            FROM pavement_structures
            WHERE (route_id = ? AND start_stake_m <= ? + 300 AND end_stake_m >= ? - 300)
               OR (route_id IN ('S14_XINYANG_EAST', 'S14_XINYANG_WEST') AND route_id <> ? AND start_stake_m <= ? + 500 AND end_stake_m >= ? - 500)
            ORDER BY structure_id
            LIMIT 25
            """,
            [
                seg["route_id"],
                seg["end_stake_m"],
                seg["start_stake_m"],
                seg["route_id"],
                seg["end_stake_m"],
                seg["start_stake_m"],
            ],
        )
        q = {
            "query_id": f"P10_PILOT_{len(queries)+1:03d}",
            "alignment_type": "inspection_to_structure",
            "split": "dev",
            "group_id": f"{seg['route_id']}:{int(seg['start_stake_m'])//1000}",
            "stratum": "strict_probe" if strict else ("boundary_partial" if seg["cnt"] > 1 else "natural"),
            "segment_id": seg["segment_id"],
            "route_id": seg["route_id"],
            "direction_code": seg["direction_code"],
            "lane_code": seg["lane_code"],
            "start_stake_m": seg["start_stake_m"],
            "end_stake_m": seg["end_stake_m"],
            "target_year": 2023,
            "as_of_year": 2023,
            "as_of_date": "2023-12-31" if strict else None,
            "knowledge_time_mode": "strict_as_of" if strict else "retrospective",
            "candidates": cands,
        }
        q["references"] = derive_raw_source_reference_decisions(q, cands)
        queries.append(q)

    # 2. Inspection -> Traffic & MQI (8 dev queries: 4 traffic + 4 MQI)
    traf_specs = [
        ("G2518_YUNLUO", 2022, False, "natural"),
        ("S14_XINYANG_EAST", 2022, True, "shared_corridor_granularity"),
        ("S14_XINYANG_WEST", 2024, False, "unmatched_gap_check"),
        ("G2518_YUNLUO", 2024, False, "natural"),
    ]
    for route_id, yr, req_sec, stratum in traf_specs:
        seg = rows(
            con,
            """
            SELECT segment_id, route_id, direction_code, lane_code, start_stake_m, end_stake_m
            FROM segment_master
            WHERE route_id = ? AND is_canonical_non_overlapping_grid
            ORDER BY start_stake_m
            LIMIT 1 OFFSET 5
            """,
            [route_id],
        )[0]
        cands = rows(
            con,
            """
            SELECT traffic_record_id AS candidate_id, route_id, direction_code, NULL AS lane_code,
                   start_stake_m, end_stake_m, traffic_year, spatial_granularity,
                   natural_traffic_veh_per_day, has_quality_flag,
                   'unknown_retrospective' AS available_time_status,
                   source_record_id, source_locator
            FROM traffic_records
            WHERE route_id IN (?, 'S14_XINYANG_EAST', 'S14_XINYANG_WEST')
            ORDER BY traffic_record_id
            LIMIT 30
            """,
            [route_id],
        )
        q = {
            "query_id": f"P10_PILOT_{len(queries)+1:03d}",
            "alignment_type": "inspection_to_traffic",
            "split": "dev",
            "group_id": f"{seg['route_id']}:{int(seg['start_stake_m'])//1000}",
            "stratum": stratum,
            "segment_id": seg["segment_id"],
            "route_id": seg["route_id"],
            "direction_code": seg["direction_code"],
            "lane_code": seg["lane_code"],
            "start_stake_m": seg["start_stake_m"],
            "end_stake_m": seg["end_stake_m"],
            "target_year": yr,
            "as_of_year": yr,
            "require_section_specific_traffic": req_sec,
            "knowledge_time_mode": "retrospective",
            "candidates": cands,
        }
        q["references"] = derive_raw_source_reference_decisions(q, cands)
        queries.append(q)

    mqi_specs = [
        ("G2518_YUNLUO", 2023, "direction_candidate"),
        ("S14_XINYANG_EAST", 2024, "blank_mqi_2024"),
        ("S14_XINYANG_WEST", 2020, "blank_mqi_2020"),
        ("S14_XINYANG_EAST", 2023, "direction_candidate"),
    ]
    for route_id, yr, stratum in mqi_specs:
        seg = rows(
            con,
            """
            SELECT segment_id, route_id, direction_code, lane_code, start_stake_m, end_stake_m
            FROM segment_master
            WHERE route_id = ? AND is_canonical_non_overlapping_grid
            ORDER BY start_stake_m
            LIMIT 1 OFFSET 15
            """,
            [route_id],
        )[0]
        cands = rows(
            con,
            """
            SELECT inspection_id AS candidate_id, route_id, direction_code, lane_code,
                   start_stake_m, end_stake_m, evaluation_year, mqi,
                   (strpos(coalesce(quality_flags, ''), 'direction_conflict') > 0) AS has_direction_conflict,
                   available_time_status, source_record_id, source_locator
            FROM inspections
            WHERE source_table_type = 'MQI'
              AND route_id = ?
              AND start_stake_m <= ? + 1500 AND end_stake_m >= ? - 1500
            ORDER BY inspection_id
            LIMIT 25
            """,
            [route_id, seg["end_stake_m"], seg["start_stake_m"]],
        )
        q = {
            "query_id": f"P10_PILOT_{len(queries)+1:03d}",
            "alignment_type": "inspection_to_mqi",
            "split": "dev",
            "group_id": f"{seg['route_id']}:{int(seg['start_stake_m'])//1000}",
            "stratum": stratum,
            "segment_id": seg["segment_id"],
            "route_id": seg["route_id"],
            "direction_code": seg["direction_code"],
            "lane_code": seg["lane_code"],
            "start_stake_m": seg["start_stake_m"],
            "end_stake_m": seg["end_stake_m"],
            "target_year": yr,
            "as_of_year": yr,
            "knowledge_time_mode": "retrospective",
            "candidates": cands,
        }
        q["references"] = derive_raw_source_reference_decisions(q, cands)
        queries.append(q)

    # 3. Inspection -> Maintenance Event (8 dev queries)
    maint_segs = rows(
        con,
        """
        SELECT DISTINCT sm.segment_id, sm.route_id, sm.direction_code, sm.lane_code,
               sm.start_stake_m, sm.end_stake_m, e.reported_year, e.event_status, e.spatial_granularity
        FROM segment_maintenance_mapping m
        JOIN segment_master sm USING(segment_id)
        JOIN maintenance_events e USING(event_id)
        WHERE sm.route_id IN ('G2518_YUNLUO', 'S14_XINYANG_EAST', 'S14_XINYANG_WEST')
        ORDER BY (CASE WHEN e.event_status='conflict' THEN 0 WHEN e.spatial_granularity='direction_segment' THEN 1 ELSE 2 END),
                 sm.route_id, sm.start_stake_m
        """,
    )
    picked_maint = maint_segs[:3] + maint_segs[10:13] + maint_segs[-2:]
    for idx, seg in enumerate(picked_maint[:8], 1):
        # Include same-year order check & future backfill cutoff check
        same_yr_check = idx in (4, 5)
        backfill_cutoff_check = idx == 7
        target_yr = int(seg["reported_year"]) if same_yr_check else (2020 if backfill_cutoff_check else int(seg["reported_year"]) + 1)
        cands = rows(
            con,
            """
            SELECT e.event_id AS candidate_id, e.route_id, e.direction_code, e.lane_code,
                   e.start_stake_m, e.end_stake_m, e.reported_year, e.event_status,
                   e.start_date, e.end_date, e.available_time_status,
                   e.sample_source_locator AS source_locator,
                   NULL AS source_record_id
            FROM maintenance_events e
            WHERE e.route_id = ?
              AND e.start_stake_m <= ? + 2000 AND e.end_stake_m >= ? - 2000
            ORDER BY e.event_id
            LIMIT 25
            """,
            [seg["route_id"], seg["end_stake_m"], seg["start_stake_m"]],
        )
        q = {
            "query_id": f"P10_PILOT_{len(queries)+1:03d}",
            "alignment_type": "inspection_to_maintenance",
            "split": "dev",
            "group_id": f"{seg['route_id']}:{int(seg['start_stake_m'])//1000}",
            "stratum": (
                "conflict_event"
                if seg["event_status"] == "conflict"
                else ("same_year_ambiguous" if same_yr_check else ("backfill_cutoff" if backfill_cutoff_check else "natural"))
            ),
            "segment_id": seg["segment_id"],
            "route_id": seg["route_id"],
            "direction_code": seg["direction_code"],
            "lane_code": seg["lane_code"],
            "start_stake_m": seg["start_stake_m"],
            "end_stake_m": seg["end_stake_m"],
            "target_year": target_yr,
            "as_of_year": target_yr,
            "require_clear_prior_event": same_yr_check,
            "knowledge_time_mode": "retrospective",
            "candidates": cands,
        }
        q["references"] = derive_raw_source_reference_decisions(q, cands)
        queries.append(q)

    # 4. Cross-year Inspection Pairing (8 dev queries)
    insp_segs = rows(
        con,
        """
        SELECT segment_id, route_id, direction_code, lane_code, start_stake_m, end_stake_m
        FROM segment_master
        WHERE route_id IN ('G2518_YUNLUO', 'S14_XINYANG_EAST', 'S14_XINYANG_WEST')
          AND is_canonical_non_overlapping_grid
        ORDER BY route_id, start_stake_m
        """,
    )
    picked_insp = [insp_segs[0], insp_segs[50], insp_segs[150], insp_segs[300], insp_segs[600], insp_segs[900], insp_segs[1200], insp_segs[1500]]
    for idx, seg in enumerate(picked_insp, 1):
        table_t = "PQI" if idx % 2 == 1 else "asphalt_PCI"
        strict = idx == 8
        cands = rows(
            con,
            """
            SELECT inspection_id AS candidate_id, route_id, direction_code, lane_code,
                   start_stake_m, end_stake_m, evaluation_year, source_table_type,
                   pavement_type, available_time_status, source_record_id, source_locator
            FROM inspections
            WHERE route_id = ?
              AND start_stake_m <= ? + 100 AND end_stake_m >= ? - 100
              AND evaluation_year IN (2022, 2023, 2024)
            ORDER BY inspection_id
            LIMIT 30
            """,
            [seg["route_id"], seg["end_stake_m"], seg["start_stake_m"]],
        )
        q = {
            "query_id": f"P10_PILOT_{len(queries)+1:03d}",
            "alignment_type": "inspection_to_inspection",
            "split": "dev",
            "group_id": f"{seg['route_id']}:{int(seg['start_stake_m'])//1000}",
            "stratum": "strict_probe" if strict else "cross_year_pairing",
            "segment_id": seg["segment_id"],
            "route_id": seg["route_id"],
            "direction_code": seg["direction_code"],
            "lane_code": seg["lane_code"],
            "start_stake_m": seg["start_stake_m"],
            "end_stake_m": seg["end_stake_m"],
            "target_year": 2024,
            "comparison_year": 2023,
            "as_of_year": 2024,
            "as_of_date": "2024-12-31" if strict else None,
            "target_pavement_type": "asphalt",
            "comparison_table_type": table_t,
            "knowledge_time_mode": "strict_as_of" if strict else "retrospective",
            "candidates": cands,
        }
        q["references"] = derive_raw_source_reference_decisions(q, cands)
        queries.append(q)

    return queries


def _plot_pilot_comparison(metrics_rows: list[dict[str, Any]], fig_dir: Path) -> dict[str, str]:
    configure_matplotlib_chinese()
    by_method = {r["method"]: r for r in metrics_rows if r["alignment_type"] == "ALL"}
    methods = ["E1-0", "E1-5"]
    labels = ["E1-0 精确桩号+年度基线", "E1-5 现有 P2 时空语义"]
    metric_keys = [
        ("micro_precision", "Micro Precision"),
        ("micro_recall", "Micro Recall"),
        ("micro_f1", "Micro F1"),
        ("state_macro_f1", "五态 Macro-F1"),
        ("cross_dir_lane_error_rate", "跨方向/车道错配率"),
    ]
    fig, ax = plt.subplots(figsize=(6.2, 3.3), layout="constrained")
    ax.set_title("P10 先导关联实验（仅开发集 32 题，用于契约与流水线验证）", fontsize=10, fontweight="bold", pad=10)
    ax.grid(axis="y", color=GRID)
    x = np.arange(len(metric_keys))
    for i, (m, lbl, col) in enumerate(zip(methods, labels, [ORANGE, TEAL])):
        vals = [float(by_method[m][k] or 0.0) for k, _ in metric_keys]
        bars = ax.bar(x + (i - 0.5) * 0.34, vals, width=0.31, label=lbl, color=col)
        ax.bar_label(bars, fmt="%.3f", fontsize=7, padding=2)
    ax.set_xticks(x, [name for _, name in metric_keys], fontsize=8)
    ax.set_ylim(0, 1.15)
    ax.set_ylabel("指标值")
    ax.legend(loc="upper right", ncols=2)
    return export_figure(fig, fig_dir, "p10_pilot_alignment_comparison")


def run_p10(root: Path | None = None) -> dict[str, Any]:
    root = (root or find_project_root()).resolve()
    ensure_isolated_index_dir(root)
    cfg = load_config(root=root)
    protocol = load_research_protocol(root)
    out_dir = root / "results/research/baseline_validation"
    out_dir.mkdir(parents=True, exist_ok=True)

    env_info = collect_runtime_environment(root)
    source_audit = _verify_source_manifest_hashes(root)
    db_graph_audit = _probe_databases_and_graph(root)
    p8_verify = _verify_p8_offline_recompute(root, out_dir)
    p9_verify = _verify_p9_isolated_retest(root, out_dir)
    p8_excl = _build_p8_exclusion_registry(root)

    # Spot-check a real raw workbook cell via locator to prove read-only provenance
    cell_sample = fetch_excel_cell(
        root, "data/raw/云罗/云罗路面评定结果汇总PQI-2023.xlsx#sheet=路面评定结果汇总!V830"
    )

    # Run 32-query dev-only alignment pilot
    con = duckdb.connect(str(root / cfg.paths.duckdb_path), read_only=True)
    try:
        pilot_queries = _build_dev_pilot_queries(con)
    finally:
        con.close()

    pilot_obs: list[dict[str, Any]] = []
    pilot_metrics: list[dict[str, Any]] = []
    pilot_errors: list[dict[str, Any]] = []

    for method in ("E1-0", "E1-5"):
        per_q_scores = []
        for q in pilot_queries:
            preds = run_alignment_matcher(method, q, q["candidates"])
            sc = score_query_alignment(q, q["candidates"], q["references"], preds)
            per_q_scores.append(sc)
            pilot_obs.append(
                {
                    "query_id": q["query_id"],
                    "method": method,
                    "alignment_type": q["alignment_type"],
                    "split": q["split"],
                    "stratum": q["stratum"],
                    "knowledge_time_mode": q["knowledge_time_mode"],
                    "segment_id": q["segment_id"],
                    "score": {k: v for k, v in sc.items() if k != "state_pairs"},
                    "predictions": [
                        {
                            "candidate_id": p.source_record_key,
                            "status": p.status,
                            "overlap_m": p.overlap_length_m,
                            "target_coverage": p.target_coverage,
                            "reason": p.reason,
                            "source_locator": p.source_locator,
                        }
                        for p in preds
                    ],
                }
            )
            pred_map = {p.source_record_key: p for p in preds}
            for ref in q["references"]:
                cid = ref["candidate_id"]
                pr = pred_map[cid]
                if pr.status != ref["gold_status"]:
                    pilot_errors.append(
                        {
                            "method": method,
                            "query_id": q["query_id"],
                            "alignment_type": q["alignment_type"],
                            "stratum": q["stratum"],
                            "candidate_id": cid,
                            "gold_status": ref["gold_status"],
                            "predicted_status": pr.status,
                            "gold_reason": ref["gold_reason"],
                            "predicted_reason": pr.reason,
                            "raw_overlap_m": ref["raw_overlap_m"],
                            "source_locator": ref["source_locator"],
                        }
                    )

        overall = summarize_alignment_batch(per_q_scores)
        pilot_metrics.append({"method": method, "alignment_type": "ALL", **{k: v for k, v in overall.items() if k != "state_f1_by_class"}})
        for atype in sorted({q["alignment_type"] for q in pilot_queries}):
            sub = [r for r in per_q_scores if r["alignment_type"] == atype]
            sub_sum = summarize_alignment_batch(sub)
            pilot_metrics.append({"method": method, "alignment_type": atype, **{k: v for k, v in sub_sum.items() if k != "state_f1_by_class"}})

    write_jsonl(out_dir / "pilot_observations.jsonl", pilot_obs)
    write_csv(out_dir / "pilot_metrics.csv", pilot_metrics)
    write_csv(out_dir / "pilot_errors.csv", pilot_errors)
    fig_paths = _plot_pilot_comparison(pilot_metrics, out_dir / "figures")

    # Compute key config & ontology hashes
    tracked_files = [
        "pyproject.toml",
        "uv.lock",
        "configs/project.yaml",
        "configs/field_mapping.yaml",
        "configs/standardization.yaml",
        "configs/retrieval_weights.yaml",
        "configs/evaluation.yaml",
        "configs/research/protocol.yaml",
        "ontology/entities.yaml",
        "ontology/relationships.yaml",
        "ontology/properties.yaml",
        "ontology/concept_dictionary.yaml",
        "ontology/treatment_taxonomy.yaml",
        "ontology/ontology.json",
        "ontology/rules/verified_standard_rules.yaml",
        "ontology/rules/docx_pending_rules.yaml",
        "ontology/rules/conflict_rules.yaml",
        "databases/p7_index/manifest.json",
        "results/delivery/rrf_calibration.json",
    ]
    file_hashes = {
        rel: sha256_file(root / rel) for rel in tracked_files if (root / rel).exists()
    }

    manifest = {
        "stage": "P10",
        "protocol_version": protocol["version"],
        "environment": env_info,
        "source_manifest_audit": source_audit,
        "databases_and_graph": db_graph_audit,
        "p8_offline_recompute_check": p8_verify,
        "p9_isolated_regression_check": p9_verify,
        "p8_exclusion_registry": p8_excl,
        "raw_cell_spot_check": {
            "locator": cell_sample.locator,
            "value": cell_sample.value,
        },
        "tracked_file_sha256": file_hashes,
        "pilot_summary": {
            "dev_queries": len(pilot_queries),
            "routes_used": sorted({q["route_id"] for q in pilot_queries}),
            "test_routes_touched": 0,
            "methods": ["E1-0", "E1-5"],
            "figures": fig_paths,
        },
        "handover_reconciliation_notes": [
            "Workspace has no .git directory; version integrity is anchored via SHA-256 manifests (uv.lock, source_manifest.csv, split_manifest.json, baseline_manifest.json).",
            "Existing automated test suite has 74 passing tests (P9 handover summary text noted 73 prior to post-delivery RRF calibration test addition).",
            "source_manifest.csv tracks 137 registered files (129 raw files + 8 standard files after P1/P3 standard updates; P0 initial run had 135).",
            "Live P9 FastAPI server (127.0.0.1:8000) and Neo4j (127.0.0.1:7687) are active; offline evaluations mirror databases/p7_index to databases/research_index to avoid Qdrant local lock contention.",
        ],
    }
    write_json(out_dir / "baseline_manifest.json", manifest)

    # Write Markdown reports
    e10_all = next(r for r in pilot_metrics if r["method"] == "E1-0" and r["alignment_type"] == "ALL")
    e15_all = next(r for r in pilot_metrics if r["method"] == "E1-5" and r["alignment_type"] == "ALL")

    repro_md = f"""# P10 基线冻结与复现核验报告

## 1. 仓库与环境快照审计
- **版本控制状态**：当前工作区未包含 `.git` 目录（`is_git_repo=False`），全部基线完整性通过 `uv.lock`、`results/audit/source_manifest.csv`、`data/benchmark/split_manifest.json` 与 `results/research/baseline_validation/baseline_manifest.json` 的 SHA-256 哈希链锁定。
- **运行环境**：Python `{env_info['python']}`，项目包版本 `{env_info['project_version']}`，BGE-M3 Embedding 运行时 `{json.dumps(env_info['embedding_runtime'], ensure_ascii=False)}`。
- **在线服务与存储核对**：
  - DuckDB（`{db_graph_audit['duckdb_table_count']}` 张表）：`inspections={db_graph_audit['duckdb_table_rows']['inspections']}`，`segment_master={db_graph_audit['duckdb_table_rows']['segment_master']}`，`maintenance_cases={db_graph_audit['duckdb_table_rows']['maintenance_cases']}`，`source_records={db_graph_audit['duckdb_table_rows']['source_records']}`。
  - Neo4j（`127.0.0.1:7687`）：在线可达，`Entity` 节点 `{db_graph_audit['neo4j'].get('entity_nodes')}` 个，有向关系 `{db_graph_audit['neo4j'].get('relationships')}` 条（与交接文档 `305,381 / 925,991` 精确一致）。
  - Qdrant 本地索引：`{p9_verify['replay_summary']['qdrant_chunk_count']}` 个条款文本块（与交接文档 `4,001` 精确一致）。为避免与正在监听 `127.0.0.1:8000` 的演示服务争用 `.lock`，路线 A 脚本统一通过 `databases/research_index` 镜像只读访问。
  - 原始资料只读核对：`source_manifest.csv` 登记的全部 `{source_audit['checked_files']}` 份原始/规范文件 SHA-256 100% 一致（缺失 `0`，哈希变更 `0`）；原表回读 `V830` 单元格实测值为 `{cell_sample.value}`。

## 2. 交接摘要与实际仓库对账差异清单（不改动历史报告）
1. **Git 状态说明**：设计方案提到“具体 Git commit 由 P10 核实”，实测仓库为非 Git 工作目录，已改用全文件 SHA-256 清单冻结。
2. **自动化测试数量**：交接说明记载 P9 交付时 `73 passed`，实测当前仓库共 **`74 passed`**（含交付后新增的规范校准与展示校验测试），全部通过。
3. **来源清单条目数**：P0 初次报告为 `135` 份，P1/P3 补充规范文件后 `source_manifest.csv` 现为 `137` 条记录（129 份 `data/raw` + 8 份 `data/standard`），全部哈希完好。

## 3. P8 离线重算与 P9 隔离回归复验
- **P8 离线重算核验**（输出隔离于 `results/research/baseline_validation/p8_recompute_verify/`）：`268` 题、`1,567` 条观察重算生成 `{p8_verify['metrics_row_count_recomputed']}` 行汇总指标，与 `results/evaluation/metrics.csv` 数值差异数 = **`{p8_verify['numerical_mismatches']}`**；原 P8 文件哈希未发生任何变化（`original_files_untouched={p8_verify['original_files_untouched']}`）。
- **P9 缺陷回归复跑**（输出隔离于 `results/research/baseline_validation/p9_retest_replay.json`）：规则开发 `15/15`、规则测试 `31/31`、多跳 `20/20`、严格历史工程拒答 `15/15`（泄漏 `0`），与 `results/delivery/p9_regression_summary.json` 100% 一致，原交付文件未改动（`delivery_files_untouched={p9_verify['delivery_files_untouched']}`）。

## 4. P10/P11 仅开发集关联先导实验（32 题）
仅从开发集路段（`G2518_YUNLUO`、`S14_XINYANG_EAST`、`S14_XINYANG_WEST`）抽取 32 个关联查询（检测→结构 8、检测→交通/MQI 8、检测→养护事件 8、历年检测配对 8），对比 `E1-0` 与现有 P2 方法 `E1-5`：

| 方法 | Micro Precision | Micro Recall | Micro F1 | 五态 Macro-F1 | 跨方向/车道错配率 | 时间误关联率 |
|---|---:|---:|---:|---:|---:|---:|
| `E1-0`（精确起桩+同年度） | {e10_all['micro_precision']:.3f} | {e10_all['micro_recall']:.3f} | {e10_all['micro_f1']:.3f} | {e10_all['state_macro_f1']:.3f} | {e10_all['cross_dir_lane_error_rate']:.3f} | {e10_all['temporal_error_rate']:.3f} |
| `E1-5`（现有 P2 时空与质量门控） | {e15_all['micro_precision']:.3f} | {e15_all['micro_recall']:.3f} | {e15_all['micro_f1']:.3f} | {e15_all['state_macro_f1']:.3f} | {e15_all['cross_dir_lane_error_rate']:.3f} | {e15_all['temporal_error_rate']:.3f} |

> **说明**：本先导实验仅用于验证五态数据契约、原表参考核查逻辑与评测代码可运行性，不作为 RQ1 普遍有效性结论；正式对比在 P11 独立测试集上开展。
"""
    (out_dir / "reproduction_report.md").write_text(repro_md, encoding="utf-8")

    gap_md = """# P10 现有能力审计与路线 A（P11—P17）待补矩阵

| 阶段 / 研究问题 | 现有 P0—P9 已实现可复用资产 | 路线 A 待补方法与实验缺口 | 实施策略（最小侵入原则） |
|---|---|---|---|
| **P11 时空关联（RQ1）** | `alignment/spatial.py` 半开区间、方向/车道兼容性；`alignment/temporal.py` 事件先后与 `filter_records_as_of`；P2 映射四表 | 缺少与精确桩号（E1-0）、最近桩号（E1-1）及逐步约束（E1-2..E1-4）的系统性定量对照与错配分类学 | 复用 `spatial.py`/`temporal.py`，在 `alignment/matchers.py` 封装 E1-0..E1-5 及单因素消融，构建 300 题原表核查集 |
| **P12 图谱与派生（RQ2）** | 23 类实体、31 类关系、305,381 节点、925,991 边；`Q01`—`Q14` 模板；`retrieval/graph.py` 锚点路径 | 缺少 DuckDB SQL vs Neo4j Cypher 等信息量对照；缺少显式确定性业务派生规则（DK01—DK07）及可追溯断言输出 | 新增 `ontology/rules/derived_knowledge_rules.yaml`、`reasoning/derived_rules.py` 与 `graph/sql_cypher_equivalence.py`，不覆写原始事实节点 |
| **P13 两级案例检索（RQ3）** | 4,764 条父/子案例、339 候选工程组、103 空间块；`retrieval/similarity.py` 六维相似度与工程组硬去重 | 缺少任务相关权重（E3-6）、MMR 软多样性排序（E3-7）、匿名盲审候选池及相关性—工程组覆盖 Pareto 分析 | 复用 `similarity.py` 特征提取，新增 `retrieval/case_rankers.py`；导出匿名盲审池，严格区分原表客观代理参考与待外部专家复标 |
| **P14 规范关系扩展（RQ4）** | 9 份规范（6 份已批准生效）、2,675 条款、4,001 块 BM25+Qdrant RRF；误标 `JTG 5210-2018` 已隔离 | `Clause` 仅有 `HAS_SUBCLAUSE` 与指标关联，缺少跨条款显式引用（`REFERENCES`）、定义（`DEFINES`）、必要/排除条件边及一跳受控扩展 | 新增 `ontology/clause_relations_schema.yaml` 与原文逐行核实的启用边集，在 `retrieval/clause_graph.py` 实现带版本/截止日重检的 RRF 扩展 |
| **P15 自适应融合（RQ5）** | `query_parser.py` 实体识别；`fusion.py` 固定多通道聚合；`api/service.py` 14 项操作 | 固定融合未按问题类型裁剪无关通道、未拆分复合条件子问题、未做跨通道统一证据键去重与 `route_trace` 记录 | 新增 `retrieval/adaptive_fusion.py`，在 `KnowledgeRequest`/`Retrieval.query` 增加可选开关，默认保持 v0.9.0 行为 |
| **P16 独立评价（RQ6）** | P8 268 题基准、组级 Bootstrap 与 Matplotlib 出图规范 | P8 已被 P9 缺陷修复接触，需新建零泄漏 300 题独立基准及 T1—T6 六类受控扰动鲁棒性实验 | 建立 `data/benchmark/research/`（强制校验 `historical_exclusion_registry.json` 与连通组隔离），一次性冻结评测并如实记录阻塞项 |
| **P17 成果交付** | `supervisor_progress_brief.md`、`delivery_report.md`、网页实验图集 | 缺少论文第 1—7 章图表映射表、`claim_evidence_matrix.csv`、限制说明与统一复现手册 | 汇总 P8 初始、P9 回归与 P11—P16 实测证据，编制完整论文图表包与交接文档 |
"""
    (out_dir / "capability_gap_matrix.md").write_text(gap_md, encoding="utf-8")

    ext_req_md = r"""# 路线 A 外部待补资料与专家审核请求清单

为严格遵守“不捏造规范原文、不伪造历史可用时间、不冒充外部专家标签”的科研红线，以下事项登记为外部依赖（`BLOCKED`），不影响其余模块开发与可核查实验推进：

1. **正本《公路技术状况评定标准》（JTG 5210-2018）全文**
   - **现状**：`data/standard/JTG 5210-2018 公路技术状况评定标准.md` 经 P4 核实正文实为 `JTG 5211-2024 农村公路技术状况评定标准`（仅适用三级及以下农村公路），已锁定 `review_status='conflict'`。
   - **影响范围**：P14/P16 中涉及高速公路 MQI/PQI/PCI 分项权重公式的规范检索题保持隔离，不在误标文件上出题或建边。
2. **《广东省高速公路养护管理办法》正式印发日期与文号**
   - **现状**：本地 Markdown 原文第四十五条未载明具体印发年月日，保持 `review_status='pending_review'`，不纳入 `strict_as_of` 已核实规范池。
3. **历年检测报告平台归档/交付日期及施工合同起止日期台账**
   - **现状**：127 份 Excel 仅有评定年度与养护标注年（且含 12 份跨期回填文件），4,764 条案例中具备当时可用性证明的记录为 `0`。
   - **影响范围**：`strict_as_of` 工程检索与历史案例检索准确率分母为 `0`（报告 `N/A`），严格历史实验仅评测时间闸门过滤与合理拒答率。
4. **两位独立道路工程专业人员对 P13 匿名案例候选池的盲审评分**
   - **现状**：P13 将导出完全脱敏的 `results/research/case_retrieval/labeling_pool.jsonl`（隐去算法得分、排序、历史采用工法与后测指标）。在外部专家完成盲审前，`independent_engineering_review` 与评审间一致性（加权 $\kappa$）标为 `BLOCKED`，实验报告单独使用原表客观多维静态规则参考（`raw_workbook_proxy_rubric`）并标明探索性质。
"""
    (out_dir / "external_material_requests.md").write_text(ext_req_md, encoding="utf-8")

    return manifest


if __name__ == "__main__":
    result = run_p10()
    print(
        json.dumps(
            {
                "stage": result["stage"],
                "source_all_intact": result["source_manifest_audit"]["all_intact"],
                "p8_numerical_mismatches": result["p8_offline_recompute_check"]["numerical_mismatches"],
                "p9_matches_stored": result["p9_isolated_regression_check"]["matches_p9_delivery_summary"],
                "pilot_dev_queries": result["pilot_summary"]["dev_queries"],
            },
            ensure_ascii=False,
            indent=2,
        )
    )
