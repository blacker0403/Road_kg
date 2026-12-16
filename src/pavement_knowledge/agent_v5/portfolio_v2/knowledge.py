"""Join audited treatment → rule → clause paths, engineering references and local scenarios."""
from collections import defaultdict
from functools import lru_cache
from hashlib import sha256

import pandas as pd

from pavement_knowledge.decision_v3.lcca_catalog import _validate
from .. import ROOT
from ..domain_search import _index, _rows, check_span
from ..quality_targets import ANCHORS, PREVENTIVE, standard_weights, standards
from ..workspace_manager import records

DESIGN = next(k for k in ANCHORS if "5421" in k)
DECISION = next(k for k in ANCHORS if "5310" in k)


@lru_cache(maxsize=2)
def source_rows(name):
    standards()
    return (ROOT/"data/standard"/name).read_text().splitlines()


def cells(name, line):
    return [s.strip() for s in source_rows(name)[line-1].strip("|").split("|")]


@lru_cache(maxsize=1)
def service_lives():
    return {name: [int(v[0]),int(v[-1])] for name,text in
            zip(cells(DESIGN,580)[1:], cells(DESIGN,582)[1:]) for v in [text.split("~")]}


@lru_cache(maxsize=1)
def preventive_design_lives():
    """The 5142-01 post-evaluation reference is conditional on the design and treatment subtype."""
    result = defaultdict(list)
    for line in (2086,*range(2088,2098)):
        name, variant, years = cells(PREVENTIVE,line)
        result[name].append(dict(variant=variant, years=list(map(int,years.split("~"))),
                                 source="JTG/T 5142-01—2021 表 13.0.3", locator=f"{PREVENTIVE}#L{line}"))
    return dict(result)


@lru_cache(maxsize=1)
def design_lives():
    """Keep structural design years distinct from a functional repair's expected life."""
    def pairs(lines):
        return {row[i]:row[i+1] for line in lines for row in [cells(DESIGN,line)] for i in (0,2)}
    return dict(structural=pairs([232,233]), functional=pairs([246,247]),
                preventive=source_rows(DESIGN)[253], source="JTG 5421—2018 表 3.3.2、表 3.3.4 及第 3.3.6 条")


def life_reference(tid, rules):
    guide = guidance(tid, rules)
    if not guide:
        return None
    family = guide["family"]
    if family == "碎石封层、纤维封层":
        family = "纤维封层" if tid == "TRT_FIBER_SEAL" else "碎石封层"
    label = {"雾封层":"含砂雾封层", "超薄罩面":"超薄磨耗层"}.get(family, family)
    if label in service_lives():
        return dict(years=service_lives()[label], family=label, source="JTG 5421—2018 表 5.5.2-1",
                    locator=f"{DESIGN}#L576-L582", analogue=label=="超薄磨耗层")
    design = preventive_design_lives().get(family,[])
    if len(design) == 1:
        return dict(**design[0], family=family, analogue=False, basis="设计年限参考")
    if design and len({item["years"][0] for item in design}) == 1:
        # An unspecified in-place recycling process has a common lower bound, not a common upper bound.
        lower = design[0]["years"][0]
        return dict(years=[lower,lower], family=family, source=design[0]["source"]+" · 工艺未分，取共同下限",
                    locator=f"{PREVENTIVE}#L2096-L2097", analogue=False, basis="设计年限共同下限")
    return None


# Page/row metadata only. Table cells are read from the checked source, never
# converted into extra approval rules or into inferred severity observations.
FAMILIES = {
    "5.2.2": (0, 506, 508), "5.2.3": (1, 524, 526), "5.2.4": (2, 540, 542),
    "5.2.5": (3, 556, 558), "5.2.6": (4, 576, 578), "5.3.2": (6, 596, 598),
    "5.3.3": (7, 619, 621), "5.4.2": (8, 643, 645),
}
DISTRESSES = {"cracking_or_broken_slab_m2": "龟裂", "longitudinal_crack_m": "纵向裂缝",
              "transverse_crack_m": "横向裂缝", "pothole_area_m2": "坑槽", "raveling_or_exposure_m2": "松散"}


@lru_cache(maxsize=1)
def tables():
    standards()
    lines = source_rows(PREVENTIVE)
    def cells(line):
        return [s.strip() for s in lines[line-1].strip("|").split("|")]
    use = {"✓":"适用", "√":"适用", "△":"可用", "×":"不适用"}
    prep = {"✓":"免预处理", "√":"免预处理", "△":"可预处理", "×":"需预处理"}
    result = {}
    for col, name in enumerate(cells(411)[1:]):
        climate = (1335, 1337) if col in (2,3) else (1706,1706) if col in (5,6) else None
        result[col] = dict(family=name,
            fit={cells(i)[1]: use[cells(i)[col+2]] for i in range(380,390)},
            functions={cells(i)[0]: use[cells(i)[col+1]] for i in range(413,418)},
            preparation=[dict(distress=cells(i)[1], severity=cells(i)[2], action=prep[cells(i)[col+3]],
                              line=i) for i in range(434,453)],
            construction=" ".join(lines[climate[0]-1:climate[1]]) if climate else None,
            construction_locator=f"{PREVENTIVE}#L{climate[0]}-L{climate[1]}" if climate else None)
    return result, lines


def guidance(tid, rules):
    group = next((r["source_clause_number"].removeprefix("表") for r in rules
                  if PREVENTIVE in r["source_locator"]
                  and r["source_clause_number"].removeprefix("表") in FAMILIES), None)
    if not group:
        return None
    col, start, end = FAMILIES[group]
    if tid == "TRT_THIN_OVERLAY":
        col = 5
    matrix, lines = tables()
    guide = matrix[col]
    actions = defaultdict(set)
    for row in guide["preparation"]:
        actions[row["distress"]].add(row["action"])
    notes = {0:403, 3:572, 4:404, 5:615, 6:615, 7:635}
    return dict(**guide, clause=group, description=" ".join(lines[start-1:end]),
                required_preparation=[k for k,v in actions.items() if v=={"需预处理"}],
                source=f"{PREVENTIVE}#L{start}-L{end}", table_source=f"{PREVENTIVE}#L373-L476",
                notes=[lines[notes[col]-1]] if col in notes else [])


@lru_cache(maxsize=1)
def references():
    result = defaultdict(list)
    source = ROOT/"data/raw/养护措施费用.docx"
    fingerprint = sha256(source.read_bytes()).hexdigest()
    for key, field in (("cost","raw_price_text"), ("life","raw_life_text")):
        frame = pd.read_parquet(ROOT/f"data/processed/{key}_references.parquet")
        for row in records(frame):
            if row["file_sha256"] != fingerprint:
                raise ValueError("费用原件与工法参考表版本不一致，请核对数据来源。")
            result[row["treatment_id"]].append(dict(id=row["id"], kind=key, text=row[field],
                status=row["review_status"], locator=row["source_locator"], variant=row.get("condition_variant"),
                unit=row.get("normalized_unit_status"), price_lo=row.get("price_min"), price_hi=row.get("price_max"),
                years=[row["life_min_years"],row["life_max_years"]] if key=="life" else None,
                file_sha256=fingerprint))
    return dict(result)


@lru_cache(maxsize=1)
def concepts():
    return {x["id"]:x for x in _rows("treatments")}


def method_names():
    from ..planning_inputs import treatment_names
    names = {k: v["standard_name"] for k,v in concepts().items()}
    names.update({"TRT_CONCRETE_CRACK_SEAL":"水泥路面裂缝密封", "TRT_CONCRETE_GROOVING":"水泥路面表面刻槽"})
    return treatment_names() | names


GRADES = {"expressway":"高速公路", "class_1":"一级公路", "class_2":"二级公路",
          "class_3":"三级公路", "class_4":"四级公路"}


def grade_limits(rule):
    """Make the vetted decision matrix readable without reinterpreting its operators."""
    conditions = rule["conditions_ast"]["conditions"]
    result = []
    for grade, label in GRADES.items():
        grouped = defaultdict(list)
        for term in conditions:
            value = term.get("grade_values",{}).get(grade)
            if term["field"] in ("pci","rqi","rdi","sri","pwi") and value is not None:
                grouped[(term["deontic_level"],term["operator"],value)].append(term["field"].upper())
        for (level,op,value), fields in grouped.items():
            result.append(dict(grade=grade, label=label, indicators=fields, value=value,
                               operator={">=":"≥","<=":"≤"}.get(op,op), level=level))
    return result


def rule_groups(engine):
    groups = {k:list(v) for k,v in engine.rules.items()}
    for rule in engine.rehab_rules:
        groups.setdefault(rule["treatment_id"], []).append(rule)
    return groups


def regional_catalog(meta, engine):
    from ..decision_inputs import settings
    cfg, catalog = settings(meta)
    cfg["pqi_weights"] = standard_weights()
    rates = catalog["treatments"]
    names = method_names()
    groups = rule_groups(engine)
    scenarios = meta.parameters.planning.scenarios if meta.parameters else {}
    adjustments = meta.parameters.planning.effects if meta.parameters else {}
    local_prices = (scenarios.keys() | meta.overrides.get("cost_overrides",{}).keys()
                    | meta.overrides.get("treatment_overrides",{}).keys()
                    | (meta.parameters.rates.keys() if meta.parameters else set()))
    for tid, local in scenarios.items():
        if tid not in groups:
            raise ValueError("补录参数只能用于已有审核规则的工法。")
        rate = local.price_yuan_m2
        surface = groups[tid][0]["applicable_scope"]["pavement_type"]
        rates[tid] = dict(name=names.get(tid,tid), price_lo=rate, price_mid=rate, price_hi=rate,
                          setup_yuan=local.setup_yuan, min_length_m=local.min_length_m,
                          life_years=[local.life_years]*2, recovery=local.recovery, pavement_types=surface,
                          source_ref=local.source, price_proxy="项目补录情景", recovery_source=local.source)
    for tid, spec in rates.items():
        reference = life_reference(engine.catalog.get(tid,{}).get("rule_treatment",tid), groups.get(tid,[]))
        spec["life_source"] = spec["source_ref"] if tid in scenarios else "《养护措施费用.docx》或项目工法表"
        if reference:
            spec["standard_life"] = reference
            if tid not in scenarios:
                spec["reference_life_years"] = spec["life_years"]
                spec["life_years"] = reference["years"]
                spec["life_source"] = reference["source"] + (" · 工法族类比" if reference["analogue"] else "")
                if spec.get("proxy_treatment") and tid not in local_prices:
                    spec["price_proxy"] = names[spec["proxy_treatment"]] + "的参考单价代理，须核对当地报价"
        spec.setdefault("recovery_source", "研究情景 · treatment_lcca_catalog.yaml")
        spec["length_source"] = spec["source_ref"] if tid in scenarios else "研究情景 · treatment_lcca_catalog.yaml"
        if local := adjustments.get(tid):
            if local.life_years is not None:
                spec.update(life_years=[local.life_years]*2, life_source=local.source)
            if local.min_length_m is not None:
                spec.update(min_length_m=local.min_length_m, length_source=local.source)
            if local.recovery:
                spec["recovery"] = spec["recovery"] | local.recovery
                spec["recovery_source"] = "、".join(k.upper() for k in local.recovery)+" · "+local.source+(
                    "。其余分项沿用"+spec["recovery_source"] if len(local.recovery)<len(spec["recovery"]) else "")
        spec["price_source"] = (spec["source_ref"] if tid in local_prices
                                else "《养护措施费用.docx》 · " + spec["source_ref"])
        _validate(spec)
    return cfg, catalog


def graph_catalog(meta):
    """One project-local read model. No historical engineering cases cross project boundaries."""
    from ..tools_knowledge import screening_engine
    engine = screening_engine(meta)
    _, catalog = regional_catalog(meta, engine)
    cards, links, _ = _index(False)
    names, groups, refs = method_names(), rule_groups(engine), references()
    out = {}
    for tid in sorted(set(names) | groups.keys() | catalog["treatments"].keys()):
        rules = groups.get(tid, [])
        parent = engine.catalog.get(tid, {}).get("rule_treatment", tid)
        paths = []
        for rule in rules:
            rid, cid = rule["id"], rule["source_clause_id"]
            if links.get(parent, {}).get(rid) != "reviewed_rule" or links[rid].get(cid) != "grounded_in":
                raise ValueError("工法对应的审核规则与条款图不一致。")
            clause = cards[cid]
            if clause["review_status"] != "approved" or not check_span(clause["source_locator"],clause["text"]):
                raise ValueError("工法适用性引用与已审核的规范原文不一致。")
            connected = [dict(id=value[1], relation=value[0], target=target)
                         for target,value in links.get(cid, {}).items() if isinstance(value, tuple)]
            paths.append(dict(rule_id=rid, clause_id=cid, clause=cards[rid]["clause_number"],
                              standard=cards[rid]["standard"], locator=cards[rid]["source_locator"],
                              scope=rule["applicable_scope"], related=connected, limits=grade_limits(rule),
                              excerpt=clause["text"], source=clause["source_locator"]))
        concept = concepts().get(tid,{})
        spec = catalog["treatments"].get(tid)
        source = spec.get("proxy_treatment", tid) if spec else tid
        guide = guidance(parent, rules)
        family = guide["family"] if guide and guide["family"] != "碎石封层、纤维封层" else names.get(parent,parent)
        out[tid] = dict(id=tid, name=names.get(tid,(spec or {}).get("name",tid)), family=family,
                         purpose=concept.get("purpose"), concept_status=concept.get("review_status"),
                         limitations=concept.get("limitations_and_exclusions"), rule_treatment=parent,
                         rules=paths, references=refs.get(source,[]), guidance=guide,
                         standard_life=life_reference(parent,rules), design_ranges=preventive_design_lives().get(family,[]),
                         active=bool(paths), scenario=spec)
    return out


def context(row, guidance):
    """Compare recorded signs with both severities. Quantities alone do not establish a grade."""
    if not guidance:
        return {}
    observed = []
    for field, name in DISTRESSES.items():
        value = pd.to_numeric(row.get(field), errors="coerce")
        if pd.notna(value) and value > 0:
            observed.append(name)
    grade = GRADES.get(row.get("highway_grade"))
    load = row.get("traffic_load_class")
    return dict(grade=guidance["fit"].get(grade), observed=observed,traffic_load_class=load,
                load_fit=guidance["fit"].get(load),
                air_temperature=row.get("ambient_temperature_c"), surface_dry=row.get("surface_dry"),
                traffic_class=row.get("traffic_class"),
                preparation=[r for r in guidance["preparation"] if r["distress"] in observed],
                required_preparation=[x for x in observed if x in guidance["required_preparation"]])


@lru_cache(maxsize=1)
def distress_index():
    """Normalized conditional relations. The engineering rule engine alone authorizes screening."""
    cards, _, _ = _index(False)
    diagnoses = [cells(DESIGN, line) for line in range(562,566)]
    index = {}
    for d in _rows("distress"):
        if d["is_patch_trace"]:
            continue
        links = []
        if d["review_status"] == "approved":
            for link in d["conditional_treatments"]:
                card = cards.get(link["evidence_source_id"])
                if card and card["kind"] == "normative_clause":
                    links.append(dict(**link, locator=card["source_locator"]))
        name = d["name_cn"]
        causes = []
        if d["pavement_type"] == "asphalt":
            for line, (_, layer, typical, investigation, why) in enumerate(diagnoses,562):
                if name in typical or (name == "块状裂缝" and "块裂" in typical):
                    causes.append(dict(layer=layer, signs=typical, investigate=investigation, hypotheses=why,
                                       source="JTG 5421—2018 表 5.4.5", locator=f"{DESIGN}#L{line}"))
        index[d["id"]] = dict(id=d["id"], name=name, pavement_type=d["pavement_type"],
                              status=d["review_status"], causes=causes, methods=links)
    return index


@lru_cache(maxsize=1)
def condition_sets():
    """Source table alternatives are for investigation, never automatic eligibility or price proxies."""
    result = []
    for table, rows in {"B-1":range(788,795), "B-2":[809,*range(818,823)],
                        "B-3":[*range(836,840),850,851], "B-4":range(862,873)}.items():
        for line in rows:
            data = cells(DECISION,line)
            if table == "B-3":
                stage, distress, condition = data[1:4]
                methods = [v.split(")",1)[-1] for v in data[-1].split(";")]
            elif table == "B-4":
                stage, distress, condition, methods = "修复养护", data[1], data[2], data[3].split("、")
            else:
                stage, distress, condition, methods = "预防养护", data[2], data[3], [data[1]]
            result.append(dict(id=f"{table}.{data[0]}", table=table, stage=stage, distress=distress,
                               condition=condition, methods=methods, locator=f"{DECISION}#L{line}",
                               pavement_type="asphalt" if table in ("B-1","B-3") else "cement"))
    return result


def countermeasure_book(meta):
    """Project-scoped normalized store: distress → conditional links → rules, costs and effects."""
    from .decay import NAMES
    from ..tools_knowledge import screening_engine
    graph = graph_catalog(meta)
    cfg, catalog = regional_catalog(meta,screening_engine(meta))
    return dict(version="countermeasures_v2", project_id=meta.project_id, parameter_version=meta.parameter_version,
                methods=graph, distresses=distress_index(), conditions=condition_sets(), models=NAMES,
                design_lives=design_lives(), preventive_design=preventive_design_lives(), expected_life=service_lives(),
                assumptions=dict(annual_loss={k:cfg["annual_loss"][k] for k in ("rqi","rdi","sri")},
                                 benefit_weights=cfg["benefit_weights"], pqi_weights=cfg["pqi_weights"],
                                 ancillary=catalog["ancillary_per_m2"], pretreatment=catalog["pretreatments_per_m2"]),
                price_basis="JTG/T 5142-01—2021 第 5.1.3 条、JTG/T 5310—2026 第 5.4.4 条要求结合定额、造价依据及当地情况确定单价。"
                            "内置参考价来自《养护措施费用.docx》，未标价格年份。进场费、最小长度和恢复比例采用研究或项目参数。",
                references=standards())
