"""Independent cohort filters and linear quantiles over disk-verified case records."""

import json
from collections import Counter, defaultdict
from math import isclose
from pathlib import Path
from statistics import median
from tempfile import TemporaryDirectory

import duckdb
import numpy as np
import pandas as pd

from ..agent_v5 import mounted_database
from ..agent_v6.case_prototypes import search_historical_cases
from ..agent_v6.unified_knowledge_store import build_local_cases, local_case_frame
from ..agent_v6.unified_project import seed_quality_keys
from . import CONFIG
from .schemas import Cases
from .sources import blocked_keys
from .stats import aggregate, scores

LOCAL, REFERENCE = "project_local", "reference_cohort"
QUANTILES = {
    "pre_pci": "pre_pci_standard",
    "observed_pci_delta": "observed_pci_delta",
    "observed_pqi_delta": "observed_pqi_delta",
}


def _reference(duckdb_path=None):
    return _load_reference(duckdb_path or mounted_database())[0]


def _load_reference(duckdb_path):
    with duckdb.connect(str(duckdb_path), read_only=True) as db:
        keys = blocked_keys(db)
        cur = db.execute("""SELECT case_id,case_level,route_id,segment_id,direction_code,lane_code,
            start_stake_m,end_stake_m,spatial_eval_block_id,treatment_id,pre_structure_category,
            pre_pavement_type,before_pqi_inspection_id,after_pqi_inspection_id,before_eval_year,
            before_pci_inspection_id,after_pci_inspection_id,
            reported_year,after_eval_year,decision_cutoff_year,event_status,re_maintenance_year,
            pre_pci_standard,post_pci_standard,pre_pqi,post_pqi,observed_pci_delta,observed_pqi_delta,
            is_causal_effect_claimed,parent_case_id,case_quality_grade,
            eligible_for_formal_recommendation_retrieval FROM maintenance_cases ORDER BY case_id""")
        fields = [d[0] for d in cur.description]
        rows = {r[0]: dict(zip(fields, r, strict=True)) for r in cur.fetchall()}
    _tag_h1(rows, keys, seed_quality_keys())
    return {
        k: r
        for k, r in rows.items()
        if r["case_quality_grade"] == "B"
        and r["eligible_for_formal_recommendation_retrieval"]
        and r["pre_pavement_type"] == "asphalt"
    }, keys


def _tag_h1(rows, keys, direct):
    # A child of any grade can contribute to the corridor's aggregated observation.
    inherited = defaultdict(list)
    for k, r in rows.items():
        if hits := _blocked(r, keys):
            r["h1_hits"] = hits
            is_direct = any((h["inspection_id"], h["evaluation_year"]) in direct for h in hits)
            r["h1_kind"] = "direct_pqi" if is_direct else "paired_pci"
            if parent := r.get("parent_case_id"):
                inherited[parent].extend(dict(h, child_case_id=k) for h in hits)
    for parent, hits in inherited.items():
        if parent in rows:
            rows[parent].setdefault("h1_hits", []).extend(hits)
            rows[parent]["h1_kind"] = "parent_corridor"


def _blocked(r, keys):
    if "h1_hits" in r:
        return r["h1_hits"]
    return [
        {
            "phase": p,
            "indicator": indicator,
            "inspection_id": r[field],
            "evaluation_year": r[p + "_eval_year"],
            "status": "quality_blocked",
        }
        for p in ("before", "after")
        for indicator in ("pqi", "pci")
        if (r.get(field := f"{p}_{indicator}_inspection_id"), r[p + "_eval_year"]) in keys
    ]


def _pair(r):
    grain = {k: r[k] for k in ("route_id", "segment_id", "direction_code", "lane_code")}
    grain.update(start_m=r["start_stake_m"], end_m=r["end_stake_m"])
    panel = [
        dict(
            **grain,
            structure_category=r["pre_structure_category"],
            pavement_type=r["pre_pavement_type"],
            inspection_id=r[phase + "_pqi_inspection_id"],
            as_of_year=r[phase + "_eval_year"],
            pci_standard_t=r[prefix + "_pci_standard"],
            pqi_t=r[prefix + "_pqi"],
            source_locator=r["case_id"],
        )
        for phase, prefix in (("before", "pre"), ("after", "post"))
    ]
    event = dict(
        **grain,
        reported_year=r["reported_year"],
        treatment_id=r["treatment_id"],
        event_status=r["event_status"],
        source_locator=r["case_id"],
    )
    return panel, event


def _local(root, cfg, ref, keys):
    panel, events = [], []
    for k in cfg["local_source_case_ids"]:
        if _blocked(ref[k], keys) or ref[k]["case_level"] != "unit_subcase":
            raise ValueError(k)
        pair, event = _pair(ref[k])
        panel.extend(pair)
        events.append(event)
    frame = build_local_cases(root, pd.DataFrame(panel), events)
    rows = frame.astype(object).where(frame.notna(), None).to_dict("records")
    if {r["primary_source_locator"] for r in rows} != set(cfg["local_source_case_ids"]):
        raise ValueError("Local fixture source mismatch")
    return {r["case_id"]: r for r in rows}, root / "tables/local_cases.parquet"


def _control(kind, r):
    panel, event = _pair(r)
    events = [event]
    if kind in ("planned", "not_implemented"):
        event["event_status"] = kind
    elif kind == "re_maintenance":
        events.append(dict(event, reported_year=r["after_eval_year"]))
    elif kind != "h1":
        raise ValueError(kind)
    return len(local_case_frame(panel, events))


def _eligible(r, f, local, keys):
    year = f["as_of_year"]
    if (
        r["case_level"] != f.get("case_level", "unit_subcase" if local else "parent_corridor_case")
        or r["after_eval_year"] > year
        or r["decision_cutoff_year"] > year
        or not r["before_eval_year"] < r["reported_year"] < r["after_eval_year"]
        or r["is_causal_effect_claimed"]
        or (keys is not None and _blocked(r, keys))
        or r.get("event_status") in ("planned", "not_implemented")
        or r.get("re_maintenance_year") is not None
        and r["re_maintenance_year"] <= r["after_eval_year"]
        or r["route_id"] == f.get("exclude_route_id")
        or not f.get("pre_pci_min", 0) <= r["pre_pci_standard"] <= f.get("pre_pci_max", 100)
    ):
        return False
    for field, key in (("treatment_id", "treatment_id"), ("structure_category", "pre_structure_category")):
        if field in f and f[field] != r[key]:
            return False
    if block := f.get("exclude_spatial_block_id"):
        route, km = block.rsplit("_KM", 1)
        a = int(km) * 1000
        if r["spatial_eval_block_id"] == block or (
            route == r["route_id"] and r["start_stake_m"] < a + 1000 and r["end_stake_m"] > a
        ):
            return False
    return True


def _oracle(local, ref, f, keys):
    if f["case_source"] != REFERENCE:
        rows = [r for r in local.values() if _eligible(r, f, True, keys)]
        if rows or f["case_source"] == LOCAL:
            return LOCAL, rows
    return REFERENCE, [r for r in ref.values() if _eligible(r, f, False, keys)]


def _quantiles(rows, metrics):
    errors = []
    for name, col in QUANTILES.items():
        values = [r[col] for r in rows if r[col] is not None]
        expected = np.quantile(values, [0.25, 0.5, 0.75], method="linear").tolist() if values else [None] * 3
        actual = [metrics[name + "_quantiles"][p] for p in ("p25", "p50", "p75")]
        if not all(
            x == y or x is not None and y is not None and isclose(x, y, abs_tol=1e-9, rel_tol=1e-10)
            for x, y in zip(expected, actual, strict=True)
        ):
            errors.append({"metric": name, "expected": expected, "observed": actual})
    return errors


def _probe(q, local, ref, keys, path, duckdb_path=None):
    f = q["filters"]
    source, cohort = _oracle(local, ref, f, keys)
    if "control_id" in q:
        control = ref[q["control_id"]]
        if not _blocked(control, keys) or not _eligible(control, f, False, None):
            raise ValueError(q["query_id"])
    out = search_historical_cases(
        duckdb_path=duckdb_path or mounted_database(), local_cases_path=path, top_k=5, **f
    )
    m = out.metrics
    ids = [r["source_case_id"] for r in out.rows]
    eligible = {r["case_id"] for r in cohort}
    errors = []
    if source != m["case_source"]:
        errors.append("source")
    if m["cohort_total"] != len(cohort):
        errors.append("cohort_total")
    if m["is_causal_effect_claimed"] is not False:
        errors.append("causal_claim")
    leaks = []
    for row in out.rows:
        k = row["source_case_id"]
        original = ref.get(k) or local.get(k)
        if k not in eligible:
            errors.append("ineligible_case")
        if (
            original
            and not original["before_eval_year"] < original["reported_year"] < original["after_eval_year"]
        ):
            errors.append("year_order")
        if row["route_id"] == f.get("exclude_route_id"):
            errors.append("route")
        if block := f.get("exclude_spatial_block_id"):
            route, km = block.rsplit("_KM", 1)
            lo = int(km) * 1000
            if row["spatial_eval_block_id"] == block or (
                row["route_id"] == route and row["start_stake_m"] < lo + 1000 and row["end_stake_m"] > lo
            ):
                errors.append("spatial_block")
        if original and (hits := _blocked(original, keys)):
            leaks.append(
                {
                    "case_id": k,
                    "kind": original.get("h1_kind", "direct_pqi"),
                    "blocked": hits,
                    "route_id": row["route_id"],
                    "before_eval_year": original["before_eval_year"],
                    "reported_year": original["reported_year"],
                    "after_eval_year": row["after_eval_year"],
                    "decision_cutoff_year": row["decision_cutoff_year"],
                    "case_quality_grade": row["case_quality_grade"],
                    "observed_pci_delta": row["observed_pci_delta"],
                    "observed_pqi_delta": row["observed_pqi_delta"],
                }
            )
        if row["after_eval_year"] > f["as_of_year"] or row["decision_cutoff_year"] > f["as_of_year"]:
            errors.append("future")
        if row.get("is_causal_effect_claimed", False) is not False:
            errors.append("causal_claim")
    quantiles = _quantiles(cohort, m)
    if quantiles:
        errors.append("quantiles")
    record = dict(
        **q,
        expected_source=source,
        actual_source=m["case_source"],
        expected_total=len(cohort),
        cohort_total=m["cohort_total"],
        retrieved_ids=ids,
        h1_leaks=leaks,
        violations=errors,
        quantile_errors=quantiles,
        is_causal_effect_claimed=m["is_causal_effect_claimed"],
    )
    if "stratum" in q:
        if not cohort:
            raise ValueError("Unverified empty case target " + q["query_id"])
        center = median(r["pre_pci_standard"] for r in cohort)
        gold = [
            r["case_id"]
            for r in sorted(cohort, key=lambda r: (abs(r["pre_pci_standard"] - center), r["case_id"]))[:5]
        ]
        record.update(gold=gold, **scores(ids, gold, (5,), (5,)))
    return record


def run(providers):
    cfg = json.loads((CONFIG / "case_retrieval_suite.json").read_bytes())
    expected = cfg["expected_reference"]
    questions = cfg["queries"] + cfg["probes"]
    if (
        len(cfg["queries"]) < 40
        or len(cfg["probes"]) != 52
        or len({q["query_id"] for q in questions}) != len(questions)
    ):
        raise ValueError("Case coverage")
    result = Cases()
    duckdb_path = mounted_database()
    ref, keys = _load_reference(duckdb_path)
    controls = [q["control_id"] for q in cfg["probes"] if q.get("control_id")]
    blocked = {k for k, r in ref.items() if _blocked(r, keys)}
    if len(controls) != len(blocked) or set(controls) != blocked:
        raise ValueError("H1 control inventory drift")
    clean = [r for k, r in ref.items() if k not in blocked]
    levels = dict(Counter(r["case_level"] for r in clean))
    candidates = dict(Counter(ref[k]["h1_kind"] for k in controls))
    t = result.tables
    t["h1_inventory"] = [
        {"case_id": k, "kind": ref[k]["h1_kind"], "blocked": ref[k]["h1_hits"]} for k in controls
    ]
    with TemporaryDirectory() as tmp:
        local, path = _local(Path(tmp).resolve(), cfg, ref, keys)
        t["local_controls"] = [
            {
                "kind": kind,
                "admitted": _control(
                    kind, ref[controls[0] if kind == "h1" else cfg["local_source_case_ids"][0]]
                ),
            }
            for kind in cfg["local_controls"]
        ]
        result.check("local_controls", [r for r in t["local_controls"] if r["admitted"]], [])
        t["routing"], t["retrieval"] = [], []
        if result.gates[-1].passed:
            for q in questions:
                row = _probe(q, local, ref, keys, path, duckdb_path)
                t["retrieval" if "stratum" in q else "routing"].append(row)
                if row["violations"] or row["h1_leaks"]:
                    result.check(
                        "h1_exclusion" if row["h1_leaks"] else "case_integrity",
                        len(row["h1_leaks"] or row["violations"]),
                        0,
                        row,
                    )
                    break
    rows = t["retrieval"] + t["routing"]
    if rows:
        for gate, codes in (
            ("temporal", {"year_order", "future"}),
            ("spatial", {"route", "spatial_block"}),
            ("source_routing", {"source"}),
            ("causal_claim", {"causal_claim"}),
            ("cohort_quantiles", {"quantiles"}),
        ):
            result.check(gate, [r["query_id"] for r in rows if codes.intersection(r["violations"])], [])
    leaks = Counter(h["kind"] for r in rows for h in r["h1_leaks"])
    h1_returned = sum(leaks.values())
    if len(rows) == len(questions) and all(g.passed for g in result.gates):
        # Cross-check unscoped API totals and quantiles against the independently filtered source.
        full = search_historical_cases(
            duckdb_path=duckdb_path, case_source=REFERENCE, case_level="all"
        ).metrics
        result.check(
            "case_integrity",
            {
                "reference_grade_b": len(clean),
                "reference_levels": levels,
                "api_total": full["cohort_total"],
                "api_grades": full["grade_counts"],
                "api_levels": {
                    "parent_corridor_case": full["parent_corridor_count"],
                    "unit_subcase": full["unit_subcase_count"],
                },
                "h1_candidates_by_kind": candidates,
                "h1_returned": h1_returned,
                "probes_run": len(t["routing"]),
                "quantile_errors": _quantiles(clean, full),
                "violations": sum(bool(r["violations"]) for r in rows),
            },
            {
                "reference_grade_b": expected["grade_b"],
                "reference_levels": expected["levels"],
                "api_total": expected["grade_b"],
                "api_grades": {"B": expected["grade_b"]},
                "api_levels": expected["levels"],
                "h1_candidates_by_kind": expected["h1_candidates_by_kind"],
                "h1_returned": 0,
                "probes_run": len(cfg["probes"]),
                "quantile_errors": [],
                "violations": 0,
            },
        )
    t["strata"] = []
    for source in (LOCAL, REFERENCE):
        arm = [r for r in t["retrieval"] if r["expected_source"] == source]
        for group in ["all", *sorted({r["stratum"] for r in arm})]:
            sample = [r for r in arm if group == "all" or group == r["stratum"]]
            if sample:
                t["strata"].append(aggregate(sample, ["recall@5", "ndcg@5"], source=source, stratum=group))
    result.kpis = {
        "local_records": len(local),
        "reference_grade_b_raw": len(ref),
        "reference_grade_b": len(clean),
        "reference_grade_b_by_level": levels,
        "reference_pre_pci_p50": {
            level: median(r["pre_pci_standard"] for r in clean if level == "all" or r["case_level"] == level)
            for level in ("all", *levels)
        },
        "queries": len(t["retrieval"]),
        "probes_run": len(t["routing"]),
        "probes_planned": len(cfg["probes"]),
        "not_run": [q["query_id"] for q in questions[len(rows) :]],
        "local_control_violations": sum(r["admitted"] for r in t["local_controls"]),
        "h1_candidates": len(blocked),
        "h1_candidates_by_kind": candidates,
        "h1_returned": h1_returned,
        "h1_returned_by_kind": {kind: leaks[kind] for kind in candidates},
        "quantile_mismatches": sum(len(r["quantile_errors"]) for r in rows),
        "routing_mismatches": sum(r["actual_source"] != r["expected_source"] for r in rows),
        "causal_claims": sum(r["is_causal_effect_claimed"] is not False for r in rows),
        "temporal_violations": sum(
            bool({"year_order", "future"}.intersection(r["violations"])) for r in rows
        ),
        "spatial_leaks": sum(bool({"route", "spatial_block"}.intersection(r["violations"])) for r in rows),
        "violations": sum(bool(r["violations"]) for r in rows),
        "strata": t["strata"],
    }
    return result
