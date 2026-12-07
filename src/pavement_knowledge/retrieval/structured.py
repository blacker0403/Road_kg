def rows(db, sql, params=()):
    cur = db.execute(sql, params)
    names = [d[0] for d in cur.description]
    return [dict(zip(names, row)) for row in cur.fetchall()]


def resolve_segments(db, p, segment, limit):
    where = []
    args = []
    if segment:
        where.append("segment_id=?")
        args.append(segment)
    elif len(p["route_ids"]) == 1 and p["stakes"]:
        where.append("route_id=?")
        args.append(p["route_ids"][0])
        if len(p["stakes"]) == 1:
            where.append("start_stake_m<=? and end_stake_m>?")
            args.extend(p["stakes"] * 2)
        else:
            where.append("start_stake_m<? and end_stake_m>?")
            args.extend([max(p["stakes"]), min(p["stakes"])])
        if p["lane"]:
            where.append("lane_code=?")
            args.append(p["lane"])
        if len(p["directions"]) == 1:
            where.append("direction_code=?")
            args += p["directions"]
    else:
        return []
    return rows(
        db,
        "select segment_id,route_id,direction_code,lane_code,start_stake_m,end_stake_m from segment_master where "
        + " and ".join(where)
        + " order by segment_id limit ?",
        [*args, limit],
    )


def route_maintenance_groups(db, route_id, start_year, end_year, years, limit):
    return rows(
        db,
        """
        SELECT reported_year, raw_measure_name, event_status, count(*) AS annotation_count,
               min(sample_source_locator) AS sample_source_locator, count(*) OVER () AS total_groups
        FROM maintenance_events
        WHERE route_id = ?
          AND (? IS NULL OR reported_year >= ?)
          AND (? IS NULL OR reported_year <= ?)
          AND (NOT ? OR reported_year IN (SELECT unnest(?::BIGINT[])))
        GROUP BY reported_year, raw_measure_name, event_status
        ORDER BY reported_year DESC NULLS LAST, raw_measure_name, event_status
        LIMIT ?
        """,
        [route_id, start_year, start_year, end_year, end_year, bool(years), years, limit],
    )


def facts(db, segments, year, years, strict_cutoff=None):
    out = dict(
        inspection_history=[],
        maintenance_history=[],
        structures=[],
        traffic=[],
        distress=[],
    )
    for s in segments:
        sid = s["segment_id"]
        params = [sid, year]
        insp = rows(
            db,
            """select m.segment_id,i.*,m.coverage_ratio,m.confidence_status from segment_inspection_mapping m
             join inspections i using(inspection_id) where m.segment_id=? and i.evaluation_year<=?
             order by evaluation_year,inspection_id""",
            params,
        )
        out["inspection_history"].extend(
            i for i in insp if not years or i["evaluation_year"] in years
        )
        out["maintenance_history"] += rows(
            db,
            """select m.segment_id,e.*,m.confidence_status,m.coverage_ratio from segment_maintenance_mapping m
             join maintenance_events e using(event_id) where m.segment_id=? and e.reported_year<=? order by reported_year,event_id""",
            params,
        )
        out["structures"] += rows(
            db,
            """select m.segment_id,s.*,m.coverage_ratio from segment_structure_mapping m
             join pavement_structures s using(structure_id) where m.segment_id=? order by structure_id""",
            [sid],
        )
        out["traffic"] += rows(
            db,
            """select m.segment_id,t.*,m.coverage_ratio from segment_traffic_mapping m
             join traffic_records t using(traffic_record_id) where m.segment_id=? and t.traffic_year<=? order by traffic_year,traffic_record_id""",
            params,
        )
    ids = [i["inspection_id"] for i in out["inspection_history"]]
    if ids:
        out["distress"] = rows(
            db,
            "select * from distress_records where inspection_id in (select unnest(?)) order by distress_record_id",
            [ids],
        )
    if strict_cutoff:
        for key, records in out.items():
            out[key] = [
                r
                for r in records
                if r.get("available_date") and str(r["available_date"]) <= strict_cutoff
            ]
    return out
