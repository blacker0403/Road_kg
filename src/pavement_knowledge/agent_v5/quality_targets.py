"""Audited grading denominators and editable, project-local planning thresholds."""
from functools import lru_cache
from hashlib import sha256

import numpy as np
import pandas as pd

from pavement_knowledge.knowledge_v4_1 import load_config

from . import ROOT

# Byte-for-byte anchors (LF normalized). A changed source cannot silently relabel a scenario.
ANCHORS = {
    "JTG 5210-2018 公路技术状况评定标准.md": [
        (189, 205, "8e4219d6df52ff7e284392b7c82a2e1578c255d397a00521222ce1c2ecfefab3"),
        (540, 560, "11248b179d2fc0951225598eec647723e1e6d9cb123389df55ff73bae9ee3676"),
        (1220, 1220, "4dc91a2f81bc56646ea3cb2e75ee550383841262b15c868b93d240ec22dc4bbf")],
    "JTG 5110-2023 公路养护技术标准.md": [
        (357, 364, "a57239418e16b785fc5e2413d1dbb81353cd9b76e25ff113c8ec9c001d029ae1"),
        (715, 715, "117f415269570e950dcd689226bc5121c46b6bf7963a91b7ed07ef06bef97a90")],
    "JTG_T 5310-2026 公路养护决策技术规范.md": [
        (420, 449, "45012f063ce2e7f5f9effa498e39d6dda6d3157d24f8cf72a55b5cfd4ab00482"),
        (524, 543, "0c013f33775f18fad034aa3006a5cff9ecbe98c71de0f6b403072d30270580ba"),
        (614, 632, "d297dafbb5ed6871471254fccd363f6eca4b6576c7c4b460cc9976fe6f11449a")],
}
# JTG 5110 §3.5.2 specifies excellent rates for expressways and excellent+good for the rest.
TARGETS = {
    "高速公路": dict(grades=["expressway"], cutoff=90, PQI=88, MQI=90),
    "一、二级公路": dict(grades=["class_1", "class_2"], cutoff=80, PQI=80, MQI=85),
    "三、四级公路": dict(grades=["class_3", "class_4"], cutoff=80, PQI=75, MQI=80),
}
GROUP = {grade: name for name, spec in TARGETS.items() for grade in spec["grades"]}
# 5110 §5.2.2 recommends an interval. Its midpoint is a scenario choice, not a mandated point.
REPAIR = dict(pci=75., rqi=75., rdi=75.)

# He et al. (2025), tables 4–6, g CO2e/m², production + transport + construction.
# Only exact method matches. Proprietary overlays are not generic ultra-thin wearing courses.
CARBON_SOURCE = "何璐等（2025）表4–6，城市沥青路面，DOI 10.16799/j.cnki.csdqyfh.240277"
EMISSIONS = {"TRT_MICRO_SURFACING": [1215.006, 19.010, 512.105],
             "TRT_HOT_IN_PLACE_RECYCLING": [1749.210, 34.061, 324.506]}
PUBLISHED_CARBON = {key: round(sum(values)/1000, 6) for key, values in EMISSIONS.items()}


@lru_cache(maxsize=1)
def standards():
    refs = []
    for name, anchors in ANCHORS.items():
        path = ROOT / "data/standard" / name
        lines = path.read_text().splitlines()
        for a, b, expected in anchors:
            if sha256("\n".join(lines[a-1:b]).encode()).hexdigest() != expected:
                raise ValueError(f"规范原文校验未通过，请复核 {name} 第 {a}–{b} 行。")
            refs.append(f"{name}#L{a}-L{b}")
    return refs


def matrix_rows():
    for block in load_config()["matrix"]:
        surface, grades = block["pavement_type"], block["grades"]
        for i, row in enumerate(block["rows"], 1):
            yield dict(key=f"{surface}.{grades[0]}.{i}", pavement_type=surface, grades=grades, row=row)


def defaults():
    return dict(targets=TARGETS, repair=REPAIR, matrix=list(matrix_rows()), references=standards(),
                carbon=PUBLISHED_CARBON, carbon_source=CARBON_SOURCE)


def thresholds(policy):
    """Allow only numeric edits to existing matrix cells, preserving source scopes and operators."""
    out, known = {}, set()
    for spec in matrix_rows():
        key, base = spec["key"], spec["row"]
        known.add(key)
        patch = policy.preventive.get(key, {})
        if patch.keys() - base.keys():
            raise ValueError("预防养护阈值只能调整原表已有指标。")
        for name, value in patch.items():
            if name == "skid_lt":
                valid = not isinstance(value, list)
            else:
                valid = (isinstance(value, list) and len(value) == len(base[name])
                         and (len(value) == 1 or value[0] < value[1]))
            if not valid:
                raise ValueError("请保留原阈值的比较方式，区间下限必须小于上限。")
        for grade in spec["grades"]:
            out.setdefault((spec["pavement_type"], grade), []).append(base | patch)
    if policy.preventive.keys() - known:
        raise ValueError("未识别的路面类型或预防养护分组。")
    return out


def target(group, policy):
    standard = TARGETS.get(group, {})
    cutoff = policy.cutoff if policy.cutoff is not None else standard.get("cutoff", 80)
    # A user changing score alone gets an explicit scenario. Never attach an
    # excellent-rate target to a different pass line as a standards requirement.
    goal = policy.target_percent
    if goal is None and cutoff == standard.get("cutoff"):
        goal = standard[policy.metric]
    return dict(group=group, cutoff=cutoff, target_percent=goal, standard_cutoff=standard.get("cutoff"),
                standard_target=standard.get(policy.metric))


def numeric(frame, name):
    if name not in frame:
        return np.full(len(frame), np.nan)
    return pd.to_numeric(frame[name], errors="coerce").to_numpy(dtype=float, na_value=np.nan)


def lengths(frame):
    actual = numeric(frame, "segment_length_m")
    span = numeric(frame, "end_m") - numeric(frame, "start_m")
    length = np.where(actual > 0, actual, span)
    return np.where(np.isfinite(length) & (length > 0), length, 0.)


def rate(scores, length, cutoff):
    valid = np.isfinite(scores) & (length > 0)
    measured = float(length[valid].sum())
    passed = float(length[valid & (scores >= cutoff)].sum())
    total = float(length.sum())
    return dict(evaluated_m=measured, passed_m=passed, total_m=total,
                evaluated_units=int(valid.sum()), units=len(scores),
                share=passed/measured if measured else None,
                coverage_percent=100*measured/total if total else None,
                percent=100*passed/measured if measured else None)


def observed_rates(frame, *, mqi_same_unit=False):
    """The numerator and denominator use the same set of direction/lane assessment units."""
    standards()
    length = lengths(frame)
    out = {}
    for metric in ("PQI", "MQI"):
        values = numeric(frame, metric.lower() + "_t")
        if metric == "MQI" and not mqi_same_unit:
            out[metric] = dict(confirmed=False, supplied=int(np.isfinite(values).sum()))
            continue
        out[metric] = dict(confirmed=True, good=rate(values, length, 80), excellent=rate(values, length, 90))
    return out
