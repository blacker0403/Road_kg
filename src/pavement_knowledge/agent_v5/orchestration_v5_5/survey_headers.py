"""Read grouped annual survey headings without treating weights or grades as scores."""
from __future__ import annotations

from collections import defaultdict
from itertools import chain, islice
from unicodedata import normalize

import pandas as pd

from .. import data_onboarding as onboarding

from .tabular import SCORES

LAYOUT = "survey_header_v1"
_GROUP = "PQI分项指标"
_SCORES = set(SCORES) - {"MQI","PQI"}
_WEIGHTS = {"规范PCI破损计算权重", "修补后PCI破损计算权重"}
_BASIS = {"规范PCI计算":"规范", "修补后PCI计算":"修补后"}
_VALUES = {("规范","DR(%)"):"DR", ("规范","规范PCI"):"标准PCI", ("规范","评定等级"):"PCI等级",
           ("修补后","DR(%)"):"DR（修补）", ("修补后","修补后PCI"):"修补后PCI",
           ("修补后","评定等级"):"修补后PCI等级"}


def _text(value):
    return normalize("NFKC", value).strip() if isinstance(value,str) else ""


def _directional(top, sub):
    columns = list(top)
    pair = [i for i,name in enumerate(top) if name=="MQI"]
    if len(pair)!=2 or pair[1]!=pair[0]+1:
        return
    for i,name in enumerate(top):
        if name==_GROUP:
            if sub[i] not in _SCORES:
                return
            columns[i]=sub[i]
        elif sub[i]!=name:
            return
    columns[pair[1]]="MQI等级"
    if "PCI" in columns:
        return dict(kind="directional", rows=2, columns=columns, distress=[])


def _damage(top, lines):
    # Positive identification requires repeated location/year labels, both
    # calculation bases and their weights. Never guess from a worksheet name.
    stack = [top]
    weights = set()
    for row in lines:
        if len(row)!=len(top):
            return
        cells = [_text(c) for c in row]
        if any(c.startswith("=") for c in cells):
            return
        if cells[top.index("起点桩号")] in _WEIGHTS or cells[top.index("终点桩号")] in _WEIGHTS:
            if cells[top.index("起点桩号")] != cells[top.index("终点桩号")]:
                return
        for i,name in enumerate(top):
            if name in ("路线编码","评定年份","路线方向","车道","长度(m)") and cells[i]!=name:
                return
            if name in ("起点桩号","终点桩号") and cells[i]!=name:
                if cells[i] not in _WEIGHTS:
                    return
                weights.add(cells[i])
        stack.append(cells)
        if weights==_WEIGHTS and {"规范PCI","修补后PCI","评定等级","DR(%)"} <= set(cells):
            break
    else:
        return
    columns, distress, bases = [], [], set()
    for i,name in enumerate(top):
        parts = [r[i] for r in stack]
        if name in ("破损率","路面损坏状况指数"):
            choices = {_BASIS[v] for v in parts if v in _BASIS}
            if len(choices)!=1:
                return
            key = (choices.pop(),parts[-1])
            if key not in _VALUES or key in bases or (name=="破损率")!=(key[1]=="DR(%)"):
                return
            bases.add(key)
            columns.append(_VALUES[key])
        elif name in ("起点桩号","终点桩号") or all(v==name for v in parts):
            columns.append(name)
        else:
            # Describe the original subcolumn. Numeric header weights are
            # metadata, never measurements and never a new scoring rule.
            if name not in ("裂缝类","松散类","变形类","其它类","其他类") and not name.endswith(("(m2)","(m)")):
                return
            if name.startswith(("长度","面积","起点","终点")):
                return
            parts = list(dict.fromkeys(v for v in parts if v and v not in ("-","—") and
                                      not v.replace(".","",1).isdigit()))
            if not parts or parts[0]!=name:
                return
            column = " / ".join(parts)
            columns.append(column)
            distress.append(column)
    if bases==set(_VALUES):
        return dict(kind="damage", rows=len(stack), columns=columns, distress=distress)


def prepare_rows(stream):
    """Return the original iterator for unrecognized formats, including true duplicates."""
    first=next(stream,())
    top=[_text(v) for v in first]
    if not {"路线编码","评定年份","起点桩号","终点桩号"} <= set(top) or not all(top):
        return None,chain((first,),stream)
    layout=None
    if _GROUP in top and top.count("MQI")==2:
        extra=list(islice(stream,1))
        if extra and len(extra[0])==len(top):
            layout=_directional(top,[_text(v) for v in extra[0]])
    elif "路面损坏状况指数" in top and top.count("破损率")==2:
        extra=list(islice(stream,7))
        layout=_damage(top,extra)
    else:
        return None,chain((first,),stream)
    if not layout:
        return None,chain((first,),extra,stream)
    return layout,chain((layout["columns"],),extra[layout["rows"]-1:],stream)


def apply_layout(frame, layout):
    if not layout:
        return frame
    if len(frame.columns)!=len(layout["columns"]):
        raise ValueError("原表和分层表头的列数不一致。")
    data=frame.iloc[layout["rows"]-1:].reset_index(drop=True)
    data.columns=layout["columns"]
    if layout["kind"]=="directional":
        entries=data["MQI等级"].dropna().astype(str).str.strip()
        if not entries.isin({"","优","良","中","次","差","-","—","未检测","未提供"}).all():
            raise ValueError("MQI 同名列无法确认为分值和等级。")
        values=data["MQI"].dropna()
        values=values[~values.isin({"","-","—","未检测","未提供"})]
        if not pd.to_numeric(values, errors="coerce").between(0,100).all():
            raise ValueError("MQI 分值列无法核准。")
    return data


def normalize_survey(frame, mapping, overrides, sheet, path, formulas):
    """Share a location check only across identical nontraffic cells in a directional register."""
    # A missing-value marker has a distinct meaning in the original. The shared
    # numerical importer only needs to know that it is not a score.
    numeric = frame
    for col,field in mapping.items():
        if field.partition("@")[0] != "pci_standard_t":
            continue
        missing = frame[col].astype("string").str.strip().isin({"缺测","--","短横线","空白","未测","不可用"})
        if missing.any():
            if numeric is frame:
                numeric = frame.copy(deep=False)
            numeric[col] = frame[col].mask(missing)
    layout=overrides.get(LAYOUT,{})
    traffic=[k for k,v in mapping.items() if v=="natural_traffic_veh_per_day"]
    if layout.get("kind")!="directional" or not traffic or "segment_id" in mapping.values() or formulas:
        return onboarding._normalize(numeric,mapping,overrides.copy(),sheet,path)[0], set()
    # The source check includes columns excluded from the analysis. Different
    # scores at one key still fail the ordinary unique-observation check.
    groups=defaultdict(list)
    for i,key in enumerate(frame.drop(columns=traffic).itertuples(index=False,name=None)):
        groups[tuple(None if pd.isna(v) else v for v in key)].append(i)
    groups=list(groups.values())
    representatives=numeric.iloc[[indices[0] for indices in groups]].reset_index(drop=True)
    normalized=onboarding._normalize(representatives,mapping,overrides.copy(),sheet,path)[0]
    if len(groups)==len(frame):
        return normalized,set()
    parents=[groups[i-2] for i in normalized["source_row"]]
    normalized=normalized.loc[normalized.index.repeat([len(g) for g in parents])].copy()
    normalized["source_row"]=[i+2 for g in parents for i in g]
    return normalized.sort_values("source_row"),{i+2 for g in parents if len(g)>1 for i in g}


def damage_details(record, original, overrides):
    layout=overrides.get(LAYOUT)
    if not layout or not layout["distress"]:
        return
    damage, patches = [], []
    for name in layout["distress"]:
        if name in overrides["sheet_mapping_v1"]:
            continue
        value=original.get(name)
        if value is None or not str(value).strip():
            continue
        bucket=patches if "修补" in name else damage
        bucket.append(f"{name}={value}")
    if damage:
        record["病害原列"]="、".join(damage)
    if patches:
        record["修补痕迹原列"]="、".join(patches)
