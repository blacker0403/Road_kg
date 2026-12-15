"""P4 end-to-end knowledge extraction, validation, DuckDB sync, and reporting pipeline."""

from __future__ import annotations

import csv
import json
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import duckdb
import pandas as pd
import pyarrow as pa
import pyarrow.parquet as pq
import yaml

from pavement_knowledge.config import find_project_root, load_config
from pavement_knowledge.ontology.schema import fields, load_schema, validate_values

from .cost_life_extractor import extract_cost_and_life_references
from .domain_knowledge import build_distress_and_treatment_knowledge
from .rules_engine import (
    ALLOWED_LOGICS,
    ALLOWED_MISSING_POLICIES,
    ALLOWED_MODALITIES,
    ALLOWED_OPERATORS,
    ALLOWED_REVIEW_STATUSES,
    RULE_FIELD_SPECS,
    build_rule_sets_and_conflicts,
    validate_rule_record,
)
from .standards_parser import (
    MISSING_REFERENCED_STANDARDS,
    TRANSFORM_VERSION,
    extract_standards_and_clauses,
)


@dataclass
class KnowledgeExtractionSummary:
    standards_count: int
    clauses_count: int
    tables_count: int
    formulas_count: int
    distress_count: int
    treatment_count: int
    cost_ref_count: int
    life_ref_count: int
    active_rules_count: int
    pending_rules_count: int
    conflict_rules_count: int
    synthetic_rules_count: int
    pending_review_queue_count: int
    rule_conflicts_count: int


def _write_jsonl(path: Path, rows: list[dict[str, Any]]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8") as f:
        for row in rows:
            f.write(json.dumps(row, ensure_ascii=False) + "\n")


def _sync_table_to_parquet_and_duckdb(
    con: duckdb.DuckDBPyConnection,
    processed_dir: Path,
    table_name: str,
    pk_col: str,
    rows: list[dict[str, Any]],
    arrow_schema: pa.Schema,
) -> None:
    """Write deterministic Parquet and mirror into DuckDB with PRIMARY KEY and exact bit_xor(hash(t)) parity."""
    pq_path = processed_dir / f"{table_name}.parquet"
    pq_path.parent.mkdir(parents=True, exist_ok=True)
    arrow_tbl = pa.Table.from_pylist(rows, schema=arrow_schema)
    pq.write_table(arrow_tbl, pq_path)

    # Infer exact DuckDB column types from read_parquet(?) so bit_xor(hash(t)) matches 100%
    col_defs: list[str] = []
    for col_name, col_type, *_ in con.execute("DESCRIBE SELECT * FROM read_parquet(?)", [str(pq_path)]).fetchall():
        pk_clause = " PRIMARY KEY" if col_name == pk_col else ""
        col_defs.append(f'"{col_name}" {col_type}{pk_clause}')
    con.execute(f'DROP TABLE IF EXISTS "{table_name}"')
    con.execute(f'CREATE TABLE "{table_name}" ({", ".join(col_defs)})')
    con.execute(f'INSERT INTO "{table_name}" SELECT * FROM read_parquet(?)', [str(pq_path)])

    chk_db = con.execute(f'SELECT count(*), bit_xor(hash(t)) FROM "{table_name}" t').fetchone()
    chk_pq = con.execute("SELECT count(*), bit_xor(hash(t)) FROM read_parquet(?) t", [str(pq_path)]).fetchone()
    if chk_db != chk_pq:
        raise RuntimeError(f"DuckDB/Parquet hash parity failed for {table_name}: {chk_db} != {chk_pq}")


def _validate_against_ontology_entity(
    schema: dict[str, Any],
    label: str,
    raw_records: list[dict[str, Any]],
) -> None:
    spec = schema["entities"][label]
    allowed = fields(schema, spec, True)
    for rec in raw_records:
        projected = {k: v for k, v in rec.items() if k in allowed and v is not None}
        projected["knowledge_kind"] = spec["default_knowledge_kind"]
        validate_values(schema, spec, projected, node=True)


def run_p4_pipeline(root: Path | None = None) -> KnowledgeExtractionSummary:
    project_root = (root or find_project_root()).resolve()
    cfg = load_config(root=project_root)
    schema = load_schema(project_root / "ontology")

    manifest_path = project_root / cfg.paths.audit_output_dir / "source_manifest.csv"
    with manifest_path.open(encoding="utf-8-sig", newline="") as f:
        manifest_rows = list(csv.DictReader(f))
    known_sources = {r["source_id"] for r in manifest_rows}

    # 1. Extract Standards & Clauses (P4.1)
    standards, clauses = extract_standards_and_clauses(project_root, manifest_path)
    known_clauses = {c["id"] for c in clauses}

    # 2. Extract Cost & Life References + DOCX Matrices (P4.3)
    docx_bundle = extract_cost_and_life_references(project_root)
    cost_refs = docx_bundle["cost_references"]
    life_refs = docx_bundle["life_references"]

    # 3. Build & Validate Executable Applicability Rules + Conflict Registry (P4.4)
    known_treatments = {t["id"] for t in schema["treatments"]}
    rule_sets, rule_conflicts = build_rule_sets_and_conflicts(clauses, docx_bundle["docx_matrices"])
    all_rules_flat: list[dict[str, Any]] = []
    for group_rules in rule_sets.values():
        for r in group_rules:
            ref_inds = validate_rule_record(r, known_treatments, known_clauses, known_sources)
            r["referenced_indicators"] = sorted(ref_inds)
            all_rules_flat.append(r)

    real_rules = [r for r in all_rules_flat if not r["synthetic"]]

    # 4. Query historical event counts from DuckDB (read-only first)
    duckdb_path = project_root / cfg.paths.duckdb_path
    with duckdb.connect(str(duckdb_path), read_only=True) as ro_con:
        hist_counts = dict(
            ro_con.execute("SELECT treatment_id, count(*) FROM maintenance_events GROUP BY 1").fetchall()
        )

    # 5. Build Distress & Treatment Knowledge Base (P4.2)
    distress_kb, treatment_kb, applicable_to_edges = build_distress_and_treatment_knowledge(
        schema=schema,
        clauses=clauses,
        cost_refs=cost_refs,
        life_refs=life_refs,
        rules=real_rules,
        historical_event_counts=hist_counts,
    )

    # 6. Validate all P4 entities against P3 Ontology Schema!
    _validate_against_ontology_entity(schema, "Standard", standards)
    _validate_against_ontology_entity(schema, "Clause", clauses)
    _validate_against_ontology_entity(schema, "DistressType", distress_kb)
    _validate_against_ontology_entity(schema, "Treatment", treatment_kb)
    _validate_against_ontology_entity(schema, "CostReference", cost_refs)
    _validate_against_ontology_entity(schema, "ServiceLifeReference", life_refs)
    _validate_against_ontology_entity(schema, "ApplicabilityRule", real_rules)

    # 7. Write JSONL deliverables in data/processed/
    processed_dir = project_root / cfg.paths.processed_dir
    _write_jsonl(processed_dir / "standards.jsonl", standards)
    _write_jsonl(processed_dir / "clauses.jsonl", clauses)
    _write_jsonl(processed_dir / "distress_knowledge.jsonl", distress_kb)
    _write_jsonl(processed_dir / "treatment_knowledge.jsonl", treatment_kb)

    # 8. Sync Parquet + DuckDB tables (preserving 100% parity for P3 ontology audit!)
    cost_schema = pa.schema(
        [
            ("cost_ref_id", pa.string()),
            ("id", pa.string()),
            ("knowledge_kind", pa.string()),
            ("treatment_id", pa.string()),
            ("raw_measure_header", pa.string()),
            ("raw_price_text", pa.string()),
            ("price_min", pa.float64()),
            ("price_max", pa.float64()),
            ("raw_unit", pa.string()),
            ("normalized_unit_status", pa.string()),
            ("reference_thickness_cm", pa.float64()),
            ("raw_thickness_text", pa.string()),
            ("pavement_type", pa.string()),
            ("condition_variant", pa.string()),
            ("price_year", pa.int64()),
            ("is_reference_only", pa.bool_()),
            ("source_table_code", pa.string()),
            ("source_clause_id", pa.string()),
            ("source_id", pa.string()),
            ("relative_path", pa.string()),
            ("source_locator", pa.string()),
            ("file_sha256", pa.string()),
            ("review_status", pa.string()),
            ("audit_note", pa.string()),
            ("transform_version", pa.string()),
        ]
    )
    life_schema = pa.schema(
        [
            ("life_ref_id", pa.string()),
            ("id", pa.string()),
            ("knowledge_kind", pa.string()),
            ("treatment_id", pa.string()),
            ("raw_measure_header", pa.string()),
            ("raw_life_text", pa.string()),
            ("life_min_years", pa.float64()),
            ("life_max_years", pa.float64()),
            ("is_open_upper_bound", pa.bool_()),
            ("reference_thickness_text", pa.string()),
            ("pavement_type", pa.string()),
            ("is_reference_only", pa.bool_()),
            ("source_table_code", pa.string()),
            ("source_clause_id", pa.string()),
            ("source_id", pa.string()),
            ("relative_path", pa.string()),
            ("source_locator", pa.string()),
            ("file_sha256", pa.string()),
            ("review_status", pa.string()),
            ("audit_note", pa.string()),
            ("transform_version", pa.string()),
        ]
    )
    rules_flat_for_db = [
        {
            **{k: v for k, v in r.items() if k not in ("conditions_ast", "referenced_indicators")},
            "conditions_ast_json": json.dumps(r["conditions_ast"], ensure_ascii=False, sort_keys=True),
            "referenced_indicators_json": json.dumps(r["referenced_indicators"], ensure_ascii=False),
        }
        for r in real_rules
    ]
    rules_db_schema = pa.schema(
        [
            ("id", pa.string()),
            ("rule_id", pa.string()),
            ("knowledge_kind", pa.string()),
            ("treatment_id", pa.string()),
            ("rule_modality", pa.string()),
            ("logic_operator", pa.string()),
            ("conditions_ast_json", pa.string()),
            ("referenced_indicators_json", pa.string()),
            ("missing_field_policy", pa.string()),
            ("standard_id", pa.string()),
            ("standard_version", pa.string()),
            ("effective_year", pa.int64()),
            ("valid_from", pa.string()),
            ("source_clause_id", pa.string()),
            ("source_clause_number", pa.string()),
            ("source_id", pa.string()),
            ("source_locator", pa.string()),
            ("applicable_scope", pa.string()),
            ("priority", pa.int64()),
            ("raw_source_excerpt", pa.string()),
            ("synthetic", pa.bool_()),
            ("review_status", pa.string()),
            ("review_basis", pa.string()),
            ("conflict_note", pa.string()),
            ("transform_version", pa.string()),
        ]
    )

    with duckdb.connect(str(duckdb_path), read_only=False) as rw_con:
        _sync_table_to_parquet_and_duckdb(rw_con, processed_dir, "cost_references", "cost_ref_id", cost_refs, cost_schema)
        _sync_table_to_parquet_and_duckdb(rw_con, processed_dir, "life_references", "life_ref_id", life_refs, life_schema)
        _sync_table_to_parquet_and_duckdb(rw_con, processed_dir, "applicability_rules", "rule_id", rules_flat_for_db, rules_db_schema)

    # 9. Write ontology/rules/*.yaml
    rules_dir = project_root / "ontology" / "rules"
    rules_dir.mkdir(parents=True, exist_ok=True)
    dsl_spec_doc = {
        "dsl_version": TRANSFORM_VERSION,
        "description": "高速公路养护工法条件化适用性规则确定性AST/DSL规范（严禁执行任意字符串代码）",
        "allowed_operators": sorted(ALLOWED_OPERATORS),
        "allowed_logic_combinators": sorted(ALLOWED_LOGICS),
        "allowed_modalities": sorted(ALLOWED_MODALITIES),
        "allowed_missing_policies": sorted(ALLOWED_MISSING_POLICIES),
        "review_lifecycle": ["draft", "pending_review", "approved", "active", "conflict", "rejected"],
        "allowed_review_statuses": sorted(ALLOWED_REVIEW_STATUSES),
        "fields": {
            k: {
                fk: (sorted(fv) if isinstance(fv, set) else fv)
                for fk, fv in v.items()
            }
            for k, v in RULE_FIELD_SPECS.items()
        },
    }
    (rules_dir / "rule_dsl_schema.yaml").write_text(
        yaml.safe_dump(dsl_spec_doc, allow_unicode=True, sort_keys=False),
        encoding="utf-8",
    )
    for fname, rlist in rule_sets.items():
        payload = {
            "rule_set": fname,
            "transform_version": TRANSFORM_VERSION,
            "rule_count": len(rlist),
            "rules": rlist,
        }
        (rules_dir / f"{fname}.yaml").write_text(
            yaml.safe_dump(payload, allow_unicode=True, sort_keys=False),
            encoding="utf-8",
        )

    # 10. Build pending_review.jsonl & rule_conflicts.csv in results/knowledge/
    knowledge_res_dir = project_root / "results" / "knowledge"
    knowledge_res_dir.mkdir(parents=True, exist_ok=True)

    pending_queue: list[dict[str, Any]] = []
    for s in standards:
        if s["review_status"] in {"pending_review", "conflict"}:
            pending_queue.append(
                {
                    "queue_item_type": "standard_document",
                    "entity_id": s["id"],
                    "review_status": s["review_status"],
                    "summary": f"{s['claimed_standard_code']} -> 实际:{s['standard_code']} ({s['validity_status']})",
                    "source_locator": s["relative_path"],
                    "reason": s["audit_note"],
                }
            )
    for cr in cost_refs:
        if cr["review_status"] in {"pending_review", "conflict"}:
            pending_queue.append(
                {
                    "queue_item_type": "cost_reference",
                    "entity_id": cr["id"],
                    "review_status": cr["review_status"],
                    "summary": f"{cr['treatment_id']} {cr['raw_price_text']} (raw_unit={cr['raw_unit']})",
                    "source_locator": cr["source_locator"],
                    "reason": cr["audit_note"],
                }
            )
    for t in treatment_kb:
        if t["review_status"] in {"pending_review", "conflict"}:
            pending_queue.append(
                {
                    "queue_item_type": "treatment_concept",
                    "entity_id": t["id"],
                    "review_status": t["review_status"],
                    "summary": f"{t['standard_name']} (in_historical_data={t['in_historical_data']})",
                    "source_locator": "ontology/treatment_taxonomy.yaml",
                    "reason": t["limitations_and_exclusions"],
                }
            )
    for r in real_rules:
        if r["review_status"] in {"pending_review", "conflict"}:
            pending_queue.append(
                {
                    "queue_item_type": "applicability_rule",
                    "entity_id": r["rule_id"],
                    "review_status": r["review_status"],
                    "summary": f"{r['treatment_id']} [{r['rule_modality']}] ({r['standard_version']} {r['source_clause_number']})",
                    "source_locator": r["source_locator"],
                    "reason": r["review_basis"],
                }
            )
    _write_jsonl(knowledge_res_dir / "pending_review.jsonl", pending_queue)
    _write_jsonl(knowledge_res_dir / "rule_conflicts.jsonl", rule_conflicts)
    pd.DataFrame(rule_conflicts).to_csv(
        knowledge_res_dir / "rule_conflicts.csv", index=False, encoding="utf-8-sig"
    )

    # 11. Generate comprehensive P4 Knowledge Extraction & Audit Report
    _write_knowledge_report(
        report_path=knowledge_res_dir / "knowledge_extraction_report.md",
        standards=standards,
        clauses=clauses,
        distress_kb=distress_kb,
        treatment_kb=treatment_kb,
        cost_refs=cost_refs,
        life_refs=life_refs,
        rule_sets=rule_sets,
        rule_conflicts=rule_conflicts,
        pending_queue=pending_queue,
        applicable_to_edges=applicable_to_edges,
    )

    return KnowledgeExtractionSummary(
        standards_count=len(standards),
        clauses_count=len(clauses),
        tables_count=sum(1 for c in clauses if c["clause_type"] == "table"),
        formulas_count=sum(1 for c in clauses if c["clause_type"] == "formula"),
        distress_count=len(distress_kb),
        treatment_count=len(treatment_kb),
        cost_ref_count=len(cost_refs),
        life_ref_count=len(life_refs),
        active_rules_count=len(rule_sets["verified_standard_rules"]),
        pending_rules_count=len(rule_sets["docx_pending_rules"]),
        conflict_rules_count=len(rule_sets["conflict_rules"]),
        synthetic_rules_count=len(rule_sets["synthetic_examples"]),
        pending_review_queue_count=len(pending_queue),
        rule_conflicts_count=len(rule_conflicts),
    )


def _write_knowledge_report(
    report_path: Path,
    standards: list[dict[str, Any]],
    clauses: list[dict[str, Any]],
    distress_kb: list[dict[str, Any]],
    treatment_kb: list[dict[str, Any]],
    cost_refs: list[dict[str, Any]],
    life_refs: list[dict[str, Any]],
    rule_sets: dict[str, list[dict[str, Any]]],
    rule_conflicts: list[dict[str, Any]],
    pending_queue: list[dict[str, Any]],
    applicable_to_edges: list[dict[str, Any]],
) -> None:
    lines: list[str] = [
        "# P4 规范、病害、工法、费用和规则知识库抽取与审核报告",
        "",
        f"- 构建版本：`{TRANSFORM_VERSION}`",
        f"- 登记规范及项目参考资料：**{len(standards)}** 份（其中已核实现行/定期实施行业标准 6 份、缺印发日期地方办法 1 份、项目附录参考 1 份、**文件内容冲突误标 1 份**）",
        f"- 结构化切分条款与图表单元：**{len(clauses)}** 条（含章节标题 `{sum(1 for c in clauses if c['clause_type']=='section_header')}`、正文条款 `{sum(1 for c in clauses if c['clause_type']=='text_clause')}`、结构化表格 `{sum(1 for c in clauses if c['clause_type']=='table')}`、公式 `{sum(1 for c in clauses if c['clause_type']=='formula')}`、条文说明 `{sum(1 for c in clauses if c['clause_type']=='commentary')}`）",
        f"- 病害及修补痕迹知识条目：**{len(distress_kb)}** 项（沥青 13 项、水泥 12 项，两套体系严格隔离）",
        f"- 养护工法知识条目：**{len(treatment_kb)}** 项（历史实测事件出现 `{sum(1 for t in treatment_kb if t['in_historical_data'])}` 项优先，费用表及词典扩展概念 `{sum(1 for t in treatment_kb if not t['in_historical_data'])}` 项；含条件化病害关联边 `{len(applicable_to_edges)}` 条）",
        f"- 参考费用记录：**{len(cost_refs)}** 条（全部强制 `is_reference_only=True`，`price_year=None`）",
        f"- 一般使用年限参考记录：**{len(life_refs)}** 条（全部强制 `is_reference_only=True`，含开放上限 `6年以上`）",
        f"- 可执行适用性规则：已核实启用(`active`) **{len(rule_sets['verified_standard_rules'])}** 条、待复核(`pending_review`) **{len(rule_sets['docx_pending_rules'])}** 条、冲突禁用(`conflict`) **{len(rule_sets['conflict_rules'])}** 条、单元测试合成样例(`synthetic=True, draft`) **{len(rule_sets['synthetic_examples'])}** 条",
        f"- 待人工审核队列（`pending_review.jsonl`）：**{len(pending_queue)}** 项；显式登记规则与标准冲突：**{len(rule_conflicts)}** 组",
        "",
        "## 1. 规范文档登记与关键审计发现（P4.1）",
        "",
        "| 标准ID | 标称编号 | 实际正文编号与名称 | 发布日期 | 实施日期 | 替代旧标 | 有效状态 | 审核状态 | 条款数(表/式) |",
        "|---|---|---|---|---|---|---|---|---:|",
    ]
    for s in standards:
        lines.append(
            f"| `{s['id']}` | `{s['claimed_standard_code']}` | `{s['standard_code']}` {s['title']} | "
            f"{s['publish_date'] or '未注明'} | {s['effective_date'] or '未注明'} | "
            f"{s['supersedes_code'] or '—'} | `{s['validity_status']}` | `{s['review_status']}` | "
            f"{s['clause_count']} ({s['table_count']}/{s['formula_count']}) |"
        )

    lines.extend(
        [
            "",
            "### 关键合规与真实性拦截说明",
            "1. **`JTG 5210-2018 公路技术状况评定标准.md` 正文张冠李戴冲突（`CONF_006`）**：该文件 YAML 头写为 `JTG 5210-2018`，但实际正文（第10–18行及第1.0.2条）为 **`JTG 5211—2024 农村公路技术状况评定标准`**（仅适用于三级及以下农村公路，二级及以上应按 JTG 5210 执行）。已将该文档及抽取出的全部条款标记为 `review_status='conflict'`，严禁将其农村公路阈值套用于高速公路；同时将真正的 `JTG 5210-2018` 列入缺失资料清单。",
            "2. **`JTG/T 5310-2026 公路养护决策技术规范` 生效时点管控**：2026-03-25 发布、**2026-06-01 实施**。对于本研究 2020—2025 年历史工程回测与 `as-of` 查询，严格按 `effective_year=2026` 过滤，防止未来规范穿越泄漏。",
            "3. **`广东省高速公路养护管理办法` 印发日期缺失处理**：文本第四十五条仅写“自印发之日起施行，有效期五年”，无具体印发日期，严格遵守“未经核实不认定现行有效”，标记 `validity_status='unverified_issue_date'`、`review_status='pending_review'`。",
            "",
            "### 待补充外引规范清单（绝不虚构条款填充）",
            "",
            "| 引用编号 | 标准名称 | 引用位置 | 当前影响与处理边界 |",
            "|---|---|---|---|",
        ]
    )
    for ms in MISSING_REFERENCED_STANDARDS:
        lines.append(
            f"| `{ms['standard_code']}` | {ms['title']} | {ms['referenced_by']} | {ms['impact']} |"
        )

    lines.extend(
        [
            "",
            "## 2. 参考造价与一般使用年限核对表（P4.3）",
            "",
            "| 费用ID | 工法ID | 原表列头 | 厚度(cm) | 变体/路面条件 | 原文价格 | 单价区间 | 原始单位 | 审核状态 |",
            "|---|---|---|---:|---|---|---|---|---|",
        ]
    )
    for cr in cost_refs:
        thk = f"{cr['reference_thickness_cm']:g}" if cr["reference_thickness_cm"] is not None else "—"
        variant_md = str(cr["condition_variant"]).replace("|", "/")
        lines.append(
            f"| `{cr['id']}` | `{cr['treatment_id']}` | {cr['raw_measure_header']} | {thk} | "
            f"{variant_md} | `{cr['raw_price_text']}` | {cr['price_min']:g}–{cr['price_max']:g} | "
            f"`{cr['raw_unit']}` | `{cr['review_status']}` |"
        )

    lines.extend(
        [
            "",
            "### 使用年限参考抽样核验",
            "- 超级微表（`TRT_SUPER_MICRO_SURFACING`）：`1.0cm` / `35元/m2` / `4~5年`（`表A.1-2`）",
            "- HET-P（`TRT_HET_P`）：`2.0~3.0cm` / `70-75元/m2` / `6年以上`（`is_open_upper_bound=True`，`life_max_years=None`，`表A.1-3`）",
            "- UTAC（`TRT_UTAC`）：原文 `2cm的55元/m1左右`，严格保留 `raw_unit='元/m1'`、`review_status='pending_review'`，未自动篡改为 `元/m²`。",
            "",
            "## 3. 规则冲突与版本差异登记表（P4.4）",
            "",
            "| 冲突ID | 类型 | 涉及主题 | 来源A及主张 | 来源B及主张 | 处置策略 |",
            "|---|---|---|---|---|---|",
        ]
    )
    for cf in rule_conflicts:
        lines.append(
            f"| `{cf['conflict_id']}` | `{cf['conflict_type']}` | {cf['subject']} | "
            f"{cf['source_a']}：{cf['source_a_claim']} | {cf['source_b']}：{cf['source_b_claim']} | {cf['handling_policy']} |"
        )

    lines.extend(
        [
            "",
            "## 4. 已核实启用规则原文抽样核对（Active Rules）",
            "",
            "| 规则ID | 工法ID | 模态 | 标准版本与条款 | 原文摘录 |",
            "|---|---|---|---|---|",
        ]
    )
    for r in rule_sets["verified_standard_rules"]:
        lines.append(
            f"| `{r['rule_id']}` | `{r['treatment_id']}` | `{r['rule_modality']}` | "
            f"`{r['standard_version']}` `{r['source_clause_number']}` | {r['raw_source_excerpt']} |"
        )

    report_path.write_text("\n".join(lines) + "\n", encoding="utf-8")
