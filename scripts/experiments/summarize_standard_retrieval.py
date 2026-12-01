"""Audit frozen artifacts and summarize the budget-corrected P14 regression.

Reads the existing P14 observations. The temporary Qdrant copy is used only
to inspect all point payloads. No evidence relation is approved by this audit.
"""

from collections import Counter, defaultdict
import csv
from itertools import combinations
import json
from pathlib import Path
import re
import shutil
from tempfile import TemporaryDirectory

import duckdb
import matplotlib
import numpy as np
from qdrant_client import QdrantClient

matplotlib.use("Agg")
import matplotlib.pyplot as plt

from pavement_knowledge.alignment.matchers import run_alignment_matcher
from pavement_knowledge.config import find_project_root
from pavement_knowledge.evaluation.research_support import (
    BLUE, GRID, NEUTRAL, configure_matplotlib_chinese,
    group_bootstrap_ci, load_research_protocol, paired_group_bootstrap, read_jsonl,
    sha256_file, write_csv, write_json, write_jsonl,
)
from pavement_knowledge.graph.neo4j_connector import Neo4jConfig, Neo4jGraphClient
from pavement_knowledge.graph.sql_cypher_equivalence import (
    execute_cypher_competency, execute_sql_competency,
)
from pavement_knowledge.ingestion.locator import fetch_excel_cell

METHODS = ["E4-0", "E4-1", "E4-2", "E4-3", "E4-4", "E4-5"]
METRICS = ("ndcg_10", "recall_10", "evidence_group_coverage",
           "complete_evidence_pass", "irrelevant_rate_10", "correct_abstention")
SCOPES = ("all", "answerable", "compositional", "single_clause", "edition_gate",
          "cross_edition_conflict", "unanswerable_abstention")


def csv_rows(path):
    with path.open(encoding="utf-8-sig", newline="") as stream:
        return list(csv.DictReader(stream))


def read_json(path):
    return json.loads(path.read_text("utf-8"))


def compact(value):
    return re.sub(r"\s+", "", value)


def corpus_audit(root, clauses, standards, out):
    index = root / "databases/research_index"
    manifest = read_json(index / "manifest.json")
    width = manifest["split"]["chunk_chars"]
    stride = width - manifest["split"]["overlap_chars"]
    expected_ids = []
    clause_path = root / "data/processed/clauses.jsonl"
    clause_rows = read_jsonl(clause_path)
    for c in clause_rows:
        for start in range(0, len(c["clean_text"]), stride):
            expected_ids.append(c["id"])
            if start + width >= len(c["clean_text"]):
                break

    observed_ids = {}
    with TemporaryDirectory(prefix="p14-index-audit-") as scratch:
        mirror = Path(scratch) / "qdrant"
        shutil.copytree(index / "qdrant", mirror, ignore=shutil.ignore_patterns(".lock"))
        db = QdrantClient(path=str(mirror))
        try:
            collections = db.get_collections().collections
            if len(collections) != 1:
                raise ValueError("P14 audit expected one frozen collection")
            cursor = None
            while True:
                batch, cursor = db.scroll(collections[0].name, offset=cursor, limit=256,
                                          with_payload=True, with_vectors=False)
                observed_ids.update((p.id, p.payload.get("clause")) for p in batch)
                if cursor is None:
                    break
        finally:
            db.close()

    rows = []
    source_provenance = {}
    chunk_counts = Counter(expected_ids)
    for s in standards.values():
        source = root / s["relative_path"]
        md = source.read_text("utf-8").splitlines() if source.suffix.lower() == ".md" else []
        linked = [c for c in clauses.values() if c["standard_id"] == s["id"]]
        digest = sha256_file(source)
        source_provenance[s["id"]] = {"source_sha256": digest, "locators": {}}
        valid = matched = metadata_matches = 0
        for c in linked:
            metadata_matches += c["source_id"] == s["source_id"] and c["file_sha256"] == digest
            if md and c.get("start_line") and 1 <= c["start_line"] <= c["end_line"] <= len(md):
                valid += 1
                start, end = c["start_line"], c["end_line"]
                exact = "\n".join(md[start-1:end]).strip()
                equals = compact(c["raw_text"]) in compact(exact)
                matched += equals
                source_provenance[s["id"]]["locators"][c["id"]] = equals
        rows.append(dict(
            standard_id=s["id"], standard_code=s["standard_code"],
            claimed_standard_code=s.get("claimed_standard_code"), review_status=s["review_status"],
            relative_path=s["relative_path"], source_sha256=digest,
            source_hash_match=digest == s["file_sha256"], listed_clauses=s["clause_count"],
            mapped_clauses=len(linked), mapped_chunks=sum(chunk_counts[c["id"]] for c in linked),
            matching_clause_source_metadata=metadata_matches,
            markdown_locators_in_bounds=valid, markdown_text_match=matched,
            docx_appendix_unverified_for_rules=len(linked) if not md else 0,
            perceptible_clause_types="|".join(sorted({c["clause_type"] for c in linked})),
        ))
    write_csv(out / "corpus_audit.csv", rows)
    return dict(
        sources=len(standards), clauses=len(clauses), approved_clauses=sum(
            c["review_status"] == "approved" and standards[c["standard_id"]]["review_status"] == "approved"
            for c in clauses.values()),
        duplicate_clause_ids=len(clause_rows) - len(clauses),
        unknown_standard_ids=sorted({c["standard_id"] for c in clauses.values()} - standards.keys()),
        source_file_hash_matches=sum(r["source_hash_match"] for r in rows),
        markdown_exact_nonwhitespace_text_matches=sum(r["markdown_text_match"] for r in rows),
        source_id_and_hash_metadata_matches=sum(r["matching_clause_source_metadata"] for r in rows),
        expected_chunks=len(expected_ids), qdrant_points=len(observed_ids),
        point_clause_payload_mismatches=sum(observed_ids.get(i) != cid for i, cid in enumerate(expected_ids))
        + len(set(observed_ids) - set(range(len(expected_ids)))),
        corpus_manifest_hash_matches=sha256_file(clause_path) == manifest["corpus_sha256"],
    ), source_provenance


def build_review_packet(out, clauses, standards, source_provenance):
    def endpoint(cid):
        if cid not in clauses:
            return dict(clause_id=cid, endpoint_status="external_missing")
        c = clauses[cid]
        s = standards[c["standard_id"]]
        source = source_provenance[s["id"]]
        return dict(
            clause_id=cid, section=c["clause_number"], kind=c["clause_type"],
            source_path=s["relative_path"], source_id=c["source_id"], locator=c["page_or_location"],
            start_line=c.get("start_line"), end_line=c.get("end_line"),
            raw_snippet=c["raw_text"][:250], source_sha256=source["source_sha256"],
            transform_version=c["transform_version"], raw_line_match=source["locators"].get(cid),
            document_review=s["review_status"], applies_to=c["applicable_scope"],
            publish_date=s.get("publish_date"), valid_from=c.get("valid_from"),
        )

    edges = read_jsonl(out / "human_review_queue.jsonl")
    packet, index = [], []
    for e in edges:
        start, end = endpoint(e["from_clause_id"]), endpoint(e["to_clause_id"])
        method = e["audit_method"]
        flags = []
        if end.get("endpoint_status") == "external_missing":
            flags.append("missing_external_endpoint")
        if method == "paired_table_to_host_clause_verified":
            flags.append("automatic_reverse_requires_direction_check")
        if method == "line_verified_normative_rule_and_conflict_curation":
            flags.append("curated_semantics_require_independent_review")
        if e["relation_type"] == "CONFLICTS_WITH":
            flags.append("verify_same_scope_and_stage")
        packet.append(dict(
            edge_id=e["edge_id"], relation_type=e["relation_type"],
            evidence_sha256=e["evidence_sha256"], extraction_method=method,
            origin_reason=e["matched_excerpt"], from_endpoint=start, to_endpoint=end,
            flags=flags, review_status="pending", reviewer_kind="human",
            reviewer_id=None, reviewed_at=None, review_note=None,
        ))
        index.append(dict(edge_id=e["edge_id"], relation_type=e["relation_type"], extraction_method=method,
            from_id=start["clause_id"], from_locator=start["locator"], to_id=end["clause_id"],
            to_locator=end.get("locator"), flag="|".join(flags),
            evidence_sha256=e["evidence_sha256"], review_status="pending"))
    write_jsonl(out / "relationship_review_packet.jsonl", packet)
    write_csv(out / "relationship_review_index.csv", index)
    return packet


def eligible(row, scope):
    if scope == "all":
        return True
    if scope == "answerable":
        return row["ndcg_10"] is not None
    if scope == "unanswerable_abstention":
        return row["correct_abstention"] is not None
    return row["subtype"] == scope


def summarize(observations, out, protocol):
    aggregate, paired = [], []
    bootstrap = dict(repeats=protocol["bootstrap"]["repeats"], seed=protocol["seeds"]["primary"])
    for split in ("dev", "test"):
        for scope in SCOPES:
            comparable = [r for r in observations if r["split"] == split and eligible(r, scope)]
            if not comparable:
                continue
            base = {r["query_id"]: r for r in comparable if r["method"] == "E4-2"}
            for method in METHODS:
                items = [r for r in comparable if r["method"] == method]
                row = dict(split=split, scope=scope, method=method, total_questions=len(items))
                for metric in METRICS:
                    stats = group_bootstrap_ci([(r["group_id"], r[metric]) for r in items], **bootstrap)
                    row[metric] = stats["mean"]
                    for field in ("n", "groups", "ci_low", "ci_high"):
                        row[f"{metric}_{field}"] = stats[field]
                    if method != "E4-2":
                        paired.append(dict(split=split, scope=scope, method=method, baseline="E4-2", metric=metric,
                            **paired_group_bootstrap([
                                (r["group_id"], r[metric], base[r["query_id"]][metric]) for r in items
                            ], **bootstrap)))
                row["max_returned_chars"] = max(r["raw_text_chars"] for r in items)
                row["unfiltered_p50_ms"], row["unfiltered_p95_ms"] = (
                    float(x) for x in np.quantile([r["duration_ms"] for r in items], (.50, .95)))
                aggregate.append(row)
    write_csv(out / "budget_corrected_comparison.csv", aggregate)
    write_csv(out / "budget_corrected_paired_differences.csv", paired)
    return aggregate, paired


def draw(aggregate, out, scope, metric, title, axis_label, stem):
    selected = {(r["method"], r["split"]): r for r in aggregate if r["scope"] == scope}
    configure_matplotlib_chinese()
    plt.rcParams.update({"font.family": "sans-serif",
                         "font.sans-serif": ["Microsoft YaHei", "Noto Sans CJK SC", "DejaVu Sans"],
                         "svg.fonttype": "none", "pdf.fonttype": 42})
    fig, ax = plt.subplots(figsize=(7.2, 3.35), layout="constrained")
    ax.set_axisbelow(True)
    ax.xaxis.grid(color=GRID, linewidth=0.65)
    ax.set(
        xlim=(-0.03, 1.035), ylim=(5.64, -0.64), yticks=np.arange(len(METHODS)),
        yticklabels=("E4-0  BM25", "E4-1  Dense", "E4-2  Hybrid",
                     "E4-3  显式扩展配置", "E4-4  语义扩展配置", "E4-5  证据角色重排"),
        xlabel=f"{axis_label}（点估计与 95% 分组 Bootstrap 区间）",
    )
    fig.suptitle(title, fontsize=10, fontweight="bold", ha="left", x=.03)
    ax.axhspan(1.7, 2.3, color=GRID, alpha=.55, zorder=0)
    for split, label, marker, color, shift in (
        ("dev", "开发集", "o", NEUTRAL, -.11), ("test", "原测试集回归", "s", BLUE, .11)
    ):
        n = selected["E4-2", split][f"{metric}_n"]
        for i, method in enumerate(METHODS):
            r = selected[method, split]
            value, lo, hi = r[metric], r[f"{metric}_ci_low"], r[f"{metric}_ci_high"]
            if value is None:
                continue
            if lo is not None and hi is not None:
                ax.errorbar(value, i+shift, xerr=[[value-lo], [hi-value]], fmt="none",
                            color=color, lw=1.1, alpha=.8)
            ax.scatter(value, i+shift, marker=marker, color=color, s=23,
                       label=f"{label}（n={n}）" if i == 0 else None, zorder=3)
    ax.legend(loc="lower center", bbox_to_anchor=(0.5, 1.0), ncols=2, fontsize=7,
              borderaxespad=0.20)
    directory = out / "figures"
    directory.mkdir(exist_ok=True)
    fig.savefig(directory / f"{stem}.pdf")
    fig.savefig(directory / f"{stem}.svg")
    fig.savefig(directory / f"{stem}.png", dpi=600)
    fig.savefig(directory / f"{stem}.tiff", dpi=600, pil_kwargs={"compression": "tiff_lzw"})
    plt.close(fig)


def min_cover_chars(q, clauses):
    groups = [set(g) for g in q["required_groups"]]
    if not groups:
        return None
    choices = sorted(set.union(*groups))
    return min(
        sum(len(clauses[c]["raw_text"]) for c in selected)
        for k in range(1, min(len(choices), 10) + 1)
        for selected in combinations(choices, k)
        if all(set(selected) & g for g in groups)
    )


def audit_evaluation(root, out, clauses, standards, questions, old, new, packet):
    original_lengths = { (r["query_id"], r["method"]): sum(len(clauses[h["id"]]["raw_text"]) for h in r["ranked"])
                         for r in old}
    budget_rows = [dict(query_id=r["query_id"], method=r["method"], split=r["split"],
                     initial_chars=original_lengths[r["query_id"], r["method"]],
                     resumed_chars=r["raw_text_chars"],
                     initial_over_budget=original_lengths[r["query_id"], r["method"]] > 6000)
                   for r in new]
    write_csv(out / "budget_audit.csv", budget_rows)

    p8 = read_jsonl(root / "data/benchmark/benchmark.jsonl")
    p8_ids = defaultdict(set)
    p8_text = set()
    for q in p8:
        if q["question_type"] == "normative":
            p8_text.add(compact(q["question"]).lower())
            for cid in set(q.get("qrels") or {}) | set(q.get("evidence_ids") or ()):
                p8_ids[cid].add(q["query_id"])
    dev_ids = set().union(*(set(q["qrels"]) for q in questions if q["split"] == "dev"))
    test_ids = set().union(*(set(q["qrels"]) for q in questions if q["split"] == "test"))
    shared_ids = dev_ids & test_ids
    original_relations = [p for p in packet if p["extraction_method"]
                          == "line_verified_normative_rule_and_conflict_curation"]
    label_rows = []
    q_index = {q["query_id"]: q for q in questions}
    for q in questions:
        gold = set(q["qrels"])
        shared_p8 = gold & p8_ids.keys()
        curated_pairs = [p["edge_id"] for p in original_relations
                         if {p["from_endpoint"]["clause_id"], p["to_endpoint"]["clause_id"]} <= gold]
        label_rows.append(dict(query_id=q["query_id"], split=q["split"], subtype=q["subtype"],
            group_id=q["group_id"], positive_clauses=len(gold),
            exact_normalized_p8_match=compact(q["question"]).lower() in p8_text,
            shared_p8_gold_ids="|".join(sorted(shared_p8)),
            linked_p8_questions="|".join(sorted(set().union(*(p8_ids[c] for c in shared_p8)))),
            positive_ids_sharedP14_dev_test="|".join(sorted(gold & shared_ids)), curated_gold_pair_ids="|".join(curated_pairs),
            minimum_full_evidence_chars=min_cover_chars(q, clauses),
        ))
    write_csv(out / "question_provenance_audit.csv", label_rows)

    def violations(obs, ranked_ids):
        q = q_index[obs["query_id"]]
        cutoff = q["as_of_date"]
        invalid_count = 0
        for cid in ranked_ids:
            c = clauses[cid]
            s = standards[c["standard_id"]]
            checks = [
                c["review_status"] == "approved",
                s["review_status"] == "approved",
                "expressway" in s["highway_grades_applicable"],
                not q["standard"] or q["standard"] in (s["id"], s["standard_code"]),
                not q["pavement"] or c["pavement_type"] in (q["pavement"], "composite"),
                not cutoff or bool(c.get("valid_from") and c["valid_from"] <= cutoff
                                   and (not c.get("valid_to") or c["valid_to"] >= cutoff)
                                   and (not s.get("superseded_year") or s["superseded_year"] > int(cutoff[:4]))),
                q["knowledge_time_mode"] != "strict_as_of"
                or bool(cutoff and s.get("publish_date") and s["publish_date"] <= cutoff),
            ]
            invalid_count += not all(checks)
        return invalid_count

    return dict(
        observations=len(new), old_budget_violations=sum(r["initial_over_budget"] for r in budget_rows),
        original_max_chars=max(original_lengths.values()),
        new_budget_violations=sum(r["raw_text_chars"] > 6000 for r in new),
        resumed_max_chars=max(r["raw_text_chars"] for r in new),
        original_strict_scope_ineligible_clauses=sum(violations(r, [h["id"] for h in r["ranked"]]) for r in old),
        resumed_strict_scope_ineligible_clauses=sum(violations(r, r["returned_ids"]) for r in new),
        resumed_explicit_unanswerable_cases=sum(r["correct_abstention"] is not None for r in new),
        resumed_correct_explicit_abstentions=sum(r["correct_abstention"] == 1 for r in new),
        exact_p8_normalized_duplicate_count=sum(r["exact_normalized_p8_match"] for r in label_rows),
        p8_shared_positive_id_questions=sum(bool(r["shared_p8_gold_ids"]) for r in label_rows),
        p8_shared_positive_id_occurrences=sum(len(r["shared_p8_gold_ids"].split("|")) for r in label_rows if r["shared_p8_gold_ids"]),
        p14_shared_dev_test_gold_ids=sorted(shared_ids),
        curated_gold_pair_questions_by_split=dict(Counter(r["split"] for r in label_rows if r["curated_gold_pair_ids"])),
        questions_exceeding_budget_even_for_minimum_required_groups=[
            r["query_id"] for r in label_rows if (r["minimum_full_evidence_chars"] or 0) > 6000
        ],
    )


def older_stage_audit(root, client, online):
    route = root / "results/research"
    bench = root / "data/benchmark/research"
    p10 = read_json(route / "baseline_validation/baseline_manifest.json")
    raw_rows = csv_rows(root / "results/audit/source_manifest.csv")
    mismatches = [r["relative_path"] for r in raw_rows
                  if not (root / r["relative_path"]).is_file() or sha256_file(root / r["relative_path"]) != r["sha256"]]
    p11 = read_json(route / "spatiotemporal_alignment/run_manifest.json")
    sample_cells = [dict(locator=p10["raw_cell_spot_check"]["locator"], expected=p10["raw_cell_spot_check"]["value"])]
    sample_cells += [dict(locator=e["verified_cell_locator"], expected=e["verified_raw_cell_value"])
                     for e in p11["verified_raw_error_examples"]]
    for cell in sample_cells:
        try:
            raw = fetch_excel_cell(root, cell["locator"]).value
            cell.update(observed=raw, equal=raw == cell["expected"])
        except (OSError, ValueError, KeyError, IndexError) as exc:
            cell.update(error=str(exc), equal=False)
    state_counts, test_accepted = Counter(), Counter()
    for q in read_jsonl(bench / "alignment_benchmark.jsonl"):
        predictions = run_alignment_matcher("E1-5", q, q["candidates"], nearest_threshold_m=p11["selected_nearest_tau_m_on_dev"])
        expected = {p["candidate_id"]: p["gold_status"] for p in q["references"]}
        for r in predictions:
            ref = expected[r.source_record_key]
            state_counts["comparisons"] += 1
            state_counts["mismatches"] += r.status != ref
            if q["split"] == "test":
                test_accepted["tp"] += ref == r.status == "accepted"
                test_accepted["fp"] += ref != "accepted" and r.status == "accepted"
                test_accepted["fn"] += ref == "accepted" and r.status != "accepted"

    p12_counts = Counter()
    with duckdb.connect(str(root / p10["databases_and_graph"]["duckdb_path"]), read_only=True) as sql:
        for q in read_jsonl(bench / "reasoning_benchmark.jsonl"):
            if q["task_category"] != "multi_hop":
                continue
            args = (q["competency_id"], q["anchor_id"], q["cutoff_year"])
            current = execute_sql_competency(sql, *args, limit=10)
            p12_counts["sql_replay_queries"] += 1
            p12_counts["sql_replay_gold_matches"] += list(map(list, current["tuples"])) == q["gold_tuples"]
            if online:
                graph = execute_cypher_competency(client, *args, limit=10)
                p12_counts["sql_cypher_parity_queries"] += 1
                p12_counts["sql_cypher_parity_matches"] += set(map(tuple, current["tuples"])) == set(map(tuple, graph["tuples"]))

    pools = read_jsonl(route / "case_retrieval/labeling_pool.jsonl")
    labels = read_jsonl(route / "case_retrieval/relevance_labels.jsonl")
    summary = csv_rows(route / "case_retrieval/ranker_comparison.csv")
    return dict(
        p10=dict(source_files_checked=len(raw_rows), source_hash_mismatches=mismatches,
                 duckdb_hash_matches_p10=sha256_file(root / p10["databases_and_graph"]["duckdb_path"])
                 == p10["databases_and_graph"]["duckdb_sha256"], source_cell=sample_cells[0]),
        p11=dict(e15_rule_reference_comparison=dict(state_counts), test_accepted=dict(test_accepted),
                 original_cell_recheck=sample_cells[1:],
                 label_limit="rule-derived from normalized candidates, plus original-source spot checks"),
        p12=dict(competency_replay=dict(p12_counts),
                 label_limit="same SQL comparator generates the source-ID-located gold tuples; data/projection parity only"),
        p13=dict(pools=len(pools), empty_pools=sum(not q["candidates"] for q in pools),
                 candidate_cards=sum(len(q["candidates"]) for q in pools), labels=len(labels),
                 label_distribution=dict(Counter(str(r["proxy_grade"]) for r in labels)),
                 per_level_test=[r for r in summary if r["method"] in ("E3-4", "E3-5") and r["split"] == "test"]),
    )


def main():
    root = find_project_root()
    out = root / "results/research/standard_retrieval/resumed"
    clauses = {c["id"]: c for c in read_jsonl(root / "data/processed/clauses.jsonl")}
    standards = {s["id"]: s for s in read_jsonl(root / "data/processed/standards.jsonl")}
    questions = read_jsonl(root / "data/benchmark/research/normative_benchmark.jsonl")
    original = read_jsonl(out.parent / "observations.jsonl")
    resumed = read_jsonl(out / "observations.jsonl")
    if len({(r["query_id"], r["method"]) for r in resumed}) != len(questions) * len(METHODS):
        raise ValueError("Resumed P14 observations have missing or duplicated query/method pairs")

    audit, provenance = corpus_audit(root, clauses, standards, out)
    packet = build_review_packet(out, clauses, standards, provenance)
    evidence_audit = audit_evaluation(root, out, clauses, standards, questions, original, resumed, packet)
    protocol = load_research_protocol(root)
    aggregate, paired = summarize(resumed, out, protocol)
    draw(aggregate, out, "compositional", "evidence_group_coverage",
         "组合题 · 必要证据组覆盖", "组覆盖率", "01_compositional_evidence_coverage")
    draw(aggregate, out, "single_clause", "ndcg_10",
         "单条款题 · 排序表现", "nDCG@10", "02_single_clause_ranking")
    client = Neo4jGraphClient(Neo4jConfig.from_env(root))
    online, _ = client.probe_availability()
    graph_status = None
    if online:
        graph_status = client.run_cypher_query(
            "MATCH ()-[r:CLAUSE_RELATION {p14_build_tag: $tag}]->() "
            "RETURN r.review_status AS review_status, count(r) AS n ORDER BY review_status",
            {"tag": "1.0.0-p14"})
    old_stage = older_stage_audit(root, client, online)
    deltas = {r["metric"]: r for r in paired if r["split"] == "test" and r["scope"] == "compositional"
              and r["method"] == "E4-5"}
    result = dict(
        corpus=audit, evaluation=evidence_audit, older_stage_evidence=old_stage,
        neo4j_p14_relation_status=graph_status, e45_vs_e42_compositional_test=deltas,
        manual_review_available=False, reviewed_edge_precision=None,
        independent_expansion_evaluation="blocked_missing_independent_human_review",
        status="prior_question_budget_regression",
        inputs=dict(observations_sha256=sha256_file(out / "observations.jsonl"),
                    benchmark_sha256=sha256_file(root / "data/benchmark/research/normative_benchmark.jsonl")),
    )
    write_json(out / "followup_audit.json", result)
    print(json.dumps({
        "corpus": audit, "evaluation": evidence_audit, "neo4j": graph_status,
        "comparison": {metric: deltas[metric] for metric in ("evidence_group_coverage", "ndcg_10")},
    }, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()

