"""A1 evidence lookup and A2 evidence-bounded inference and testing plans."""
from collections import Counter
from dataclasses import asdict
from functools import lru_cache
import json

import pandas as pd

from pavement_knowledge.knowledge_v4_1 import load_config
from pavement_knowledge.knowledge_v4_1.combinatorial_voi import PackagePlanner
from pavement_knowledge.knowledge_v4_1.deontic_screening import Screening
from pavement_knowledge.knowledge_v4_1.network_adapter import NetworkAdapter, maintenance_triage
from pavement_knowledge.prediction_v3_1.panel_adapter import PanelForecastAdapter

from . import CONFIG, EMPTY, MOUNT, ROAD
from .data_onboarding import L1_KEYS, SCORES
from .evidence_selector import search
from .engineering_facts import imported_facts, mounted_facts
from .registry import output, tool
from .regional_assessment import assessment as assess_region
from .tools_prediction_v3_2 import available_v3_2, load_v3_2_unit_evidence
from .workspace_manager import WorkspaceManager, records, select_rows

FACT_NAMES = {"pci_standard_t": "pci", "rqi_t": "rqi", "rdi_t": "rdi", "sri_t": "sri",
              "pbi_t": "pbi", "pwi_t": "pwi", "pqi_t": "pqi", "pssi_t": "pssi"}
LISTS = ["l2_missing", "min_verification_set", "obstacles", "advisory_deviations", "advisory_gaps",
         "pretreatment_codes"]


@tool
def search_domain_knowledge(query, project_id=EMPTY, top_k=5, char_budget=CONFIG["pcst"]["char_budget"],
                            *, projects_root=None):
    from .portfolio_v2.lookup import lookup, topic
    if subject := topic(query):
        meta = WorkspaceManager(projects_root).get_project(project_id)
        packet = lookup(meta, subject, top_k, char_budget)
        if packet:
            return output(packet, "已核对养护对策库、原表和关联条文。",
                          mode="live_inference",source="local_corpus",units="元/㎡、年，项目试算参数与规范原文分列",
                          refs=packet["verified_anchors"],dependencies=["approved_clause_graph","check_span","countermeasures_v2"])
    packed = search(query, top_k, char_budget, include_cases=project_id == ROAD)
    return output(packed, f"打包 {len(packed['cards'])} 条证据，逐字核验 {len(packed['verified_anchors'])} 处。",
                  mode="live_inference", source="local_corpus", units="原文字符，限已核验的条款与规则",
                  refs=packed["verified_anchors"], dependencies=["BM25", "approved_clause_graph", "pack_pcst", "check_span"])


@tool
def query_engineering_facts(project_id, route_id=None, segment_id=None, *, as_of_year=None, limit=10,
                            assessment=False, readiness=False, direction_code=None, region=None,
                            projects_root=None):
    if assessment and readiness:
        raise ValueError("路况评价和建库检查请分别查询。")
    if assessment or readiness:
        if project_id == ROAD:
            raise ValueError("地区路况统计使用已导入项目的原表指标。")
        manager = WorkspaceManager(projects_root)
        meta = manager.get_project(project_id)
        data = assess_region(manager, meta, route_id=route_id, segment_id=segment_id, as_of_year=as_of_year,
                             direction_code=direction_code, region=region, readiness=readiness)
        refs = [meta.source_sha256 or meta.data_version, *data["source_sheets"]]
        if readiness:
            check = data["readiness"]
            return output(data, f"{data['as_of_year']} 年检查 {data['unit_count']} 个单元，"
                          f"其中 {check['pricing']} 个具备排序和计价基础字段。",
                          mode="archived_query", source="project_parquet", refs=refs, missing=check["missing"],
                          units="按检测单元逐行核查，分阶段统计同一行内齐全的字段",
                          uncertainty={"readiness": "仅核对字段，不代表通过工法筛查或预算试排。"})
        refs.extend("material:" + m["id"] + "#" + m["passage"]["locator"] for m in data["materials"])
        return output(data, f"{data['as_of_year']} 年完整统计 {data['unit_count']} 个单元，"
                      f"关联 {len(data['materials'])} 份地区资料。", mode="archived_query", source="project_parquet",
                      units="原表实测分值，按有效检测单元等权，分级沿用原表", refs=refs,
                      uncertainty={"regional_materials": "供核查，不自动写入评分、规则或预算"})
    if region or direction_code:
        raise ValueError("按政区或方向统计时，请使用地区路况评价。")
    args = route_id, segment_id, as_of_year, limit
    if project_id == ROAD:
        layers, conflicts = mounted_facts(*args)
        source = "duckdb_read_only"
    else:
        layers, conflicts = imported_facts(WorkspaceManager(projects_root), project_id, *args)
        source = "project_parquet"
    missing = [k for k, v in layers.items() if not v]
    if "distress_items" in missing and any(r.get("distress_observation_status") == "inspected_no_distress"
                                           for r in layers["historical_metrics"]):
        missing.remove("distress_items")
    refs = sorted({r["source_record_id"] for rows in layers.values() for r in rows if r.get("source_record_id")})
    result = dict(**layers, conflicts=conflicts, layer_counts={k: len(v) for k, v in layers.items()})
    if project_id == ROAD and segment_id is not None and available_v3_2():
        result["v3_2_evidence"] = load_v3_2_unit_evidence(segment_id, as_of_year=as_of_year)
    return output(result, f"{len(layers['units'])} 个单元，{len(conflicts)} 条冲突记录。",
                  mode="archived_query", source=source, units="米桩及各表原始空间粒度",
                  refs=refs, missing=missing, uncertainty={"missing_history_is_unknown": True,
                      "year_filter": ("through observation and source years; actual availability may be unknown"
                                      if as_of_year is not None else "unfiltered; construction order may be unknown")})


def read_matrix(route_ids=None, segment_ids=None, *, candidate_field=None):
    filters = [(k, "in", list(v)) for k, v in (("route_id", route_ids), ("segment_id", segment_ids))
               if v is not None]
    if candidate_field:
        filters.append((candidate_field, "=", True))
    return pd.read_parquet(MOUNT["matrix"], filters=filters or None)


def mounted_observations(matrix):
    keys = ["segment_id", "route_id", "direction_code", "lane_code", "start_m", "end_m",
            "source_record_id", "detail_id"]
    one = matrix.drop_duplicates("segment_id").reset_index(drop=True)
    facts = pd.DataFrame(one.screening_inputs.map(json.loads).tolist())
    return pd.concat([one[keys], facts], axis=1)


@lru_cache(maxsize=1)
def _engine():
    return Screening()


def screening_engine(meta):
    aliases = {k: v for k, v in meta.overrides.get("treatment_overrides", {}).items()
               if isinstance(v, dict) and v.get("rule_treatment")}
    if not aliases:
        return _engine()
    cfg = load_config()
    for tid, spec in aliases.items():
        parent = spec["rule_treatment"]
        if tid in cfg["treatment_catalog"]:
            raise ValueError("Cannot rebind an existing reviewed method")
        cfg["treatment_catalog"][tid] = cfg["treatment_catalog"][parent] | {"rule_treatment": parent}
    return Screening(cfg)


def _observations(df, engine):
    frame = df.rename(columns=FACT_NAMES)
    # Preserve special/unknown structures in the engineering network. A rule with
    # a narrower vocabulary receives no evidence for that predicate.
    if "structure_category" in frame:
        values = frame.structure_category
        frame["structure_category"] = values.where(values.isin(engine.config["domains"]["structure_category"]))
    return frame


def complete_network(df, engine, boundary):
    return NetworkAdapter.from_dataframe(_observations(df, engine), engine.config, boundary)


def _inspection_needs(project_id, manager, routes, segments, candidates, *, units=None):
    """Unpriced network inspections stay separate from funded treatment test orders."""
    missing, omitted = [], 0
    if project_id == ROAD:
        path = MOUNT["matrix"].with_name("network_triage_queues_v4_1.csv")
        df = pd.read_csv(path, usecols=["route_id", "segment_id", "maintenance_triage", "full_5_inspection_required"])
        df = select_rows(df[df.full_5_inspection_required], routes, segments)
        pending = dict(zip(df.segment_id, df.maintenance_triage))
        if pending:
            units = pd.read_parquet(MOUNT["observations"], columns=["segment_id", *SCORES],
                                    filters=[("segment_id", "in", list(pending))])
    else:
        if units is None:
            units = select_rows(manager.units(project_id), routes, segments)
        df = units.copy()
        gaps = df.reindex(columns=L1_KEYS).isna()
        omitted = int(gaps.any(axis=1).sum())
        missing = list(gaps.columns[gaps.any()]) if len(df) else ["current_year_observations"]
        pending = {}
        if not df.empty:
            for key in ("highway_grade", "pavement_type"):
                if key not in df:
                    df[key] = "unknown"
            panel = PanelForecastAdapter().adapt(df)
            fallback = panel[panel.input_mode.eq("pci_fallback")]
            for row in records(fallback[["segment_id", "pci_standard_t", "rqi_t", "rdi_t"]].rename(columns=FACT_NAMES)):
                sid = row["segment_id"]
                queue = maintenance_triage({k: v for k, v in row.items() if v is not None}, sid in candidates,
                                           "pci_fallback")
                if queue != "routine_monitoring":
                    pending[sid] = queue
    gaps = {}
    if pending:
        scores = units.set_index("segment_id").reindex(index=list(pending), columns=SCORES)
        gaps = {k: scores.index[scores[k].isna()].tolist() for k in SCORES if scores[k].isna().any()}
    return dict(l1_inspection_count=len(pending), l1_inspections=pending, l1_inspection_cost_yuan=None,
                l1_queue_counts=dict(Counter(pending.values())), l1_missing_by_field=gaps,
                omitted_units=omitted, missing_l1_inputs=missing)


def _inspection_fields(needs):
    return [*needs["missing_l1_inputs"], *(["full_5_inspection"] if needs["l1_inspection_count"] else []),
            *needs["l1_missing_by_field"]]


def decision_row(unit, d):
    row = asdict(d)
    row.pop("hard_terms")
    row.pop("mandatory_missing")
    return dict(segment_id=unit.segment_id, route_id=unit.route_id, candidate=unit.candidate,
                candidate_inclusive=unit.candidate_inclusive, candidate_state=unit.candidate_state,
                source_record_id=unit.source_record_id, U_hard=d.U_hard, l2_verified=d.l2_verified,
                requires_pretreatment=d.requires_pretreatment, **row)


@tool
def run_deontic_screening(project_id, route_id=None, segment_id=None, treatment_id=None, *,
                          route_ids=None, segment_ids=None, overrides=None, execution_mode=None,
                          boundary="strict_upper_open", limit=20, projects_root=None):
    routes = [route_id] if route_id else route_ids
    segments = [segment_id] if segment_id else segment_ids
    manager = WorkspaceManager(projects_root)
    mode = execution_mode or ("archived_query" if project_id == ROAD and not overrides and
                              boundary == "strict_upper_open" else "live_inference")
    if mode not in ("archived_query", "live_inference", "counterfactual"):
        raise ValueError("Unknown screening mode")
    if mode == "archived_query" and (project_id != ROAD or overrides or boundary != "strict_upper_open"):
        raise ValueError("Changed observations or boundary require live screening")
    coverage = {}
    if project_id == ROAD:
        matrix = read_matrix(routes, segments)
        if mode == "archived_query":
            units = matrix.drop_duplicates("segment_id")
            coverage = dict(scope_unit_count=len(units), candidate_count=int(units.candidate.sum()))
        matrix = matrix[matrix.segment_id.isin(matrix.segment_id.drop_duplicates().head(limit))]
        df = mounted_observations(matrix)
    else:
        scoped = select_rows(manager.units(project_id), routes, segments)
        df = scoped.head(limit).copy()
    missing = [k for k in L1_KEYS if k not in df or df[k].isna().any()]
    changed = boundary != "strict_upper_open"
    if mode == "archived_query":
        rows = records(matrix)
        for row in rows:
            for key in LISTS + ["screening_inputs"]:
                row[key] = json.loads(row[key])
    else:
        engine = screening_engine(manager.get_project(project_id))
        if boundary not in engine.config["matrix_boundary_conventions"]:
            raise ValueError(f"Unknown boundary convention: {boundary}")
        df = _observations(df, engine)
        changes = {FACT_NAMES.get(k, k): v for k, v in (overrides or {}).items()}
        for field, value in changes.items():
            if field not in engine.layers:
                raise ValueError(f"Unknown screening observation: {field}")
            default = engine.config["field_defaults"].get(field)
            original = df[field] if field in df else pd.Series(default, index=df.index, dtype=object)
            if default is not None:
                original = original.fillna(default)
                value = default if value is None else value
            same = original.isna() if value is None else original.eq(value).fillna(False)
            changed |= not same.all()
            df[field] = value
        if mode == "counterfactual" and not changed:
            raise ValueError("Counterfactual screening requires a changed observation or boundary")
        missing = [k for k in L1_KEYS if k not in df or df[k].isna().any()]
        complete = df.reindex(columns=L1_KEYS).notna().all(axis=1)
        rows = []
        if complete.any():
            for unit in NetworkAdapter.from_dataframe(df[complete], engine.config, boundary):
                rows.extend(decision_row(unit, d) for d in engine.screen_unit(unit))
        for obs in records(df[~complete]):
            facts = {k: v for k, v in obs.items() if k in engine.layers and v is not None}
            methods = engine.treatments_for(facts["pavement_type"]) if "pavement_type" in facts else engine.catalog
            for tid in methods:
                d = engine.screen(tid, facts)
                fields = asdict(d)
                fields.pop("hard_terms")
                fields.pop("mandatory_missing")
                rows.append(dict(segment_id=obs["segment_id"], route_id=obs["route_id"],
                                 source_record_id=obs.get("source_record_id"),
                                 candidate_state="unknown", U_hard=d.U_hard, **fields))
    if treatment_id is not None:
        rows = [r for r in rows if r["treatment_id"] == treatment_id]
    verify = sorted({k for r in rows for k in r["min_verification_set"]})
    refs = sorted({r["source_record_id"] for r in rows if r.get("source_record_id")})
    if coverage:
        refs.insert(0, MOUNT["matrix"].name)
    if mode == "archived_query":
        coverage.update(_inspection_needs(project_id, manager, routes, segments, ()))
    elif project_id != ROAD and not overrides:
        # The presentation limit applies to treatment details, never to the network inspection count.
        ready = scoped.reindex(columns=L1_KEYS).notna().all(axis=1)
        candidates = {u.segment_id for u in complete_network(scoped[ready], engine, boundary)
                      if u.candidate} if ready.any() else set()
        coverage.update(scope_unit_count=len(scoped), candidate_count=len(candidates))
        coverage.update(_inspection_needs(project_id, manager, routes, segments, candidates, units=scoped))
    if "l1_inspection_count" in coverage:
        missing = list(dict.fromkeys(missing + _inspection_fields(coverage)))
    return output(dict(decisions=rows, min_verification_set=verify, partial_l1=bool(missing), **coverage),
                  f"筛查 {len(rows)} 个单元工法组合，待核字段 {len(verify)} 项。",
                  mode=mode,
                  source="phase_a_matrix" if mode == "archived_query" else "reviewed_rules+project_observations",
                  units="单元 × 工法，硬条件信念与似然区间 [0,1]", refs=refs,
                  dependencies=["verified_standard_rules_v4_1"], missing=missing+verify,
                  counterfactual=changed,
                  uncertainty={"L2_verification_pending": any(r["l2_missing"] for r in rows)})


def package_planner(project_id, manager, route_ids=None, segment_ids=None, *, boundary="strict_upper_open",
                    methods=None, allowed_packages=None, cost_scale=1., pass_prob_overrides=None):
    meta = manager.get_project(project_id)
    engine = screening_engine(meta)
    cfg = load_config()
    packages = cfg["test_packages"]
    if allowed_packages is not None:
        if not allowed_packages or set(allowed_packages)-packages.keys():
            raise ValueError("Empty or unknown package selection")
        cfg["test_packages"] = {k: packages[k] for k in allowed_packages}
    for spec in cfg["test_packages"].values():
        for k in ("mobilisation_cost_yuan", "unit_cost_yuan"):
            spec[k] *= cost_scale
    priors = pass_prob_overrides or {}
    if set(priors)-engine.layers.keys():
        raise ValueError("Unknown pass probability field")
    cfg["voi"]["pass_probabilities"].update(priors)
    if project_id == ROAD:
        flag = "candidate_inclusive" if boundary == "inclusive_boundary" else "candidate"
        df = mounted_observations(read_matrix(route_ids, segment_ids, candidate_field=flag))
    else:
        df = select_rows(manager.units(project_id), route_ids, segment_ids)
        df = df.loc[df.reindex(columns=L1_KEYS).notna().all(axis=1)]
    if df.empty:
        return PackagePlanner([], [], cfg)
    units = [u for u in complete_network(df, engine, boundary) if u.candidate]
    matrix = [[d for d in engine.screen_unit(u) if methods is None or d.treatment_id in methods] for u in units]
    return PackagePlanner(units, matrix, cfg)


@tool
def optimize_combinatorial_voi(project_id, route_ids=None, segment_ids=None, budget_yuan=500000.0,
                                allowed_packages=None, cost_scale=1.0, pass_prob_overrides=None, *,
                                boundary="strict_upper_open", projects_root=None):
    manager = WorkspaceManager(projects_root)
    planner = package_planner(project_id, manager, route_ids, segment_ids,
                              boundary=boundary, allowed_packages=allowed_packages, cost_scale=cost_scale,
                              pass_prob_overrides=pass_prob_overrides)
    row, orders = planner.solve(budget_yuan)
    curve = [planner.solve(budget_yuan*f)[0] for f in (.25, .5, .75)] + [row]
    previous = 0.
    for point in curve:
        point["marginal_objective"] = point["objective"] - previous
        previous = point["objective"]
    needs = _inspection_needs(project_id, manager, route_ids, segment_ids, planner.units)
    n = needs["l1_inspection_count"]
    note = f"L1 另有 {n} 个单元需五指标补检，费用待核，未计入检测包。" if n else ""
    return output(dict(**row, **needs, workorders=orders, marginal_curve=curve),
                  f"L2 补测覆盖 {row['tested_units']} 个单元，费用 {row['spent_yuan']:,.2f} 元。" + note,
                  mode="live_optimization", source="PackagePlanner", units="元，按路线和检测包共用进场费",
                  refs=sorted(set(planner.units) | needs["l1_inspections"].keys()),
                  missing=_inspection_fields(needs),
                  dependencies=["Screening", "PackagePlanner.solve"],
                  uncertainty={"costs_and_pass_probabilities": "research_scenario"},
                  counterfactual=bool(allowed_packages or pass_prob_overrides or cost_scale != 1
                                      or boundary != "strict_upper_open"))
