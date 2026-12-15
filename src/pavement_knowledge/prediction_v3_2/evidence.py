"""Retrospective source ledger and dated, outcome-side flags for training only."""
from hashlib import sha256

import duckdb
import numpy as np
import pandas as pd
from openpyxl import load_workbook

from pavement_knowledge.prediction_v3_1.panel_adapter import PanelForecastAdapter

from . import DB, PANEL, ROOT

AUDIT = ROOT/"archive/legacy_results/research/pci_recovery_audit_20261214"
MEASURES = dict(long_crack_m="LONG_CRACK", trans_crack_m="TRANS_CRACK",
                long_patch_m="PATCH_STRIP_LONG", trans_patch_m="PATCH_STRIP_TRANS",
                block_patch_m2="PATCH_BLOCK")
NEW, INCREASED, NONE = "new_same_orientation", "increased_same_orientation", "no_matching_pattern"


def event_links():
    """One candidate per lane unit and event. Date evidence locally, not at a project extremity."""
    with duckdb.connect(str(DB), read_only=True) as db:
        return db.sql("""
            WITH disputes AS (
                SELECT e.event_id, min(greatest(e.earliest_non_backfill_eval_year,
                                              f.earliest_non_backfill_eval_year)) AS conflict_year
                FROM maintenance_events e JOIN maintenance_events f
                ON e.route_id=f.route_id AND e.direction_code=f.direction_code
                    AND e.start_stake_m<f.end_stake_m AND e.end_stake_m>f.start_stake_m
                    AND e.treatment_id=f.treatment_id AND e.reported_year<>f.reported_year
                    AND e.conflict_reason=f.conflict_reason
                WHERE e.event_status='conflict' AND f.event_status='conflict' GROUP BY e.event_id
            )
            SELECT u.segment_id, u.route_id, u.direction_code, u.lane_code, e.event_id,
                   e.reported_year, e.treatment_id, e.raw_measure_name, e.event_status,
                   e.spatial_granularity AS source_granularity, e.conflict_reason, d.conflict_year,
                   e.start_stake_m AS event_start_m, e.end_stake_m AS event_end_m,
                   (least(u.end_stake_m,e.end_stake_m)-greatest(u.start_stake_m,e.start_stake_m))
                        /(u.end_stake_m-u.start_stake_m) AS coverage_ratio,
                   min(src.source_eval_year) FILTER (WHERE NOT src.is_backfilled_into_earlier_table
                         AND src.source_eval_year>=o.reported_year) AS first_evidence_year,
                   bool_or(src.is_backfilled_into_earlier_table) AS has_backfill,
                   count(DISTINCT src.obs_source_id) AS source_count,
                   string_agg(src.source_record_id,'|' ORDER BY src.obs_source_id) AS source_record_ids,
                   string_agg(src.source_locator,'|' ORDER BY src.obs_source_id) AS source_locators,
                   string_agg(src.source_eval_year::VARCHAR,'|' ORDER BY src.obs_source_id) AS source_years,
                   string_agg(src.is_backfilled_into_earlier_table::INT::VARCHAR,'|'
                              ORDER BY src.obs_source_id) AS source_backfill
            FROM segment_master u JOIN maintenance_events e
              ON u.route_id=e.route_id AND u.direction_code=e.direction_code
              AND (e.lane_code IS NULL OR u.lane_code=e.lane_code)
              AND u.start_stake_m<e.end_stake_m AND u.end_stake_m>e.start_stake_m
            JOIN maintenance_event_observations eo USING (event_id)
            JOIN maintenance_observations o ON o.observation_id=eo.observation_id
              AND u.route_id=o.route_id AND u.direction_code=o.direction_code
              AND (o.lane_code IS NULL OR u.lane_code=o.lane_code)
              AND u.start_stake_m<o.end_stake_m AND u.end_stake_m>o.start_stake_m
            JOIN maintenance_observation_sources src ON src.observation_id=o.observation_id
            LEFT JOIN disputes d ON d.event_id=e.event_id
            GROUP BY ALL ORDER BY u.segment_id, e.reported_year, e.event_id
        """).df()


def _measurements(cutoff=None):
    quantities = ", ".join(f"sum(measured_value) FILTER (WHERE distress_code='ASPHALT_{code}') AS {name}"
                           for name, code in MEASURES.items())
    with duckdb.connect(str(DB), read_only=True) as db:
        return db.sql(f"""
            WITH damage AS (
                SELECT inspection_id, {quantities},
                       string_agg(distress_record_id,'|' ORDER BY distress_record_id) AS distress_ids,
                       string_agg(distress_code||':'||severity||':'||value_state||':'||raw_value,
                                  '|' ORDER BY distress_record_id) AS distress_detail
                FROM distress_records WHERE pavement_domain='asphalt' GROUP BY inspection_id
            ), supplied AS (
                SELECT DISTINCT m.segment_id, m.evaluation_year, true AS history_provided
                FROM segment_inspection_mapping m JOIN maintenance_observation_sources a
                  ON a.source_inspection_id=m.inspection_id
                JOIN maintenance_observations o USING (observation_id)
                WHERE m.source_table_type IN ('asphalt_PCI','PQI')
                  AND NOT a.is_backfilled_into_earlier_table AND a.source_eval_year>=o.reported_year
            )
            SELECT m.segment_id, m.evaluation_year, i.inspection_id AS pci_inspection_id,
                   i.distress_observation_status AS distress_status, i.source_locator AS pci_locator,
                   i.source_record_id AS pci_source_id, s.row_number AS pci_row, s.source_id AS batch,
                   i.maintenance_history_raw AS raw_history, i.available_time_status AS availability,
                   m.coverage_ratio AS pci_coverage, coalesce(h.history_provided,false) AS history_provided,
                   d.* EXCLUDE(inspection_id)
            FROM segment_inspection_mapping m JOIN inspections i USING (inspection_id)
            JOIN segment_master u ON u.segment_id=m.segment_id
            JOIN source_records s ON i.source_record_id=s.source_record_id
            LEFT JOIN damage d ON d.inspection_id=i.inspection_id
            LEFT JOIN supplied h ON h.segment_id=m.segment_id AND h.evaluation_year=m.evaluation_year
            WHERE i.source_table_type='asphalt_PCI' AND i.route_id=u.route_id
              AND (? IS NULL OR m.evaluation_year <= ?)
              AND i.direction_code=u.direction_code AND i.lane_code=u.lane_code
              AND i.start_stake_m<u.end_stake_m AND i.end_stake_m>u.start_stake_m
            ORDER BY m.segment_id,m.evaluation_year
        """, params=[cutoff, cutoff]).df()


def patch_flags(p):
    """Only observed rows can lose a positive crack. Blank and measured zero stay distinct."""
    inspected = p.pci_inspection_id_t.notna() & p.pci_inspection_id_t1.notna()
    flags = {}
    for t in ("t", "t1"):
        for name in MEASURES:
            x = p[f"{name}_{t}"]
            flags[f"{name}_state_{t}"] = np.select(
                [p[f"pci_inspection_id_{t}"].isna(), x.isna(), x.eq(0)],
                ["not_inspected", "blank", "measured_zero"], "measured_positive")
    for axis in ("long", "trans"):
        crack, patch = axis+"_crack_m", axis+"_patch_m"
        lost = inspected & p[crack+"_t"].gt(0) & ~p[crack+"_t1"].gt(0)
        a, b = p[patch+"_t"], p[patch+"_t1"]
        flags[axis+"_new"] = lost & ~a.gt(0) & b.gt(0)
        flags[axis+"_increased"] = lost & a.gt(0) & b.gt(a)
    new = flags["long_new"] | flags["trans_new"]
    increase = flags["long_increased"] | flags["trans_increased"]
    flags["patch_pattern"] = np.select([new, increase], [NEW, INCREASED], NONE)
    flags["suspected_routine_patch"] = new | increase
    flags["block_patch_increase"] = inspected & p.block_patch_m2_t1.gt(p.block_patch_m2_t.fillna(0))
    flags["strict_pattern"] = ((new | increase) & p.distress_status_t1.eq("inspected_only_patch_trace")
                               & ~p[["long_patch_m_t", "trans_patch_m_t", "block_patch_m2_t"]].gt(0).any(axis=1))
    return pd.DataFrame(flags, index=p.index)


def _neighbors(p):
    """Touching units only. Neighbor outcomes are retrospective diagnostics, never covariates."""
    keys = ["route_id", "direction_code", "lane_code", "as_of_year"]
    sides = []
    for a, b in [("start_stake_m", "end_stake_m"), ("end_stake_m", "start_stake_m")]:
        side = p[keys+[a]].merge(p[keys+[b, "segment_id", "target_delta_pci_standard",
                                        "suspected_routine_patch"]].rename(columns={b: a}),
                                 how="left", on=keys+[a], validate="1:1")
        sides.append(side)
    changes = pd.concat([s.target_delta_pci_standard for s in sides], axis=1)
    return pd.DataFrame(dict(neighbor_left=sides[0].segment_id, neighbor_right=sides[1].segment_id,
                             neighbor_n=changes.count(axis=1), neighbor_rises=changes.gt(0).sum(axis=1),
                             neighbor_mean_delta=changes.mean(axis=1),
                             neighbor_patches=sum(s.suspected_routine_patch.eq(True).astype(int) for s in sides)))


def _attach_events(p, links):
    years = pd.concat([p[["panel_row_id", "segment_id", c]].rename(columns={c: "reported_year"})
                       for c in ("as_of_year", "after_eval_year")])
    rows = years.merge(links, on=["segment_id", "reported_year"]).sort_values(["panel_row_id", "event_id"])
    lane = rows.source_granularity.eq("lane_segment")
    rows["first_lane_year"] = rows.first_evidence_year.where(lane)
    rows["first_direction_year"] = rows.first_evidence_year.where(~lane)
    # Keep both provenance paths. A duplicate direction report cannot count as a second job.
    rows = rows[rows.first_evidence_year.notna()].copy()
    rows["dated_events"] = (rows.first_evidence_year.astype(int).astype(str)+":"+rows.event_id+":"
                            +rows.reported_year.astype(str)+":"+rows.treatment_id+":"
                            +rows.has_backfill.astype(int).astype(str))
    rows["online_lane_id"] = rows.event_id.where(lane & rows.first_evidence_year.le(
        rows.panel_row_id.map(p.set_index("panel_row_id").after_eval_year)), "")
    group = rows.groupby("panel_row_id")
    dates = group.agg(first_lane_year=("first_lane_year", "min"),
                      first_direction_year=("first_direction_year", "min"),
                      conflict_year=("conflict_year", "min"),
                      dated_events=("dated_events", "|".join),
                      online_lane_ids=("online_lane_id", lambda xs: "|".join(filter(bool, xs))))
    return p.merge(dates, on="panel_row_id", how="left", validate="1:1")


def as_of(pairs, cutoff):
    """Restrict outcomes and both sides of a dispute to the evidence cutoff."""
    p = pairs.loc[pairs.after_eval_year.le(cutoff)].copy()
    p["conflict"] = p.conflict_year.le(cutoff).fillna(False).astype(bool)
    p["same_lane"] = p.first_lane_year.le(cutoff).fillna(False).astype(bool) & ~p.conflict
    p["direction_only"] = (p.first_direction_year.le(cutoff).fillna(False).astype(bool)
                           & ~(p.same_lane | p.conflict))
    p["strict_order"] = False  # No year can fall strictly between adjacent integer years.
    p["history_unprovided"] = ~(p.history_provided_t.eq(True) | p.history_provided_t1.eq(True))
    p["evidence_class"] = np.select(
        [p.conflict, p.strict_order, p.same_lane, p.direction_only, p.suspected_routine_patch,
         p.history_unprovided],
        ["conflict", "same_lane_strict_order", "same_lane_same_year_order_unknown",
         "direction_level_candidate", "suspected_routine_patch", "history_unprovided"],
        "no_record_found")
    def visible(ledger):
        active = [item for item in (x.split(":") for x in ledger.split("|") if x) if int(item[0]) <= cutoff]
        return ("|".join(x[1] for x in active), len({(x[2], x[3]) for x in active}),
                any(x[4] == "1" for x in active))

    records = p.dated_events.fillna("").map(visible)
    fields = ["event_ids", "candidate_count", "has_backfill"]
    p[fields] = pd.DataFrame(records.tolist(), columns=fields, index=p.index)
    return p


def _pairs(links):
    from pavement_knowledge.prediction_v3_1.markov_ipcw_sensitivity import risk_roster

    panel = pd.read_parquet(PANEL)
    if not panel.after_eval_year.eq(panel.as_of_year+1).all():
        raise ValueError("Only adjacent annual outcomes are eligible")
    measurements = _measurements().set_index(["segment_id", "evaluation_year"])
    for t, year in (("t", "as_of_year"), ("t1", "after_eval_year")):
        panel = panel.join(measurements.add_suffix("_"+t), on=["segment_id", year], validate="m:1")
    p = pd.concat([panel, patch_flags(panel)], axis=1)
    p = _attach_events(pd.concat([p, _neighbors(p)], axis=1), links)
    p = as_of(p, int(p.after_eval_year.max()))
    # Mirror the historical risk set, including its automatically assigned block partitions.
    roster = risk_roster(PanelForecastAdapter().adapt(PANEL, cutoff=2024), 2024, censor_patches=False)
    old = roster[roster.partition.ne("prob") & roster.retained &
                 roster.pci_standard_t.between(85, 90, inclusive="left")]
    keys = ["route_id", "segment_id", "as_of_year"]
    p["fit_85_to_lt90"] = pd.MultiIndex.from_frame(p[keys]).isin(pd.MultiIndex.from_frame(old[keys]))
    p["ends_ge90"] = p.target_pci_standard_t1.ge(90)
    return p


def _audit(p):
    """Read the two screened files *after* reconstruction, solely for reconciliation."""
    lookup = p.set_index("panel_row_id")
    annual = pd.read_parquet(AUDIT/"annual_evidence.parquet")
    a = lookup.reindex(annual.panel_row_id).reset_index(drop=True)
    cols = ["segment_id", "as_of_year", "fit_85_to_lt90", "patch_pattern", "strict_pattern",
            "pci_locator_t", "pci_locator_t1"]
    disagreement = (a[cols] != annual[cols]).any(axis=1)
    two = pd.read_parquet(AUDIT/"two_year_windows.parquet")
    left = lookup.reindex(two.first_panel_row_id).reset_index(drop=True)
    right = lookup.reindex(two.second_panel_row_id).reset_index(drop=True)
    consistent = (left.segment_id.eq(two.segment_id) & right.segment_id.eq(two.segment_id)
                  & left.as_of_year.eq(two.pre_year) & left.after_eval_year.eq(two.middle_year)
                  & right.as_of_year.eq(two.middle_year) & right.after_eval_year.eq(two.post_year)
                  & left.pci_locator_t.eq(two.pci_locator_before)
                  & left.pci_locator_t1.eq(two.pci_locator_middle)
                  & right.pci_locator_t1.eq(two.pci_locator_after)
                  & left.pci_standard_t.eq(two.pci_before) & right.pci_standard_t.eq(two.pci_middle)
                  & right.target_pci_standard_t1.eq(two.pci_after))
    between = two.evidence_group.eq("between")
    matched = np.array([event in x.split("|") and event in y.split("|") if middle else not x and not y
                        for middle, event, x, y in zip(between, two.lane_event_id, left.event_ids, right.event_ids)])
    return pd.DataFrame([dict(source="annual_evidence", n=len(a), disagreements=disagreement.sum()),
                         dict(source="two_year_windows", n=len(two),
                              disagreements=(~(consistent & matched)).sum())])


def _batch_headers():
    """Check the original 2023/24 headings and weights, independent of extracted values."""
    with duckdb.connect(str(DB), read_only=True) as db:
        files = db.sql("""
            SELECT DISTINCT i.evaluation_year, s.source_id AS batch, s.relative_path AS source_path,
                            s.sheet_name, s.file_sha256
            FROM source_records s JOIN inspections i USING (source_record_id)
            WHERE s.source_table_type='asphalt_PCI' AND i.evaluation_year IN (2023,2024)
            ORDER BY batch
        """).df()
    headers = []
    for f in files.itertuples():
        path = ROOT/f.source_path
        if sha256(path.read_bytes()).hexdigest() != f.file_sha256:
            raise ValueError(f"PCI workbook differs from ingestion: {path}")
        book = load_workbook(path, read_only=True, data_only=True)
        try:
            rows = book[f.sheet_name].iter_rows(min_row=1, max_row=4, min_col=23, max_col=42, values_only=True)
            fields = [str(v).strip() for row in rows for v in (*row[:4], *row[-5:])]
            headers.append("|".join(fields))
        finally:
            book.close()
    return files.assign(header_W_Z_AL_AP=headers)


def _summaries(p):
    fit = p.fit_85_to_lt90
    good = fit & p.ends_ge90
    flagged = good & p.suspected_routine_patch
    rise = p.target_pci_standard_t1.gt(p.pci_standard_t)
    counts = dict(annual_pairs=len(p), fit_85_to_lt90=fit.sum(), ends_ge90=good.sum(),
                  patch_total=flagged.sum(), new_patch=(good & p.patch_pattern.eq(NEW)).sum(),
                  increased_patch=(good & p.patch_pattern.eq(INCREASED)).sum(),
                  strict_pattern=(good & p.strict_pattern).sum(), patch_2023=(flagged & p.as_of_year.eq(2023)).sum(),
                  patch_below90=(fit & ~p.ends_ge90 & p.suspected_routine_patch).sum(),
                  reach90_with_event=(good & p.event_ids.ne("")).sum(), rising=rise.sum(),
                  rise_lane=(rise & p.same_lane).sum(), rise_direction=(rise & p.direction_only).sum(),
                  rise_conflict=(rise & p.conflict).sum())
    indicators = p[["route_id", "as_of_year", "batch_t", "batch_t1", "suspected_routine_patch"]].copy()
    for suffix in ["t", "t1"]:
        for category in ["crack", "patch"]:
            cols = [a+"_"+category+"_m_"+suffix for a in ("long", "trans")]
            indicators[f"{category}_{suffix}"] = p[cols].gt(0).any(axis=1)
    indicators["old_reach90"] = good
    indicators["old_flagged"] = flagged
    indicators["n"] = 1

    def grouped(keys):
        g = indicators.groupby(keys, as_index=False).sum(numeric_only=True)
        g["flag_rate"] = g.suspected_routine_patch/g.n
        g["flag_given_prior_crack"] = g.suspected_routine_patch/g.crack_t.replace(0, np.nan)
        return g

    return dict(evidence_recount=pd.DataFrame([counts]), evidence_groups=p.groupby(
        ["as_of_year", "route_id", "evidence_class"], as_index=False).agg(
            n=("panel_row_id", "size"), indirect_patch=("suspected_routine_patch", "sum"),
            history_missing=("history_unprovided", "sum"), mean_delta=("target_delta_pci_standard", "mean")),
        patch_by_year=grouped(["as_of_year"]), patch_by_batch=grouped(
            ["route_id", "as_of_year", "batch_t", "batch_t1"]), audit_reconciliation=_audit(p),
        patch_headers=_batch_headers())


def build_evidence():
    links = event_links()
    pairs = _pairs(links)
    return pairs, links, _summaries(pairs)
