"""Resolve catalogue questions against the same approved clauses and parameter version as the workbench."""
from functools import cache

from ..domain_search import _index, _rows, check_span
from ..evidence_selector import _clauses, _clean, _codes, _concepts
from .knowledge import concepts, condition_sets, distress_index, graph_catalog, method_names


@cache
def vocabulary():
    from ..planning_inputs import treatment_names
    methods = {}
    for tid, item in concepts().items():
        for name in [item["standard_name"], *item["aliases"]]:
            if len(name) >= 3:
                methods[_clean(name)] = tid
    for catalogue in (method_names(), treatment_names()):
        methods.update({_clean(name):tid for tid,name in catalogue.items()})
    diseases = {_clean(name):d["id"] for d in _rows("distress") if not d["is_patch_trace"]
                for name in [d["name_cn"],*d["aliases"]] if len(name) >= 2}
    return methods, diseases


def topic(query):
    """Match named catalogue entries. Explicit clause requests go to the exact-identifier index."""
    q = _clean(query)
    if _codes(q) or _clauses(q) or any(x in q for x in ("试排","预算","预测","排序","项目库","禁用","只用")):
        return None
    parameters = any(x in q for x in ("价格","单价","造价","计价","多少钱","报价","年限","寿命","效果参数"))
    scope = any(x in q for x in ("适用范围","适用条件","路况要求","适用阈值"))
    disease = any(x in q for x in ("养护对策","养护措施","适用对策","怎么养护","如何处治","怎么处治","备选方案"))
    if not (parameters or scope or disease):
        return None
    methods, diseases = vocabulary()
    def match(names):
        hits = [s for s in names if s in q]
        # Do not match ordinary micro-surfacing inside the name of a different product.
        return list(dict.fromkeys(names[s] for s in hits if not any(s != t and s in t for t in hits)))
    if disease and (ids := match(diseases)):
        surface = "cement" if "水泥" in q else "asphalt" if "沥青" in q else None
        ids = [i for i in ids if not surface or distress_index()[i]["pavement_type"] == surface]
        if ids:
            return "distress", ids
    if (parameters or scope) and (ids := match(methods)):
        # A general method card can't answer a separate engineering condition.
        # Preserve graph retrieval for that condition, excluding words in the method name.
        if not parameters:
            rest = q
            for name in sorted((s for s in methods if s in q), key=len, reverse=True):
                rest = rest.replace(name, "")
            if any(term in rest for term in _concepts()):
                return None
        return "methods", ids
    if (parameters or scope) and any(x in q for x in ("养护措施","养护对策","工法库","对策库","各类工法")):
        return "catalog", []


@cache
def approved():
    return {(c["standard"],c["clause_number"]):c for c in _index(False)[0].values()
            if c.get("kind") == "normative_clause" and c.get("review_status") == "approved"
            and c.get("standard") and c.get("clause_number")}


def lookup(meta, subject, top_k, char_budget):
    kind, ids = subject
    graph = graph_catalog(meta)
    cards, rows = {}, []
    def include(card):
        nonlocal char_budget
        if not card or card.get("review_status") != "approved" or not card.get("standard"):
            return False
        if card["id"] in cards:
            return True
        if len(cards) >= top_k or len(card["text"]) > char_budget or not check_span(card["source_locator"],card["text"]):
            return False
        cards[card["id"]] = dict(card,anchor_verified=True)
        char_budget -= len(card["text"])
        return True

    s, design = "JTG/T 5142-01-2021", "JTG 5421-2018"
    if kind == "distress":
        for key in ids:
            d = distress_index()[key]
            for link in d["methods"]:
                card = _index(False)[0][link["evidence_source_id"]]
                if include(card):
                    rows.append(dict(id=link["treatment_id"],name=graph[link["treatment_id"]]["name"], condition=link["condition_note"],
                                     severity=link["target_severities"], distress=d["name"], card=card["id"]))
    else:
        include(approved().get(("JTG/T 5310-2026","5.4.4")))
        for tid in ids[:top_k]:
            node = graph[tid]
            g, spec, ref = node["guidance"], node["scenario"], node["standard_life"]
            row = dict(id=tid,name=node["name"], active=node["active"], price=None, reference=None)
            if g and include(approved().get((s,g["clause"]))):
                row["scope"] = g["description"]
            if ref:
                life_key = (design,"表5.5.2-1") if "5421" in ref["source"] else (s,"表13.0.3")
                if include(approved().get(life_key)):
                    row["reference"] = ref
                    if len(node["design_ranges"]) > 1:
                        row["variants"] = node["design_ranges"]
            for rule in node["rules"]:
                if rule["limits"] and include(_index(False)[0][rule["clause_id"]]):
                    row.setdefault("limits",[]).append(dict(standard=rule["standard"],clause=rule["clause"],
                                                             rows=rule["limits"]))
                if rule["clause"] == "表B-2" and include(_index(False)[0][rule["clause_id"]]):
                    row["scope"] = next(x["distress"]+"。" for x in condition_sets()
                                        if x["table"]=="B-2" and x["methods"][0] in node["name"])
            if spec:
                row.update(price=[spec["price_lo"],spec["price_hi"]], proxy=spec.get("price_proxy"),
                           price_source=spec["price_source"], life=spec["life_years"], recovery=spec["recovery"])
            row["cost_records"] = [r for r in node["references"] if r["kind"]=="cost"]
            rows.append(row)
        include(approved().get((s,"5.1.3")))
    if not cards or (kind == "distress" and not rows):
        return None
    facts = dict(kind=kind, rows=rows, method_count=len(graph),
                 active=sum(x["active"] for x in graph.values()),
                 priced=sum(bool(x["scenario"]) for x in graph.values()))
    return dict(cards=list(cards.values()), evidence_status="relevant_verified", catalogue=facts,
                parameter_version=meta.parameter_version, selection_counts={"relevant_verified":len(cards)},
                verified_anchors=[c["source_locator"] for c in cards.values()])


def findings(data):
    facts = data["catalogue"]
    def interval(pair):
        return "～".join(f"{x:g}" for x in dict.fromkeys(pair))
    if facts["kind"] == "distress":
        yield "以下是病害对应的调查方向。需按病害程度、结构和路况核定适用性。"
        for item in facts["rows"]:
            levels = "、".join({"light":"轻","medium":"中","heavy":"重","none":"不分级"}.get(x,x) for x in item["severity"])
            summary = f'{item["distress"]}（{levels or "程度待核"}）可核查{item["name"]}。'
            # Numeric design limits stay with the full table, including its units and scope.
            if not any(c.isdigit() for c in item["condition"]):
                summary += item["condition"] + "。"
            yield summary
    else:
        if facts["kind"] == "catalog":
            yield (f'养护对策库有 {facts["method_count"]} 个工法条目，{facts["active"]} 项接入审核规则，'
                   f'{facts["priced"]} 项有试算参数。可在研究工作台按工法查看价格原表、年限和效果参数。')
        for item in facts["rows"]:
            info = item["name"] + "。"
            if item.get("scope"):
                info += item["scope"].removeprefix("1 ").replace("  2 ","").replace(",","，").replace(";","。")
            for table in item.get("limits",[]):
                levels = {}
                for r in table["rows"]:
                    limit = "、".join(r["indicators"]) + r["operator"] + f'{r["value"]:g}'
                    levels.setdefault(r["label"],[]).append(limit)
                grouped = {}
                for name, values in levels.items():
                    grouped.setdefault("，".join(values),[]).append(name)
                qualifier = "建议值" if table["rows"][0]["level"]=="advisory_soft" else "筛选条件"
                info += table["clause"] + qualifier + "，" + "。".join(
                    "、".join(grades)+" "+value for value,grades in grouped.items())+"。"
            if not item["active"]:
                info += "该工法未接入已审核适用性规则。"
            if ref := item["reference"]:
                if variants := item.get("variants"):
                    info += "设计未明确时，" + "，".join(v["variant"]+" "+interval(v["years"])+" 年" for v in variants)
                    info += "。未区分工艺时按共同下限 "+interval(ref["years"])+" 年试算。"
                else:
                    info += f'按{ref["family"]}{"类比" if ref["analogue"] else ""}参考 {interval(ref["years"])} 年。'
            if item["price"]:
                info += "试算单价 "+interval(item["price"])+" 元/㎡。"
                if item["proxy"]:
                    info += item["proxy"] + "。"
                if item["life"] != (ref or {}).get("years"):
                    info += "本项目试算年限 "+interval(item["life"])+" 年。"
                info += "恢复比例为研究或项目情景参数。"
            elif item["cost_records"]:
                costs = item["cost_records"]
                if len(costs) == 1 and costs[0]["unit"] == "verified_yuan_per_m2":
                    rate = costs[0]
                    amount = interval([rate["price_lo"],rate["price_hi"]])
                    info += "原表参考价 "+amount+" 元/㎡" + ("，尚待审核" if rate["status"] != "approved" else "") + "。"
                else:
                    info += "需按费用原表核实规格和计价单位。"
                info += "尚无完整试算参数。"
            else:
                info += "目前没有可采用的单价。"
            yield info
        yield "工程单价依据定额及当地造价资料确定。内置参考价取自《养护措施费用.docx》，未注明价格年份。项目补录值另列，均需核对当地报价。"
    yield "可回查" + "、".join(f'《{c["standard"]}》{c["clause_number"]}' for c in data["cards"]) + "。"
