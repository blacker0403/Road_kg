"""Six linked layers of observations, retaining the source granularity of each join."""
import re

import duckdb

from . import mounted_database
from .data_onboarding import YEAR
from .workspace_manager import records, select_rows


def _historical_layers(db, layers, conflicts, year):
    # A cell can contain both contemporary observations and later annotations.
    metrics = layers["historical_metrics"]
    notes = dict(db.execute("""
        SELECT os.source_inspection_id,
               string_agg(os.raw_token, ',' ORDER BY strpos(os.raw_full_cell_text, os.raw_token))
        FROM maintenance_observation_sources os JOIN maintenance_observations o USING (observation_id)
        WHERE os.source_inspection_id IN (SELECT unnest(?))
          AND os.source_eval_year <= ? AND o.reported_year <= ? AND NOT os.is_backfilled_into_earlier_table
        GROUP BY os.source_inspection_id
    """, [[r["inspection_id"] for r in metrics if r["maintenance_history_raw"]], year, year]).fetchall())
    surfaces = {}
    for r in metrics:
        if r["match_method"] == "exact_lane_interval" and r["pavement_type"] not in (None, "unknown"):
            surfaces.setdefault(r["segment_id"], set()).add(r["pavement_type"])
        if r["maintenance_history_raw"]:
            r["maintenance_history_raw"] = notes.get(r["inspection_id"])
            if not r["maintenance_history_raw"]:
                r["maintenance_history_status"] = "unknown"
            flags = [s for s in r["quality_flags"].split(";") if s and s != "maint_backfilled_future_year"]
            r.update(quality_flags=";".join(flags), has_quality_flag=bool(flags))
    for unit in layers["units"]:
        for index in ("pci", "pqi"):
            key = "years_observed_" + index
            years = [y for y in unit[key].split("|") if y and int(y) <= year]
            unit[key], unit[index + "_years_count"] = "|".join(years), len(years)
        # This flag is defined against the complete archive, including later years.
        unit.pop("is_common_ab_comparable_set")
        types = surfaces.get(unit["segment_id"], set())
        unit.update(pavement_types_observed="|".join(sorted(types)), has_pavement_type_shift=len(types) > 1)

    visible = {eid for eid, in db.execute("""
        SELECT event_id FROM maintenance_events
        WHERE reported_year <= ? AND earliest_non_backfill_eval_year <= ?
    """, [year, year]).fetchall()}
    conflicts = [c for c in conflicts if c["standard_table"] != "maintenance_events"
                 or set(c["record_id"].split("|")) <= visible]
    disputed = {eid for c in conflicts for eid in c["record_id"].split("|")}
    for r in layers["maintenance_records"]:
        r["sample_source_locator"] = r["source_locator"]
        r.pop("has_backfill_evidence")
        if r["event_status"] == "conflict" and r["event_id"] not in disputed:
            r.update(event_status="reported", conflict_reason=None, confidence_status=None)
    return conflicts


def mounted_facts(route_id, segment_id, as_of_year, limit):
    with duckdb.connect(str(mounted_database()), read_only=True) as db:
        units = db.execute("""
            SELECT * FROM segment_master WHERE (? IS NULL OR route_id=?) AND (? IS NULL OR segment_id=?)
              AND (? IS NULL OR least(try_cast(split_part(years_observed_pqi, '|', 1) AS INT),
                                      try_cast(split_part(years_observed_pci, '|', 1) AS INT)) <= ?)
            ORDER BY route_id, direction_code, lane_code, start_stake_m LIMIT ?
        """, [route_id, route_id, segment_id, segment_id, as_of_year, as_of_year, limit]).df()
        ids = units.segment_id.tolist()
        layers = {"units": records(units)}
        sources = set(ids)
        for layer, mapping, table, key, date in [
            ("historical_metrics", "inspection", "inspections", "inspection_id", "evaluation_year"),
            ("distress_items", "inspection", "distress_records", "inspection_id", "evaluation_year"),
            ("structures", "structure", "pavement_structures", "structure_id", None),
            ("traffic", "traffic", "traffic_records", "traffic_record_id", "traffic_year"),
            ("maintenance_records", "maintenance", "maintenance_events", "event_id", "reported_year"),
        ]:
            events = layer == "maintenance_records"
            link = ("JOIN maintenance_event_observations eo USING(event_id) "
                    "JOIN maintenance_observation_sources os USING(observation_id)" if events else "")
            source = "os.source_record_id" if events else "t.source_record_id"
            extra = (", os.source_record_id, os.source_eval_year, os.observation_id, os.source_locator, "
                     "os.is_backfilled_into_earlier_table" if events else "")
            where = f"AND t.{date} <= ?" if date and as_of_year is not None else ""
            args = [ids, as_of_year] if where else [ids]
            if events and where:
                where += " AND os.source_eval_year <= ? AND NOT os.is_backfilled_into_earlier_table"
                args.append(as_of_year)
            frame = db.execute(f"""
                SELECT m.segment_id, m.match_method, m.coverage_ratio, m.confidence_status, t.*,
                       s.relative_path AS source_file, s.sheet_name, s.row_number {extra}
                FROM segment_{mapping}_mapping m JOIN {table} t USING ({key}) {link}
                LEFT JOIN source_records s ON s.source_record_id={source}
                WHERE m.segment_id IN (SELECT unnest(?)) {where}
                ORDER BY m.segment_id, t.{date or key}, t.{key}, s.source_record_id
            """, args).df()
            if events and where:
                frame["constituent_observation_count"] = frame.groupby("event_id").observation_id.transform("nunique")
            layers[layer] = records(frame)
            for col in (key, "source_record_id", "distress_record_id", "observation_id"):
                if col in frame:
                    sources.update(frame[col].dropna())
        conflicts = records(db.execute("""
            SELECT * FROM data_conflicts WHERE list_has_any(string_split(record_id, '|'), ?) ORDER BY conflict_id
        """, [sorted(sources)]).df())
        if as_of_year is not None:
            conflicts = _historical_layers(db, layers, conflicts, as_of_year)
    return layers, conflicts


def _dated_notes(value, year):
    if isinstance(value, list):
        return [item for v in value if (item := _dated_notes(v, year)) is not None]
    if isinstance(value, dict):
        if any(int(y) > year for k, v in value.items() if "year" in k.lower() for y in YEAR.findall(str(v))):
            return None
        return {k: _dated_notes(v, year) for k, v in value.items()}
    if isinstance(value, str):
        return ",".join(s for s in re.split("[,，;；\\n]", value)
                        if not any(int(y) > year for y in YEAR.findall(s))) or None
    return value


def imported_facts(manager, project_id, route_id, segment_id, as_of_year, limit):
    df = manager.units(project_id, history=True)
    df = select_rows(df, [route_id] if route_id else None, [segment_id] if segment_id else None)
    if as_of_year is not None:
        df = df[df.as_of_year <= as_of_year]
    ids = df.segment_id.drop_duplicates().head(limit)
    history = df[df.segment_id.isin(ids)].sort_values(["segment_id", "as_of_year"])
    if as_of_year is not None and "maintenance_records" in history:
        history["maintenance_records"] = [_dated_notes(r["maintenance_records"], as_of_year)
                                          for r in records(history[["maintenance_records"]])]
    layers = {"units": records(history.drop_duplicates("segment_id", keep="last")),
              "historical_metrics": records(history)}
    for name, field in [("distress_items", "distress_items"), ("structures", "structure_category"),
                        ("traffic", "natural_traffic_veh_per_day"), ("maintenance_records", "maintenance_records")]:
        layers[name] = records(history[history[field].notna()]) if field in history else []
    return layers, []
