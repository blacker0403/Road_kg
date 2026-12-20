"""Prioritize recovery of survey evidence, never assign a score to a missing field."""
from collections import Counter, defaultdict
from decimal import Decimal
import re

from .diagnosis import _SITE, _basis, _score, _year
from .scenario_checks import _count, _result
from .screening import _COHORT
from .tabular import SCORES, _missing_state, _number, _text
from .worksheet import _replay

TITLE = "逐项追档与补测队列"
_FIELD = "(?:" + "|".join(SCORES) + ")"
_MONEY = r"(\d{1,10}(?:\.\d{1,4})?)(万元|元)"
_PRICE = re.compile(r"每(?:个)?(?:路段|区段|段|单元)(?:补测)?(?:费用|成本|单价|需)?(?:为|按|约|改为)?" + _MONEY + r"(?![/／每])")
_PER_SEGMENT = re.compile(_MONEY + r"[/／](?:段|路段|单元)")
_BUDGET = re.compile(r"(?:经费|预算|资金)(?:上限|总额)?(?:为|按|约|仅有|改为|不超过)?" + _MONEY)
_SLOTS = re.compile(r"(?:名额|最多|只能|仅能|限于|只够)(?:为|有|改为|安排|补测|覆盖)*([一二两三四五六七八九十\d]{1,4})(?:个)?(?:路段|段|单元|名额|区段|(?=[，。；,;]|$))")
_ACTION = {
    "补测": ("检测岗", "核适用性和作业窗口，按同桩同向复测，复核岗验收原始读数"),
    "追档": ("资料岗", "核检测批次和原始记录，复核岗核对后补录，无法恢复再申请补测"),
    "待核": ("资料岗", "核适用性、检测计划与批次，已测先追档，未测且适用才补测"),
    "不适用": ("技术复核岗", "留存不适用依据，复核范围，不计入补测"),
    "已有值": ("资料岗", "保留原值，不重复补测"),
    "冲突": ("技术复核岗", "核状态与原值冲突，暂不排入补测"),
}


def _state(row, field):
    raw = row.get(field)
    status = str(row.get(field+"状态") or row.get(field+"原始状态") or raw or "").strip()
    value = _score(row, field)
    if status in {"不适用", "无需检测", "未检测", "未测", "已测待追档", "已测未录入", "已测未归档", "已测"}:
        action = ("不适用" if status in {"不适用", "无需检测"} else
                  "补测" if status in {"未测", "未检测"} else "追档")
        if value is not None:
            action = "已有值" if status == "已测" else "冲突"
        return status, action
    if status in {"冲突", "不一致"}:
        return status, "冲突"
    if value is not None:
        return "有效原值", "已有值"
    if _number(raw) is not None:
        return "数值或状态待核", "冲突"
    if field not in row and not status:
        return "未提供列", "待核"
    return status or _missing_state(raw), "待核"


def _parameters(turns):
    params = {}
    for line in turns:
        for key, pattern in (("单价", _PRICE), ("预算", _BUDGET), ("名额", _SLOTS)):
            hits = pattern.findall(line)
            if key == "单价":
                hits.extend(_PER_SEGMENT.findall(line))
            if not hits:
                continue
            try:
                values = {_count(v) if key == "名额" else Decimal(v[0])*(10000 if v[1] == "万元" else 1) for v in hits}
            except (IndexError, ValueError):
                values = set()
            params[key] = values.pop() if len(values) == 1 else None
    return params


def _targets(turns, rows):
    # A target for recovery and a measured prioritization axis are independent.
    axes, priority, selected = [], [], []
    for turn in turns:
        if m := re.search(rf"(?:按|依据|参考)({_FIELD})(?:由低到高|低值|从低到高|排序|优先)", turn):
            axes = [m[1]]
        elif "行驶质量优先" in turn:
            axes = ["RQI"]
        elif "路面损坏优先" in turn:
            axes = ["PCI"]
        if m := re.search(rf"(?:优先补测|先补测|优先补齐|先查|先)({_FIELD})|({_FIELD})优先", turn):
            priority = [m[1] or m[2]]
        if m := re.search(rf"({_FIELD})(?:缺测|补测)?(?:的)?(?:优先级|紧迫性)高于({_FIELD})",turn):
            priority = [m[1],m[2]]
        if m := re.search(rf"(?:按|顺序为)({_FIELD}(?:[→、]{{1}}{_FIELD})+)(?:的?顺序|依次|先后)", turn):
            priority = re.findall(_FIELD, m[1])
        if m := re.search(rf"(?:仅|只)(?:补测|补齐|追档)({_FIELD}(?:[、和及与]{_FIELD})*)", turn):
            selected = re.findall(_FIELD, m[1])
    if not selected:
        mentioned = set(re.findall(_FIELD, "".join(turns)))
        gaps = [k for k in SCORES if any((k in r or k+"状态" in r or k+"原始状态" in r)
                                        and _state(r,k)[1] != "已有值" for r in rows)]
        selected = [k for k in SCORES if k in mentioned and k not in axes and (k in gaps or not any(k in r for r in rows))]
        selected = selected or [k for k in gaps if k not in axes] or [k for k in SCORES if k in mentioned and k not in axes]
    selected = list(dict.fromkeys(selected))
    return selected, [k for k in dict.fromkeys(priority) if k in selected], axes or ["PCI", "RQI", "PQI"]


def _rank(rows, axes, eligible):
    cohorts = defaultdict(list)
    for i in eligible:
        r = rows[i]
        key = (_year(r), *(_text(r.get(k)) for k in _COHORT), *(_basis(r, k) for k in axes))
        cohorts[key].append(i)
    ranks = defaultdict(dict)
    for members in cohorts.values():
        for k in axes:
            values = {i: _score(rows[i], k) for i in members if _state(rows[i], k)[1] == "已有值"}
            if len(set(values.values())) < 2:
                continue
            order = {}
            for rank, v in enumerate(sorted(values.values()), 1):
                order.setdefault(v, rank)
            for i,v in values.items():
                ranks[i][k] = order[v]
    return cohorts, ranks


def _allocate(queue, params, warnings):
    price, budget, slots = (params.get(k) for k in ("单价", "预算", "名额"))
    layers = defaultdict(list)
    for items in queue.values():
        layers[min((r["指标顺位"], r["组内批次"]) for r in items)].append(items)
    blocked = any(v is None for v in params.values()) or (budget is not None and not price)
    if blocked:
        warnings.append("预算缺有效每段价格或同轮参数冲突，保留分层，不作资源分配。")
    for layer in sorted(layers):
        units = layers[layer]
        count = len(units)
        cost = count*price if price is not None else None
        if not blocked and ((slots is not None and count > slots) or (budget is not None and cost > budget)):
            blocked = True
            warnings.append("资源不足以覆盖整批，保留同批并列，不跳过优先段。")
        reserve = not blocked and (budget is not None or slots is not None)
        if reserve:
            if slots is not None:
                slots -= count
            if budget is not None:
                budget -= cost
        for items in units:
            for j, r in enumerate(items):
                r.update(资源安排="待定" if blocked else "条件预留" if reserve else "仅分层",
                         单元计费主行=j == 0, 单元估算元=price if j == 0 else None,
                         预留元=price if j == 0 and reserve else None,
                         批后剩余名额=slots if reserve else None, 批后剩余元=budget if reserve else None)


def analyze_survey_queue(original, rows, *, followups=(), instructions=""):
    text = re.sub(r"[ \t　]", "", _replay(original, followups)).upper()
    if (not any(re.search("补测|补齐|追档", clause) and re.search("优先|排序|队列|顺序|名额|分配|分批|最多补测", clause)
                for clause in re.split("[。；;\n]", text))
            or re.search("(?:不用|无需|不再|不要)(?:安排|编制)?(?:补测|追档|排序)", text)
            or not re.search("缺测|缺项|空白|漏测|未测|指标|"+_FIELD, text)):
        return _result([], [], [])
    if followups and followups[-1].startswith(("撤销补测", "取消补测", "撤回补测")):
        return _result([], [], [])
    if "撤销对象待核" in text or any(len({_text(r.get(k)) for r in rows}) > 1 for k in ("项目ID","project_id")):
        return _result([], [], ["核实项目和有效委托范围后再排补测队列。"])
    turns = text.splitlines()
    targets, priority, axes = _targets(turns, rows)
    if not rows:
        return _result([], [], ["未见调查原表，无法按同年同段绑定缺测指标。"])
    if not targets:
        return _result([], [], ["未定位缺测指标，需核原表字段及调查范围。"])
    params = _parameters(turns)
    unsupported = re.search(rf"{_FIELD}(?:由高到低|从高到低|高值优先)|按(?:交通量|重车比例|衰减速度|病害数量)", text)
    ids = [(_year(r), *(_text(r.get(k)) for k in _SITE[:-2]), *(_number(r.get(k)) for k in _SITE[-2:])) for r in rows]
    counts = Counter(ids)
    eligible = {i for i,key in enumerate(ids) if key[0] and key[1] and key[4] and None not in key[-2:]
                and key[-2] < key[-1] and counts[key] == 1 and rows[i].get("knowledge_kind") != "model_prediction"}
    if unsupported:
        axes = []
    cohorts, ranks = _rank(rows, axes, eligible)
    out, warnings, queue = [], [], defaultdict(list)
    order = {k:j+1 for j,k in enumerate(priority)}
    if len(eligible) < len(rows):
        warnings.append("年份或空间键不全、同段同年不唯一或非实测的行未排位或计费。")
    for i,row in enumerate(rows):
        rank = ranks[i]
        tier = min(rank.values()) if rank else None
        for k in sorted(targets, key=lambda k: order.get(k, len(priority)+1)):
            state, action = _state(row, k)
            role, path = _ACTION[action]
            candidate = action in {"补测", "待核"} and i in eligible
            item = dict({f:row.get(f) for f in (*_SITE, "年份", "行号", "原表行号", "检测批次", "原始记录编号")},
                        核查项="分项调查队列", 指标=k, 原始状态=state, 原值=row.get(k), 路径=action,
                        责任岗位=role, 处置条件=path, 指标顺位=order.get(k, len(priority)+1),
                        组内批次=tier if candidate else None,
                        有值项依据="、".join(f"{f}={_score(row,f):g}第{n}位" for f,n in rank.items()) or "无可区分位次",
                        资源安排="不列补测" if not candidate else "待核顺序", 预留元=None, 单元估算元=None,
                        单元计费主行=False, 批后剩余名额=None, 批后剩余元=None)
            out.append(item)
            if candidate:
                queue[i].append(item)
    # A flat cohort is one tied batch. Never order incomparable cohorts by row number.
    for members in cohorts.values():
        tied = not unsupported and not any(ranks[i] for i in members)
        for i in members:
            if tied and i in queue:
                for item in queue[i]:
                    item["组内批次"] = 1
    if any(r["组内批次"] is None for batch in queue.values() for r in batch):
        warnings.append("个别候选没有同口径有效分项，需补优先依据，未作资源分配。")
    elif queue:
        _allocate(queue, params, warnings)
    if any(r["路径"] == "冲突" for r in out):
        warnings.append("状态与原值冲突的项目未分配。")
    reason = ("委托排序目标尚待绑定，未另换排序依据。" if unsupported else
              f"按{'、'.join(axes)}已有值的最低位次分批，低值先核，同批并列，无可区分值时同组并列。")
    notes = [f"逐项核对{len(out)}条，按年、方向、车道、技术等级、路面、构造物及检测口径分组。先追档，缺值不能证明未测。"
             f"{reason}位次仅为调查线索，不给缺测项打分，不据此判断结构承载。"
             "不同组的同一顺位和批次共同核名额。同一段年合并调查一次，待核项按确认适用且无法追档情景预留，非实际支出。"]
    actions = Counter(r["路径"] for r in out)
    notes.append("、".join(f"{a}{n}项" for a,n in actions.items())+"。")
    first = list(dict.fromkeys(str(r["行号"]) for r in out if r["组内批次"] == 1 and r["指标顺位"] == 1 and r["行号"]))
    if first and len(first) <= 12:
        notes.append("各组首批核实"+"、".join(first)+"。")
    if priority:
        notes.append(f"优先处理{priority[0]}，同段其余缺项随段核实。")
    if "结构" in text or "承载" in text:
        notes.append("结构风险须另核同桩弯沉、轴载与层位。车辙和跳车用于定位复测，不能据补测顺序推定结构损伤。")
    if params:
        booked = [r for r in out if r["资源安排"] == "条件预留" and r["单元计费主行"]]
        notes.append(f"条件预留{len(booked)}个段年。")
        if booked and params.get("单价") is not None:
            notes.append(f"每段{params['单价']}元，合计{sum(r['预留元'] for r in booked)}元。")
    # A stable display order is not an allocation tie-breaker.
    out.sort(key=lambda r: (r["指标顺位"], r["组内批次"] or len(rows)+1))
    return _result(out, notes, warnings)
