"""Minimise the on-premise prompt. The decision model never needs a project worksheet or its cells."""
from __future__ import annotations

import re

from ..orchestration_v5_4.privacy import screen


_CODE = re.compile(r"((?:项目|合同|任务|标段|工单)(?:编号|编码|号|代码)\s*(?:[:：]|改为|为|是)?\s*)[A-Z0-9][A-Z0-9_./-]*", re.I)
_STATION = re.compile(r"[KkＫｋ]\s*\d{1,9}(?:\s*\+\s*\d{1,4})?(?:\.\d+)?")
_LOCATION = re.compile(r"((?:起点|终点|起桩|终桩|桩号|桩位|起始桩|结束桩|原表行号|行号|资料号)(?:位置|编号|为|是)?[\s:：=]*)"
                       r"[A-Za-z0-9０-９][A-Za-z0-9０-９_./+-]*")
_SPAN = re.compile(r"(?<![\d.])\d{3,9}(?:\.\d+)?\s*(?:至|到|~|—|-)\s*\d{3,9}(?:\.\d+)?(?!\d|年)")
_ROAD = re.compile(r"(?<![A-Za-z0-9])[GS]\d{1,6}(?!\d)",re.I)


def aliases_for(meta, rows, attachments, requests):
    named = {v: "当前项目" for v in (meta.project_id, meta.display_name, meta.source_file) if v}
    for item in meta.history_coverage.get("source_union",{}).get("sources",()):
        for value in (item.get("filename"),item.get("sheet_name"),item.get("identity")):
            if value:
                named[value] = "检测来源"
    if meta.overrides.get("sheet_name"):
        named[meta.overrides["sheet_name"]] = "检测工作表"
    prompt = "\n".join(requests).casefold()
    for attr, prefix in (("路线","线路"),("管理段","区段"),("地区","片区"),("行号","记录"),("原行号","原记录"),("路段名称","路段"),("二级单位","管养机构"),("资料号","资料")):
        values = {str(r[attr]).strip() for r in rows if r.get(attr)}
        selected = sorted(v for v in values if len(v)>=2 and not v.isdecimal() and v.casefold() in prompt)
        named.update({v:f"{prefix}{i}" for i,v in enumerate(selected,1)})
    named.update({m["filename"]:"项目随件" for m in attachments if m["filename"]})
    return named


def project_text(text,aliases):
    """Resolve identifiers locally. The model only needs the semantics of an interval."""
    clean=screen(text,aliases).text
    clean=_CODE.sub(r"\1内部编号",clean)
    clean=_STATION.sub("桩位",clean)
    clean=_SPAN.sub("所选区间",clean)
    clean=_LOCATION.sub(r"\1内部位置",clean)
    return _ROAD.sub("本线路",clean)


# Only declared summaries pass this boundary. In particular a one-row mean, min or max is
# a measurement, and a pair of segment extrema with their row indices may be reversible.
_COUNTS = {"matched","returned","groups","screened","cohorts","relative_low","discordant",
           "comparisons","reversals","sites","missing_rows","computed_count","feasible_count",
           "unmatched_count","verified","editions","excerpts","row_count","pending_items"}
_FLAGS = {"完成子任务","source_conflict","scope_conflict","structure_check","traffic_check",
          "available_unconfirmed","pending_amendments",
          "budget_check","skid_check","needs_review","mixed_effect_units","selected_feasible"}
_METRICS = {"PCI","PQI","RQI","RDI","PBI","SRI","PSSI","PWI","MQI"}


def project_evidence(evidence):
    output = {}
    for title,data in evidence.items():
        item = {k:v for k,v in data.items() if (k in _COUNTS and type(v) is int and v>=0)
                or (k in _FLAGS and type(v) is bool)}
        if "valid" in data:
            item["valid"]={k:v for k,v in data["valid"].items()
                           if k in _METRICS and type(v) is int and v>=0}
        if data.get("trend"):
            item["可对照跨期变化"]=True
        if data.get("status") in {"feasible","infeasible","unresolved"}:
            item["status"]=data["status"]
        output[title]=item
    return output
