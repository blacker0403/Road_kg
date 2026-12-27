import json
from collections import Counter, defaultdict
from hashlib import sha256
from math import isfinite
from pathlib import Path
from tempfile import TemporaryDirectory

import duckdb
import pandas as pd

from ..agent_v5 import ROAD, data_onboarding, mounted_database, project_management
from ..agent_v5.workspace_manager import WorkspaceManager
from ..agent_v6 import supplemental_tables as st
from ..agent_v6 import unified_knowledge_store as store
from ..agent_v6.unified_project import UnifiedProjectManager, knowledge_profile
from . import CONFIG
from .schemas import Tables
from .sources import blocked_keys
from .stats import wilson

UNIT = {
    "route_id": "S14",
    "segment_id": "A0",
    "direction_code": "UP",
    "lane_code": "1",
    "start_m": 100,
    "end_m": 200,
    "as_of_year": 2024,
}


def classification(pairs):
    tp, fp, fn, tn = [
        sum((bool(a), bool(b)) == key for a, b in pairs)
        for key in [(True, True), (False, True), (True, False), (False, False)]
    ]
    return {
        "tp": tp,
        "fp": fp,
        "fn": fn,
        "tn": tn,
        "precision": tp / max(1, tp + fp),
        "recall": tp / max(1, tp + fn),
        "f1": 2 * tp / max(1, 2 * tp + fp + fn),
    }


def _imports(root, cfg, tables):
    paths = {}
    for role, (header, data, field, target) in cfg["schema"].items():
        path = paths[role] = root / (role + ".csv")
        path.write_text(header + "\n" + data + "\n")
        addition = st._prepare(path, role=role)
        r = addition.frame.iloc[0]
        tables["normalization"].append(
            {
                "role": role,
                "field": field,
                "expected": target,
                "actual": str(r[field]),
                "passed": bool(r[field] == target and r.start_m == 587000 and r.end_m == 587100),
            }
        )
    for key, value in cfg["invalid"]:
        try:
            st._value(key, value)
        except ValueError:
            rejected = True
        else:
            rejected = False
        tables["rejection"].append({"field": key, "value": value, "rejected": rejected})
    manager = WorkspaceManager(root / "projects")
    path = paths["inspection_append"]
    data_onboarding.confirm_and_ingest(
        "test", path, data_onboarding.propose_schema_mapping(path), projects_root=manager.projects_root
    )
    project = manager.project_dir("test")
    (project / "originals").mkdir()
    (project / "originals" / path.name).write_bytes(path.read_bytes())

    def panel_hash():
        path = project / "panel.parquet"
        return sha256((path if path.exists() else project / "units.parquet").read_bytes()).hexdigest()

    baseline = panel_hash()
    for role, path in paths.items():
        if role == "inspection_append":
            continue
        item = st.commit_table(manager, manager.get_project("test"), path, role=role)["item"]
        active = panel_hash()
        try:
            st.commit_table(manager, manager.get_project("test"), path, role=role)
        except project_management.ProjectConflict:
            dedup = active == panel_hash()
        else:
            dedup = False
        st.set_table_active(manager, manager.get_project("test"), item["table_id"], False)
        tables["withdrawal"].append(
            {
                "role": role,
                "baseline_sha256": baseline,
                "post_withdraw_sha256": panel_hash(),
                "changed": active != baseline,
                "dedup": dedup,
                "restored": panel_hash() == baseline,
            }
        )


def _alignment(cfg, t):
    for i, (role, a, b, d, l, y, ratio) in enumerate(cfg["alignment"], 1):
        year = st._TABLE_YEARS.get(role, "effective_year")
        item = dict(
            route_id="S14",
            start_m=a,
            end_m=b,
            direction_code=d,
            lane_code=l,
            climate_zone="季风",
            **{year: y},
        )
        found = list(st._Intervals(role, [item]).candidates(UNIT))
        actual = found[0][1] if found else 0.0
        t["alignment"].append(
            {
                "query_id": f"ALIGN-{i:02}",
                "role": role,
                "expected": ratio,
                "actual": actual,
                "passed": abs(actual - ratio) < 1e-10,
            }
        )

    def check(name, actual, expected):
        t["semantics"].append(
            {"name": name, "actual": actual, "expected": expected, "passed": actual == expected}
        )

    for category in ("bridge", "tunnel"):
        item = dict(
            UNIT,
            structure_category=category,
            effective_year=2023,
            source_locator="survey!R2",
            table_id="survey",
        )
        joined, _, _ = st._join(pd.DataFrame([UNIT]), {"structure": [item]})
        check(category, joined.iloc[0].structure_category, category)
    check("blank", st._value("measured_value", ""), None)
    check("measured_zero", st._value("measured_value", "0"), 0.0)
    patch = {"is_patch_trace": True, "measured_value": 1.0, "unit": "m2"}
    check("patch_not_work", store.is_maintenance_record(patch), False)
    check("patch_not_pretreatment", store.diagnose_unit_distresses([patch])["requires_pretreatment"], False)
    check("same_year", store.status_at_inspection({"reported_year": 2024}, UNIT), "same_year_order_unknown")
    check("km_to_m", st._value("start_m", "1.25", "km"), 1250.0)
    check("m_to_km", st._value("end_m", 1250, "m") / 1000, 1.25)


def _conflicts(root, cfg, t):
    for kind, (role, base, info, key, positive, negative) in cfg["conflicts"].items():
        for expected, value in [(True, positive), (False, negative)]:
            item = UNIT | info | {key: value, "source_locator": kind + "!R2", "table_id": kind}
            if role == "maintenance_history":
                item = st._maintenance(item)
            _, events, _ = st._join(pd.DataFrame([UNIT | base]), {role: [item]})
            ledger = store.ConflictLedger.from_events(root, events * 2)
            ledger.save()
            actual = store.ConflictLedger(root).aggregate()
            t["conflict_probes"].append(
                {
                    "kind": kind,
                    "expected": expected,
                    "observed": actual,
                    "codes": [e["code"] for e in events],
                    "dedup": len(ledger.records) == len(events),
                }
            )
    for kind in sorted(store.ConflictLedger.KINDS):
        pairs = [(r["kind"] == kind and r["expected"], kind in r["observed"]) for r in t["conflict_probes"]]
        t["conflicts"].append(dict(kind=kind, **classification(pairs)))


_MEASURE_UNITS = {
    "ASPHALT_ALLIGATOR_CRACK": "m2",
    "ASPHALT_BLOCK_CRACK": "m2",
    "ASPHALT_POTHOLE": "m2",
    "ASPHALT_RAVELING": "m2",
    "ASPHALT_LONG_CRACK": "m",
    "ASPHALT_TRANS_CRACK": "m",
    "ASPHALT_PATCH_BLOCK": "m2",
    "ASPHALT_PATCH_STRIP_LONG": "m",
    "ASPHALT_PATCH_STRIP_TRANS": "m",
}


def _expected_labels(rows):
    """JTG 5421 §5.5.3 and §A.2.7, independently scored from raw asphalt measurements."""
    pretreat = coring = patch = False
    for row in rows:
        code, value = row["distress_code"], row["measured_value"]
        if value is None:
            continue
        if not isfinite(value) or value < 0 or row["unit"] != _MEASURE_UNITS[code]:
            raise ValueError(f"Invalid raw measurement for {code}")
        if value == 0:
            continue
        if row["is_patch_trace"] or code.startswith("ASPHALT_PATCH_"):
            patch = True
            continue
        # All recorded severity levels count, without imposing an area or length threshold.
        if row["severity"] not in {"light", "medium", "heavy"}:
            raise ValueError(f"Invalid raw severity for {code}")
        pretreat = True
        coring |= code == "ASPHALT_ALLIGATOR_CRACK"
    group = "alligator" if coring else "other" if pretreat else "patch_only" if patch else "empty"
    return group, [pretreat, coring]


def _real_sample(n):
    with duckdb.connect(str(mounted_database()), read_only=True) as db:
        blocked = blocked_keys(db)
        paired = db.execute("""
            SELECT p.source_record_id, d.source_record_id, p.inspection_id, d.inspection_id, p.evaluation_year,
                   list(struct_pack(distress_code := r.distress_code, severity := r.severity,
                        measured_value := r.measured_value, unit := r.unit, is_patch_trace := r.is_patch_trace,
                        distress_record_id := r.distress_record_id) ORDER BY r.distress_record_id)
                        FILTER (WHERE r.distress_record_id IS NOT NULL)
            FROM inspections p JOIN inspections d ON p.paired_pqi_inspection_id = d.inspection_id
                 AND d.paired_pqi_inspection_id = p.inspection_id AND p.evaluation_year = d.evaluation_year
            LEFT JOIN distress_records r ON r.inspection_id = d.inspection_id AND r.evaluation_year = d.evaluation_year
            WHERE p.source_table_type = 'PQI' AND d.source_table_type = 'asphalt_PCI' AND p.evaluation_year = 2025
                  AND d.distress_observation_status IN
                    ('inspected_no_distress','inspected_with_distress','inspected_only_patch_trace')
            GROUP BY ALL ORDER BY p.source_record_id, d.source_record_id, p.inspection_id, d.inspection_id
        """).fetchall()
    eligible = Counter()
    buckets = defaultdict(list)
    for p_src, d_src, pqi, pci, year, records in paired:
        if (pqi, year) in blocked or (pci, year) in blocked:
            continue
        rows = records or []
        group, expected = _expected_labels(rows)
        eligible[group] += 1
        if len(buckets[group]) >= n:
            continue
        obs = store.diagnose_unit_distresses(rows)
        actual = [obs["requires_pretreatment"], obs["requires_dual_point_coring"]]
        buckets[group].append(
            {
                "source_ids": [p_src, d_src],
                "pqi_inspection_id": pqi,
                "pci_inspection_id": pci,
                "evaluation_year": year,
                "distress_ids": [r["distress_record_id"] for r in rows],
                "stratum": group,
                "expected": expected,
                "observed": actual,
                "passed": actual == expected,
            }
        )
    sample = [r for group in buckets.values() for r in group]
    return sample, {
        "source_observations": len(paired),
        "h1_excluded": len(paired) - sum(eligible.values()),
        "eligible_observations": sum(eligible.values()),
        "eligible_by_stratum": dict(eligible),
        "sample_by_stratum": {k: len(v) for k, v in buckets.items()},
        "h1_overlap": sum(
            any((r[k], r["evaluation_year"]) in blocked for k in ("pqi_inspection_id", "pci_inspection_id"))
            for r in sample
        ),
    }


def run(providers):
    cfg = json.loads((CONFIG / "table_conflict_suite.json").read_bytes())
    if (
        set(cfg["schema"]) != st.ROLES.keys()
        or set(cfg["conflicts"]) != store.ConflictLedger.KINDS
        or len(cfg["alignment"]) < 36
    ):
        raise ValueError("Table coverage")
    result = Tables()
    t = result.tables = defaultdict(list)
    with TemporaryDirectory() as tmp:
        root = Path(tmp).resolve()
        _imports(root, cfg, t)
        _alignment(cfg, t)
        _conflicts(root, cfg, t)
        t["diagnoses"], inventory = _real_sample(cfg["sample_per_stratum"])
        t["environment"] = [
            {"inputs": r, "tags": store.environment_risk_tags([r])} for r in cfg["negative_environment"]
        ]
        manager = UnifiedProjectManager(root / "seed")
        coverage = knowledge_profile(manager.project_dir(ROAD), manager.get_project(ROAD))["readiness"]
    for name in ("normalization", "alignment", "semantics", "diagnoses"):
        result.check(name, [r for r in t[name] if not r["passed"]], [])
    result.check("conflict_matrix", [r for r in t["conflicts"] if r["f1"] != 1], [])
    result.check("ledger_dedup", [r for r in t["conflict_probes"] if not r["dedup"]], [])
    result.check(
        "reimport_withdrawal",
        [r for r in t["withdrawal"] if not all(r[k] for k in ("changed", "dedup", "restored"))],
        [],
    )
    result.check("environment_fp", [r for r in t["environment"] if r["tags"]], [])
    result.check("invalid_accepted", [r for r in t["rejection"] if not r["rejected"]], [])
    result.check(
        "diagnosis_strata",
        inventory["sample_by_stratum"],
        dict.fromkeys(("alligator", "other", "patch_only", "empty"), cfg["sample_per_stratum"]),
    )
    result.check("h1_sample_overlap", inventory["h1_overlap"], 0)
    result.check(
        "jtg5310_slots",
        coverage,
        {"inspection" if r == "inspection_append" else r: r != "environment" for r in st.ROLES},
    )

    def rate(name, field):
        return sum(r[field] for r in t[name]) / len(t[name])

    n = len(t["diagnoses"])
    bad = sum(not r["passed"] for r in t["diagnoses"])
    result.kpis = {
        "roles": len(t["normalization"]),
        "normalized": rate("normalization", "passed"),
        "rejection_rate": rate("rejection", "rejected"),
        "alignment": classification([(r["expected"], r["actual"]) for r in t["alignment"]]),
        "semantic_fidelity": rate("semantics", "passed"),
        "conflicts": t["conflicts"],
        "dedup": rate("withdrawal", "dedup"),
        "withdrawal": rate("withdrawal", "restored"),
        "sample": n,
        **inventory,
        "disagreements": bad,
        "agreement_ci95": wilson(n - bad, n),
        "environment_fp": sum(bool(r["tags"]) for r in t["environment"]),
        "jtg5310_coverage": coverage,
    }
    result.tables = dict(t)
    return result
