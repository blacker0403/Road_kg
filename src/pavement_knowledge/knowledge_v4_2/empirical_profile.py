"""Observed route profiles, same-year H2 cross-sections and archived metric reconciliation."""
from collections import Counter, defaultdict
import csv
import json
from math import fsum, isclose
from pathlib import Path
from statistics import fmean, median

import duckdb

from pavement_knowledge.core.hashing import sha256
from pavement_knowledge.core.io import read_csv, read_jsonl, read_yaml, write_csv, write_json
from pavement_knowledge.knowledge_v4_1 import RULES, load_config as load_v41
from pavement_knowledge.knowledge_v4_1.network_adapter import matrix_state
from pavement_knowledge.knowledge_v4_1.verbatim_audit_v4_1 import audit

from . import KNOWLEDGE_KIND, ROOT, load_config
from .holistic_view import SCENARIOS, VEHICLES, YEAR, traffic_load_class
from .verbatim_audit_v4_2 import LOCATORS, audit_v4_2

ARCHIVE = "archive/legacy_results/research"
P11 = f"{ARCHIVE}/spatiotemporal_alignment"
P13 = f"{ARCHIVE}/case_retrieval"
INVENTORY = "archive/FILE_INVENTORY.tsv"
INPUTS = [INVENTORY, f"{P11}/method_comparison.csv", f"{P11}/alignment_labels.jsonl", f"{P13}/ranker_comparison.csv",
          *(f"{folder}/{name}" for folder in (P11, P13)
            for name in ("observations.jsonl", "run_manifest.json", "report.md"))]
INDICES = ("pci_standard", "pci_repaired", "rqi", "rdi", "sri", "pssi", "mqi")
TREATMENTS = {"TRT_CAP_FOG_SEAL": "fog", "TRT_MICRO_SURFACING": "micro",
              "TRT_COMPOSITE_SEAL": "composite", "TRT_THIN_OVERLAY": "thin",
              "TRT_HIGH_TOUGHNESS_ULTRA_THIN": "ultrathin"}


def _rows(db, query):
    result = db.execute(query)
    names = [column[0] for column in result.description]
    return [dict(zip(names, row, strict=True)) for row in result.fetchall()]


def _network(db, units):
    # One record vote. Never fan the direction-level MQI out to individual lanes.
    fields = []
    for name in INDICES:
        source = "MQI" if name == "mqi" else "PQI"
        for func, suffix in (("avg", "mean"), ("count", "n")):
            fields.append(f"{func}({name}) FILTER (WHERE source_table_type='{source}') AS {name}_{suffix}")
    rows = _rows(db, f"""
        SELECT r.route_id, r.display_name AS route_name, y.evaluation_year, r.opening_year,
               y.evaluation_year-r.opening_year AS age_years, 'asphalt' AS pavement_type,
               'all_asphalt_source_rows' AS scope, 'lane_segment' AS pqi_scope, 'direction_segment' AS mqi_scope,
               {', '.join(fields)},
               avg(pci_repaired-pci_standard) FILTER (WHERE source_table_type='PQI') AS paired_gap_mean,
               count(*) FILTER (WHERE has_quality_flag) AS quality_flagged_records
        FROM routes r CROSS JOIN range(2020, {YEAR + 1}) y(evaluation_year)
        LEFT JOIN inspections i ON i.route_id=r.route_id AND i.evaluation_year=y.evaluation_year
            AND i.source_table_type IN ('PQI','MQI') AND i.pavement_type='asphalt'
        GROUP BY ALL ORDER BY r.route_id, y.evaluation_year
    """)
    h2 = Counter(u.route_id for u in units)
    for row in rows:
        current = row["evaluation_year"] == YEAR
        row["h2_operational_n"] = h2[row["route_id"]] if current else None
        row["outside_h2_n"] = row["pci_standard_n"] - row["h2_operational_n"] if current else None
    return rows


def _patch(db, units):
    # The all-records denominator includes recorded zeros and both pavement domains.
    # Inspect one source family at a time to avoid counting the paired PQI row twice.
    by_inspection = _rows(db, """
        WITH distress AS (
            SELECT inspection_id, count(*) AS items, count(*) FILTER (WHERE is_patch_trace) AS patches,
                   count(*) FILTER (WHERE measured_value=0) AS zeros
            FROM distress_records GROUP BY inspection_id
        )
        SELECT i.route_id, evaluation_year, evaluation_year-opening_year AS age_years, i.pavement_type,
               i.pci_standard, i.pci_repaired, coalesce(items,0) AS items,
               coalesce(patches,0) AS patches, coalesce(zeros,0) AS zeros
        FROM inspections i JOIN routes r USING(route_id) LEFT JOIN distress USING(inspection_id)
        WHERE i.source_table_type IN ('asphalt_PCI','cement_PCI') ORDER BY i.inspection_id
    """)
    rows = []
    groups = defaultdict(list)
    for r in by_inspection:
        groups["all_records", None, None, None, None].append(r)
        groups[r["pavement_type"] + "_records", None, None, None, None].append(r)
        if r["pavement_type"] == "asphalt":
            groups["asphalt_route_year", r["route_id"], r["evaluation_year"], r["age_years"], None].append(r)
    # Hold historical structures out of the crosstab: the dominant mapping applies here to H2 only.
    for u in units:
        rec = dict(pci_standard=u.pci_standard, pci_repaired=u.pci_repaired,
                   items=sum(len(d.record_ids) for d in u.distress.values()),
                   patches=sum(len(u.distress[k].record_ids) for k in ("strip_patch", "block_patch")),
                   zeros=sum(d.measured_zero_count for d in u.distress.values()))
        route, age, base = u.route_id, YEAR - u.opening_year, u.base_category
        for scope, rid, years, category in (("all", None, None, None), ("route", route, age, None),
                                            ("age", None, age, None), ("base", None, None, base),
                                            ("route_age_base", route, age, base)):
            groups[f"h2_{scope}", rid, YEAR, years, category].append(rec)
    for (scope, rid, year, years, base), group in groups.items():
        n = sum(r["items"] for r in group)
        patches = sum(r["patches"] for r in group)
        # The combined record share has no pooled asphalt/cement PCI estimate.
        paired = [r for r in group if scope != "all_records" and
                  r["pci_repaired"] is not None and r["pci_standard"] is not None]
        gaps = [r["pci_repaired"] - r["pci_standard"] for r in paired]
        traced = [g for g, r in zip(gaps, paired, strict=True) if r["patches"]]
        rows.append(dict(scope=scope, route_id=rid, evaluation_year=year, age_years=years, base_category=base,
                         units=len(group), distress_records=n, patch_records=patches, patch_share=patches/n if n else None,
                         measured_zero_records=sum(r["zeros"] for r in group), paired_units=len(paired),
                         gap_definition="PCI_repaired - PCI_standard",
                         pci_standard_mean=fmean(r["pci_standard"] for r in paired) if paired else None,
                         pci_repaired_mean=fmean(r["pci_repaired"] for r in paired) if paired else None,
                         patch_gap_mean=fmean(gaps) if gaps else None, patch_gap_median=median(gaps) if gaps else None,
                         patch_gap_max=max(gaps, default=None), traced_paired_units=len(traced),
                         traced_gap_mean=fmean(traced) if traced else None,
                         positive_gap_units=sum(g > 0 for g in gaps) if gaps else None))
    all_records = rows[0]
    totals = db.execute("SELECT count(*), sum(is_patch_trace) FROM distress_records").fetchone()
    if (all_records["distress_records"], all_records["patch_records"]) != totals:
        raise ValueError("Distress denominator did not reconcile")
    return rows


def _crosstab(units):
    groups = defaultdict(list)
    for u in units:
        groups[u.structure_category, u.base_category].append(u)
    rows = []
    for (structure, base), group in sorted(groups.items()):
        counts = {f"{name}_units": sum(u.distress[name].count > 0 for u in group) for name in group[0].distress}
        causes = Counter(c for u in group for c in u.candidate_cause_types)
        rows.append(dict(structure_category=structure, base_category=base, units=len(group),
                         multi_structure_units=sum(u.multi_structure for u in group),
                         thickness_conflict_units=sum(u.has_thickness_conflict for u in group), **counts,
                         candidate_cause_units=dict(causes), knowledge_kind=KNOWLEDGE_KIND,
                         source_locator=LOCATORS["JTG 5421-2018 §5.4.5"]))
    return rows


def _spec(units):
    """Keep treatment-level condition tables distinct from the 2026 network demand matrix."""
    if not audit()["passed"] or not audit_v4_2()["passed"]:
        raise ValueError("Unverified normative spans")
    doc = read_yaml(RULES)
    criteria, refs = {}, {}
    for rule in doc["rules"]:
        name = TREATMENTS.get(rule["treatment_id"])
        ast = rule["conditions_ast"]
        if not name or ast["logic"] != "all":
            continue
        key = f"{name}_{rule['standard_version'][-4:]}"
        bounds = {c["field"]: [c["grade_values"]["expressway"]] for c in ast["conditions"]
                  if c["field"] in ("pci", "rqi", "rdi", "sri") and c["operator"] == ">="}
        if bounds:
            criteria[key] = bounds
            refs[key] = rule["rule_id"]
        if key == "micro_2021":
            fill, = (c for c in ast["conditions"] if c.get("pretreatment_code") == "PRE_MICRO_RUT_FILL")
            fill_lo, fill_hi = fill["value"]
    if set(criteria) != {f"{k}_{year}" for k in TREATMENTS.values() for year in (2019, 2021)}:
        raise ValueError("Incomplete paired expressway tables")
    matrix, = (m["rows"] for m in load_v41()["matrix"]
               if m["pavement_type"] == "asphalt" and "expressway" in m["grades"])
    rows = []
    for u in units:
        if (u.highway_grade, u.pavement_type) != ("expressway", "asphalt"):
            raise ValueError("Unexpected H2 road class")
        facts = u.facts
        states = {key: matrix_state(facts, [bounds], False) for key, bounds in criteria.items()}
        # Only the 2026 tilde cells have alternative endpoints. The explicit 2021 RDI < 90 stays strict.
        states["network_2026_open"] = matrix_state(facts, matrix, False)
        states["network_2026_closed"] = matrix_state(facts, matrix, True)
        if (states["network_2026_open"], states["network_2026_closed"] == "yes") != (
                u.candidate_state, u.candidate_inclusive):
            raise ValueError("H2 boundary state drift")
        rows.append(dict(segment_id=u.segment_id, route_id=u.route_id, source_record_id=u.source_record_id,
                         input_mode=u.input_mode, fact_year=YEAR, **{k: facts.get(k) for k in ("pci","rqi","rdi","sri","pwi")},
                         **states, micro_2021_rut_fill_trigger=("unknown" if "rdi" not in facts else
                             "yes" if fill_lo <= facts["rdi"] < fill_hi else "no"),
                         scope_2019="mandatory_condition_indices_only", scope_2021="advisory_condition_indices_only",
                         scope_2026="retrospective_network_threshold_scenario", knowledge_kind=KNOWLEDGE_KIND))
    counts = {k: {s: sum(r[k] == s for r in rows) for s in ("yes", "no", "unknown", "conflict")}
              for k in (*states, "micro_2021_rut_fill_trigger")}
    refs.update(network_2026_open="matrix_asphalt", network_2026_closed="matrix_asphalt",
                micro_2021_rut_fill_trigger=refs["micro_2021"])
    return rows, counts, refs


def _esal(db, units, cfg):
    # Latest measured natural flow is section-length weighted across directional records.
    # Report its own conversion alongside the H2 averages, which include median-imputed years.
    fields = ("natural_traffic_veh_per_day", "heavy_vehicle_veh_per_day", *VEHICLES)
    means = ", ".join(f"sum({k}*section_length_m)/sum(section_length_m) AS {k}" for k in fields)
    routes = _rows(db, f"""
        WITH latest AS (
            SELECT * FROM traffic_records WHERE traffic_year <= {YEAR}
            QUALIFY traffic_year=max(traffic_year) OVER (PARTITION BY route_id)
        )
        SELECT route_id, display_name AS route_name, traffic_year, {means}
        FROM latest JOIN routes USING(route_id) GROUP BY ALL ORDER BY route_id
    """)
    grouped = defaultdict(list)
    for u in units:
        grouped[u.route_id].append(u)
    for row in routes:
        group = grouped[row["route_id"]]
        first = group[0]
        eta = cfg["eta"][first.lane_count]
        row.update(units=len(group), opening_year=first.opening_year, lane_count=first.lane_count, eta=eta,
                   design_cumulative_axle_loads=first.design_cumulative_axle_loads,
                   traffic_scope="latest_observed_section_length_weighted_directional_mean",
                   service_scope="H2_unit_mean_opening_year_through_2025_inclusive",
                   proxy_units=sum(u.traffic_scope == "route_direction_proxy" for u in group),
                   imputed_years=sorted({y for u in group for y in u.traffic_imputed_years}),
                   outlier_years=sorted({y for u in group for y in u.traffic_outlier_years}),
                   source_locator=LOCATORS["JTG 5421-2018 §4.2.3"], knowledge_kind=KNOWLEDGE_KIND)
        for label, scenario in zip(("lo", "mid", "hi"), SCENARIOS, strict=True):
            row[f"latest_esal_annual_{label}"] = 365 * eta * fsum(row[k]*cfg["factors"][scenario][k] for k in VEHICLES)
            for measure in ("esal_annual", "esal_cumulative", "service_load_ratio"):
                key = f"{measure}_{label}"
                row[key] = fmean(getattr(u, key) for u in group)
        row["traffic_load_class_interval"] = [traffic_load_class(row[f"esal_cumulative_{k}"],
                                                                 cfg["load_class_boundaries"]) for k in ("lo", "hi")]
    return routes


def _archive():
    with (ROOT / INVENTORY).open(encoding="utf-8-sig", newline="") as stream:
        inventory = {r["archive_path"]: r["sha256"] for r in csv.DictReader(stream, delimiter="\t")}
    files = {p: sha256(ROOT / p) for p in INPUTS if p != INVENTORY}
    if any(inventory.get(k) != v for k, v in files.items()):
        raise ValueError("P11/P13 archive hash mismatch")
    p11, p13 = (json.loads((ROOT / folder / "run_manifest.json").read_text(encoding="utf-8")) for folder in (P11, P13))
    primary = {r["method"]: r for r in read_csv(ROOT / P11 / "method_comparison.csv")
               if r["split"] == "test" and r["scope"] == "ALL"}
    alignment = [r for r in read_jsonl(ROOT / P11 / "observations.jsonl")
                 if r["method"] == "E1-5" and r["split"] == "test"]
    gold = {r["query_id"]: {v["candidate_id"]: v["gold_status"] for v in r["references"]}
            for r in read_jsonl(ROOT / P11 / "alignment_labels.jsonl")
            if r["split"] == "test" and r["label_origin"] == "raw_source_verified"}
    pairs = Counter()
    for r in alignment:
        target = gold[r["query_id"]]
        pred = {v["candidate_id"]: v["status"] for v in r["predictions"]}
        if target.keys() != pred.keys():
            raise ValueError("P11 candidate mismatch")
        pairs.update((target[k], pred[k]) for k in target)
    states = {s for pair in pairs for s in pair}
    macro = fmean(2*pairs[s, s]/sum(pairs[s, t] + pairs[t, s] for t in states) for s in states)
    counts = dict(accepted_tp=pairs["accepted", "accepted"],
                  accepted_fp=sum(pairs[s, "accepted"] for s in states if s != "accepted"),
                  accepted_fn=sum(pairs["accepted", s] for s in states if s != "accepted"))
    if (len(alignment) != p11["test_queries"] or {r["query_id"] for r in alignment} != gold.keys()
            or not isclose(macro, float(primary["E1-5"]["state_macro_f1"]))
            or any(int(primary["E1-5"][k]) != v for k, v in counts.items())):
        raise ValueError("P11 archived observations disagree with method comparison")
    one = {k: p11[k] for k in ("total_queries", "dev_queries", "test_queries", "hard_gate_e15_false_accepts")}
    one.update(label_origin="raw_source_verified", limitations=["archived_route_split", "boundary_enriched",
                "not_external_validation"], test_strata=dict(Counter(r["sample_origin"] for r in alignment)))
    for method in ("E1-2", "E1-4", "E1-5", "E1-5_no_temporal", "E1-5_no_conflict_check"):
        fields = ("micro_precision", "micro_recall", "micro_f1", "state_macro_f1", "cross_dir_lane_error_rate",
                  "temporal_error_rate", *counts)
        one[method] = {k: json.loads(primary[method][k]) for k in fields}

    two = {k: p13[k] for k in ("total_queries", "strict_as_of_returned_count", "expert_human_review_status",
                                "leakage_or_d_grade_violations", "p8_overlap_count", "case_grade_distribution")}
    two.update(method="E3-5", label_origin="raw_workbook_proxy_rubric",
               limitations=["proxy_rubric_only", "strict_as_of_metrics_not_applicable", "few_positive_queries"])
    ranked = read_csv(ROOT / P13 / "ranker_comparison.csv")
    evidence = read_jsonl(ROOT / P13 / "observations.jsonl")
    for level in ("unit_subcase", "parent_corridor_case"):
        row, = (r for r in ranked if r["split"] == "test" and r["case_level"] == level
                and r["method"] == two["method"] and r["label_origin"] == two["label_origin"])
        sub = [r["metrics"] for r in evidence if r["split"] == "test" and r["case_level"] == level
               and r["method"] == two["method"]]
        metrics = ("ndcg_10", "group_recall_10", "group_redundancy_10", "unique_groups_10")
        if (len(sub) != int(row["queries"]) or sum(r["ndcg_10"] is not None for r in sub) != int(row["valid_positive_queries"])
                or any(not isclose(fmean(r[k] for r in sub if r[k] is not None), float(row[k])) for k in metrics)):
            raise ValueError("P13 archived observations disagree with ranker comparison")
        two[level] = {k: json.loads(row[k]) for k in ("queries", "valid_positive_queries", *metrics,
                                                      "ndcg_10_ci_low", "ndcg_10_ci_high",
                                                      "group_recall_10_ci_low", "group_recall_10_ci_high")}
    return dict(P11=one, P13=two, archive_inventory=INVENTORY, files_sha256=files, mismatches=0)


def write_profiles(units, out):
    """Export the six descriptive tables plus the read-only P11/P13 comparison."""
    out = Path(out)
    out.mkdir(parents=True, exist_ok=True)
    archive = _archive()
    spec, states, refs = _spec(units)
    with duckdb.connect(str(ROOT / load_v41()["operational_benchmark"]["database"]), read_only=True) as db:
        db.execute("SET threads=1")
        network = _network(db, units)
        patch = _patch(db, units)
        esal = _esal(db, units, load_config()["esal"])
        conflicts = _rows(db, """
            SELECT conflict_id, category, severity, route_id, standard_table, record_id, source_locator,
                   sha256(raw_value) AS raw_value_sha256, sha256(detail) AS detail_sha256,
                   handling_action, transform_version
            FROM data_conflicts ORDER BY conflict_id
        """)
    crosstab = _crosstab(units)
    if (len(units) != 14090 or len(network) != 42 or len(esal) != 7
            or len(conflicts) != 866 or len({r["conflict_id"] for r in conflicts}) != len(conflicts)
            or sum(r["units"] for r in crosstab) != len(units)):
        raise ValueError("Profile scope drift")
    for name, rows in (("network_age_condition_profile", network), ("patch_scissor_gap_analysis", patch),
                       ("base_distress_crosstab", crosstab), ("data_conflicts_anatomy", conflicts),
                       ("spec_evolution_2019_2021_2026", spec), ("esal_route_summary", esal)):
        write_csv(out / f"{name}.csv", rows)
    write_json(out / "archived_p11_p13_reconciliation.json", archive)
    return dict(patch={r["scope"]: r for r in patch if r["scope"] in ("all_records", "asphalt_records", "h2_all")},
                spec=states, spec_references=refs, esal=esal, archive=archive,
                conflicts=dict(Counter(r["category"] for r in conflicts)))
