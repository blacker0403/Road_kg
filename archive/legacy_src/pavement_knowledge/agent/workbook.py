"""Read the original PQI cells by trusted file, sheet, row and field identifiers."""

from collections import defaultdict
from contextlib import closing
from math import isclose
import warnings

from openpyxl import load_workbook
from openpyxl.utils import get_column_letter

from pavement_knowledge.audits.manifest_guard import sha256

from .inventory import ACTIVE, raw_path
from .s1 import OBSERVED
from .tools import Rejected

HEADERS = {
    "raw_route_name": "路段名称", "route_code": "路线编码", "evaluation_year": "评定年份",
    "direction": "路线方向", "lane_code": "车道", "surface": "路面类型",
    "start_stake_m": "起点桩号", "end_stake_m": "终点桩号", "segment_length_m": "长度（m）",
    "pci_standard": "PCI", "rqi": "RQI", "rdi": "RDI", "pbi": "PBI",
    "sri": "SRI", "pwi": "PWI", "pqi": "PQI",
}


def _same(actual, expected):
    if type(expected) in (int, float):
        return type(actual) in (int, float) and isclose(actual, expected, rel_tol=0, abs_tol=1e-8)
    return actual == expected


def verify_rows(root, units, routes, *, detail=False):
    """One read per worksheet. Only operational units may return measured fields."""
    by_route = {r["route_id"]: r for r in routes}
    work = defaultdict(dict)
    for u in units:
        if u["status"] not in ACTIVE:
            continue
        key = (u["relative_path"], u["sheet_name"], u["file_sha256"])
        if u["row_number"] in work[key]:
            raise Rejected("duplicate_source_row")
        work[key][u["row_number"]] = u
    checked, cells, columns = 0, {}, {}
    for (filename, sheet, expected_hash), wanted in work.items():
        path = raw_path(root, filename)
        if sha256(path) != expected_hash:
            raise Rejected("source_hash_mismatch")
        with warnings.catch_warnings():
            warnings.filterwarnings("ignore", message="Workbook contains no default style.*",
                                    category=UserWarning, module="openpyxl.styles.stylesheet")
            book = load_workbook(path, read_only=True, data_only=True)
        with closing(book):
            ws = book[sheet]
            # Several source exports declare A1:A1 despite containing thousands of rows.
            ws.reset_dimensions()
            rows = ws.iter_rows(max_row=max(wanted), values_only=True)
            header = next(rows)
            if any(header.count(name) != 1 for name in HEADERS.values()):
                raise Rejected("ambiguous_source_columns")
            pos = {k: header.index(name) for k, name in HEADERS.items()}
            columns[filename + "#" + sheet] = {k: get_column_letter(i + 1) for k, i in pos.items()}
            for n, row in enumerate(rows, start=2):
                if n not in wanted:
                    continue
                u = wanted.pop(n)
                route = by_route[u["route_id"]]
                expected = dict(u, raw_route_name=route["raw_route_name"], route_code=route["route_code"],
                                direction={"UP": "上行", "DOWN": "下行"}[u["direction_code"]], surface="沥青")
                actual = {k: row[i] if i < len(row) else None for k, i in pos.items()}
                if any(not _same(value, expected[k]) for k, value in actual.items()):
                    raise Rejected("workbook_value_conflict")
                checked += 1
                if detail:
                    cells[u["segment_id"]] = {
                        k: dict(cell=f"{get_column_letter(pos[k] + 1)}{n}", value=actual[k])
                        for k in OBSERVED
                    }
        if wanted:
            raise Rejected("source_row_missing")
    return dict(verified_rows=checked, columns=columns, cells=cells)
