"""Snapshot the six published engineering ledgers. Requests never resolve filesystem paths."""
import csv
from io import BytesIO, StringIO
from itertools import islice
import re

from openpyxl import load_workbook


def _sheets(name, content):
    if name.endswith(".csv"):
        yield "CSV", list(csv.reader(StringIO(content.decode("utf-8-sig"), newline="")))
        return
    book = load_workbook(BytesIO(content), read_only=True, data_only=True)
    try:
        for sheet in book:
            rows = [row for row in sheet.values if any(c is not None for c in row)]
            # The published workbook has a title and note above the tabular header.
            first = next((i for i, r in enumerate(rows) if sum(x is not None for x in r) > 1), 0)
            cols = [i for i, c in enumerate(rows[first]) if c is not None] if rows else []
            yield sheet.title, [[r[i] for i in cols] for r in rows[first:]]
    finally:
        book.close()


class Ledgers:
    def __init__(self, directory, labels, verify):
        self.files, self.items = {}, []
        if directory.is_symlink():
            raise ValueError("Expected a ledger directory, not a symbolic link")
        for key, label in labels.items():
            matches = [p for p in directory.iterdir()
                       if re.fullmatch(re.escape(key) + r"_[\w-]+\.(csv|xlsx)", p.name)]
            if len(matches) != 1 or matches[0].is_symlink() or not matches[0].is_file():
                raise ValueError(f"Missing or ambiguous ledger {key}")
            path = matches[0]
            verify(path)
            content = path.read_bytes()
            sheets = dict(_sheets(path.name, content))
            sizes = {s: max(0, len(rows) - 1) for s, rows in sheets.items()}
            self.files[key] = (path.name, content, sheets)
            self.items.append(dict(ledger_id=key, label=label, filename=path.name,
                                   row_count=sum(sizes.values()), sheets=sizes,
                                   download_url=f"/api/v3_research/ledgers/{key}?download=1"))

    def preview(self, key, limit, offset, sheet=None):
        _, _, sheets = self.files[key]
        sheet = sheet or next(iter(sheets))
        data = sheets[sheet]
        columns = data[0] if data else []
        return dict(ledger_id=key, sheet=sheet, columns=columns, total=max(0, len(data) - 1),
                    offset=offset, limit=limit, rows=[dict(zip(columns, row))
                                                    for row in islice(data, offset + 1, offset + 1 + limit)])
