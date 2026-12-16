"""Audited grading denominators and editable, project-local planning thresholds."""
from functools import lru_cache
from hashlib import sha256
from xml.etree import ElementTree

import numpy as np
import pandas as pd

from pavement_knowledge.knowledge_v4_1 import load_config

from . import ROOT

# Byte-for-byte anchors (LF normalized). A changed source cannot silently relabel a scenario.
PREVENTIVE = "JTG_T 5142-01-2021 公路沥青路面预防养护技术规范.md"
ANCHORS = {
    PREVENTIVE: [
        (702, 702, "f0a75b5106c5802a12e6aa85916084bb256e71f553d1420334c4f0ea9d6ee2fb"),
        (2068, 2110, "393b38271e2f2fca345a0f5d2803df60012a2c4acc489cbc48c7e6a3b753b88f"),
        (2114, 2221, "bd8be58b6a9f4e126262e18e29122aae61fb061d56e68572ce69a796d71fda61"),
        (482, 494, "dc5ae070e477587191486d236b0c776cad82eda115c5cbf8ce4fabd7316aea34"),
        (373, 476, "3f7640851fe8add787186689ed8fb85ad114e93d2a6bc2ac1e0acb9fbea1caa5"),
        (498, 665, "37e81d3f1275905c79e5e0a37350ca2af70c950f34b0c95daf53576f0f955273"),
        (1335, 1337, "58113140fd7171b524e4bef71fbebaaef8b66dbfb89d0f8412b6211a5107a252"),
        (1706, 1706, "96091c20a1cdb231971fcc194f9ace1c36983f44f8e6a3a0c8961c4a1616a306")],
    "JTG 5421-2018 公路沥青路面养护设计规范.md": [
        (540, 544, "98c2ea00e8eb8ec53d493bafef2e5f9ee7df2edba1965657937defafbf3f841a"),
        (226, 239, "66eb5fa173933c6a142fc2c2a51df0884b4146eea4adaf3ae5459e02459c0790"),
        (240, 254, "69ebbe2797b0311132860984af0fbe0bbc39b54b32497cb9493f25bdfa92215b"),
        (550, 611, "27b1048eae58f8a2dfc1bc828819a7a872cf97a6bc7c0cafda6c03df4d6ee37e"),
        (1362, 1362, "1552d56d5c0cb87e9ebfe07fdcab7a0a83e6b00044cd8a8f72cd1f490d47c2d5"),
        (1869, 1869, "ab2ba28ba92f3680a35f4308b84aec457af3769f441160f420791c2c4acc7cd5"),
        (1266, 1312, "8cbbdd794de24c25aabb399499a11782b810289ade7c80c266fba486513666d7")],
    "JTG 5210-2018 公路技术状况评定标准.md": [
        (626, 626, "39452ea981a16e82488435ee72c144c74ffad18fc117d4f87dad20f6cc3c721b"),
        (592, 617, "5392b08a8634df59000f7330792e13aabc35b4c306e679a4e8379be30b6cda26"),
        (409, 411, "dfa2e89b8fe912efb3249e0ff27a1c94d63235bc871a743f6bc6bc6c4a9c71c6"),
        (532, 532, "09de46122f44bd44b1b8b2b0b11d24798156c523c91efb26f815323ac479a852"),
        (189, 205, "8e4219d6df52ff7e284392b7c82a2e1578c255d397a00521222ce1c2ecfefab3"),
        (540, 560, "11248b179d2fc0951225598eec647723e1e6d9cb123389df55ff73bae9ee3676"),
        (1220, 1220, "4dc91a2f81bc56646ea3cb2e75ee550383841262b15c868b93d240ec22dc4bbf")],
    "JTG 5110-2023 公路养护技术标准.md": [
        (357, 364, "a57239418e16b785fc5e2413d1dbb81353cd9b76e25ff113c8ec9c001d029ae1"),
        (689, 699, "f39cb4103ef03cae7c866ed0e28a6fec2fbf9a4b6a5e7ea28348d5d644fa177c"),
        (733, 739, "2af30025b7cb550fdd94faac0e3d22f940ce7f8634bb1efa327a5d536c130b28"),
        (715, 727, "151e6df79d5bb84820410a3c3aaf97ee7d8a97a02c9ec8cc7e40c810404edacc")],
    "JTG_T 5310-2026 公路养护决策技术规范.md": [
        (460, 466, "d0dbe014b41ebb49ff61a77f7c84f258bb8998cdf5b0e1b8a063194028f5a6a5"),
        (174, 190, "f8b6735ea206593653924640b101fbac1471199a9981dee6cebda3ed76ef4308"),
        (782, 872, "a67bbca7514d9ab73e73ec493cfddc0a883dad4167f464fd8dab43f679a37cd3"),
        (351, 369, "e7cd4a5f34e57a3dc61ae60abef38f4273c3e256b3524c0e066812be97db078e"),
        (396, 414, "43d25331a3c6522a49594c4c59e33d4f6edd5132e52fb23cf393e94c68858527"),
        (470, 486, "9f45a46ffb360d2c7c19b4c1bd82401fc40970e681a9ab411cf55f22ac5f9520"),
        (698, 712, "e9340eeea19a3c9980b5105dddda70b6c11007105903514e15ec0b4915f4f36e"),
        (724, 741, "a0b0d9c37639c85686eaf1e771e5fd6fdbb490284bb04b91f203f67a3ade7846"),
        (763, 772, "053734ad9d73aa683cecc24a3600ea304f72741345ea40419816b3f0e93265e8"),
        (420, 449, "45012f063ce2e7f5f9effa498e39d6dda6d3157d24f8cf72a55b5cfd4ab00482"),
        (488, 522, "5d1aca637ebb8d5e9449654fef1f8a64a2a9e66770b7a18cd3fdab3b66fc489c"),
        (524, 543, "0c013f33775f18fad034aa3006a5cff9ecbe98c71de0f6b403072d30270580ba"),
        (614, 632, "d297dafbb5ed6871471254fccd363f6eca4b6576c7c4b460cc9976fe6f11449a")],
}
# JTG 5110 §3.5.2 specifies excellent rates for expressways and excellent+good for the rest.
TARGETS = {
    "高速公路": dict(grades=["expressway"], cutoff=90, PQI=88, MQI=90, PQI_mean=90, MQI_mean=90),
    "一、二级公路": dict(grades=["class_1", "class_2"], cutoff=80, PQI=80, MQI=85, PQI_mean=80, MQI_mean=85),
    "三、四级公路": dict(grades=["class_3", "class_4"], cutoff=80, PQI=75, MQI=80, PQI_mean=80, MQI_mean=80),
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


@lru_cache(maxsize=1)
def standard_weights():
    """Read JTG 5210 table 7.4.3 after checking the original table and its SRI/PWI note."""
    standards()
    path = ROOT/"data/standard"/next(name for name in ANCHORS if "5210" in name)
    table = ElementTree.fromstring(path.read_text().splitlines()[616])
    weights = {}
    for tr in table.findall("./tbody/tr"):
        surface, field, high, ordinary = [cell.text for cell in tr]
        key = field.removeprefix("w_").split("(")[0].lower()
        pavement = {"沥青路面":"asphalt","水泥混凝土路面":"cement"}[surface]
        for grade in GROUP:
            value = high if grade in ("expressway","class_1") else ordinary
            if value != "—":
                weights.setdefault(pavement,{}).setdefault(grade,{})[key] = float(value)
    return weights


def pqi_origin(frame, profiles):
    """Keep the source PQI intact. Separately derive only rows with a complete set of required components."""
    reported = numeric(frame,"pqi_t")
    index = {k:numeric(frame,k+"_t") for k in ("rqi","rdi","sri","pwi","pbi")}
    index["pci"] = numeric(frame,"pci_standard_t")
    pwi = ~np.isfinite(index["sri"]) & np.isfinite(index["pwi"])
    index["sri"] = np.where(pwi,index["pwi"],index["sri"])
    values = reported.copy()
    sources = np.where(np.isfinite(values),"原表 PQI","分项不全").astype(object)
    for i in np.flatnonzero(~np.isfinite(reported)):
        weights = profiles[i]
        if weights and all(np.isfinite(index[k][i]) for k in weights):
            values[i] = sum(weight*index[k][i] for k,weight in weights.items())
            sources[i] = "按表 7.4.3 重算" + (" · " + ("PWI" if pwi[i] else "SRI") if "sri" in weights else "")
    return values, sources


def defaults():
    return dict(targets=TARGETS, appendix_a=appendix_a(), repair=REPAIR, matrix=list(matrix_rows()), references=standards(),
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


@lru_cache(maxsize=1)
def appendix_a():
    """Road type and region are distinct dimensions from the technical grade."""
    standards()
    name = next(k for k in ANCHORS if "5310" in k)
    lines = (ROOT/"data/standard"/name).read_text().splitlines()
    def row(i):
        return [x.strip() for x in lines[i-1].strip("|").split("|")]
    out = {}
    for metric, express, national in [("MQI",708,734), ("PQI",710,737)]:
        out[metric] = {"expressway": int(row(express)[-1]),
                       **{road:dict(zip(("east","central","west"),map(int,row(national)[start:start+3])))
                          for road,start in [("national",3),("provincial",6)]}}
    out["PQI"]["rural"] = {"一、二级公路":int(row(771)[-1]), "三、四级公路":int(row(772)[-1])}
    # A.0.3 uses excellent + good + fair for MQI. It cannot replace the good-road share.
    out["rural_mqi_fair"] = int(row(769)[-1])
    return out


def target(group, policy, *, grade=None, road_class=None, current=None, current_mean=None):
    standard = TARGETS.get(group, {})
    metric = policy.metric
    reference = standard.get("cutoff")
    cutoff = max(reference or 0, policy.cutoff if policy.cutoff is not None else reference or 80)
    rules = [r for r in policy.planning_requirements if r.metric == metric
             and r.grade in (None,grade) and r.road_class in (None,road_class)]
    guide, table = None, None
    values = appendix_a()[metric]
    if group == "高速公路":
        guide, table = values["expressway"], "A.0.1"
    elif road_class in ("national","provincial") and policy.planning_region:
        guide, table = values[road_class][policy.planning_region], "A.0.2"
    elif road_class == "rural" and metric == "PQI":
        guide, table = values["rural"].get(group), "A.0.3"
    def highest(numbers):
        return max((v for v in numbers if v is not None), default=None)
    required = highest([standard.get(metric), *(r.target_percent for r in rules)])
    # The appendix supplies a planning reference only in the absence of a specific local rate.
    use_reference = guide is not None and not any(r.target_percent is not None for r in rules)
    base = highest([required, policy.target_percent, guide if use_reference else None])
    required_mean = highest([standard.get(metric+"_mean"), *(r.mean for r in rules)])
    goal = highest([base, current if policy.maintain_current else None])
    mean = highest([required_mean, current_mean if policy.maintain_current else None])
    return dict(group=group, cutoff=cutoff, target_percent=goal, standard_cutoff=reference,
                standard_target=standard.get(metric), standard_mean=standard.get(metric+"_mean"),
                minimum_percent=required, minimum_mean=required_mean, target_mean=mean,
                current_percent=current, current_mean=current_mean, appendix_percent=guide, appendix_table=table,
                appendix_used=use_reference and guide > max(required or 0, policy.target_percent or 0),
                below_current=(current is not None and goal is not None and goal < current
                               or current_mean is not None and mean is not None and mean < current_mean),
                floor_adjusted=(policy.cutoff is not None and policy.cutoff < cutoff or
                                policy.target_percent is not None and policy.target_percent < (required or 0)),
                requirements=[r.model_dump() for r in rules])


def numeric(frame, name):
    if name not in frame:
        return np.full(len(frame), np.nan)
    return pd.to_numeric(frame[name], errors="coerce").to_numpy(dtype=float, na_value=np.nan)


def lengths(frame):
    actual = numeric(frame, "segment_length_m")
    span = numeric(frame, "end_m") - numeric(frame, "start_m")
    length = np.where(actual > 0, actual, span)
    return np.where(np.isfinite(length) & (length > 0), length, 0.)


def mean_weights(metric, scores, length, routes=None):
    """JTG 5210 §§7.2.4–5. Each assessed route contributes its length, split equally among its MQI units."""
    if metric != "MQI" or routes is None:
        return length
    valid = np.isfinite(scores) & (length > 0)
    measured = pd.Series(np.where(valid, length, np.nan))
    return measured.groupby(np.asarray(routes), dropna=False).transform("mean").fillna(0).to_numpy()


def rate(scores, length, cutoff, weights=None):
    valid = np.isfinite(scores) & (length > 0)
    measured = float(length[valid].sum())
    passed = float(length[valid & (scores >= cutoff)].sum())
    total = float(length.sum())
    weights = length if weights is None else weights
    mean = float(np.average(scores[valid], weights=weights[valid])) if measured else None
    return dict(mean=mean, evaluated_m=measured, passed_m=passed, total_m=total,
                evaluated_units=int(valid.sum()), units=len(scores),
                share=passed/measured if measured else None,
                coverage_percent=100*measured/total if total else None,
                percent=100*passed/measured if measured else None)


def observed_rates(frame, *, mqi_same_unit=False, rated_length=None):
    """The numerator and denominator use the same set of direction/lane assessment units."""
    standards()
    if rated_length is None:
        from .portfolio_v2.units import assessment_lengths
        rated_length, _ = assessment_lengths(frame)
    length = rated_length
    out = {}
    for metric in ("PQI", "MQI"):
        values = numeric(frame, metric.lower() + "_t")
        if metric == "MQI" and not mqi_same_unit:
            out[metric] = dict(confirmed=False, supplied=int(np.isfinite(values).sum()))
            continue
        weights = mean_weights(metric, values, length, frame.get("route_id"))
        out[metric] = dict(confirmed=True, good=rate(values, length, 80, weights),
                           excellent=rate(values, length, 90, weights))
    return out
