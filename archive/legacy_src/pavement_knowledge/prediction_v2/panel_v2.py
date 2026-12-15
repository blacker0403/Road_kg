"""Rebuild the v1 annual selection, including unmatched 2025 baselines, from read-only facts."""
import hashlib
import json

import duckdb
import numpy as np
import pandas as pd

from pavement_knowledge.prediction import panel_builder as v1
from pavement_knowledge.prediction.normative import SUBINDICES, synthesize_pqi
from . import CFG, ROOT, DATA, META, regime

INDICES = (*SUBINDICES, "pqi")
GY = "G80_GUANGYUN"
SURFACE = """e.treatment_review_status = 'approved'
             AND e.process_type NOT IN ('base_or_subgrade_grouting', 'unknown_mill_or_overlay')"""


def block(route, stake):
    return f"{route}_KM{int(stake // 1000):04d}"


def partition(name):
    # The same route-km remains in one partition across all years, lanes and directions.
    fold = int(hashlib.sha256(f"{CFG['seed']}:{name}".encode()).hexdigest(), 16) % 10
    return "prob" if fold == 0 else "interval" if fold in (1, 2) else "fit"


def topology(c):
    observed = c.sql("""SELECT route_id, direction_code, list(DISTINCT lane_code ORDER BY lane_code)
                        FROM inspections WHERE pavement_type='asphalt' AND lane_code IS NOT NULL GROUP BY ALL""").fetchall()
    expected = {(r, d): order[:n] for r, n in CFG["lanes_per_direction"].items()
                for d, order in CFG["lane_order"].items()}
    if {(r, d): lanes for r, d, lanes in observed} != expected:
        raise ValueError("Observed lane codes differ from configured topology")
    return expected


def add_spatial_features(rows, lanes):
    keys = ["route_id", "direction_code", "evaluation_year", "lane_code", "start_stake_m"]
    table = rows.set_index(keys)[["source_record_id", "end_stake_m", "structure_id", "partition",
                                  "dominant_structure_coverage_t",
                                  "is_standard_100m", *[f"{i}_t" for i in INDICES]]]
    if not table.index.is_unique:
        raise ValueError("Ambiguous spatial lookup")
    nearby = {}
    for (route, direction), order in lanes.items():
        for j, lane in enumerate(order):
            nearby[route, direction, lane] = (order[j-1] if j else None, order[j+1] if j+1 < len(order) else None)
    pairs = [nearby[k] for k in zip(rows.route_id, rows.direction_code, rows.lane_code)]
    sides = [dict(start_stake_m=rows.start_stake_m - 100), dict(start_stake_m=rows.end_stake_m),
             *[dict(lane_code=list(codes)) for codes in zip(*pairs)]]
    neighbors, gates, valid, boundaries = [], [], [], []
    pure = rows.dominant_structure_coverage_t.eq(1)
    for j, changes in enumerate(sides):
        other = table.reindex(pd.MultiIndex.from_frame(rows[keys].assign(**changes))).set_axis(rows.index)
        match = other.source_record_id.notna()
        if j < 2:
            match &= rows.is_standard_100m & other.is_standard_100m.eq(True)
            if j == 0:
                match &= other.end_stake_m.eq(rows.start_stake_m)
        else:
            match &= other.end_stake_m.eq(rows.end_stake_m)
        known = match & other.structure_id.notna() & rows.structure_id.notna()
        same = pure & other.dominant_structure_coverage_t.eq(1) & other.structure_id.eq(rows.structure_id)
        # A partition edge removes the donor, but is not itself a structure boundary.
        boundaries.append(known & ~same)
        gates.append(known & same & other.partition.eq(rows.partition))
        valid.append(match)
        neighbors.append(other)
    left, right, inner, outer = gates
    feat = dict(left_same_struct_t=left, right_same_struct_t=right, lateral_same_struct_t=inner | outer,
                lateral_inner_same_struct_t=inner, lateral_outer_same_struct_t=outer,
                gated_neighbor_count_t=left.astype(int) + right.astype(int),
                adjacent_lane_count_t=valid[2].astype(int) + valid[3].astype(int),
                lateral_gated_count_t=inner.astype(int) + outer.astype(int))
    feat["is_structure_boundary_t"] = rows.dominant_structure_coverage_t.lt(1) | boundaries[0] | boundaries[1]
    for name in INDICES:
        col = f"{name}_t"
        measures = [n[col].where(g) for n, g in zip(neighbors, gates)]
        for offset, mean, diff in [(0, "gated_neighbor_mean", "spatial_residual"),
                                   (2, "adjacent_lane_mean", "lateral_difference")]:
            avg = pd.concat(measures[offset:offset+2], axis=1).mean(axis=1)
            feat[f"{name}_{mean}_t"] = avg
            feat[f"{name}_{diff}_t"] = rows[col] - avg
    feat["neighbor_source_record_ids_t"] = [
        v1._record_ids(*ids) for ids in zip(*(n.source_record_id.where(g) for n, g in zip(neighbors, gates)))]
    result = pd.concat([rows, pd.DataFrame(feat, index=rows.index)], axis=1)
    for (r, d), order in lanes.items():
        if len(order) > 1 and not result.loc[(rows.route_id == r) & (rows.direction_code == d),
                                             "adjacent_lane_count_t"].gt(0).any():
            raise ValueError(f"No observed lateral links for {r} {d}")
    return result


def latest_child_pci_year(children):
    """An undated contributing child makes the entire parent unusable."""
    years = children.groupby("parent_case_id").after_eval_year.agg(["max", "count", "size"])
    return years.loc[years["count"].eq(years["size"]), "max"].to_dict()


def read_cases(c, dropped_gy_segments, endpoint):
    events = c.sql(f"""SELECT event_id, earliest_non_backfill_eval_year FROM maintenance_events e
                       WHERE {SURFACE} AND event_status='reported'
                       AND earliest_non_backfill_eval_year IS NOT NULL""").fetchall()
    evidence = dict(events)
    children = c.sql("""SELECT parent_case_id, segment_id, after_eval_year FROM maintenance_cases
                        WHERE case_level='unit_subcase' AND post_pci_standard IS NOT NULL""").df()
    # A stored parent delta cannot be separated from a discarded child observation.
    affected = children.after_eval_year.eq(endpoint) & children.segment_id.isin(dropped_gy_segments)
    excluded = set(children.loc[affected, "parent_case_id"])
    latest = latest_child_pci_year(children)
    records = []
    with (ROOT / CFG["cases"]).open() as stream:
        for line in stream:
            case = json.loads(line)
            pre = case["retrospective_pre_state_features"]
            post = case["historical_action_and_post_observations"]
            if not (case["case_level"] == "parent_corridor_case"
                    and case["case_id"] in latest
                    and case["case_quality_grade"] in CFG["priors"]["grades"]
                    and case["eligible_for_formal_recommendation_retrieval"]
                    and post["event_id"] in evidence and not post["conflict_reason"]
                    and post["can_compute_observational_delta"] and post["observed_pci_delta"] is not None
                    and pre["pre_pavement_type"] == "asphalt"
                    and pre["before_eval_year"] < post["reported_year"] < post["after_eval_year"]):
                continue
            route = pre["route_id"]
            blocks = [block(route, k*1000) for k in range(int(pre["start_stake_m"]//1000),
                                                          int(np.ceil(pre["end_stake_m"]/1000)))]
            records.append(dict(case_id=case["case_id"], route_id=route, blocks=blocks,
                                grade=case["case_quality_grade"], treatment_id=post["treatment_id"],
                                after_eval_year=post["after_eval_year"], evidence_year=evidence[post["event_id"]],
                                max_child_after_eval_year=latest[case["case_id"]],
                                structure=pre["pre_structure_category"], pci=pre["pre_pci_standard"],
                                delta=post["observed_pci_delta"], fit_blocks=all(partition(b) == "fit" for b in blocks)))
    cases = pd.DataFrame(records)
    discard = cases.case_id.isin(excluded)
    return cases[~discard].sort_values("case_id").reset_index(drop=True), int(discard.sum())


def annual_data():
    years = CFG["base_years"]
    endpoint = max(years) + 1
    with duckdb.connect(str(ROOT / CFG["database"]), read_only=True) as c:
        lanes = topology(c)
        matches = c.execute(v1.INSPECTION_MATCHES_SQL, [min(years), max(years)+1]).df()
        annual, winners, audit = v1._select_annual_inspections(matches, CFG["min_coverage"])
        rows = annual.drop(columns=["seg_insp_map_id", "source_coverage_ratio"])
        wide = rows.pivot(index="segment_id", columns="evaluation_year", values="pci_standard_t")
        same = wide.index[(wide[min(years)] < 100) & (wide[min(years)] == wide[endpoint])]
        dropped_gy_segments = set(same) & set(rows.loc[rows.route_id.eq(GY), "segment_id"])
        drop = rows.evaluation_year.eq(endpoint) & rows.segment_id.isin(dropped_gy_segments)
        audit.update(dropped_guangyun_equal_non100_2025_rows=int(drop.sum()),
                     dropped_guangyun_segment_count=len(dropped_gy_segments),
                     dropped_guangyun_segment_ids=sorted(dropped_gy_segments),
                     dropped_guangyun_source_record_ids=sorted(rows.loc[drop, "source_record_id"]))
        # Keep every earlier observation, including valid 2024 spatial donors.
        annual = rows.loc[~drop].copy()
        c.register("prediction_bases", annual)
        c.register("prediction_inspection_winners", winners)
        # Use exactly the v1 conflict and first-evidence gates also for the surface proxy.
        sql = v1.CONTEXT_SQL.replace("m.reported_year, src.first_evidence_year",
            f"m.reported_year, ({SURFACE}) AS is_surface, src.first_evidence_year").replace(
            "AS years_since_prior_maint_lt_t,", """AS years_since_prior_maint_lt_t,
            evaluation_year - max(reported_year) FILTER (WHERE reported_year < evaluation_year
                 AND as_of_kind='lane' AND is_surface) AS years_since_last_surface_maint,""")
        context = c.execute(sql).df()
        coverage = c.sql("""SELECT segment_id, structure_id, coverage_ratio AS dominant_structure_coverage_t
                            FROM segment_structure_mapping WHERE coverage_ratio > 0""").df()
        context = context.merge(coverage, on=["segment_id", "structure_id"], how="left", validate="m:1")
        cases, audit["dropped_guangyun_p6_parents"] = read_cases(c, dropped_gy_segments, endpoint)
    rows = v1._add_history(annual.drop(columns="pci_repaired_t")).merge(context, on=v1.KEY, validate="1:1")
    rows["as_of_year"] = rows.evaluation_year
    rows["eval_only_equal_non100"] = rows.segment_id.isin(set(same) - dropped_gy_segments) & rows.as_of_year.ge(endpoint-1)
    rows["guangyun_2020_2025_duplicate_flag"] = rows.eval_only_equal_non100 & rows.route_id.eq(GY)
    rows["patch_gap_t"] = rows.pci_repaired_t - rows.pci_standard_t
    rows["mask_pssi_t"] = rows.pssi_t.notna()
    rows["is_main_driving_lane"] = rows.lane_code.isin(["A", "B"])
    rows["history_length_years"] = rows.history_years_count_le_t
    rows["cold_start_no_prev_pci"] = rows.pci_standard_t_minus_1.isna()
    rows["structure_effective_time_unknown"] = rows.structure_effective_time_status.fillna("unknown").eq("unknown")
    rows["input_mode"] = np.where(rows[v1.INDEX_COLUMNS].notna().all(axis=1), "full_5", "pci_fallback")
    rows["prediction_mode"] = rows.input_mode
    rows["pqi_t"] = synthesize_pqi(*(rows[col] for col in v1.INDEX_COLUMNS))
    rows["spatial_block_id"] = [block(r, s) for r, s in zip(rows.route_id, rows.start_stake_m)]
    rows["partition"] = rows.spatial_block_id.map({k: partition(k) for k in rows.spatial_block_id.unique()})
    rows["traffic_outlier_mask"] = rows.traffic_is_suspected_outlier.eq(True).fillna(False)
    for col, cap in CFG["traffic_caps"].items():
        rows[col+"_raw"] = rows[col]
        rows[col+"_capped"] = rows[col].clip(0, cap)
        rows[col] = rows[col+"_capped"].mask(rows.traffic_outlier_mask)
    rows = add_spatial_features(rows, lanes)
    ids = ["source_record_id", "distress_source_record_id", "route_source_record_id", "traffic_source_record_id",
           "structure_source_record_ids", "maint_source_record_ids", "history_source_record_ids_le_t",
           "neighbor_source_record_ids_t"]
    rows["source_record_ids"] = [v1._record_ids(*x) for x in rows[ids].itertuples(index=False, name=None)]
    return rows, cases, audit


def add_priors(rows, panel, cases, held_route=None):
    """Rank independently within each donor route. Calibration blocks never donate outcomes."""
    cfg = CFG["priors"]
    donor = panel.partition.eq("fit") & panel.route_id.ne(held_route)
    pool = panel.loc[donor].sort_values(["after_eval_year", "panel_row_id"], ascending=[False, True])
    p6 = cases[cases.fit_blocks & cases.route_id.ne(held_route)]
    # Route-prefixed km keys imply disjoint blocks whenever routes differ.
    if not all(b.startswith(r+"_KM") for b, r in zip(rows.spatial_block_id, rows.route_id)):
        raise ValueError("Unscoped block")
    profiles = pd.DataFrame(dict(year=rows.as_of_year, route=rows.route_id,
                                 tier=(rows.pci_standard_t // 2).astype(int),
                                 structure=rows.structure_category.fillna("unknown"), mode=rows.input_mode))
    groups = profiles.groupby(list(profiles), sort=True).indices
    deltas = panel.target_delta_pci_standard.to_numpy()
    blocks = panel.spatial_block_id.to_numpy()
    routes = panel.route_id.to_numpy()
    after = panel.after_eval_year.to_numpy()
    donors = {}
    for r, part in pool.groupby("route_id"):
        donors[r] = (part.panel_row_id.to_numpy(), part.pci_standard_t.to_numpy(),
                     part.structure_category.fillna("unknown").to_numpy(), part.input_mode.to_numpy())
    cache, records = {}, []
    group_no = np.empty(len(rows), dtype=int)
    for (year, route, tier, struct, mode), positions in groups.items():
        group_no[positions] = len(records)
        refs = []
        center = min(100, 2*tier + 1)
        for r, (ids, pci, structure, modes) in donors.items():
            if r == route:
                continue
            key = (year, tier, struct, mode, r)
            if key not in cache:
                eligible = np.flatnonzero(after[ids] <= year)
                distance = (abs(pci[eligible]-center) + 3*(structure[eligible] != struct)
                            + 2*(modes[eligible] != mode))
                counts, selected = {}, []
                for i in ids[eligible[np.argsort(distance, kind="stable")]]:
                    b = blocks[i]
                    if counts.get(b, 0) >= cfg["per_block"]:
                        continue
                    counts[b] = counts.get(b, 0)+1
                    selected.append(int(i))
                    if len(selected) == cfg["per_route"]:
                        break
                cache[key] = selected
            refs.extend(cache[key])
        weights = 0.8 ** (year - after[refs])
        if refs:
            weights /= weights.sum()
        shares = np.array([weights[routes[refs] == r].sum() for r in set(routes[refs])])
        eligible = p6[(p6.route_id != route) & (p6.after_eval_year <= year) & (p6.evidence_year <= year)
                      & (p6.max_child_after_eval_year <= year)]
        matched = eligible[(eligible.structure == struct) & (abs(eligible.pci-center) <= 3)]
        n, k = len(matched), cfg["shrinkage"]
        records.append(dict(k2c_ref_row_ids=refs, k2c_route_entropy=float(-np.sum(shares*np.log(shares))),
                            k2c_effective_sample_size=1/(weights@weights) if refs else 0.,
                            k2c_distinct_blocks=len(set(blocks[refs])),
                            k2c_pci_delta=weights@deltas[refs] if refs else np.nan,
                            k2d_ref_case_ids=matched.case_id.tolist(), k2d_global_case_ids=eligible.case_id.tolist(),
                            k2d_support_count=n, k2d_shrinkage_weight=n/(n+k),
                            k2d_pci_delta=(matched.delta.sum()+k*eligible.delta.mean())/(n+k)))
    return pd.DataFrame(records).iloc[group_no].set_axis(rows.index)


def build():
    rows, cases, audit = annual_data()
    endpoint = max(CFG["base_years"]) + 1
    dropped_gy_segments = set(audit["dropped_guangyun_segment_ids"])
    rows["regime_tag"] = rows.as_of_year.map(regime)
    labels = {f"{i}_t": f"target_{i}_t1" for i in SUBINDICES}
    labels.update(eval_only_pqi_t="target_pqi_t1", source_record_id="target_source_record_id",
                  inspection_coverage_ratio="target_inspection_coverage_ratio")
    targets = rows[[*v1.KEY, *labels]].rename(columns=labels)
    targets["after_eval_year"] = targets.evaluation_year
    targets["evaluation_year"] -= 1
    panel = rows.merge(targets, on=v1.KEY, validate="1:1").sort_values(v1.KEY[::-1]).reset_index(drop=True)
    panel = panel.copy()
    panel["panel_row_id"] = np.arange(len(panel), dtype=np.int32)
    panel["split"] = panel.as_of_year.map(lambda t: "test" if t == endpoint-1 else "val" if t == endpoint-2 else "train")
    panel["eval_target_full_5"] = panel.input_mode.eq("full_5") & panel[
        [f"target_{i}_t1" for i in SUBINDICES]].notna().all(axis=1)
    panel["eval_only_is_natural_regime"] = ~panel.eval_only_has_t_or_t1_maint
    for i in INDICES:
        panel[f"target_delta_{i}"] = panel[f"target_{i}_t1"] - panel[f"{i}_t"]
    check = [*v1.KEY, "route_id", "as_of_year", "input_mode", "source_record_id", "target_source_record_id",
             "eval_target_full_5", *v1.INDEX_COLUMNS, *[f"target_{i}_t1" for i in INDICES]]
    old = pd.read_parquet(ROOT / CFG["reference_panel"], columns=check)
    drop = old.route_id.eq(GY) & old.as_of_year.eq(endpoint-1) & old.segment_id.isin(dropped_gy_segments)
    if sorted(old.loc[drop, "target_source_record_id"]) != audit["dropped_guangyun_source_record_ids"]:
        raise ValueError("Discarded endpoint observations do not match v1 targets")
    old = old[~drop].sort_values(v1.KEY[::-1]).reset_index(drop=True)
    pd.testing.assert_frame_equal(panel[check], old, check_dtype=False, check_exact=True)
    np.testing.assert_array_equal(panel.panel_row_id, np.arange(len(panel)))
    # Check all years together: a calibration target at t+1 can become a later feature.
    for part, subset in rows.groupby("partition"):
        donors = set(subset.neighbor_source_record_ids_t.explode().dropna())
        foreign = panel.loc[panel.partition.ne(part), "target_source_record_id"]
        if not donors.isdisjoint(foreign):
            raise ValueError(f"Cross-partition spatial sources in {part}")
    for col in ["traffic_year", "maint_max_source_year_t", "maint_max_conflict_year_t"]:
        if rows[col].gt(rows.as_of_year).any():
            raise ValueError(f"Future evidence in {col}")
    op = rows[rows.as_of_year.eq(endpoint)].copy().reset_index(drop=True)
    op = op.drop(columns=[c for c in op if c.startswith("eval_only_")]).assign(**META, target_year=endpoint+1)
    panel = pd.concat([panel, add_priors(panel, panel, cases)], axis=1)
    op = pd.concat([op, add_priors(op, panel, cases)], axis=1)
    audit.update(annual_rows=len(rows), transitions=len(panel), v1_exact_match=True, p6_eligible_parents=len(cases),
                 reference_blocks="fit only", operational_rows=len(op), cold_starts=int(op.cold_start_no_prev_pci.sum()),
                 lateral_rows=int(panel.adjacent_lane_count_t.gt(0).sum()),
                 mixed_structure_rows=int(panel.dominant_structure_coverage_t.lt(1).sum()),
                 spatial_donor_policy="same partition, both cells fully covered by the same structure",
                 lateral_gated_rows=int(panel.lateral_same_struct_t.sum()),
                 retained_boundary_rows=int((panel.is_structure_boundary_t & panel.gated_neighbor_count_t.gt(0)).sum()),
                 guangyun_flagged=int(panel.guangyun_2020_2025_duplicate_flag.sum()),
                 traffic_masked=int(panel.traffic_outlier_mask.sum()),
                 by_year_mode={str(k): len(g) for k, g in panel.groupby(["as_of_year", "input_mode"])})
    return panel, op, cases, audit
