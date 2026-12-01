"""P8 audit of P5 graph exports against DuckDB and independent source evidence."""

from __future__ import annotations

import argparse
import csv
import hashlib
import json
import re
from collections import defaultdict
from pathlib import Path
from warnings import catch_warnings, filterwarnings

import duckdb
import yaml
from docx import Document
from openpyxl import load_workbook
from openpyxl.utils.cell import get_column_letter

from pavement_knowledge.config import load_config


NODE_PROJECTIONS = {
    "Route": ("routes", "route_id"),
    "Segment": ("segment_master", "segment_id"),
    "Structure": ("pavement_structures", "structure_id"),
    "StructureLayer": ("structure_layers", "layer_id"),
    "Inspection": ("inspections", "inspection_id"),
    "TrafficRecord": ("traffic_records", "traffic_record_id"),
    "MaintenanceEvent": ("maintenance_events", "event_id"),
    "MaintenanceObservation": ("maintenance_observations", "observation_id"),
    "CostReference": ("cost_references", "id"),
    "ServiceLifeReference": ("life_references", "id"),
    "ApplicabilityRule": ("applicability_rules", "id"),
    "MaintenanceCase": ("maintenance_cases", "case_id"),
    "Source": ("source_records", "source_record_id"),
}

EDGE_PROJECTIONS = {
    "HAS_DISTRESS": ("distress_records", "distress_record_id", "distress_record_id"),
    "CONSOLIDATED_FROM": (
        "maintenance_event_observations",
        "(event_id, observation_id)",
        "(head, tail)",
    ),
    "HAS_INSPECTION": (
        "segment_inspection_mapping",
        "(segment_id, inspection_id)",
        "(head, tail)",
    ),
    "HAS_STRUCTURE": (
        "segment_structure_mapping",
        "(segment_id, structure_id)",
        "(head, tail)",
    ),
    "COVERED_BY": (
        "segment_traffic_mapping",
        "(segment_id, traffic_record_id)",
        "(head, traffic_record_id)",
    ),
    "AFFECTED_BY": (
        "segment_maintenance_mapping",
        "(segment_id, event_id)",
        "(head, tail)",
    ),
    "NEXT_INSPECTION": (
        "inspection_temporal_links",
        "(curr_inspection_id, next_inspection_id, metric_channel)",
        "(head, tail, metric_channel)",
    ),
}


def _rows(db, query, parameters=None):
    result = db.execute(query, parameters or [])
    names = [column[0] for column in result.description]
    return [dict(zip(names, row)) for row in result.fetchall()]


def _rate(numerator, denominator):
    return {
        "numerator": numerator,
        "denominator": denominator,
        "rate": numerator / denominator if denominator else None,
    }


def _add(audit, metric, case, expected, observed, evidence):
    audit.append(
        {
            "metric": metric,
            "case_id": case,
            "passed": observed == expected,
            "expected": expected,
            "observed": observed,
            "evidence": evidence,
        }
    )


def _projection(db, expected, observed):
    ((denominator,),) = db.execute(f"SELECT count(*) FROM ({expected})").fetchall()
    ((matched,),) = db.execute(
        f"SELECT count(*) FROM (({expected}) INTERSECT ALL ({observed}))"
    ).fetchall()
    ((observed_count,),) = db.execute(f"SELECT count(*) FROM ({observed})").fetchall()
    return {
        **_rate(matched, denominator),
        "export_rows": observed_count,
        "unmatched_expected": denominator - matched,
        "unmatched_export": observed_count - matched,
    }


def _load_exports(db, path):
    for folder, prefix in (("nodes", "n"), ("edges", "e")):
        files = sorted((path / folder).glob("*.parquet"))
        if not files:
            raise FileNotFoundError(path / folder)
        for file in files:
            db.register(f"{prefix}_{file.stem}", db.from_parquet(str(file)))
        fields = "id" if prefix == "n" else "head, tail, edge_key"
        kind = "label" if prefix == "n" else "relation"
        union = " UNION ALL ".join(
            f"SELECT '{file.stem}' AS {kind}, {fields} FROM {prefix}_{file.stem}"
            for file in files
        )
        db.execute(f"CREATE TEMP TABLE graph_{folder} AS {union}")


def _structure(db, contracts):
    node_counts = _rows(
        db,
        """SELECT label, count(*) AS node_count FROM graph_nodes
                          GROUP BY label ORDER BY label""",
    )
    edge_counts = _rows(
        db,
        """SELECT relation, count(*) AS edge_count FROM graph_edges
                          GROUP BY relation ORDER BY relation""",
    )
    nodes, unique_nodes = db.execute(
        "SELECT count(*), count(DISTINCT id) FROM graph_nodes"
    ).fetchone()
    edges, unique_edges = db.execute(
        "SELECT count(*), count(DISTINCT edge_key) FROM graph_edges"
    ).fetchone()
    endpoint_types = _rows(
        db,
        """
        SELECT e.relation, h.label AS head, t.label AS tail, count(*) AS edge_count
        FROM graph_edges e LEFT JOIN graph_nodes h ON e.head = h.id
        LEFT JOIN graph_nodes t ON e.tail = t.id GROUP BY ALL ORDER BY ALL
    """,
    )
    missing = sum(
        row["edge_count"]
        for row in endpoint_types
        if row["head"] is None or row["tail"] is None
    )
    invalid = [
        row
        for row in endpoint_types
        if row["head"] is not None
        and row["tail"] is not None
        and (
            row["relation"] not in contracts
            or row["head"] not in contracts[row["relation"]]["head_labels"]
            or row["tail"] not in contracts[row["relation"]]["tail_labels"]
        )
    ]
    (synthetic,) = db.execute(
        "SELECT count(*) FROM n_ApplicabilityRule WHERE synthetic"
    ).fetchone()
    return {
        "node_count": nodes,
        "edge_count": edges,
        "node_counts": node_counts,
        "edge_counts": edge_counts,
        "duplicate_or_null_node_ids": _rate(nodes - unique_nodes, nodes),
        "duplicate_or_null_edge_keys": _rate(edges - unique_edges, edges),
        "dangling_edges": _rate(missing, edges),
        "synthetic_rule_nodes": synthetic,
        "invalid_endpoint_labels": _rate(
            sum(row["edge_count"] for row in invalid), edges
        ),
        "invalid_endpoint_label_details": invalid,
    }


def _provenance(db, root, manifest):
    db.execute(
        "CREATE TEMP TABLE audit_assets (path VARCHAR, sha256 VARCHAR, verified BOOLEAN, category VARCHAR)"
    )
    assets = []
    for row in manifest:
        path = root / row["relative_path"]
        actual = (
            hashlib.sha256(path.read_bytes()).hexdigest() if path.is_file() else None
        )
        assets.append(
            (
                row["relative_path"],
                row["sha256"],
                actual == row["sha256"],
                row["file_category"],
            )
        )
    db.executemany("INSERT INTO audit_assets VALUES (?, ?, ?, ?)", assets)
    db.execute(
        """
        CREATE TEMP TABLE located_sources AS
        SELECT d.head, d.tail, d.source_locator
        FROM e_DERIVED_FROM d JOIN n_Source s ON d.tail = s.id
        JOIN audit_assets a ON s.relative_path = a.path AND s.file_sha256 = a.sha256 AND a.verified
        WHERE (d.source_locator = a.path OR starts_with(d.source_locator, a.path || '#'))
          AND (NOT ends_with(a.path, '.xlsx') OR regexp_matches(d.source_locator, '#sheet=.+![A-Z]*[0-9]+$'))
    """
    )
    labels = (
        "'Route','Inspection','Structure','StructureLayer','TrafficRecord','MaintenanceEvent',"
        "'MaintenanceObservation','MaintenanceCase','Standard','Clause','ApplicabilityRule',"
        "'CostReference','ServiceLifeReference'"
    )
    rows = _rows(
        db,
        f"""
        WITH located_facts AS (
            SELECT head AS id FROM located_sources
            UNION SELECT e.head FROM e_CONSOLIDATED_FROM e JOIN located_sources l ON e.tail = l.head
        )
        SELECT n.label, count(l.id) AS located, count(*) AS facts FROM graph_nodes n
        LEFT JOIN located_facts l ON n.id = l.id WHERE n.label IN ({labels}) GROUP BY 1 ORDER BY 1
    """,
    )
    return {
        "manifest_file_hashes": _rate(sum(item[2] for item in assets), len(assets)),
        "missing_or_changed_assets": [item[0] for item in assets if not item[2]],
        "located_fact_nodes": _rate(
            sum(row["located"] for row in rows), sum(row["facts"] for row in rows)
        ),
        "by_fact_label": rows,
        "scope": "Named fact nodes with at least one locatable, hash-verified local asset via DERIVED_FROM or CONSOLIDATED_FROM. Locator existence and content are independently sampled below.",
    }


def _excel_rows(root, requests):
    grouped = defaultdict(set)
    for path, sheet, row in requests:
        grouped[(path, sheet)].add(row)
    result = {}
    for (path, sheet), wanted in sorted(grouped.items()):
        with catch_warnings():
            filterwarnings("ignore", message="Workbook contains no default style")
            book = load_workbook(root / path, read_only=True, data_only=True)
        try:
            page = book[sheet]
            page.reset_dimensions()
            selected = wanted | set(range(1, 6))
            rows = {
                number: values
                for number, values in enumerate(
                    page.iter_rows(max_row=max(selected), values_only=True), 1
                )
                if number in selected
            }
            for number in wanted:
                result[(path, sheet, number)] = (
                    rows[number],
                    [rows[i] for i in range(1, 6)],
                )
        finally:
            book.close()
    return result


def _source_fields(sample, raw, headers):
    first = headers[0]
    columns = {
        "raw_route_name": first.index("路段名称"),
        "route_code": first.index("路线编码"),
        "evaluation_year": first.index("评定年份"),
        "direction_code": first.index("路线方向"),
        "start_stake_m": first.index("起点桩号"),
        "end_stake_m": first.index("终点桩号"),
        "pavement_type": first.index("路面类型"),
    }
    if "车道" in first:
        columns["lane_code"] = first.index("车道")
    table = sample["source_table_type"]
    if table == "MQI":
        columns.update(mqi=first.index("MQI"), tci=first.index("TCI"))
    elif table == "PQI":
        columns.update(pqi=first.index("PQI"), pci_standard=first.index("PCI"))
    else:
        score_header = next((row for row in headers if "规范PCI" in row), ())
        columns["pci_standard"] = score_header.index("规范PCI")
    values = {
        key: raw[index] if index < len(raw) else None for key, index in columns.items()
    }
    values.setdefault("lane_code", None)
    values["direction_code"] = {"上行": "UP", "下行": "DOWN"}.get(
        values["direction_code"], values["direction_code"]
    )
    values["pavement_type"] = {"沥青": "asphalt", "水泥": "cement"}.get(
        values["pavement_type"], values["pavement_type"]
    )
    for key in (
        "mqi",
        "tci",
        "pqi",
        "pci_standard",
        "evaluation_year",
        "start_stake_m",
        "end_stake_m",
    ):
        if key in values and isinstance(values[key], str):
            values[key] = float(values[key]) if values[key].strip() else None
    locators = {
        key: get_column_letter(index + 1) + str(sample["row_number"])
        for key, index in columns.items()
    }
    return values, locators


def _engineering_samples(db, root, seed, audit):
    samples = _rows(
        db,
        """
        WITH picked AS (
            SELECT *, row_number() OVER (PARTITION BY route_id, source_table_type
                        ORDER BY md5(source_record_id || ?), source_record_id) AS nth
            FROM source_records WHERE standard_table = 'inspections' AND primary_entity_id IS NOT NULL
        )
        SELECT p.primary_entity_id, p.source_record_id, p.relative_path, p.sheet_name, p.row_number,
               p.source_table_type, i.*, r.raw_route_name, r.route_code,
               EXISTS (SELECT 1 FROM located_sources d WHERE d.head = i.id AND d.tail = p.source_record_id) AS source_link
        FROM picked p LEFT JOIN n_Inspection i ON p.primary_entity_id = i.id
        LEFT JOIN n_Route r ON i.route_id = r.id WHERE p.nth <= 2
        ORDER BY p.route_id, p.source_table_type, p.nth
    """,
        [str(seed)],
    )
    request = lambda sample: (
        sample["relative_path"],
        sample["sheet_name"],
        sample["row_number"],
    )
    excel = _excel_rows(root, map(request, samples))
    for sample in samples:
        entity = sample["primary_entity_id"]
        path, sheet, row = request(sample)
        evidence = {"path": path, "sheet": sheet, "row": row}
        try:
            expected, cells = _source_fields(sample, *excel[(path, sheet, row)])
        except (ValueError, StopIteration) as error:
            audit.append(
                {
                    "metric": "attribute_accuracy",
                    "case_id": entity,
                    "passed": None,
                    "evidence": evidence,
                    "reason": f"Source column could not be identified: {error}",
                }
            )
            continue
        evidence["cells"] = cells
        keys = (
            "raw_route_name",
            "route_code",
            "evaluation_year",
            "direction_code",
            "lane_code",
            "start_stake_m",
            "end_stake_m",
        )

        def graph_value(key):
            return sample[key] if key in sample else None

        _add(
            audit,
            "entity_accuracy",
            entity,
            [expected[key] for key in keys],
            [graph_value(key) for key in keys],
            {**evidence, "identity_fields": list(keys)},
        )
        _add(
            audit,
            "relationship_accuracy",
            f"{entity}:DERIVED_FROM",
            True,
            sample["source_link"],
            {**evidence, "source_record_id": sample["source_record_id"]},
        )
        for key in expected.keys() - set(keys):
            _add(
                audit,
                "attribute_accuracy",
                f"{entity}:{key}",
                expected[key],
                graph_value(key),
                evidence,
            )


def _clause_samples(db, root, seed, audit):
    samples = _rows(
        db,
        """
        WITH picked AS (
          SELECT *, row_number() OVER (PARTITION BY standard_id ORDER BY md5(id || ?), id) AS nth
          FROM n_Clause WHERE clause_type = 'text_clause' AND contains(page_or_location, '#L')
        )
        SELECT p.*, EXISTS (SELECT 1 FROM e_CONTAINS_CLAUSE e WHERE e.head = p.standard_id AND e.tail = p.id) AS linked
        FROM picked p WHERE nth <= 2 ORDER BY standard_id, nth
    """,
        [str(seed)],
    )
    cache = {}
    for sample in samples:
        path, line = sample["page_or_location"].split("#L", 1)
        start, end = map(int, re.match(r"(\d+)-L(\d+)", line).groups())
        if path not in cache:
            cache[path] = (root / path).read_text(encoding="utf-8-sig").splitlines()
        actual = "\n".join(cache[path][start - 1 : end]).strip()
        evidence = {"path": path, "lines": [start, end]}
        smooth = lambda value: re.sub(r"\s+", " ", value or "").strip()
        _add(
            audit,
            "attribute_accuracy",
            f"{sample['id']}:raw_text",
            smooth(actual),
            smooth(sample["raw_text"]),
            evidence,
        )
        _add(
            audit,
            "relationship_accuracy",
            f"{sample['id']}:CONTAINS_CLAUSE",
            True,
            sample["linked"],
            evidence,
        )


def _spatiotemporal_samples(db, root, seed, audit):
    spatial = {
        "HAS_INSPECTION": "Inspection",
        "HAS_STRUCTURE": "Structure",
        "COVERED_BY": "TrafficSection",
        "AFFECTED_BY": "MaintenanceEvent",
    }
    geometry = {}
    for relation, label in spatial.items():
        candidate = "'candidate_direction_level', 'candidate_unknown_lane', 'conflict_unverified_direction'"
        if label == "MaintenanceEvent":
            candidate += ", 'conflict'"
        lane = (
            f"""AND ((b.lane_code IS NOT NULL AND a.lane_code = b.lane_code)
                       OR (b.lane_code IS NULL AND e.confidence_status IN ({candidate})))"""
            if label in ("Inspection", "MaintenanceEvent")
            else ""
        )
        geometry[relation] = _rows(
            db,
            f"""
            WITH checked AS (
              SELECT e.edge_key, e.overlap_length_m, e.coverage_ratio, e.source_coverage_ratio,
                   a.start_stake_m AS segment_start, a.end_stake_m AS segment_end,
                   b.start_stake_m AS source_start, b.end_stake_m AS source_end,
                   (a.route_id = b.route_id AND (b.direction_code IS NULL OR a.direction_code = b.direction_code) {lane}) AS compatible
              FROM e_{relation} e JOIN n_Segment a ON e.head = a.id JOIN n_{label} b ON e.tail = b.id
            ), fixed AS (
              SELECT *, least(segment_end, source_end) - greatest(segment_start, source_start) AS intersection
              FROM checked
            )
            SELECT count(*) AS evaluated, count(*) FILTER (WHERE compatible AND intersection > 0
                AND abs(intersection - overlap_length_m) < 1e-6
                AND abs(intersection / (segment_end - segment_start) - coverage_ratio) < 1e-6
                AND abs(intersection / (source_end - source_start) - source_coverage_ratio) < 1e-6) AS passed
            FROM fixed
        """,
        )[0]
        selected = _rows(
            db,
            f"""
            SELECT e.edge_key, e.overlap_length_m, e.coverage_ratio, e.source_coverage_ratio,
                   [a.start_stake_m, a.end_stake_m] AS segment, [b.start_stake_m, b.end_stake_m] AS source,
                   a.route_id AS segment_route, b.route_id AS source_route,
                   a.direction_code AS segment_direction, b.direction_code AS source_direction
            FROM e_{relation} e JOIN n_Segment a ON e.head = a.id JOIN n_{label} b ON e.tail = b.id
            ORDER BY md5(e.edge_key || ?), e.edge_key LIMIT 8
        """,
            [str(seed)],
        )
        for row in selected:
            segment, source = row["segment"], row["source"]
            overlap = max(0, min(segment[1], source[1]) - max(segment[0], source[0]))
            rounded = lambda items: [round(value, 6) for value in items]
            _add(
                audit,
                "geometry_sample_graph_endpoints",
                row["edge_key"],
                rounded(
                    [
                        overlap,
                        overlap / (segment[1] - segment[0]),
                        overlap / (source[1] - source[0]),
                    ]
                ),
                rounded(
                    [
                        row["overlap_length_m"],
                        row["coverage_ratio"],
                        row["source_coverage_ratio"],
                    ]
                ),
                row,
            )
    temporal = _rows(
        db,
        """
      WITH links AS (
        SELECT 'NEXT_INSPECTION' AS relation, e.year_gap, b.evaluation_year - a.evaluation_year AS expected,
               a.route_id = b.route_id AND a.direction_code = b.direction_code
               AND a.lane_code IS NOT DISTINCT FROM b.lane_code AS compatible
        FROM e_NEXT_INSPECTION e JOIN n_Inspection a ON e.head = a.id JOIN n_Inspection b ON e.tail = b.id
        UNION ALL
        SELECT e.relation, e.year_gap,
               (b.evaluation_year - a.reported_year) * CASE e.relation WHEN 'BEFORE_INSPECTION' THEN 1 ELSE -1 END,
               a.event_status <> 'conflict' AND a.spatial_granularity = 'lane_segment'
               AND a.route_id = b.route_id AND a.direction_code = b.direction_code AND a.lane_code = b.lane_code
        FROM (SELECT 'BEFORE_INSPECTION' AS relation, * FROM e_BEFORE_INSPECTION UNION ALL BY NAME
              SELECT 'AFTER_INSPECTION' AS relation, * FROM e_AFTER_INSPECTION) e
        JOIN n_MaintenanceEvent a ON e.head = a.id JOIN n_Inspection b ON e.tail = b.id
      ) SELECT relation, count(*) AS evaluated,
               count(*) FILTER (WHERE expected > 0 AND expected = year_gap AND compatible) AS passed
        FROM links GROUP BY 1 ORDER BY 1
    """,
    )
    _raw_spatiotemporal(db, root, audit)
    return {"spatial_geometry_and_direction": geometry, "temporal_year_order": temporal}


def _raw_spatiotemporal(db, root, audit):
    workbook = "data/raw/云罗/云罗公路技术状况(MQI)-评定明细表-2020.xlsx"
    sheet = "公路技术状况（MQI）"
    event_file = "data/raw/云罗/云罗百米单元--沥青-损坏状况PCI-2020.xlsx"
    post_file = "data/raw/云罗/云罗百米单元--沥青-损坏状况PCI-2021.xlsx"
    event_sheet = "沥青-损坏状况PCI"
    sheets = _excel_rows(
        root,
        [
            (workbook, sheet, 3),
            (workbook, sheet, 15),
            (event_file, event_sheet, 834),
            (post_file, event_sheet, 2362),
        ],
    )
    for segment, interval, entity, row in (
        ("S51_YUNLUO_UP_A_30000_30100", (30000, 30100), "INSP_000001", 3),
        ("S51_YUNLUO_UP_A_31000_31100", (31000, 31100), "INSP_000001", 3),
        ("S51_YUNLUO_UP_A_36300_36400", (36300, 36400), "INSP_000013", 15),
    ):
        raw, _ = sheets[(workbook, sheet, row)]
        intersection = max(0.0, min(interval[1], raw[12]) - max(interval[0], raw[11]))
        expected = (
            []
            if not intersection
            else [(intersection, intersection / 100, "candidate_direction_level")]
        )
        actual = db.execute(
            """SELECT overlap_length_m, coverage_ratio, confidence_status FROM e_HAS_INSPECTION
                              WHERE head = ? AND tail = ?""",
            [segment, entity],
        ).fetchall()
        detail = {
            "path": workbook,
            "sheet": sheet,
            "cells": [f"L{row}", f"M{row}"],
            "raw_interval_m": list(raw[11:13]),
            "segment_interval_m": list(interval),
        }
        _add(audit, "spatial_independent", segment, expected, actual, detail)
    raw, _ = sheets[(event_file, event_sheet, 834)]
    same_year = str(int(raw[2])) + "年1.2cm高韧超薄磨耗层" in raw[3]
    matches = db.execute(
        """
        SELECT count(*) FROM graph_edges e JOIN n_Inspection i ON e.tail = i.id
        WHERE e.head = 'MEVT_00687' AND e.relation IN ('BEFORE_INSPECTION', 'AFTER_INSPECTION')
          AND i.evaluation_year = ?
    """,
        [raw[2]],
    ).fetchone()[0]
    _add(
        audit,
        "temporal_independent",
        "same_year_unknown",
        {"same_year_text": True, "ordered_edges": 0},
        {"same_year_text": same_year, "ordered_edges": matches},
        {
            "path": event_file,
            "sheet": event_sheet,
            "cells": ["C834", "D834"],
            "annotation": raw[3],
        },
    )
    post, _ = sheets[(post_file, event_sheet, 2362)]
    gap = int(post[2]) - int(raw[2])
    compatible = post[11:15] == raw[11:15]
    actual = db.execute(
        """SELECT year_gap, temporal_order_basis FROM e_BEFORE_INSPECTION
        WHERE head = 'MEVT_00687' AND tail = 'INSP_005089' AND segment_id = 'S51_YUNLUO_UP_A_36400_36500'"""
    ).fetchall()
    _add(
        audit,
        "temporal_independent",
        "clear_after_by_year",
        [(gap, "strict_year_order")] if compatible and gap > 0 else [],
        actual,
        {
            "paths": [event_file, post_file],
            "sheet": event_sheet,
            "cells": ["C834,D834,L834:O834", "C2362,L2362:O2362"],
            "event_annotation": raw[3],
            "years": [raw[2], post[2]],
            "direction_lane_intervals": [raw[11:15], post[11:15]],
        },
    )
    for path, standard, expression, cutoff in (
        (
            "data/standard/JTG 5110-2023 公路养护技术标准.md",
            "STD_JTG_5110_2023",
            r"(2024-03-01)\s*实施",
            "2023-12-31",
        ),
        (
            "data/standard/JTG_T 5310-2026 公路养护决策技术规范.md",
            "STD_JTGT_5310_2026",
            r"(2026-06-01)\s*实施",
            "2025-12-31",
        ),
    ):
        raw_text = (root / path).read_text(encoding="utf-8-sig")
        matched = re.search(expression, raw_text)
        date = matched.group(1) if matched else None
        observed = db.execute(
            "SELECT valid_from, valid_from <= ? FROM n_Standard WHERE id = ?",
            [cutoff, standard],
        ).fetchall()
        _add(
            audit,
            "temporal_independent",
            standard,
            [(date, False)] if date else [],
            observed,
            {"path": path, "as_of": cutoff, "effective_date_source": date},
        )


def _conflict_samples(db, root, audit):
    mqi = "公路技术状况（MQI）"
    pci = "沥青-损坏状况PCI"
    structure_path = "data/raw/河惠莞/路面结构信息.xlsx"
    direction_path = "data/raw/河惠莞/河惠莞公路技术状况(MQI)-2023.xlsx"
    uhpp_path = "data/raw/新博/新博沥青-损坏状况PCI-2025.xlsx"
    nova_mqi = "data/raw/新阳/新阳东2020-公路技术状况(MQI)-评定明细表.xlsx"
    nova_pci = "data/raw/新阳/新阳东2020-百米单元--沥青-损坏状况PCI.xlsx"
    tci_path = "data/raw/云罗/云罗公路技术状况(MQI)-评定明细表-2023.xlsx"
    requests = [(structure_path, "路面结构信息", row) for row in (2, 32)] + [
        (direction_path, mqi, 3),
        (direction_path, mqi, 4),
        (uhpp_path, pci, 1085),
        (nova_mqi, mqi, 9),
        (nova_pci, pci, 70),
        (tci_path, mqi, 38),
    ]
    raw = _excel_rows(root, requests)
    for row, entity in ((2, "STR_00723"), (32, "STR_00753")):
        values, _ = raw[(structure_path, "路面结构信息", row)]
        layers = [
            float(re.match(r"([\d.]+)cm", layer).group(1))
            for layer in values[17:20]
            if layer
        ]
        expected = [(values[13] != sum(layers), values[13], sum(layers))]
        observed = db.execute(
            """SELECT has_thickness_conflict, surface_thickness_cm, parsed_surface_layers_sum_cm
                               FROM n_Structure WHERE id = ?""",
            [entity],
        ).fetchall()
        detail = {
            "path": structure_path,
            "sheet": "路面结构信息",
            "row": row,
            "reported_column": "N",
            "layer_columns": "R:T",
        }
        _add(
            audit,
            (
                "conflict_identification"
                if expected[0][0]
                else "conflict_negative_controls"
            ),
            entity,
            expected,
            observed,
            detail,
        )
    first = raw[(direction_path, mqi, 3)][0]
    second = raw[(direction_path, mqi, 4)][0]
    direction = (
        first[10:13] == second[10:13] and first[5] != second[5] and first[10] == "上行"
    )
    flags = db.execute(
        """SELECT count(*) FROM n_Inspection WHERE id IN ('INSP_097287', 'INSP_097288')
                         AND contains(quality_flags, 'direction_conflict_duplicate_up')"""
    ).fetchone()[0]
    _add(
        audit,
        "conflict_identification",
        "S6_duplicate_up",
        2 if direction else 0,
        flags,
        {
            "path": direction_path,
            "sheet": mqi,
            "cells": ["F3", "F4", "K3:M4"],
            "raw_values": [
                list(first[10:13]),
                list(second[10:13]),
                first[5],
                second[5],
            ],
        },
    )
    uhpp = raw[(uhpp_path, pci, 1085)][0][3]
    mqi_source = raw[(nova_mqi, mqi, 9)][0]
    pci_source = raw[(nova_pci, pci, 70)][0]
    for case, ids, has_conflict, detail in (
        (
            "G0422_UHPP",
            ["MEVT_00001", "MEVT_00005"],
            all(f"{year}年2cmUHPP" in uhpp for year in (2024, 2025)),
            {"path": uhpp_path, "sheet": pci, "cell": "D1085", "raw_values": uhpp},
        ),
        (
            "S14_Novachip",
            ["MEVT_00550", "MEVT_00564"],
            "2022年2cmNovachip" in mqi_source[3]
            and "2023年2cmNovachip" in pci_source[3]
            and min(mqi_source[12], pci_source[14])
            > max(mqi_source[11], pci_source[13]),
            {
                "paths": [nova_mqi, nova_pci],
                "sheets": [mqi, pci],
                "cells": ["D9,L9:M9", "D70,N70:O70"],
                "raw_values": [
                    mqi_source[3],
                    pci_source[3],
                    mqi_source[11:13],
                    pci_source[13:15],
                ],
            },
        ),
    ):
        observed = db.execute(
            """SELECT count(*) FROM n_MaintenanceEvent WHERE id IN (?, ?) AND event_status = 'conflict'
            AND NOT EXISTS (SELECT 1 FROM graph_edges e WHERE e.head = id AND e.relation IN ('BEFORE_INSPECTION','AFTER_INSPECTION'))""",
            ids,
        ).fetchone()[0]
        _add(
            audit,
            "conflict_identification",
            case,
            2 if has_conflict else 0,
            observed,
            {**detail, "entity_ids": ids},
        )
    path = "data/standard/JTG 5210-2018 公路技术状况评定标准.md"
    lines = (root / path).read_text(encoding="utf-8-sig").splitlines()
    actual_code = lines[9].replace("—", "-").strip()
    observed = db.execute(
        "SELECT review_status, standard_code FROM n_Standard WHERE id = 'STD_JTG_5210_2018'"
    ).fetchall()
    _add(
        audit,
        "conflict_identification",
        "JTG_filename_content",
        [("conflict", actual_code)],
        observed,
        {
            "path": path,
            "line": 10,
            "filename_code": "JTG 5210-2018",
            "body_code": actual_code,
        },
    )
    path = "data/raw/养护措施费用.docx"
    doc = Document(root / path)
    caption = next(p.text for p in doc.paragraphs if p.text.startswith("表A.1-5 "))
    level = doc.tables[4].rows[0].cells[2].text
    rules = db.execute(
        """SELECT DISTINCT review_status FROM n_ApplicabilityRule
                          WHERE id LIKE 'RULE_CONFLICT_DOCX_A15_%'"""
    ).fetchall()
    _add(
        audit,
        "conflict_identification",
        "DOCX_A.1-5_traffic_scope",
        [("conflict",)] if "中、轻交通" in caption and level == "重、特重" else [],
        rules,
        {
            "path": path,
            "caption": caption,
            "table_index": 4,
            "cell": "R0C2",
            "raw_value": level,
        },
    )
    tci = raw[(tci_path, mqi, 38)][0][26]
    flagged = db.execute(
        "SELECT tci, has_quality_flag FROM n_Inspection WHERE id = 'INSP_000747'"
    ).fetchall()
    _add(
        audit,
        "anomaly_control",
        "S51_negative_TCI",
        [(tci, True)],
        flagged,
        {"path": tci_path, "sheet": mqi, "cell": "AA38", "raw_value": tci},
    )


def evaluate_graph(root: Path, output: Path, seed: int) -> dict:
    """Recompute P8 graph quality. All graph and source access is read-only."""
    root = Path(root).resolve()
    output = Path(output)
    cfg = load_config(root=root)
    processed = root / cfg.paths.processed_dir
    manifest_path = root / cfg.paths.audit_output_dir / "source_manifest.csv"
    with manifest_path.open(encoding="utf-8-sig", newline="") as handle:
        manifest = list(csv.DictReader(handle))
    contracts = yaml.safe_load(
        (root / "ontology/relationships.yaml").read_text(encoding="utf-8")
    )["relationships"]
    audit = []
    with duckdb.connect(str(root / cfg.paths.duckdb_path), read_only=True) as db:
        _load_exports(db, processed / "graph_import")
        structure = _structure(db, contracts)
        coverage = {
            label: _projection(
                db, f"SELECT {key} FROM {table}", f"SELECT id FROM n_{label}"
            )
            for label, (table, key) in NODE_PROJECTIONS.items()
        }
        coverage["Source"][
            "scope"
        ] = "Normalized Excel source rows; export additionally holds document-level source nodes."
        coverage.update(
            {
                relation: _projection(
                    db,
                    f"SELECT {key} FROM {table}",
                    f"SELECT {other} FROM e_{relation}",
                )
                for relation, (table, key, other) in EDGE_PROJECTIONS.items()
            }
        )
        provenance = _provenance(db, root, manifest)
        coverage["Standard"] = _projection(
            db,
            "SELECT path FROM audit_assets WHERE category IN ('standard_document','cost_reference_docx')",
            "SELECT DISTINCT s.relative_path FROM n_Standard n JOIN e_DERIVED_FROM d ON n.id=d.head JOIN n_Source s ON d.tail=s.id",
        )
        clauses = db.read_json(str(processed / "clauses.jsonl"))
        db.register("normative_clauses", clauses)
        coverage["Clause"] = _projection(
            db, "SELECT id FROM normative_clauses", "SELECT id FROM n_Clause"
        )
        _engineering_samples(db, root, seed, audit)
        _clause_samples(db, root, seed, audit)
        consistency = _spatiotemporal_samples(db, root, seed, audit)
        _conflict_samples(db, root, audit)
    sample_metrics = {}
    for name in sorted({item["metric"] for item in audit}):
        items = [item for item in audit if item["metric"] == name]
        evaluated = [item for item in items if item["passed"] is not None]
        sample_metrics[name] = {
            **_rate(sum(item["passed"] for item in evaluated), len(evaluated)),
            "sampled": len(items),
            "unverified": len(items) - len(evaluated),
        }
    summary = {
        "seed": seed,
        "graph_snapshot": (processed / "graph_import").relative_to(root).as_posix(),
        "structure": structure,
        "projection_coverage": coverage,
        "provenance": provenance,
        "exhaustive_internal_consistency": consistency,
        "source_sample_metrics": sample_metrics,
        "sample_methods": {
            "engineering": "Two raw source rows per available route/inspection-table stratum, ranked by seeded MD5 of source row ID. Identity, source relationship and selected reported attributes are separate units.",
            "normative": "Two located Markdown text clauses per available standard, ranked by seeded MD5 of clause ID. Text checked against project-held transcription.",
            "spatial_temporal": "Exhaustive consistency uses graph endpoints. Independent checks use source-located, hand-reproducible examples, including a half-open boundary and strict calendar order.",
            "conflicts": "Purposive source-backed positive cases from the project checklist and one negative check. Counts apply to these cases only. A candidate year conflict is not adjudicated as a confirmed construction year.",
            "uncertainty": "Counts and unverified samples are explicit. Cases were not randomly drawn across all node/relationship types or across the population of conflicts; project-wide semantic accuracy is unestimated.",
        },
    }
    output.mkdir(parents=True, exist_ok=True)
    (output / "graph_quality_summary.json").write_text(
        json.dumps(summary, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    ordered = sorted(audit, key=lambda row: (row["metric"], row["case_id"]))
    with (output / "graph_quality_audit.jsonl").open("w", encoding="utf-8") as handle:
        for row in ordered:
            handle.write(json.dumps(row, ensure_ascii=False) + "\n")
    return summary


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, default=Path.cwd())
    parser.add_argument("--output", type=Path, default=Path("results/evaluation"))
    parser.add_argument("--seed", type=int, default=20261201)
    args = parser.parse_args()
    quality = evaluate_graph(args.root, args.output, args.seed)
    print(json.dumps(quality["source_sample_metrics"], ensure_ascii=False, indent=2))
