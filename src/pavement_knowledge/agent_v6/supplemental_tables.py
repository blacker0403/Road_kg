"""Regional inspection sources and reversible, interval-scoped engineering evidence."""
from __future__ import annotations

from bisect import bisect_left, bisect_right
from collections import Counter, defaultdict
from contextlib import closing, contextmanager, nullcontext, suppress
import csv
from dataclasses import dataclass
from datetime import date, datetime
from functools import lru_cache
from hashlib import sha256
from io import BytesIO, StringIO
from itertools import accumulate
import json
from math import isfinite
import os
from pathlib import Path
import re
import stat
from tempfile import TemporaryDirectory
from threading import RLock
from time import time
from typing import Literal
from unicodedata import normalize
from uuid import uuid4
import warnings
from zipfile import BadZipFile

from openpyxl import load_workbook
from openpyxl.utils.exceptions import InvalidFileException
import pandas as pd
from pydantic import Field, JsonValue

from ..agent_v5 import ROOT, data_onboarding as onboarding, history_interpolation, import_fields
from ..agent_v5 import highway_grades, project_management, project_parameters, server_uploads
from ..agent_v5.schemas import ProjectMetadata, SheetMapping
from ..agent_v5.workspace_manager import records
from ..core.io import read_yaml
from .schemas import SPATIAL, Strict, SupplementalTablesSummary

ROLES = {"inspection_append": "追加年度检测表", "distress_detail": "病害明细表", "section": "路段基础信息表",
         "structure": "路面结构信息表", "traffic": "路面交通流量表", "maintenance_history": "建养历史台账表",
         "environment": "自然环境数据表"}
Role = Literal["inspection_append", "distress_detail", "section", "structure", "traffic", "maintenance_history",
               "environment"]
FORMAT_ERROR = "仅支持非空 .csv、.xlsx 或 .parquet 文件。"
TABLE_ID = re.compile(r"^tbl_[0-9a-f]{16}$")
_STAGING_TOKEN = re.compile(r"[0-9a-f]{32}")
_FORMATS = {".csv", ".xlsx", ".parquet"}
_LOCATION = {"route_id": "路线编码", "start_m": "起点桩号", "end_m": "终点桩号"}
_COMMON = _LOCATION | {"route_name": "路段名称"}
_LANE = _COMMON | {"direction_code": "路线方向", "lane_code": "检测车道"}
_LAYERS = {"wearing_course": "上面层", "binder_course": "中面层", "lower_surface_course": "下面层",
           "upper_base": "上基层", "lower_base": "下基层", "subbase": "底基层", "cushion_layer": "垫层"}
_FIELDS = {
    "traffic": _COMMON | {"direction_code": "路线方向", "traffic_year": "年份", "toll_section_name": "收费站间断面",
        "natural_traffic_veh_per_day": "交通量（自然数）（辆/日）", "heavy_vehicle_veh_per_day": "重车数量（辆/日）",
        "heavy_vehicle_ratio_pct": "重车比例（%）", **{f"vehicle_type_{i}": f"{i}型车" for i in range(1, 7)},
        "vehicle_type_other": "其他", "management_unit": "管养单位", "measured_cumulative_esal": "实测累计标准轴载次数"},
    "structure": _COMMON | {"direction_code": "路线方向", "effective_year": "生效年份",
        "pavement_type": "路面类型", "structure_category": "构造物",
        "base_category": "基层类型", "structure_layer_type": "结构层类型", "bridge_tunnel_name": "桥隧名称",
        "surface_thickness_cm": "面层厚度（cm）", "base_thickness_cm": "基层厚度（cm）",
        "cushion_thickness_cm": "垫层厚度（cm）", "total_thickness_cm": "总厚度（cm）", **_LAYERS, "remark": "备注"},
    "section": _COMMON | {"opening_year": "通车时间", "route_length_km": "路线长度", "lane_count": "车道数",
        "structure_category": "构造物", "bridge_tunnel_name": "桥隧名称",
        "last_major_rehab_year": "最近一次全线大修年", "design_deflection_001mm": "设计弯沉（0.01mm）",
        "design_cumulative_axle_loads": "设计年限内累计轴载次数", "management_unit": "管养单位",
        "secondary_unit": "二级单位", "project_name": "项目名称", "pavement_width_m": "路面宽度（米）",
        "highway_grade": "公路技术等级", "geometry_grade_pct": "纵坡（%）", "bridge_clearance_m": "桥梁净空（m）",
        "tunnel_clearance_m": "隧道净空（m）", "joint_spacing_m": "接缝间距（m）"},
    "distress_detail": _LANE | {"evaluation_year": "检测年份", "pavement_type": "路面类型",
        "distress_code": "病害编码", "distress_name_cn": "病害名称", "severity": "严重程度",
        "measured_value": "实测值", "unit": "单位", "is_patch_trace": "是否修补痕迹",
        "inspected_area_m2": "检测面积（平方米）"},
    "maintenance_history": _LANE | {"reported_year": "养护年份", "start_date": "开工日期", "end_date": "完工日期",
        "raw_measure_name": "养护措施", "treatment_id": "工法编码", "thickness_cm": "厚度（cm）",
        "contract_no": "合同编号", "cost_yuan": "费用（元）", "cost_basis": "费用口径", "event_status": "事件状态"},
    "environment": _COMMON | {"direction_code": "路线方向", "observation_year": "观测年份", "climate_zone": "气候区",
        "freeze_thaw_zone": "冻融分区", "annual_rainfall_mm": "年降雨量（mm）",
        "annual_freeze_thaw_cycles": "年冻融循环次数", "min_temp_c": "最低气温（℃）", "max_temp_c": "最高气温（℃）",
        "hydrology_risk": "水文风险", "geology_type": "地质类型", "elevation_m": "海拔（m）"},
}
_ALIASES = {
    "route_name": ["路线名称", "路段"], "traffic_year": ["交通量年份", "交通年份", "年度"],
    "effective_year": ["结构年份", "竣工年份", "改造年份", "年份"],
    "natural_traffic_veh_per_day": ["交通量（自然数）", "日均交通量（辆/日）", "自然交通量"],
    "heavy_vehicle_veh_per_day": ["重车数量", "重车交通量（辆/日）", "重车流量"],
    "opening_year": ["通车年份", "通车年", "通车日期"], "route_length_km": ["路段长度（km）", "路线长度（km）"],
    "last_major_rehab_year": ["最近一次大修年", "最近一次全线大修年份", "最近大修年份"],
    "design_deflection_001mm": ["设计弯沉"], "design_cumulative_axle_loads": ["设计累计轴载次数"],
    "start_m": ["起点桩号（米）", "起点桩号（km）", "起点桩号（m）"],
    "end_m": ["终点桩号（米）", "终点桩号（km）", "终点桩号（m）"],
    "pavement_width_m": ["路面宽度", "路面宽度(m)"], "geometry_grade_pct": ["纵坡坡度", "坡度", "纵坡度"],
    "bridge_clearance_m": ["桥梁净空", "桥下净空(m)", "桥梁净空(米)"],
    "tunnel_clearance_m": ["隧道净空", "隧道净空(米)"], "joint_spacing_m": ["接缝间距", "接缝间距(米)"],
    "measured_cumulative_esal": ["实测累计轴载次数", "实测累计ESAL", "累计ESAL", "累计标准轴载次数"],
    "evaluation_year": ["评定年份", "评定年度", "检测年度", "年份", "年度", "as_of_year"],
    "distress_name_cn": ["病害类型", "病害", "病害种类", "损坏类型", "distress_name"],
    "distress_code": ["病害代码", "病害代号"], "severity": ["病害程度", "严重度", "程度", "损坏程度"],
    "measured_value": ["病害数量", "病害量", "数量", "实测数量", "测量值"], "unit": ["计量单位", "病害单位"],
    "is_patch_trace": ["是否修补", "是否为修补痕迹"],
    "inspected_area_m2": ["检测面积", "检测面积(m²)", "调查面积(m²)", "调查面积"],
    "reported_year": ["养护年度", "养护年", "标注年份", "施工年份", "实施年份", "年份", "年度"],
    "raw_measure_name": ["工法", "工法名称", "养护工法", "养护措施名称", "养护类型", "措施名称", "措施"],
    "treatment_id": ["养护措施编码", "工法ID"], "start_date": ["施工开始日期", "开始日期", "开工时间"],
    "end_date": ["施工结束日期", "结束日期", "竣工日期", "完工时间"], "contract_no": ["合同号", "合同段编号"],
    "thickness_cm": ["厚度", "养护厚度(cm)", "处治厚度(cm)", "厚度(厘米)"],
    "cost_yuan": ["费用", "养护费用(元)", "工程费用(元)", "造价(元)", "金额(元)", "成本(元)", "养护费用"],
    "cost_basis": ["价格口径", "造价口径", "费用依据"], "event_status": ["施工状态", "养护状态"],
    "observation_year": ["观测年度", "环境年份", "年份", "年度"], "climate_zone": ["气候分区", "气候带"],
    "freeze_thaw_zone": ["冻融区", "冻融区划"], "annual_rainfall_mm": ["年降雨量", "年降水量(mm)", "年降雨量(毫米)"],
    "annual_freeze_thaw_cycles": ["年冻融次数", "冻融循环次数", "冻融次数"],
    "min_temp_c": ["最低气温", "最低温度(℃)", "年最低气温(℃)"], "max_temp_c": ["最高气温", "最高温度(℃)", "年最高气温(℃)"],
    "hydrology_risk": ["水文地质风险"], "geology_type": ["地质类别", "地质条件"], "elevation_m": ["海拔", "海拔(米)", "高程(m)"],
}
_BLOCKS = "一二三四五"
_TRAFFIC = ("natural_traffic_veh_per_day", "heavy_vehicle_veh_per_day")
_TRAFFIC_MEASURES = (*_TRAFFIC, "measured_cumulative_esal")
_TABLE_YEARS = {"distress_detail": "evaluation_year", "maintenance_history": "reported_year",
                "environment": "observation_year"}
_THICKNESS = ("surface_thickness_cm", "base_thickness_cm", "cushion_thickness_cm", "total_thickness_cm")
_SIGNED = {"min_temp_c", "max_temp_c", "geometry_grade_pct", "elevation_m"}
_NUMERIC = {*_TRAFFIC_MEASURES, *_THICKNESS, *_SIGNED, "heavy_vehicle_ratio_pct", "lane_count", "route_length_km",
            "pavement_width_m", "bridge_clearance_m", "tunnel_clearance_m", "joint_spacing_m", "measured_value",
            "inspected_area_m2", "thickness_cm", "cost_yuan", "annual_rainfall_mm", "annual_freeze_thaw_cycles",
            "design_deflection_001mm", "design_cumulative_axle_loads", "vehicle_type_other",
            *(f"vehicle_type_{i}" for i in range(1, 7))}


class TableSheet(Strict):
    staging_token: str = Field(pattern=r"^[a-f0-9]{32}$")
    role: Role | None = None
    sheet_name: str | None = Field(None, min_length=1, max_length=128)


class TableSelection(TableSheet):
    mapping: dict[str, str] | None = None
    unit_hints: dict[str, str] = Field(default_factory=dict)
    sheets: list[SheetMapping] = Field(default_factory=list)
    metadata_overrides: dict[str, JsonValue] = Field(default_factory=dict)
    expected_version: str | None = None


@dataclass(frozen=True)
class Source:
    name: str
    content: bytes

    def __post_init__(self):
        if (not self.content or not self.name or self.name.startswith(("~", ".")) or len(self.name.encode()) > 220
                or any(c in self.name for c in "/\\\x00\r\n") or Path(self.name).suffix.lower() not in _FORMATS):
            raise ValueError(FORMAT_ERROR)


def _local(path):
    """Reject links in both the leaf and intermediate directories, including dangling links."""
    if path.is_symlink() or path.absolute() != path.resolve():
        raise ValueError("表格和项目文件必须位于本地目录，不得使用符号链接。")
    return path


def _bytes(path):
    _local(path)
    if not path.is_file():
        raise KeyError("找不到表格原件。")
    with os.fdopen(os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), "rb") as stream:
        if not stat.S_ISREG(os.fstat(stream.fileno()).st_mode):
            raise ValueError("请选择普通文件。")
        return stream.read()


def _source(value):
    if isinstance(value, Source):
        return value
    path = Path(value).expanduser().absolute()
    if path.resolve().is_relative_to(ROOT):
        raise ValueError("请选择工作区之外的本地数据文件。")
    return Source(path.name, _bytes(path))


def _present(value):
    return not (value is None or isinstance(value, str) and not value.strip()
                or pd.api.types.is_scalar(value) and pd.isna(value))


def column_names(header, width=0):
    """Use identical physical column positions for mapping and original-cell tracing."""
    names, seen = [], Counter()
    for i in range(max(len(header), width)):
        value = header[i] if i < len(header) else None
        name = str(value) if _present(value) else f"Unnamed: {i}"
        names.append(f"{name}.{seen[name]}" if seen[name] else name)
        seen[name] += 1
    if len(set(names)) != len(names):
        raise ValueError("工作表存在重复列名，请核对表头。")
    return names


def _grouped_header(contents, numbers):
    weights = {"规范PCI破损计算权重", "修补后PCI破损计算权重"}
    found = {cell: i for i, (n, row) in enumerate(zip(numbers[:6], contents[:6]))
             if 2 <= n <= 6 for cell in row if cell in weights}
    if found.keys() != weights or numbers[0] != 1:
        return None
    # Asphalt has three header levels. Cement has two, and shares some patch names
    # with asphalt. Keep those explicitly qualified to prevent an asphalt mapping.
    levels = contents[:min(found.values())]
    cement = any("破碎板" in str(c) or "板角断裂" in str(c) for c in levels[0])
    names, parent = [], ""
    for i in range(max(map(len, levels))):
        cells = [str(row[i]).strip() if i < len(row) and _present(row[i]) else "" for row in levels]
        leaf = cells[-1]
        group = next((v for v in reversed(cells[:-1]) if v), "")
        if group and not (group.endswith("类") and leaf in ("轻", "中", "重")):
            parent = group
        name = group or leaf
        if leaf in ("轻", "中", "重"):
            stem, unit, tail = parent.rpartition("(")
            name = stem + leaf + unit + tail if unit else parent + leaf
        elif leaf in ("(m)", "(㎡)", "(m²)"):
            name = parent + leaf
        elif "PCI计算" in leaf:
            name += leaf
        if cement and ("修补" in name or "坑洞" in name or name.startswith("裂缝")):
            name = "水泥" + name
        names.append(name)
    return names, max(found.values()) + 1


def _tabular_rows(rows, *, excel=False):
    # Keep the worksheet row number even when a blank line is discarded.
    contents, numbers = [], []
    for number, row in rows:
        end = len(row)
        while end and not _present(row[end - 1]):
            end -= 1
        if end:
            numbers.append(number)
            contents.append(row[:end])
    if len(contents) < 2:
        raise ValueError("所选工作表没有可读取的数据行。")
    grouped = _grouped_header(contents, numbers) if excel else None
    if grouped:
        header, start = grouped
        contents, numbers = [header, *contents[start:]], [1, *numbers[start:]]
        if len(contents) < 2:
            raise ValueError("所选工作表没有可读取的数据行。")
    header, *body = contents
    width = max(map(len, contents))
    names = column_names(header, width)
    # An absent last header cell is omitted from the worksheet XML. Retain its data
    # column on an engineering sheet, without accepting a ragged cover as a table.
    if width > len(header) and _LOCATION.keys().isdisjoint(_mapping(names, "traffic").values()):
        raise ValueError("存在没有表头的数据列，请核对工作表。")
    frame = pd.DataFrame([list(r) + [None]*(len(names)-len(r)) for r in body], columns=names, dtype=object)
    if grouped:
        frame.attrs["grouped_distress_header"] = True
    return frame.replace("", None), numbers[0], numbers[1:]


def _workbook(source):
    with warnings.catch_warnings():
        warnings.filterwarnings("ignore", "Workbook contains no default style, apply openpyxl's default",
                                UserWarning, module="openpyxl.styles.stylesheet")
        return closing(load_workbook(BytesIO(source.content), read_only=True, data_only=True, keep_links=False))


def _worksheet(book, name):
    page = book[name]
    page.reset_dimensions()
    frame, header, numbers = _tabular_rows(enumerate(page.iter_rows(values_only=True), 1), excel=True)
    frame.attrs.update(sheet_name=name, sheet_names=book.sheetnames, source_rows=numbers, header_row=header)
    return frame


def read_table(source, sheet_name=None):
    """Read original coordinates without trusting Excel's cached worksheet bounds."""
    source = _source(source)
    suffix = Path(source.name).suffix.lower()
    sheets = []
    if sheet_name and suffix != ".xlsx":
        raise ValueError("只有工作簿可以指定工作表。")
    try:
        if suffix == ".xlsx":
            with _workbook(source) as book:
                sheets = book.sheetnames
                if not sheets or sheet_name is not None and sheet_name not in sheets:
                    raise ValueError("找不到所选工作表，请重新选择。")
                for name in sheets if sheet_name is None else [sheet_name]:
                    try:
                        return _worksheet(book, name)
                    except ValueError:
                        if sheet_name is not None:
                            raise
                        continue
                else:
                    raise ValueError("没有可读取的数据工作表，请核对表头和数据行。")
        elif suffix == ".csv":
            try:
                text = source.content.decode("utf-8-sig")
            except UnicodeDecodeError:
                text = source.content.decode("gb18030")
            reader = csv.reader(StringIO(text, newline=""), strict=True)
            frame, header, numbers = _tabular_rows((reader.line_num, row) for row in reader)
        else:
            frame = pd.read_parquet(BytesIO(source.content)).reset_index(drop=True)
            frame.columns = frame.columns.astype(str)
            if frame.columns.has_duplicates:
                raise ValueError("工作表存在重复列名，请核对表头。")
            frame = frame.dropna(how="all")
            header, numbers = 0, (frame.index + 1).tolist()
            frame = frame.reset_index(drop=True)
    except (BadZipFile, InvalidFileException, KeyError, UnicodeError, csv.Error, OSError, TypeError) as exc:
        raise ValueError("无法读取表格，请核对文件内容与格式。") from exc
    if frame.empty:
        raise ValueError("所选工作表没有可读取的数据行。")
    frame.attrs.update(sheet_name=sheet_name, sheet_names=sheets, source_rows=numbers, header_row=header)
    return frame


_INSPECTION_DATE = dict(key="inspection_date", label="检测日期", group="路段与检测", dated=False, reference=False,
                        aliases=["检测时间", "评定日期", "调查日期", "实测日期"])
_DISTRESSES = {
    "ALLIGATOR_CRACK": ("m2", "龟裂", "网裂", "alligator_crack"),
    "LONG_CRACK": ("m", "纵向裂缝", "纵裂", "纵缝", "longitudinal_crack"),
    "TRANS_CRACK": ("m", "横向裂缝", "横裂", "横缝", "transverse_crack"),
    "BLOCK_CRACK": ("m2", "块状裂缝", "块裂", "block_crack"),
    "POTHOLE": ("m2", "坑槽", "坑洞", "pothole"),
    "RAVELING": ("m2", "松散", "麻面", "掉粒", "raveling"),
    "PATCH_BLOCK": ("m2", "块状修补(沥青)", "块修", "块状修补", "修补痕迹", "修补", "block_patch"),
    "PATCH_STRIP": ("m", "条修", "条状修补", "strip_patch"),
    "PATCH_STRIP_LONG": ("m", "条状修补(纵裂)", "纵向条修", "纵裂灌缝修补"),
    "PATCH_STRIP_TRANS": ("m", "条状修补(横裂)", "横向条修", "横裂灌缝修补"),
}
_SIGN_NAMES = {import_fields.normalized(name): "ASPHALT_" + code
               for code, (_, *aliases) in _DISTRESSES.items() for name in ("ASPHALT_" + code, *aliases)}
# Quantities from concrete surveys remain independent evidence for site review.
# Generic "裂缝" is only a slab crack in a typed concrete sheet.
_CEMENT = {
    "SLAB_BREAK": ("m2", "破碎板", "断板"), "CRACK": ("m", "水泥裂缝"),
    "CORNER_BREAK": ("m2", "板角断裂"), "FAULTING": ("m", "错台"),
    "PUMPING": ("m", "唧泥"), "SPALLING": ("m", "边角剥落"),
    "JOINT_SEAL": ("m", "接缝料损坏"), "POTHOLE": ("m2", "水泥坑洞"),
    "BLOWUP": ("m2", "拱起"), "EXPOSED": ("m2", "露骨"),
    "PATCH_STRIP": ("m", "水泥条状修补"), "PATCH_BLOCK": ("m2", "水泥块状修补"),
}
_SIGN_NAMES.update({import_fields.normalized(name): "CEMENT_" + code
                    for code, (_, *aliases) in _CEMENT.items() for name in ("CEMENT_" + code, *aliases)})
_SIGN_INFO = {"ASPHALT_" + k: v for k, v in _DISTRESSES.items()} | {"CEMENT_" + k: v for k, v in _CEMENT.items()}
_SEVERITIES = {name: severity for severity, aliases in (
    ("light", ["轻度", "轻微", "轻", "mild"]), ("medium", ["中度", "中等", "中", "moderate"]),
    ("heavy", ["重度", "严重", "重", "severe"])) for name in [severity, *aliases]}
_UNITS = {"平方米": "m2", "平方": "m2", "m2": "m2", "米": "m", "m": "m"}


def _distress_heading(label, *, cement=False):
    """Match an entire measurement heading, including explicit unit and severity, in either order."""
    severity, unit = "unknown", None
    for _ in range(2):
        if severity == "unknown":
            for token, level in _SEVERITIES.items():
                if label.startswith(token) or label.endswith(token):
                    severity = level
                    label = label.removeprefix(token).removesuffix(token)
                    break
        if unit is None:
            for token in (*_UNITS, "面积", "长度"):
                if label.endswith(token):
                    unit = _UNITS.get(token, "m2" if token == "面积" else "m")
                    label = label.removesuffix(token)
                    break
    label = label.removesuffix("面积").removesuffix("长度")
    if cement and label in {"裂缝", "坑洞", "条状修补", "块状修补"}:
        label = "水泥" + label
    if label in {"修补", "修补痕迹"} and unit == "m":
        label = "条修"
    if code := _SIGN_NAMES.get(label):
        expected = _SIGN_INFO[code][0]
        if unit and unit != expected:
            raise ValueError("病害表头单位与病害类型不符，请核对面积和长度。")
        return f"measured_value@{code}:{severity}"


def role_field_options(role):
    if role == "inspection_append":
        return [*import_fields.field_options(), _INSPECTION_DATE.copy()]
    if role not in _FIELDS:
        raise ValueError("表格类型无效。")
    return [dict(key=k, label=label, group=ROLES[role], dated=False, reference=False,
                 aliases=list(dict.fromkeys([*import_fields.ALIASES.get(k, "").split(), *_ALIASES.get(k, [])])))
            for k, label in _FIELDS[role].items()]


def _mapping(columns, role):
    names = {import_fields.normalized(name): opt["key"] for opt in role_field_options(role)
             for name in (opt["key"], opt["label"], *opt["aliases"])}
    # A flattened worksheet loses the multi-level concrete header. Bind
    # only the shared, unqualified headings to the reported surface.
    concrete = False
    if role == "distress_detail" and isinstance(columns, pd.DataFrame):
        surface = [col for col in columns if names.get(import_fields.normalized(col)) == "pavement_type"]
        if len(surface) == 1:
            values = {_value("pavement_type", v) for v in columns[surface[0]].dropna().unique()}
            concrete = values == {"cement"}
    mapping = {}
    for col in columns:
        label = import_fields.normalized(col)
        block = ""
        if role == "section" and label and label[-1] in _BLOCKS:
            block = "@" + str(_BLOCKS.index(label[-1]) + 1)
            label = label[:-1]
        if label in names:
            mapping[col] = names[label] + block
        elif role == "distress_detail" and (target := _distress_heading(label, cement=concrete)):
            mapping[col] = target
    if role == "distress_detail" and "measured_value" in mapping.values():
        for col in columns:
            if import_fields.normalized(col) == "修补痕迹":
                mapping[col] = "is_patch_trace"
    return mapping


def direction_summary(columns):
    names = {import_fields.normalized(c) for c in columns}
    if not (any("mqi" in name for name in names)
            and any(token in name for name in names for token in ("sci", "bci", "tci", "pqi分项指标"))):
        return False
    undated = [import_fields.YEAR.sub("", name).strip("年") for name in names]
    mapped = set(_mapping(undated, "inspection_append").values())
    return not {"lane_code", "pci_standard_t"} <= mapped


def detect_role(columns):
    if isinstance(columns, pd.DataFrame):
        if columns.attrs.get("grouped_distress_header"):
            return "distress_detail"
        columns = columns.columns
    if direction_summary(columns):
        return "section"  # No skip role in the legacy single-table picker.
    names = {import_fields.normalized(c) for c in columns}
    pci = {import_fields.normalized(s) for s in ["PCI", "pci_standard_t", *import_fields.ALIASES["pci_standard_t"].split(),
                                                import_fields.label("pci_standard_t")]}
    if any(import_fields.YEAR.sub("", name).strip("年") in pci for name in names):
        return "inspection_append"
    for role, signals in (
            ("maintenance_history", {"raw_measure_name", "treatment_id", "contract_no", "cost_yuan", "start_date", "end_date"}),
            ("distress_detail", {"distress_code", "distress_name_cn", "measured_value", "is_patch_trace"}),
            ("environment", set(_FIELDS["environment"]) - set(_COMMON) - {"direction_code", "observation_year"})):
        if any(v.partition("@")[0] in signals for v in _mapping(columns, role).values()):
            return role
    traffic = set(_mapping(columns, "traffic").values())
    if traffic.intersection(_TRAFFIC_MEASURES) or "traffic_year" in traffic and "toll_section_name" in traffic:
        return "traffic"
    section = set(_mapping(columns, "section").values())
    if any("@" in k for k in section) or section.intersection({"opening_year", "lane_count", "route_length_km",
            "design_deflection_001mm", "last_major_rehab_year", "pavement_width_m", "geometry_grade_pct",
            "bridge_clearance_m", "tunnel_clearance_m", "joint_spacing_m"}):
        return "section"
    if set(_mapping(columns, "structure").values()) - set(_COMMON) - {"direction_code"}:
        return "structure"
    return "section"


def _inspection_proposal(frame, filename):
    # Delegate to V5 using the rectangular, decoded sheet, never the broken workbook dimensions.
    with TemporaryDirectory() as tmp:
        if Path(filename).suffix.lower() == ".parquet":
            clean = Path(tmp) / "sheet.parquet"
            frame.to_parquet(clean, index=False)
        else:
            clean = Path(tmp) / "sheet.csv"
            frame.to_csv(clean, index=False, encoding="utf-8-sig")
        proposal = onboarding.propose_schema_mapping(clean).model_dump()
    for key, value in _mapping(frame.columns, "inspection_append").items():
        if value == "inspection_date":
            proposal["mapping"][key] = value
            if key in proposal["unmapped_columns"]:
                proposal["unmapped_columns"].remove(key)
    year = onboarding._sheet_year(frame.attrs["sheet_name"])
    proposal["profile"].update(suggested_year=year, highway_grades=highway_grades.proposed_grades(
        frame, proposal["mapping"], filename, frame.attrs["sheet_name"]))
    if year and "as_of_year" in proposal["missing_fields"]:
        proposal["missing_fields"].remove("as_of_year")
    return proposal


def _distance_hints(raw, mapping):
    hints = {}
    for col, target in mapping.items():
        key = target.split("@")[0]
        if key in ("start_m", "end_m"):
            name = col.rstrip(_BLOCKS)
            suggested, _ = onboarding._distance_hints(raw[[col]].rename(columns={col: name}), {name: key})
            hints[col] = suggested[name]
    return hints


def _supplemental_fields(frame, role):
    mapping = _mapping(frame, role)
    fields = {v.partition("@")[0] for v in mapping.values()}
    missing = sorted(_LOCATION.keys() - fields)
    if role == "traffic":
        if "traffic_year" not in fields:
            missing.append("traffic_year")
        if not fields.intersection(_TRAFFIC_MEASURES):
            missing.append("|".join(_TRAFFIC_MEASURES))
    elif role in _TABLE_YEARS:
        if _TABLE_YEARS[role] not in fields:
            missing.append(_TABLE_YEARS[role])
        if role == "distress_detail":
            if "measured_value" not in fields:
                missing.append("measured_value")
            if not fields & {"distress_name_cn", "distress_code"} and not any(
                    k.startswith("measured_value@") for k in mapping.values()):
                missing.append("distress_name_cn|distress_code")
    hints = _distance_hints(frame, mapping)
    flags = ["多列匹配同一字段，请只保留一列。"] if len(set(mapping.values())) < len(mapping) else []
    return mapping, hints, flags, missing


def propose_table_mapping(source, role=None, sheet_name=None):
    source = _source(source)
    frame = read_table(source, sheet_name)
    detected = detect_role(frame)
    role = role or detected
    if role == "inspection_append":
        result = _inspection_proposal(frame, source.name)
    else:
        mapping, hints, flags, missing = _supplemental_fields(frame, role)
        result = dict(mapping=mapping, unit_hints=hints, ambiguities=flags, missing_fields=missing,
                      unmapped_columns=[c for c in frame if c not in mapping],
                      profile=onboarding._profile(frame, mapping, hints, frame.attrs["sheet_name"],
                                                  frame.attrs["sheet_names"], frame.attrs["header_row"] + 1))
    result["profile"].update(sheet_name=frame.attrs["sheet_name"], sheet_names=frame.attrs["sheet_names"])
    return result | dict(file_path=source.name, role=role, detected_role=detected)


def _value(field, raw, unit="m"):
    # A recorded "未知" implementation status is evidence of uncertainty, unlike an omitted column.
    if field == "event_status" and _present(raw):
        return str(raw).strip()
    if not _present(raw) or str(raw).strip().lower() in onboarding.EMPTY_KEYS:
        return None
    text = str(raw).strip()
    if field in ("pavement_type", "structure_category", "highway_grade"):
        return onboarding.DOMAINS.get(text.lower(), text.lower())
    if field in ("inspection_date", "start_date", "end_date"):
        if isinstance(raw, date):
            return raw.strftime("%Y-%m-%d")
        # Partial dates must not acquire a fictitious first day of the month or year.
        value = re.sub(r"[/年月.]", "-", text.removesuffix("日"))
        try:
            if re.match(r"^\d{4}-\d{2}-\d{2}[T ]", text):
                return datetime.fromisoformat(text).date().isoformat()
            if re.fullmatch(r"\d{8}", value):
                return datetime.strptime(value, "%Y%m%d").date().isoformat()
            return datetime.strptime(value, "%Y-%m-%d").date().isoformat()
        except ValueError as exc:
            raise ValueError("日期应为有效年月日，例如 2024-05-01。") from exc
    if field == "is_patch_trace":
        if text.lower() in {"1", "1.0", "是", "true"}:
            return True
        if text.lower() in {"0", "0.0", "否", "false"}:
            return False
        raise ValueError("修补痕迹应为是或否。")
    if field == "effective_year" or field in _TABLE_YEARS.values():
        year = raw.year if isinstance(raw, date) else pd.to_numeric(text.removesuffix("年"), errors="coerce")
        if not isfinite(year) or year % 1 or not import_fields.YEAR.fullmatch(str(int(year))):
            label = "结构生效年份" if field == "effective_year" else "年份"
            raise ValueError(f"{label}应为四位整数年份。")
        return int(year)
    if field.endswith("_year"):
        years = set(import_fields.YEAR.findall(text))
        if len(years) != 1:
            raise ValueError("年份无效，请核对表格。")
        return int(years.pop())
    if field in ("start_m", "end_m"):
        if unit not in {"m", "km", "K+m"}:
            raise ValueError("请核对桩号单位。")
        number = onboarding._stake(raw, unit)
    elif field in _NUMERIC:
        number = pd.to_numeric(text.replace(",", "").removesuffix("%"), errors="coerce")
    else:
        return text
    if (not isfinite(number) or number < 0 and field not in _SIGNED
            or field == "heavy_vehicle_ratio_pct" and number > 100
            or field == "annual_freeze_thaw_cycles" and number % 1
            or field in ("inspected_area_m2", "pavement_width_m") and not number):
        raise ValueError("表格包含无效的数值或桩号，请核对。")
    if field == "lane_count" and (number % 1 or not number):
        raise ValueError("车道数应为正整数。")
    return float(number)


@lru_cache(maxsize=1)
def _treatments():
    aliases = defaultdict(set)
    for item in read_yaml(ROOT / "ontology/treatment_taxonomy.yaml")["treatments"]:
        name = item["standard_name"]
        for text in (item["id"], name, name.removeprefix("普通"), *item.get("aliases", ())):
            aliases[_measure_key(text)].add((item["id"], item["review_status"]))
    return {name: next(iter(hits)) for name, hits in aliases.items() if len(hits) == 1}


def _measure_key(text):
    return re.sub(r"\s+", "", normalize("NFKC", text)).casefold()


def _maintenance(data):
    from .unified_knowledge_store import implementation_status
    names = [data[k] for k in ("raw_measure_name", "treatment_id") if data.get(k)]
    matches = {_treatments().get(_measure_key(name)) for name in names}
    item = matches.pop() if len(matches) == 1 else None
    tid, review = item or (None, "pending_review")
    start, end, year = data.get("start_date"), data.get("end_date"), data["reported_year"]
    order = "dated" if start and end else "same_year_order_unknown"
    if (start and end and start > end) or (start and int(start[:4]) > year) or (end and int(end[:4]) < year):
        order = "date_conflict"
    status = data.get("event_status") or order
    if not names:
        status = "unknown"
    elif review != "approved":
        status = "pending_review"
    elif order == "date_conflict":
        status = order
    return data | dict(raw_treatment_id=data.get("treatment_id"), raw_event_status=data.get("event_status"),
                       implementation_status=implementation_status(data),
                       treatment_id=tid, review_status=review, event_status=status, temporal_status=order)


def _distress(data, column, locator):
    names = [data[k] for k in ("distress_code", "distress_name_cn") if data.get(k)]
    if not names or data.get("measured_value") is None:
        raise ValueError("病害明细应提供病害编码或名称及实测值。")
    unit = data.get("unit")
    names = ["条修" if name in {"修补", "修补痕迹"} and _UNITS.get(import_fields.normalized(unit or "")) == "m"
             else name for name in names]
    if data.get("pavement_type") == "cement":
        names = ["水泥" + n if n in {"裂缝", "坑洞", "条状修补", "块状修补"} else n for n in names]
    codes = {_SIGN_NAMES.get(import_fields.normalized(name)) for name in names} - {None}
    if len(codes) > 1:
        raise ValueError("病害编码与名称不一致，请核对。")
    code = next(iter(codes), data.get("distress_code"))
    patch = data.get("is_patch_trace")
    if codes:
        expected, name, *_ = _SIGN_INFO[code]
        if unit and _UNITS.get(import_fields.normalized(unit)) != expected:
            raise ValueError("病害单位与病害类型不符，请核对面积和长度。")
        unit = expected
        patch = patch or code.startswith(("ASPHALT_PATCH_", "CEMENT_PATCH_"))
        if code.startswith("CEMENT_") and data.get("pavement_type") is None:
            data["pavement_type"] = "cement"
        data["distress_name_cn"] = data.get("distress_name_cn") or name
    level = (data.get("severity") or "unknown").lower()
    reviewed = codes and code.startswith("ASPHALT_") and data.get("pavement_type") in {None, "asphalt"}
    return data | dict(distress_code=code, is_patch_trace=patch, severity=_SEVERITIES.get(level, level), unit=unit,
                       review_status="approved" if reviewed else "pending_review", source_column=column,
                       distress_record_id=locator, source_locator=locator)


def _normalize_table(archive_name, role, frame, mapping, unit_hints, stake_unit):
    mapping = _mapping(frame, role) if mapping is None else mapping
    if not mapping or not mapping.keys() <= set(frame) or len(set(mapping.values())) != len(mapping):
        raise ValueError("请核对表头映射，同一字段只能选择一列。")
    groups, wide = defaultdict(dict), {}
    for col, target in mapping.items():
        key, sep, block = target.partition("@")
        if role == "distress_detail" and sep and key == "measured_value":
            code, _, severity = block.partition(":")
            if code not in _SIGN_NAMES.values() or severity not in {*_SEVERITIES.values(), "unknown"}:
                raise ValueError("病害宽表的类型或程度无效。")
            # Mixed-surface sheets can use the same neutral column for both
            # materials. An explicit asphalt code or qualified name is never
            # reinterpreted as concrete by this rule.
            label = import_fields.normalized(col)
            alternative = code
            if code in {"ASPHALT_POTHOLE", "ASPHALT_PATCH_STRIP", "ASPHALT_PATCH_BLOCK"} and (
                    _distress_heading(label) == target):
                concrete = _distress_heading(label, cement=True)
                alternative = concrete.partition("@")[2].partition(":")[0]
            wide[col] = (code, alternative, severity, frame.columns.get_loc(col) + 1)
            continue
        if key not in _FIELDS[role] or sep and (role != "section" or block not in {"1", "2", "3", "4", "5"}):
            raise ValueError("目标字段不属于所选表格。")
        groups[block][key] = col
    if wide and groups[""].keys() & {"distress_name_cn", "distress_code", "measured_value"}:
        raise ValueError("病害长表和宽表不能混合匹配。")
    hints = _distance_hints(frame, mapping)
    if stake_unit:
        hints = dict.fromkeys(hints, stake_unit)
    hints.update(unit_hints)
    sheet = frame.attrs["sheet_name"]
    prefix = archive_name + (f"#sheet={sheet}" if sheet else "")
    normalized = []
    for n, row in zip(frame.attrs["source_rows"], frame.to_dict("records"), strict=True):
        groups_for_row = {b: {k: _value(k, row[c], hints.get(c, "m")) for k, c in cols.items()}
                          for b, cols in groups.items()}
        common = groups_for_row.pop("", {})
        blocks = [(b, values) for b, values in sorted(groups_for_row.items()) if any(v is not None for v in values.values())]
        # A wide row describes its children once. A parent covering the same interval must not compete with them.
        for block, fields in blocks or [("", {})]:
            data = common | {k: v for k, v in fields.items() if v is not None}
            if role in ("section", "structure"):
                from ..decision_v4_1.network_loader import split_marked_stake
                for key in ("start_m", "end_m"):
                    column = groups[block].get(key)
                    if column and (kind := split_marked_stake(row[column])[1]):
                        data["stake_structure_category"] = kind
            if block and (fields.get("start_m") is None or fields.get("end_m") is None):
                raise ValueError("分段资料缺少起止桩号。")
            if not data.get("route_id") or any(data.get(k) is None for k in ("start_m", "end_m")):
                raise ValueError("缺少路线编码或起止桩号。")
            if data["end_m"] <= data["start_m"]:
                raise ValueError("终点桩号必须大于起点桩号。")
            if role == "traffic" and (not data.get("traffic_year") or all(data.get(k) is None for k in _TRAFFIC_MEASURES)):
                raise ValueError("交通量表必须提供年份，并至少填写自然交通量、重车数量或实测累计标准轴载次数。")
            locator = f"{prefix}!R{n}" + (f"#{block}" if block else "")
            if role in _TABLE_YEARS:
                if not data.get(_TABLE_YEARS[role]):
                    raise ValueError(f"{ROLES[role]}缺少年份。")
                # Keep the same physical schema for optional fields regardless of source columns.
                data = dict.fromkeys(_FIELDS[role]) | data
                if role == "distress_detail":
                    data["source_row"] = n
                    if wide:
                        for col, (code, concrete_code, severity, number) in wide.items():
                            value = _value("measured_value", row[col])
                            if value is not None:
                                level = data.get("severity") if severity == "unknown" else severity
                                kind = concrete_code if data.get("pavement_type") == "cement" else code
                                detail = data | dict(distress_code=kind, measured_value=value, severity=level)
                                normalized.append(_distress(detail, col, f"{locator}C{number}"))
                    elif data.get("measured_value") is not None:
                        normalized.append(_distress(data, groups[""].get("measured_value"), locator))
                    continue
                if role == "maintenance_history":
                    data = _maintenance(data)
            normalized.append(data | dict(source_locator=locator, source_row=n))
    if not normalized:
        raise ValueError("没有可用的实测记录，请核对空白和缺测标记。")
    return pd.DataFrame(normalized), mapping, hints


def _normalize_inspections(source, archive_name, mapping, single_sheet, sheets, overrides):
    if sheets and (mapping or {"as_of_year", "sheet_name", "unit_hints", "stake_unit"} & overrides.keys()):
        raise ValueError("合并时请逐表设置字段、年份和里程单位。")
    specs = [SheetMapping.model_validate(s) for s in sheets]
    if specs and (Path(source.name).suffix.lower() != ".xlsx" or len({s.sheet_name for s in specs}) != len(specs)):
        raise ValueError("请选择同一个工作簿中不重复的工作表。")
    frames, confirmed, issues = [], [], []
    for spec in specs or [None]:
        raw = read_table(source, spec.sheet_name) if spec else single_sheet
        name = raw.attrs["sheet_name"]
        options = overrides.copy()
        if spec:
            options.update(spec.model_dump(exclude={"mapping"}, exclude_none=True))
        server_uploads._check_overrides("inspection_append", options)
        selected = spec.mapping if spec else mapping
        if selected is None:
            selected = _inspection_proposal(raw, source.name)["mapping"]
        if not selected:
            raise ValueError("请先确认检测字段映射。")
        if not set(selected) <= set(raw) and set(selected.values()) <= set(raw):
            selected = {src: dest for dest, src in selected.items()}
        dates = [col for col, field in selected.items() if field == "inspection_date"]
        if len(dates) > 1 or dates and dates[0] not in raw:
            raise ValueError("请确认唯一的检测日期列。")
        legacy = {col: field for col, field in selected.items() if col not in dates}
        # Let V5 derive location IDs for blanks, then restore any supplied IDs by physical row.
        ids = [col for col, field in legacy.items() if field == "segment_id"]
        supplied = {}
        if len(ids) == 1 and ids[0] in raw:
            column, = ids
            missing = onboarding._blank(raw[column])
            if missing.any():
                legacy.pop(column)
                supplied = {n: str(v).strip() for n, v, blank in
                            zip(raw.attrs["source_rows"], raw[column], missing, strict=True) if not blank}
        normalized, resolved, audit = onboarding._normalize(raw, legacy, options, name, Path(archive_name))
        # V5 assumes consecutive source rows. Reinstate physical coordinates after dropping blank rows.
        offset = 1 if Path(archive_name).suffix.lower() == ".parquet" else 2
        positions = dict(enumerate(raw.attrs["source_rows"], offset))
        prefix = archive_name + (f"#sheet={name}" if name else "")
        for event in audit:
            event["source_row"] = positions[event["source_row"]]
            if supplied:
                event["segment_id"] = supplied.get(event["source_row"], "")
            locator = f"{prefix}!R{event['source_row']}"
            if event["source_record_id"] == event["source_locator"]:
                event["source_record_id"] = locator
            event["source_locator"] = locator
        default_id = normalized.source_record_id.eq(normalized.source_locator)
        normalized["source_row"] = normalized.source_row.map(positions)
        if supplied:
            explicit = normalized.source_row.map(supplied)
            normalized["segment_id_inferred"] = explicit.isna()
            normalized["segment_id"] = explicit.fillna(normalized.segment_id)
            resolved[ids[0]] = "segment_id"
        normalized["inspection_date"] = None
        if dates:
            column, = dates
            calendar = {n: _value("inspection_date", value)
                        for n, value in zip(raw.attrs["source_rows"], raw[column], strict=True)}
            # One original wide row can represent several surveys. Bind the day to its matching year only.
            day = normalized.source_row.map(calendar)
            matched = day.str[:4] == normalized.as_of_year.astype(str)
            if not set(normalized.source_row[day.notna()]) <= set(normalized.source_row[matched]):
                raise ValueError("检测日期与检测年份不一致，请核对。")
            normalized["inspection_date"] = day.where(matched, None)
            resolved[column] = "inspection_date"
        normalized["inspection_date_precision"] = normalized.inspection_date.notna().map({True: "day", False: "year_only"})
        normalized["source_locator"] = prefix + "!R" + normalized.source_row.astype(str)
        normalized.loc[default_id, "source_record_id"] = normalized.loc[default_id, "source_locator"]
        frames.append(normalized)
        issues.extend(audit)
        confirmed.append(dict(sheet_name=name, mapping=resolved, unit_hints=options.get("unit_hints", {}),
                              as_of_year=options.get("as_of_year"), years=sorted(normalized.as_of_year.unique().tolist()),
                              header_row=raw.attrs["header_row"], rows=len(raw)))
    panel = pd.concat(frames, ignore_index=True)
    onboarding._check_identity(panel)
    return panel, confirmed, issues


def _direction(value):
    if not _present(value):
        return None
    value = str(value).strip().upper()
    if value in {"上行", "UP", "S", "顺向"}:
        return "UP"
    if value in {"下行", "DOWN", "X", "逆向"}:
        return "DOWN"
    return value


_LOCATION_KEY = ["route_id", "direction_code", "lane_code", "start_m", "end_m"]


def _seed_locations(base):
    """Index distinct source IDs, not annual rows. Incomplete lane locations cannot be inferred."""
    locations = defaultdict(set)
    columns = [*_LOCATION_KEY, "segment_id"]
    known = base.reindex(columns=columns).dropna().drop_duplicates()
    for route, direction, lane, start, end, sid in known.itertuples(index=False, name=None):
        locations[route, _direction(direction), str(lane), start, end].add((sid, direction, lane))
    return locations


def _bind_append_ids(frame, source, locations):
    """Resolve only generated IDs, preserving the original file, cell locators and supplied IDs."""
    inferred = {s["sheet_name"] for s in source["sheets"] if "segment_id" not in s["mapping"].values()}
    if not set(_LOCATION_KEY) <= set(frame):
        return
    selected = frame.source_sheet.isin(inferred)
    if "segment_id_inferred" in frame:
        selected |= frame.segment_id_inferred.isin([True])
    if None in inferred:
        selected |= frame.source_sheet.isna()
    for ix, route, direction, lane, start, end in frame.loc[selected, _LOCATION_KEY].dropna().itertuples(name=None):
        matches = locations.get((route, _direction(direction), str(lane), start, end))
        if not matches:
            continue
        if len(matches) != 1:
            raise ValueError("相同路线、方向、车道和桩号对应多个单元编号，请明确指定单元编号。")
        # Align the direction spelling too, so equivalent values (UP / 上行) share one history.
        sid, original_direction, original_lane = next(iter(matches))
        frame.at[ix, "segment_id"] = sid
        frame.at[ix, "direction_code"] = original_direction
        frame.at[ix, "lane_code"] = original_lane


class _Intervals:
    """A sorted interval index per route and direction, shared by all annual rows."""
    def __init__(self, role, rows):
        self.role = role
        grouped = defaultdict(list)
        for row in rows:
            direction = None if role == "section" else _direction(row.get("direction_code"))
            grouped[row["route_id"], direction].append(row)
        self.groups = {}
        for key, items in grouped.items():
            items.sort(key=lambda i: i["start_m"])
            self.groups[key] = ([i["start_m"] for i in items],
                                list(accumulate((i["end_m"] for i in items), max)), items)

    def candidates(self, row):
        start, end = row.get("start_m"), row.get("end_m")
        if start is None or end is None or end <= start:
            return
        direction = _direction(row.get("direction_code"))
        directions = (None,) if self.role == "section" or not direction else (direction, None)
        for direct in directions:
            group = self.groups.get((row["route_id"], direct))
            if not group:
                continue
            starts, ends, items = group
            for i in range(bisect_right(ends, start), bisect_left(starts, end)):
                item = items[i]
                if self.role in _TABLE_YEARS:
                    if (item.get("route_name") and row.get("route_name") and item["route_name"] != row["route_name"]
                            or item.get("lane_code") is not None and str(item["lane_code"]) != str(row.get("lane_code"))):
                        continue
                    if self.role == "environment" and not any(
                            item.get(k) is not None for k in _ENVIRONMENT_FIELDS):
                        continue
                    year = item[_TABLE_YEARS[self.role]]
                else:
                    year = item["traffic_year"] if self.role == "traffic" else (item.get("effective_year") or 0)
                if year > row["as_of_year"] or self.role == "distress_detail" and year != row["as_of_year"]:
                    continue
                overlap = min(end, item["end_m"]) - max(start, item["start_m"])
                if overlap > 0:
                    yield year, overlap / (end - start), item


def _traffic(row, item, ratio, report):
    natural, heavy = _TRAFFIC
    supplied, trucks = item.get(natural), item.get(heavy)
    measured = row.get(natural)
    effective = measured if measured is not None else supplied
    year = item["traffic_year"]
    result = dict(traffic_spatial_granularity="toll_section_direction" if item.get("direction_code") else "route_interval",
                  traffic_toll_section=item.get("toll_section_name"), traffic_overlap_ratio=ratio,
                  traffic_year_gap=row["as_of_year"] - year, traffic_source_locator=item["source_locator"],
                  supplemental_traffic_year=year, supplemental_natural_traffic_veh_per_day=supplied,
                  supplemental_heavy_vehicle_veh_per_day=trucks)
    if item.get("measured_cumulative_esal") is not None:
        result["measured_cumulative_esal"] = item["measured_cumulative_esal"]
        if row.get("measured_cumulative_esal") not in (None, item["measured_cumulative_esal"]):
            report("traffic_esal_conflict")
    if row.get("traffic_year") is not None and row["traffic_year"] != year:
        report("traffic_year_mismatch")
        return result
    # One shared traffic_year dates both columns in the V5 forecast. Never date an undated observation.
    result["traffic_year"] = year if measured is None and row.get(heavy) is None else row.get("traffic_year")
    result["heavy_vehicle_ratio_pct"] = item.get("heavy_vehicle_ratio_pct")
    if measured is None:
        if supplied is not None and row.get(heavy) is not None and row[heavy] > supplied:
            report("traffic_value_conflict")
        else:
            result[natural] = supplied
    elif supplied is not None and abs(measured - supplied) > max(1., .05 * supplied):
        report("traffic_value_conflict")
    if row.get(heavy) is None:
        result[heavy] = None
        if trucks is not None:
            if effective is None:
                result[heavy] = trucks
                result["traffic_heavy_ratio_check"] = "pending_natural_traffic"
            elif trucks <= effective:
                result[heavy] = trucks
            else:
                report("traffic_heavy_exceeds_measured_natural")
    return result


def _structure(row, item, ratio, report):
    year = item.get("effective_year")
    result = {key: item.get(key) for key in ("base_category", "structure_layer_type", "bridge_tunnel_name", *_THICKNESS)}
    result.update(structure_layers_summary="；".join(f"{label} {item[key]}" for key, label in _LAYERS.items()
                                                     if item.get(key)) or None,
                  structure_spatial_granularity="structure_direction_interval", structure_overlap_ratio=ratio,
                  structure_effective_time_status="known" if year is not None else "unknown",
                  structure_effective_year=year, structure_source_locator=item["source_locator"])
    conflicts = set()
    for key, code in (("pavement_type", "structure_pavement_type_conflict"),
                      ("structure_category", "structure_category_conflict")):
        result["supplemental_" + key] = item.get(key)
        if row.get(key) is None and year is not None:
            result[key] = item.get(key)
        elif row.get(key) is not None and item.get(key) is not None and row[key] != item[key]:
            report(code)
            conflicts.add(key)
    values = [item.get(k) for k in _THICKNESS]
    conflict = None not in values and abs(sum(values[:3]) - values[3]) > .5
    surface = values[0]
    pavement = row.get("pavement_type") or result.get("pavement_type")
    if surface and pavement == "asphalt" and not conflicts:
        derived = {"original_asphalt_paving_thickness_cm": surface, "original_asphalt_thickness_mm": surface * 10.}
        conflict |= any(row.get(k) is not None and abs(row[k] - v) > 1e-6 for k, v in derived.items())
        if not conflict:
            result.update(derived)
    if conflict:
        report("structure_thickness_conflict")
    result["structure_thickness_conflict"] = conflict
    return result


def _section(row, item, ratio, report):
    result = {key: item.get(key) for key in ("opening_year", "last_major_rehab_year", "management_unit",
              "route_name", "design_deflection_001mm", "design_cumulative_axle_loads")}
    result.update(section_structure_category=item.get("structure_category"),
                  section_bridge_tunnel_name=item.get("bridge_tunnel_name"))
    for key in ("pavement_width_m", "highway_grade", "geometry_grade_pct", "bridge_clearance_m",
                "tunnel_clearance_m", "joint_spacing_m"):
        if item.get(key) is not None:
            result[key] = item[key]
            if key == "highway_grade" and row.get(key) is None:
                result["grade_source"] = "section_table"
            if row.get(key) not in (None, item[key]):
                report("section_" + key + "_conflict")
    result.update(route_lane_count=item.get("lane_count"), section_spatial_granularity="route_section",
                  section_overlap_ratio=ratio, section_source_locator=item["source_locator"],
                  management_unit_from_section=row.get("management_unit") is None and item.get("management_unit") is not None)
    opening = item.get("opening_year")
    if opening is not None:
        if opening > row["as_of_year"]:
            report("opening_year_after_survey")
        elif row.get("service_age_years") is None:
            result["service_age_years"] = row["as_of_year"] - opening
    return result


_ENVIRONMENT_FIELDS = tuple(k for k in _FIELDS["environment"]
                            if k not in _COMMON and k not in ("direction_code", "observation_year"))


def _environment(row, item, ratio, report):
    from .unified_knowledge_store import environment_risk_tags
    data = {k: item.get(k) for k in _ENVIRONMENT_FIELDS}
    return dict(data, observation_year=item["observation_year"],
                environment_source_locator=item["source_locator"], environment_overlap_ratio=ratio,
                environment_risk_tags=environment_risk_tags([item]))


_JOIN = {"traffic": _traffic, "structure": _structure, "section": _section, "environment": _environment}
_MULTI = ("distress_detail", "maintenance_history")
_EVIDENCE_YEAR = {"traffic": "supplemental_traffic_year", "structure": "structure_effective_year",
                  "environment": "observation_year"}


def _observations(role, row, candidates, events, matched):
    """Retain all eligible source rows, counting each uploaded table once per survey."""
    from .unified_knowledge_store import diagnose_unit_distresses, is_maintenance_record, status_at_inspection
    evidence, links = [], []
    for year, ratio, item in candidates:
        code = None
        if role == "distress_detail":
            # Never duplicate an aggregate across lanes or split a quantity at a unit boundary.
            surface = item.get("pavement_type")
            unit_surface = row.get("pavement_type")
            kind = str(item.get("distress_code") or "").partition("_")[0]
            compatible = (surface in (None, "asphalt") and unit_surface in (None, "asphalt") and kind != "CEMENT"
                          or surface == unit_surface == "cement" and kind != "ASPHALT")
            if not compatible:
                code = "distress_pavement_type_conflict"
            elif (item["start_m"] < row["start_m"] or item["end_m"] > row["end_m"]
                  or row.get("lane_code") is not None and not item.get("lane_code")
                  or row.get("direction_code") and not item.get("direction_code")):
                code = "distress_detail_ambiguous_boundary"
        elif item.get("temporal_status") == "date_conflict":
            code = "maintenance_date_conflict"
        elif not is_maintenance_record(item):
            continue
        if code:
            events.append(dict(code=code, role=role, segment_id=row["segment_id"], as_of_year=row["as_of_year"],
                               source_locator=item["source_locator"], table_id=item["table_id"], coverage_ratio=ratio))
            continue
        evidence.append(item)
        links.append((item["table_id"], year, item["source_locator"], ratio))
    if not evidence:
        return {}
    matched.update({link[0] for link in links})
    data = {role + "_source_locator": evidence[0]["source_locator"], role + "_count": len(evidence),
            role + "_links": _json(links)}
    if role == "distress_detail":
        if row.get("pavement_type") == "cement":
            keys = ("distress_code", "distress_name_cn", "severity", "measured_value", "unit",
                    "is_patch_trace", "source_locator", "source_column")
            return data | {"cement_distress_review": _json([{k: item.get(k) for k in keys} for item in evidence])}
        diagnosis = diagnose_unit_distresses(evidence)
        data.update({k: v for k, v in diagnosis.items() if k != "distress"})
        data["distress_diagnosis"] = _json(diagnosis["distress"])
    else:
        year = evidence[0]["reported_year"]
        recent = [e for e in evidence if e["reported_year"] == year]
        treatments = {e["treatment_id"] for e in recent}
        statuses = {status_at_inspection(e, row) for e in recent}
        data.update(maintenance_reported_year=year,
                    maintenance_event_status=(statuses.pop() if len(statuses) == len(treatments) == 1
                                              else "same_year_order_unknown"),
                    maintenance_treatment_id=treatments.pop() if len(treatments) == 1 else None)
    return data


def _join(panel, tables):
    events, matched = [], Counter()
    if not tables:
        return panel, events, matched
    # Avoid copying every source-only inspection column into a Python dictionary per observation.
    fields = {*_COMMON, "segment_id", "as_of_year", "inspection_date", "inspection_date_precision",
              "direction_code", "lane_code",
              *_TRAFFIC_MEASURES, "traffic_year",
              "pavement_width_m", "highway_grade", "geometry_grade_pct", "bridge_clearance_m",
              "tunnel_clearance_m", "joint_spacing_m",
              "pavement_type", "structure_category", "original_asphalt_paving_thickness_cm",
              "original_asphalt_thickness_mm", "service_age_years", "management_unit"}
    base = records(panel[panel.columns.intersection(fields)])
    output = panel.copy()
    for role in (*_JOIN, *_MULTI):
        if not tables.get(role):
            continue
        index = _Intervals(role, tables[role])
        additions = []
        for row in base:
            candidates = sorted(index.candidates(row), key=lambda c: c[:2], reverse=True)
            if not candidates:
                additions.append({})
                continue
            if role in _MULTI:
                additions.append(_observations(role, row, candidates, events, matched))
                continue
            year, ratio, item = candidates[0]
            structural_review = {}
            if role in ("section", "structure"):
                from ..decision_v4_1.network_loader import structure_kind
                # A bridge edge can occupy only metres of a survey unit. The
                # overlap is a review flag, not evidence for assigning thickness.
                for candidate_year, _, candidate in candidates:
                    if candidate_year != year:
                        break
                    if kind := structure_kind(candidate):
                        structural_review = {"special_kind": kind, "structure_review": True}
                        break

            def report(code, **details):
                events.append(dict(code=code, role=role, segment_id=row["segment_id"], as_of_year=row["as_of_year"],
                                   source_locator=item["source_locator"], table_id=item["table_id"], coverage_ratio=ratio,
                                   **details))

            if (role != "environment" and ratio < .5 or
                    len(candidates) > 1 and candidates[1][:2] == (year, ratio)):
                report(role + "_ambiguous_boundary", source_locators=sorted(
                    r["source_locator"] for y, share, r in candidates if (y, share) == (year, ratio)))
                additions.append(structural_review)
                continue
            matched[item["table_id"]] += 1
            additions.append(_JOIN[role](row, item, ratio, report) | structural_review)
        extra = pd.DataFrame(additions, index=output.index)
        for key in extra:
            # An all-null object column cannot be compared numerically by regional_forecast.
            if key in (*_TRAFFIC, "traffic_year"):
                extra[key] = pd.to_numeric(extra[key])
            if key not in output:
                output[key] = extra[key]
            else:
                output[key] = output[key].where(output[key].notna(), extra[key])
    return output, events, matched


def _root(manager, meta):
    if meta.data_source != "project_parquet":
        raise ValueError("请选择已导入的地区项目。")
    root = manager.project_dir(meta.project_id)
    _local(root / "supplemental")
    return root


def sheet_preview(source, role=None, sheet_name=None):
    proposal = propose_table_mapping(source, role, sheet_name)
    options = role_field_options(proposal["role"])
    if proposal["role"] == "distress_detail":
        for col, target in proposal["mapping"].items():
            if target.startswith("measured_value@"):
                options.append(dict(key=target, label=col, group=ROLES["distress_detail"],
                                    dated=False, reference=False, aliases=[]))
    return dict(proposal=proposal, role=proposal["role"], roles=ROLES, field_options=options,
                canonical_fields=sorted(opt["key"] for opt in options))


def _staging(manager, meta, token):
    if not _STAGING_TOKEN.fullmatch(token):
        raise KeyError("暂存编号无效。")
    return _local(_root(manager, meta) / "supplemental/staging" / token)


def discard_staged(manager, meta, token, *, publish_guard=nullcontext):
    """Retire the token atomically with respect to confirm, then reclaim its bytes outside the locks."""
    folder = _staging(manager, meta, token)
    with TemporaryDirectory(dir=_root(manager, meta)) as tmp:
        with publish_guard(), publish_lock():
            if not _local(folder).exists():
                return False
            binding = json.loads(_bytes(folder / "binding.json"))
            if not isinstance(binding, dict) or binding.get("project_id") != meta.project_id:
                raise project_management.ProjectConflict("暂存表格与项目绑定不符。")
            folder.rename(Path(tmp) / token)
    return True


def _prune_staged(staging, retired):
    """Move only expired token directories into this upload's private cleanup directory."""
    cutoff = time() - 24 * 3600
    with suppress(OSError, ValueError):
        for folder in _local(staging).iterdir():
            if not _STAGING_TOKEN.fullmatch(folder.name):
                continue
            with suppress(OSError, ValueError), publish_lock():
                info = folder.lstat()
                if stat.S_ISDIR(info.st_mode) and info.st_mtime < cutoff:
                    _local(folder).rename(retired / folder.name)


def stage_table(manager, meta, source, role=None, *, publish_guard=nullcontext, prepare_project=None):
    """Only the target project can resolve this token. Never accept a client filesystem path."""
    preview = sheet_preview(source, role)
    if prepare_project is not None:
        prepare_project(meta.project_id)
    token = uuid4().hex
    destination = _staging(manager, meta, token)
    binding = dict(project_id=meta.project_id, filename=source.name, sha256=sha256(source.content).hexdigest())
    with TemporaryDirectory(dir=_root(manager, meta), ignore_cleanup_errors=True) as tmp:
        folder = Path(tmp) / token
        folder.mkdir(mode=0o700)
        (folder / "content").write_bytes(source.content)
        (folder / "content").chmod(0o444)
        (folder / "binding.json").write_text(_json(binding))
        with publish_guard(), publish_lock():
            _local(destination)
            destination.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
            folder.rename(destination)
        _prune_staged(destination.parent, Path(tmp))
    return preview | dict(staging_token=token, data_version=meta.data_version, filename=source.name)


def staged_source(manager, meta, token):
    folder = _staging(manager, meta, token)
    try:
        binding = json.loads(_bytes(folder / "binding.json"))
        content = _bytes(folder / "content")
    except FileNotFoundError:
        # Discard or confirm can retire the directory between the path check and open.
        raise KeyError("暂存文件不存在或已导入。") from None
    if binding.get("project_id") != meta.project_id or sha256(content).hexdigest() != binding.get("sha256"):
        raise project_management.ProjectConflict("暂存表格与上传记录不一致，请重新上传。")
    return Source(binding["filename"], content)


def _initial_source(meta):
    return dict(role="inspection", source_file=meta.source_file, source_sha256=meta.source_sha256,
                filename=meta.source_file, mapping=meta.mapping, sheets=[s.model_dump() for s in meta.sheets],
                sheet_name=meta.overrides.get("sheet_name"), years=meta.years, active=True)


def read_manifest(manager, meta):
    path = _local(_root(manager, meta) / "supplemental/manifest.json")
    if not path.exists():
        if any(_local(path.parent / name).exists() for name in ("base_panel.parquet", "base_units.parquet")):
            raise project_management.ProjectConflict("缺少已登记的补充表索引，不能将关联结果当作实测底表。")
        return dict(project_id=meta.project_id, data_version=meta.data_version,
                    base_sources=[_initial_source(meta)], tables=[], summary=SupplementalTablesSummary().model_dump())
    data = json.loads(_bytes(path))
    if data.get("project_id") != meta.project_id or data.get("data_version") != meta.data_version:
        raise project_management.ProjectConflict("项目数据版本已变化，请刷新后重新核对。")
    if not data.get("base_sources") or data["base_sources"][0].get("source_file") != meta.source_file:
        raise ValueError("检测来源与项目绑定不符。")
    for item in _items(data):
        if (not TABLE_ID.fullmatch(item["table_id"]) or item["role"] not in ROLES
                or item["source_file"] != item["table_id"] + "_" + item["filename"]
                or Path(item["source_file"]).name != item["source_file"]):
            raise ValueError("项目表格索引无效。")
    data["summary"] = SupplementalTablesSummary.model_validate(data["summary"]).model_dump()
    return data


def _items(manifest):
    return [*manifest["tables"], *manifest["base_sources"][1:]]


def list_tables(manager, meta):
    manifest = read_manifest(manager, meta)
    return dict(items=_items(manifest), base_sources=manifest["base_sources"], roles=ROLES,
                summary=manifest["summary"], data_version=meta.data_version)


def _item(manifest, table_id):
    if TABLE_ID.fullmatch(table_id):
        for item in _items(manifest):
            if item["table_id"] == table_id:
                return item
    raise KeyError("找不到当前项目的这份表格。")


def _archive(item):
    parent = Path("originals") if item["role"] == "inspection_append" else Path("supplemental/originals")
    return parent / item["source_file"]


def _verified_original(root, item):
    path = _local(root / _archive(item))
    data = _bytes(path)
    if sha256(data).hexdigest() != item.get("source_sha256"):
        raise project_management.ProjectConflict("表格原件校验不一致，无法确认与登记版本一致。")
    return data


def table_file(manager, meta, table_id):
    item = _item(read_manifest(manager, meta), table_id)
    return item, _verified_original(_root(manager, meta), item)


def _verified_snapshot(path, expected):
    data = _bytes(path)
    if sha256(data).hexdigest() != expected:
        raise project_management.ProjectConflict("实测底表或规范化表格校验不一致，无法重建项目。")
    return data


def _normalized(root, item):
    path = root / "supplemental/normalized" / (item["table_id"] + ".parquet")
    return pd.read_parquet(BytesIO(_verified_snapshot(path, item.get("normalized_sha256"))))


def local_cases_path(manager, meta):
    """Use only the derived file registered to this project version under the read lock."""
    manifest = read_manifest(manager, meta)
    pin = manifest.get("local_cases_sha256")
    if pin and manifest["summary"]["local_case_count"]:
        path = _root(manager, meta) / "tables/local_cases.parquet"
        if sha256(_bytes(path)).hexdigest() != pin:
            raise ValueError("本地案例摘要与当前项目版本不符。")
        return path


@dataclass
class _Addition:
    item: dict
    frame: pd.DataFrame
    source: Source
    issues: list


def _prepare(source, role=None, mapping=None, *, sheet_name=None, sheets=(), unit_hints=None,
             metadata_overrides=None, raw_frame=None):
    source = _source(source)
    overrides = dict(metadata_overrides or {})
    if role is not None and role not in ROLES:
        raise ValueError("表格类型无效。")
    if overrides.keys() - {"sheet_name", "unit_hints", "stake_unit", "as_of_year", "highway_grade",
                           "pavement_type", "structure_category"}:
        raise ValueError("表格导入不能修改项目参数。")
    if unit_hints:
        overrides["unit_hints"] = unit_hints
    if not isinstance(overrides.get("unit_hints", {}), dict) or any(
            v not in ("m", "km", "K+m") for v in overrides.get("unit_hints", {}).values()):
        raise ValueError("请核对桩号单位。")
    if any(not isinstance(v, (str, int)) for k, v in overrides.items() if k != "unit_hints"):
        raise ValueError("请核对工作表、年份和默认字段。")
    sheet_name = sheet_name or overrides.get("sheet_name")
    raw = None
    if sheets:
        if sheet_name:
            raise ValueError("合并时请逐表设置字段、年份和里程单位。")
        role = role or "inspection_append"
        if role != "inspection_append":
            raise ValueError("只有年度检测表支持一次合并多张工作表。")
    else:
        raw = read_table(source, sheet_name) if raw_frame is None else raw_frame
        role = role or detect_role(raw)
        sheet_name = raw.attrs["sheet_name"]
    table_id = "tbl_" + uuid4().hex[:16]
    archive_name = table_id + "_" + source.name
    item = dict(table_id=table_id, source_id=table_id, filename=source.name, source_file=archive_name,
                source_sha256=sha256(source.content).hexdigest(), role=role, active=True, sheet_name=sheet_name)
    if role == "inspection_append":
        frame, confirmed, issues = _normalize_inspections(source, archive_name, mapping, raw, sheets, overrides)
        item.update(sheets=confirmed, mapping=confirmed[0]["mapping"] if len(confirmed) == 1 else {},
                    years=sorted(frame.as_of_year.unique().tolist()))
    else:
        frame, resolved, hints = _normalize_table(archive_name, role, raw, mapping, overrides.get("unit_hints", {}),
                                                 overrides.get("stake_unit"))
        item.update(mapping=resolved, unit_hints=hints, sheets=[])
        if role == "distress_detail":
            # The normalized table has one row per nonempty quantity, including
            # measured zeroes. It is not a count of physical worksheet rows.
            item.update(source_data_rows=len(raw), rows_with_measurements=int(frame.source_row.nunique()))
        if role in _TABLE_YEARS or role == "traffic":
            year = _TABLE_YEARS.get(role, "traffic_year")
            item["years"] = sorted(frame[year].unique().tolist())
        elif role == "structure" and "effective_year" in frame and frame.effective_year.notna().all():
            item["years"] = sorted(frame.effective_year.astype(int).unique().tolist())
        issues = []
    frame.attrs.clear()
    item.update(row_count=len(frame))
    return _Addition(item, frame, source, issues)


def source_mappings(sources):
    # Identical worksheet names in different files can have different column mappings.
    lookup = {}
    for source in sources:
        if not source["active"]:
            continue
        for spec in source["sheets"] or [source]:
            lookup[source["source_file"], spec["sheet_name"]] = spec["mapping"]
    return lookup


def _history(panel, sources):
    lookup = source_mappings(sources)
    aliases = {}
    for filename, sheet in panel[["source_file", "source_sheet"]].drop_duplicates().itertuples(index=False, name=None):
        sheet = sheet if _present(sheet) else None
        key = (filename, sheet)
        aliases[key] = SheetMapping(sheet_name=f"source-{len(aliases)}", mapping=lookup.get(key, lookup.get((filename, None), {})))
    source_keys = [aliases[filename, sheet if _present(sheet) else None].sheet_name
                   for filename, sheet in zip(panel.source_file, panel.source_sheet, strict=True)]
    completed, audit = history_interpolation.interpolate(panel.assign(source_sheet=source_keys), sheets=aliases.values())
    onboarding._require_rows(completed, ["pci_standard_t"], "检测记录")
    return audit


def _metadata(meta, panel, units, interpolations):
    years = sorted(panel.as_of_year.unique().tolist())
    resolved = highway_grades.apply_highway_grades(units, meta.parameters.highway_grades)
    effective = project_parameters.pricing_geometry(resolved, meta.parameters.width_m)
    tier, missing = onboarding._tier(effective, years)
    updated = meta.model_copy(update=dict(data_version=uuid4().hex, years=years, unit_count=len(units),
        route_ids=sorted(panel.route_id.unique()), columns=list(resolved), input_coverage=onboarding.input_coverage(effective),
        estimated_area_count=int(effective.area_estimated.sum()), completeness_tier=tier, missing_fields=missing,
        history_coverage=onboarding.history_coverage(panel) | {"interpolation": history_interpolation.summary(interpolations)}))
    updated.parameter_version = project_parameters.version(updated, updated.parameters)
    return ProjectMetadata.model_validate(updated.model_dump())


def _summary(manifest, panel, events, root):
    from .unified_knowledge_store import jtg5310_coverage
    active = [item for item in manifest["tables"] if item["active"]]
    ambiguous = sum(e["code"].endswith("_ambiguous_boundary") for e in events)

    def available(field):
        return field in panel and bool(panel[field].notna().any())

    def matched(role):
        key = role + "_source_locator"
        return int(panel[key].notna().sum()) if key in panel else 0

    distress, history, environment = map(matched, (*_MULTI, "environment"))
    summary = SupplementalTablesSummary(table_count=len(manifest["tables"]),
        active_table_count=len(active), roles_present=sorted({t["role"] for t in active}),
        appended_source_count=sum(t["active"] and t["role"] == "inspection_append" for t in manifest["base_sources"]),
        traffic_matched_rows=matched("traffic"), structure_matched_rows=matched("structure"),
        distress_matched_rows=distress, maintenance_history_matched_rows=history, environment_matched_rows=environment,
        has_distress_detail=bool(distress), has_maintenance_history=bool(history), has_environment_data=bool(environment),
        local_case_count=int(panel["local_case_count"].sum()) if "local_case_count" in panel else 0,
        section_matched_rows=matched("section"), conflict_count=len(events) - ambiguous, ambiguous_count=ambiguous,
        has_heavy_traffic=available("heavy_vehicle_veh_per_day"), has_service_age=available("service_age_years"),
        has_asphalt_thickness=available("original_asphalt_thickness_mm")).model_dump()
    summary["jtg5310_coverage"] = jtg5310_coverage(root, {"unit_count": len(panel)}, {"summary": summary})
    return summary


def measured_section(row):
    # A supplementary maintenance organisation cannot replace an inspection's district.
    unit = None if row.get("management_unit_from_section") else row.get("management_unit")
    return unit or row.get("region_name")


def _inventory_panel(manager, meta, scope, cutoff, rows):
    fields = {"segment_id", "as_of_year", "source_file", "source_sheet", "heavy_vehicle_veh_per_day",
              "service_age_years", "original_asphalt_thickness_mm", *_EVIDENCE_YEAR.values(),
              "local_case_count", *(role + "_links" for role in _MULTI),
              *(role + "_source_locator" for role in (*_JOIN, *_MULTI))}
    filters = [("as_of_year", "<=", cutoff)]
    for key, column, op in (("year", "as_of_year", "="), ("segment_id", "segment_id", "="),
                            ("route", "route_id", "="), ("lane", "lane_code", "="),
                            ("direction", "direction_code", "="), ("start_m", "end_m", ">"), ("end_m", "start_m", "<")):
        if scope.get(key) is not None:
            if column not in meta.columns:
                return pd.DataFrame(columns=sorted(fields))
            filters.append((column, op, scope[key]))
    if scope.get("section") is not None:
        fields.update(("region_name", "management_unit", "management_unit_from_section"))
    frame = manager.units(meta.project_id, history=True, columns=sorted(fields.intersection(meta.columns)), filters=filters)
    if rows is not None:
        # Use precisely the observations retained by DomainAdapter, including any host-bound exclusions.
        keys = {(r["segment_id"], r.get("year", r.get("as_of_year"))) for r in rows}
        frame = frame.loc[[key in keys for key in zip(frame.segment_id, frame.as_of_year, strict=True)]]
    if scope.get("section") is not None:
        frame = frame.loc[[measured_section(r) == scope["section"] for r in records(frame)]]
    return frame


def inventory(manager, meta, scope, rows=None):
    """Count evidence at the selected survey grain, including eligible earlier-year traffic."""
    manifest = read_manifest(manager, meta)
    year = scope.get("year")
    cutoff = scope.get("as_of_year") or year or max(meta.years)
    if year is not None:
        cutoff = min(cutoff, year)
    panel = _inventory_panel(manager, meta, scope, cutoff, rows)
    if panel.empty:
        return [], SupplementalTablesSummary().model_dump()
    sheets = defaultdict(lambda: defaultdict(set))
    observed = panel[["source_file", "source_sheet", "as_of_year"]].drop_duplicates()
    for filename, sheet, survey in observed.itertuples(index=False, name=None):
        sheets[filename][sheet if _present(sheet) else None].add(survey)
    sources = []
    for source in manifest["base_sources"]:
        selected = sheets.get(source["source_file"])
        if not source["active"] or not selected:
            continue
        source = source | {"years": sorted(set().union(*selected.values()))}
        if source["sheets"]:
            source["sheets"] = [s | {"years": sorted(selected[s["sheet_name"]])}
                                for s in source["sheets"] if s["sheet_name"] in selected]
        sources.append(source)
    if "base_panel_sha256" not in manifest:
        return sources, manifest["summary"]

    keys = set(zip(panel.segment_id, panel.as_of_year, strict=True))
    root = _root(manager, meta)
    audit = _bytes(root / "supplemental/join_audit.jsonl")
    events = [e for e in map(json.loads, audit.splitlines()) if (e["segment_id"], e["as_of_year"]) in keys]
    scoped = year is not None or any(scope.get(k) is not None for k in SPATIAL)
    linked_years = defaultdict(set)
    for role in _MULTI:
        if (column := role + "_links") in panel:
            for value in panel[column].dropna().unique():
                for table_id, evidence_year, _, _ in json.loads(value):
                    linked_years[table_id].add(evidence_year)
    tables = []
    for item in manifest["tables"]:
        if item["role"] in _MULTI:
            used = linked_years.get(item["table_id"])
            if not used:
                continue
            item = item | {"years": sorted(used)}
        elif scoped:
            # The archived ID distinguishes two uploads with the same original filename.
            locator = item["role"] + "_source_locator"
            if locator not in panel:
                continue
            matched = panel[locator].str.startswith(item["table_id"] + "_", na=False)
            if not matched.any():
                continue
        if item.get("years"):
            years = [y for y in item["years"] if y <= cutoff]
            field = _EVIDENCE_YEAR.get(item["role"])
            if scoped and field in panel:
                # For an exact survey year retain only the evidence actually used, including carry-forward.
                used = set(panel.loc[matched, field].dropna())
                years = [y for y in years if y in used]
            if not years:
                continue
            item = item | {"years": years}
        tables.append(item)
    summary = _summary(dict(base_sources=sources, tables=tables), panel, events, root)
    summary["roles_present"] = sorted(role for role in (*_JOIN, *_MULTI) if summary["jtg5310_coverage"][role])
    if not tables and not summary["appended_source_count"]:
        # A future-only upload must not be discoverable from the earlier inventory.
        summary["jtg5310_coverage"] = {}
    return sources + [t for t in tables if t["active"]], summary


_PUBLISH_LOCK = RLock()


@contextmanager
def publish_lock():
    """A read must see either side of the multi-file replacement, including rollback.

    When both locks are needed the workbench takes its host lock first. Never call the
    host or a progress callback while holding this process-local publication lock.
    """
    with _PUBLISH_LOCK:
        yield


def _check_current(manager, meta):
    current = manager.get_project(meta.project_id)
    if (current.data_version, current.parameter_version, current.management_version) != (
            meta.data_version, meta.parameter_version, meta.management_version):
        raise project_management.ProjectConflict("项目数据、参数或名称已变化，请刷新后重新核对。")
    return current


def _publish(root, pending, files):
    """Replace prepared files on one volume. Keep old inodes until metadata commits."""
    backups = {}
    for rel in files:
        path = _local(root / rel)
        if not path.is_relative_to(root) or path.exists() and not path.is_file():
            raise ValueError("项目文件位置无效。")
    try:
        for i, rel in enumerate(files):
            path = root / rel
            path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
            _local(path)
            backup = None
            if path.exists():
                backup = pending / f"old_{i}"
                os.link(path, backup, follow_symlinks=False)
            backups[path] = backup
            os.replace(pending / rel, path)
    except BaseException:
        for path, backup in reversed(backups.items()):
            if backup is None:
                path.unlink(missing_ok=True)
            elif not path.exists() or not path.samefile(backup):
                # If the swap failed before changing this inode, retrying the same failed
                # destination could prevent rollback of the files already published.
                os.replace(backup, path)
        raise


def _json(data):
    return json.dumps(data, ensure_ascii=False, allow_nan=False, separators=(",", ":"))


def rebuild_project_panel(manager, meta, *, addition=None, additions=(), toggle=None, preview=False, publish_guard=nullcontext,
                          staging_token=None, initial_import=False):
    """Rebuild from measurements, never from a previously enriched panel."""
    root = _root(manager, meta)
    with publish_lock():
        manifest = read_manifest(manager, meta)
    batch = tuple(additions)
    if batch and (addition or toggle):
        raise ValueError("请分别提交批量登记与单表变更。")
    incoming = (addition,) if addition else batch
    prepared = {a.item["table_id"]: a.frame for a in incoming}
    item = None
    if toggle:
        table_id, active = toggle
        item = _item(manifest, table_id)
        if active:
            _verified_original(root, item)
        if item["active"] == active:
            with publish_guard(), publish_lock():
                current = _check_current(manager, meta)
            return dict(unchanged=True, item=item, role=item["role"], manifest=manifest, summary=manifest["summary"],
                        data_version=current.data_version, project=current.model_dump(mode="json"),
                        row_count=item["row_count"], matched_rows=item.get("matched_rows", item["row_count"] if active else 0),
                        panel_rows=current.history_coverage.get("observations", current.unit_count))
    sub = root / "supplemental"
    first = not (sub / "manifest.json").exists()
    panel_path = _local(root / "panel.parquet")
    units_path = _local(root / "units.parquet")
    if first:
        base_units = _bytes(units_path)
        base_data = _bytes(panel_path) if panel_path.exists() else base_units
    else:
        base_data = _verified_snapshot(sub / "base_panel.parquet", manifest.get("base_panel_sha256"))
        base_units = _verified_snapshot(sub / "base_units.parquet", manifest.get("base_units_sha256"))
    initial_data = None
    changed_base = False
    for entry in incoming:
        item = entry.item
        if item["role"] == "inspection_append":
            manifest["base_sources"].append(item)
            changed_base = True
        else:
            if any(all(t.get(k) == item.get(k) for k in ("source_sha256", "role", "mapping", "sheet_name", "unit_hints"))
                   for t in manifest["tables"]):
                raise project_management.ProjectConflict("相同表格及对应关系已登记，请在列表中查看。")
            manifest["tables"].append(item)
    if toggle:
        changed_base = item["role"] == "inspection_append"
        item["active"] = active
    if changed_base:
        # Recreate the union in registration order. Filtering rows out of a concatenated frame would
        # leave withdrawn columns (and their coerced dtypes) in the supposedly measured snapshot.
        if "initial_panel_sha256" not in manifest:
            initial_data = base_data
            manifest["initial_panel_sha256"] = sha256(initial_data).hexdigest()
        else:
            base_data = _verified_snapshot(sub / "initial_panel.parquet", manifest["initial_panel_sha256"])
    base = pd.read_parquet(BytesIO(base_data))
    if changed_base:
        parts = [base]
        locations = _seed_locations(base)
        for source in manifest["base_sources"][1:]:
            if source["active"]:
                frame = prepared[source["table_id"]] if source["table_id"] in prepared else _normalized(root, source)
                _bind_append_ids(frame, source, locations)
                parts.append(frame)
        if len(parts) > 1:
            base = pd.concat(parts, ignore_index=True)
    onboarding._check_identity(base)
    if meta.overrides.get("seed_data_version"):
        from .unified_project import enrich_seed_panel
        base = enrich_seed_panel(base)
    grouped = defaultdict(list)
    for table in manifest["tables"]:
        if table["active"]:
            frame = prepared[table["table_id"]] if table["table_id"] in prepared else _normalized(root, table)
            grouped[table["role"]].extend(records(frame.assign(table_id=table["table_id"])))
    annotated = highway_grades.restore_sources(base, highway_grades.legacy_sources(root, meta))
    panel, events, matched = _join(annotated, grouped)
    from .unified_knowledge_store import ConflictLedger, local_case_frame
    ledger = ConflictLedger.from_events(root, events)
    cases = None
    if any(t["role"] == "maintenance_history" for t in manifest["tables"]):
        cases = local_case_frame(panel, grouped.get("maintenance_history", ()))
        if not cases.empty:
            # A case becomes observable on the actual after-survey, never on the treatment row.
            counts = Counter(zip(cases.segment_id, cases.after_eval_year, strict=True))
            panel["local_case_count"] = [counts[k] for k in zip(panel.segment_id, panel.as_of_year, strict=True)]
    # V5 interpolates the published panel. A dated pavement change can break endpoint alignment.
    interpolations = _history(panel, manifest["base_sources"])
    units = panel.loc[panel.as_of_year.eq(panel.as_of_year.max())].reset_index(drop=True)
    if batch and changed_base and meta.import_purpose == "portfolio":
        effective = project_parameters.pricing_geometry(units, meta.parameters.width_m)
        onboarding._require_rows(effective, ["start_m", "end_m", "pavement_type"], "最新年度项目库")
    for table in manifest["tables"]:
        table["matched_rows"] = matched[table["table_id"]]
    summary = _summary(manifest, panel, events, root)
    result = dict(item=item, summary=summary, panel_rows=len(panel),
                  audit_counts=dict(Counter(e["code"] for e in events)), audit_preview=events[:10])
    if batch:
        result["table_results"] = [
            dict(table_id=t["table_id"], filename=t["filename"], sheet_name=t["sheet_name"], role=t["role"],
                 row_count=t["row_count"], matched_rows=t.get("matched_rows", t["row_count"]), panel_rows=len(panel),
                 **{k: t[k] for k in ("source_data_rows", "rows_with_measurements") if k in t})
            for t in (a.item for a in batch)]
        item = result["item"] = None
    if item:
        result.update(role=item["role"], row_count=item["row_count"],
                      matched_rows=item.get("matched_rows", item["row_count"] if item["active"] else 0))
    if preview:
        return result
    initial = (meta.model_copy(update={"parameters": highway_grades.import_parameters(meta.parameters, panel)})
               if initial_import else meta)
    updated = _metadata(initial, panel, units, interpolations)
    _, revision = project_parameters._snapshot(root, meta)
    manifest.update(summary=summary, data_version=updated.data_version)
    with TemporaryDirectory(dir=root) as tmp:
        pending = Path(tmp)
        files = []

        def write(rel, data, *, readonly=False):
            path = pending / rel
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(data)
            if readonly:
                path.chmod(0o444)
            files.append(rel)

        if initial_data is not None:
            write("supplemental/initial_panel.parquet", initial_data, readonly=True)
        if first or changed_base:
            if changed_base:
                if len(parts) > 1:
                    base_data = base.to_parquet(index=False)
                base_units = base.loc[base.as_of_year.eq(base.as_of_year.max())].to_parquet(index=False)
            manifest.update(base_panel_sha256=sha256(base_data).hexdigest(), base_units_sha256=sha256(base_units).hexdigest())
            write("supplemental/base_panel.parquet", base_data, readonly=True)
            write("supplemental/base_units.parquet", base_units, readonly=True)
        for entry in incoming:
            item = entry.item
            normalized = entry.frame.to_parquet(index=False)
            item["normalized_sha256"] = sha256(normalized).hexdigest()
            write(_archive(item), entry.source.content, readonly=True)
            write("supplemental/normalized/" + item["table_id"] + ".parquet", normalized, readonly=True)
        issues = [issue for entry in incoming for issue in entry.issues]
        if issues:
            current = _local(root / "import_issues.jsonl")
            existing = _bytes(current) if current.exists() else b""
            write("import_issues.jsonl", existing + "".join(_json(i) + "\n" for i in issues).encode())
            counts = Counter(i["reason"] == "missing_marker" for i in issues)
            for key, n in (("count", counts[False]), ("missing_markers", counts[True])):
                updated.import_issues[key] = updated.import_issues.get(key, 0) + n
        # An older immutable seed may lack the quality/structure projection of the live panel.
        projected = grouped or meta.overrides.get("seed_data_version")
        write("panel.parquet", panel.to_parquet(index=False) if projected else base_data)
        write("units.parquet", units.to_parquet(index=False) if projected else base_units)
        write("interpolations.parquet", interpolations.to_parquet(index=False))
        write("tables/conflicts.jsonl", ledger.to_bytes())
        if cases is not None:
            local = cases.to_parquet(index=False)
            manifest["local_cases_sha256"] = sha256(local).hexdigest()
            write("tables/local_cases.parquet", local)
        write("supplemental/join_audit.jsonl", "".join(_json(e) + "\n" for e in events).encode())
        write("supplemental/manifest.json", _json(manifest).encode())
        # Without this sidecar V5 derives management_version from data_version, even after a data-only edit.
        identity = project_management.Identity(project_id=meta.project_id, data_version=updated.data_version,
                                              display_name=meta.display_name, management_version=meta.management_version)
        write("management.json", identity.model_dump_json(indent=2).encode())
        write("metadata.json", updated.model_dump_json(indent=2).encode())
        with publish_guard(), publish_lock():
            _check_current(manager, meta)
            staged = _staging(manager, meta, staging_token) if staging_token else None
            if staged:
                if not staged.is_dir():
                    raise KeyError("暂存文件不存在或已导入。")
                staged.rename(pending / "consumed")
            try:
                _publish(root, pending, files)
            except BaseException:
                if staged:
                    (pending / "consumed").rename(staged)
                raise
    # V5 stores the import hash in metadata.json. Its live parameter editor also binds the saved revision.
    result.update(project=updated.model_dump(mode="json"), data_version=updated.data_version)
    result["project"]["parameter_version"] = project_parameters.version(updated, updated.parameters, revision)
    return result


def preview_join(manager, meta, source, role=None, mapping=None, **options):
    addition = _prepare(source, role, mapping, **options)
    return rebuild_project_panel(manager, meta, addition=addition, preview=True)


def commit_table(manager, meta, source, role=None, mapping=None, *, publish_guard=nullcontext, staging_token=None, **options):
    addition = _prepare(source, role, mapping, **options)
    return rebuild_project_panel(manager, meta, addition=addition, publish_guard=publish_guard, staging_token=staging_token)


def set_table_active(manager, meta, table_id, active, *, publish_guard=nullcontext):
    if type(active) is not bool:
        raise ValueError("请选择有效的表格启用状态。")
    return rebuild_project_panel(manager, meta, toggle=(table_id, active), publish_guard=publish_guard)
