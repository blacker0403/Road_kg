"""Bind H1/H2 review flags to the exact source observation of an imported survey."""
from collections import defaultdict
from functools import lru_cache
from pathlib import Path

import duckdb
import pandas as pd

from ..decision_v4_1 import ROOT, load_config
from . import supplemental_tables as tables


_FLAGS = ("quality_blocked", "safety_recheck")
_MEASUREMENTS = ("pci_standard_t", "rqi_t", "rdi_t", "pbi_t", "sri_t", "pwi_t", "pqi_t")
_LOCATION = ("route_id", "direction_code", "lane_code", "start_m", "end_m", "as_of_year")
_SOURCE = ("source_file", "source_row", "source_sheet")


@lru_cache(maxsize=2)
def _references(pins, year):
    """Use the original PCI and location for matching, never as a planning input."""
    h1, h2, database = (str(pin[0]) for pin in pins)
    with duckdb.connect(database, read_only=True) as db:
        return db.sql("""
            WITH h1 AS (
              SELECT * FROM read_json(?, format='newline_delimited', columns={
                segment_id:'VARCHAR', inspection_id:'VARCHAR', source_record_id:'VARCHAR',
                evaluation_year:'INTEGER', status:'VARCHAR', relative_path:'VARCHAR',
                file_sha256:'VARCHAR', sheet_name:'VARCHAR', row_number:'INTEGER'})
              WHERE evaluation_year=?
            ), h2 AS (
              SELECT * FROM read_json(?, format='newline_delimited', columns={
                segment_id:'VARCHAR', source_record_id:'VARCHAR', need:'STRUCT(actions VARCHAR[])'})
            )
            SELECT h1.file_sha256, h1.sheet_name AS source_sheet, h1.row_number AS source_row,
                   h1.relative_path, h1.evaluation_year AS as_of_year, r.route_code AS route_id,
                   i.direction_code, i.lane_code, i.start_stake_m AS start_m, i.end_stake_m AS end_m,
                   i.pci_standard AS pci_standard_t, i.rqi AS rqi_t, i.rdi AS rdi_t, i.pbi AS pbi_t,
                   i.sri AS sri_t, i.pwi AS pwi_t, i.pqi AS pqi_t,
                   h1.status='quality_blocked' AS quality_blocked,
                   coalesce(list_contains(h2.need.actions,'safety_recheck'),false) AS safety_recheck
            FROM h1 LEFT JOIN h2 USING (segment_id, source_record_id)
            JOIN inspections i ON i.inspection_id=h1.inspection_id AND i.source_record_id=h1.source_record_id
                               AND i.evaluation_year=h1.evaluation_year
            JOIN routes r ON r.route_id=i.route_id
            WHERE h1.status='quality_blocked' OR list_contains(h2.need.actions, 'safety_recheck')
        """, params=[h1, year, h2]).to_arrow_table().to_pylist()


def _survey_key(row):
    values = [row.get(k) for k in _LOCATION]
    if any(pd.isna(v) for v in values):
        return None
    values[1] = tables._direction(values[1])
    return tuple(values)


def _same_scores(row, ref):
    # A consolidated workbook names its source file and row but lacks its
    # digest. Require identical PCI and all comparable measured components.
    if pd.isna(row.get("pci_standard_t")) or pd.isna(ref.get("pci_standard_t")):
        return False
    return all(pd.isna(row.get(k)) or pd.isna(ref.get(k)) or abs(row[k]-ref[k]) <= 1e-7
               for k in _MEASUREMENTS)


@lru_cache(maxsize=8)
def _merged_locators(path, digest, size, modified, sheet, candidates):
    """Read only a registered workbook. Never follow a path supplied inside a cell."""
    raw = tables._verified_snapshot(path, digest)
    with tables._workbook(tables.Source(path.name, raw)) as book:
        if sheet not in book.sheetnames:
            return {}
        page = book[sheet]
        page.reset_dimensions()
        rows = page.iter_rows(values_only=True)
        header = next(rows, ())
        if header.count("来源文件") != 1 or header.count("原始行号") != 1:
            return {}
        a, b = header.index("来源文件"), header.index("原始行号")
        result = {}
        for n, cells in enumerate(rows, 2):
            if n not in candidates or len(cells) <= max(a, b):
                continue
            name = str(cells[a] or "").replace("\\", "/").strip()
            number = str(cells[b]).removesuffix(".0")
            if name and number.isdecimal():
                result[n] = name, int(number)
        return result


def match_reviews(frame, sources, root, references):
    """Return a copy with additive flags. A matching location alone never establishes identity."""
    if not set(_SOURCE + ("as_of_year",)) <= set(frame) or not references:
        return frame
    by_source, by_survey = defaultdict(list), defaultdict(list)
    years = set()
    for ref in references:
        year = ref["as_of_year"]
        years.add(year)
        by_source[ref["file_sha256"], ref["source_sheet"], ref["source_row"], year].append(ref)
        if key := _survey_key(ref):
            by_survey[key].append(ref)
    roster = {s["source_file"]: s["source_sha256"] for s in sources if s.get("active", True)}
    mask = frame.as_of_year.isin(years) & frame.source_file.isin(roster)
    fields = list(dict.fromkeys(k for k in (*_SOURCE, *_LOCATION, *_MEASUREMENTS) if k in frame))
    targets, checked, merged = {}, set(), defaultdict(list)
    direct_digests = {ref["file_sha256"] for ref in references}
    for pos, row in zip(mask.to_numpy().nonzero()[0], frame.loc[mask, fields].to_dict("records")):
        filename, number, sheet = (row[k] for k in _SOURCE)
        digest = roster[filename]
        if not digest or pd.isna(number) or Path(filename).name != filename:
            continue
        path = root / "originals" / filename
        if digest in direct_digests:
            matches = by_source.get((digest, sheet, number, row["as_of_year"]), ())
            if len(matches) == 1:
                if path not in checked:
                    tables._verified_snapshot(path, digest)
                    checked.add(path)
                targets[pos] = matches[0]
        elif path.suffix.lower() == ".xlsx" and sheet and (key := _survey_key(row)) in by_survey:
            if any(_same_scores(row, ref) for ref in by_survey[key]):
                merged[path, digest, sheet].append((pos, row, key))
    for (path, digest, sheet), group in merged.items():
        info = tables._local(path).stat()
        selected = frozenset(r["source_row"] for _, r, _ in group)
        locators = _merged_locators(path, digest, info.st_size, info.st_mtime_ns, sheet, selected)
        for pos, row, key in group:
            locator = locators.get(row["source_row"])
            if locator is None:
                continue
            label, number = locator
            matches = [ref for ref in by_survey[key] if ref["source_row"] == number
                       and ("/" + ref["relative_path"].replace("\\", "/")).endswith("/" + label)
                       and _same_scores(row, ref)]
            if len(matches) == 1:
                targets[pos] = matches[0]
    if not targets:
        return frame
    result = frame.copy()
    for key in _FLAGS:
        # Pandas may expose a read-only NumPy view under copy-on-write.
        flags = (frame[key].isin([True]) if key in frame else pd.Series(False, index=frame.index)).to_numpy(copy=True)
        for pos, ref in targets.items():
            if ref[key]:
                flags[pos] = True
        result[key] = flags
    return result


def apply_source_reviews(manager, meta, frame):
    if frame.empty or not set(_SOURCE + ("as_of_year",)) <= set(frame):
        return frame
    spec = load_config()["seed_network"]
    year = spec["as_of_year"]
    if (not frame.as_of_year.eq(year).any()
            or not any(isinstance(f, str) and f.lower().endswith(".xlsx") for f in frame.source_file.unique())):
        return frame
    paths = [ROOT / spec[k] for k in ("h1", "h2", "database")]
    if not all(p.is_file() for p in paths):
        return frame
    pins = tuple((p, p.stat().st_size, p.stat().st_mtime_ns) for p in paths)
    sources = tables.read_manifest(manager, meta)["base_sources"]
    return match_reviews(frame, sources, manager.project_dir(meta.project_id), _references(pins, year))
