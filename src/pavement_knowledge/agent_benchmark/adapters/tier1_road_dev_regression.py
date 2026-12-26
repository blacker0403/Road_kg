"""Per-trial host-side imports of public historical requests and their original measurements."""
from collections import Counter, defaultdict
from io import BytesIO
import json
from uuid import uuid4

from ..dev_regression import (ROAD_PROJECT, SUITE, TASK_FILE, DevRegressionTask, is_data_receipt, load_source,
                              verify_dev_regression)
from ..exposure import read_json
from .tier1_road import PairedWorkbenchAdapter, _request, _scorer_digest

_FIELDS = {"行号": "source_record_id", "路线": "route_id", "年份": "as_of_year", "方向": "direction_code",
           "地区": "region_name", "车道": "lane_code", "管理段": "management_unit", "路面": "pavement_type",
           "构造物": "structure_category", "技术等级": "highway_grade", "PCI": "pci_standard_t",
           "PQI": "pqi_t", "RQI": "rqi_t", "RDI": "rdi_t", "PBI": "pbi_t",
           "原表PQI等级": "pqi_grade", "原表PCI等级": "pci_grade",
           "横缝原列": "raw_transverse", "纵缝原列": "raw_longitudinal", "坑槽原列": "raw_pothole",
           "IRI原列": "iri_m_per_km", "RD原列": "rut_depth_mm"}
_DISTANCES = {"起点": "start_m", "终点": "end_m", "长度": "segment_length_m"}


def _mapping(columns):
    mapping = {k: _FIELDS[k] for k in columns if k in _FIELDS}
    hints = {}
    for label, field in _DISTANCES.items():
        # Source keys specify the export unit, even if the commission asks for a report in km.
        units = [unit for unit in ("m", "km") if label + unit in columns]
        if len(units) != 1:
            raise ValueError(f"missing or ambiguous distance unit: {label}")
        source = label + units[0]
        mapping[source], hints[source] = field, units[0]
    return mapping, hints


def _workbook(rows):
    from openpyxl import Workbook

    book = Workbook()
    book.remove(book.active)
    annual = defaultdict(list)
    for row in rows:
        annual[int(row["年份"])].append(row)
    for year, group in sorted(annual.items()):
        sheet = book.create_sheet(f"{year}年检测")
        columns = list(group[0])
        sheet.append(columns)
        for row in group:
            if row.keys() != group[0].keys():
                raise ValueError("inconsistent annual columns")
            sheet.append([None if row[key] == "空白" else row[key] for key in columns])
    stream = BytesIO()
    book.save(stream)
    return stream.getvalue(), annual


def _attach(client, project, title, text, kind):
    item = _request(client, f"/projects/{project}/materials",
                    headers={"x-v6-host-token": client.cookies["v6_host_token"]},
                    files={"file": (title + ".txt", text.encode(), "text/plain")},
                    data={"scope": json.dumps({"kind": kind})})
    return item["id"]


def mount_task(client, task):
    rows, material = load_source(task)
    if task.kind == "simulation":
        return {"project_id": ROAD_PROJECT}
    # GET / redirects to the host UI, which issues the strict same-site cookie.
    client.get("/", follow_redirects=True).raise_for_status()
    data, annual = _workbook(rows)
    upload = _request(client, "/projects/upload", files={"file": ("年度检测.xlsx", data)})
    token = {"staging_token": upload["staging_token"]}
    sheets, supplemental = [], []
    for year, group in sorted(annual.items()):
        name = f"{year}年检测"
        preview = _request(client, "/projects/preview_sheet", json=token | {"sheet_name": name})
        if preview["profile"]["row_count"] != len(group):
            raise ValueError("staged row count mismatch")
        mapping, hints = _mapping(group[0])
        # V5 generates source_row for the new workbook. Preserve original locators separately.
        missing = [key for key in group[0] if key not in mapping]
        if missing:
            supplemental.extend({key: row[key] for key in ("行号", "年份", *missing)} for row in group)
        sheets.append(dict(sheet_name=name, mapping=mapping, unit_hints=hints, as_of_year=year,
                           highway_grade="expressway" if task.track == "G" else None))
    meta = _request(client, "/projects/confirm_mapping", json=token | {
        "display_name": "临时检测-" + uuid4().hex[:12], "sheets": sheets})
    coverage = meta["history_coverage"]
    if (coverage["observations"] != task.rows_count or
            {r["year"]: r["observations"] for r in coverage["annual"]} != {y: len(g) for y, g in annual.items()}):
        raise ValueError("mounted annual observations differ from public rows")
    if material:
        meta["material_id"] = _attach(client, meta["project_id"], "随附材料", material,
                                      "standard" if material.startswith("随附文本") else "other")
    if supplemental:
        text = "\n".join(json.dumps(row, ensure_ascii=False) for row in supplemental)
        meta["supplement_id"] = _attach(client, meta["project_id"], "原表未映射补充列", text, "other")
    return meta


class RoadDevRegressionAdapter(PairedWorkbenchAdapter):
    suite = SUITE
    call_limit = 2000
    live_mode = "live_qwen_dev_regression"

    def list_tasks(self):
        tasks = [DevRegressionTask.model_validate(row) for row in read_json(TASK_FILE)]
        if (Counter(t.track for t in tasks) != self.spec.strata
                or len({t.slot for t in tasks}) != self.spec.task_count
                or len({t.task_id for t in tasks}) != self.spec.task_count):
            raise ValueError("invalid dev-regression task inventory")
        return tasks

    def _prepare(self, tasks):
        self.metadata.update(suite_version="v1", exposure_status="dev_regression_only",
            summary=dict(clusters=len({t.cluster for t in tasks}), kinds=dict(Counter(t.kind for t in tasks)),
                         extra_materials=sum(t.has_extra_material for t in tasks)))
        scorer = _scorer_digest("v1", ("dev_regression.py", "adapters/tier1_road_dev_regression.py",
                                       "adapters/tier1_road.py"))
        return None, scorer, {"suite": self.suite}

    def _mount(self, client, task, tables):
        return mount_task(client, task)["project_id"]

    def _fresh_memory(self, task):
        # Every simulation shares road_kg_default, unlike the uniquely named uploaded projects.
        return task.kind == "simulation"

    def _observe(self, client, sid, project, turn):
        if project == ROAD_PROJECT:
            return turn
        # The wire receipt omits project identity. Look up the host's session-bound artifact.
        for receipt in turn["receipts"]:
            aid = receipt.get("artifact_id")
            if aid and receipt.get("ok") and is_data_receipt(receipt):
                meta = _request(client, f"/sessions/{sid}/artifacts/{aid}?limit=1")["artifact"]
                if meta["artifact_id"] != aid or meta["artifact_kind"] != receipt["artifact_kind"]:
                    raise ValueError("artifact identity mismatch")
                receipt["project_id"] = meta["project_id"]
        return turn

    def _score(self, task, trace, project, arm, tables, evaluated):
        return verify_dev_regression(task, trace, project, evaluated=evaluated)
