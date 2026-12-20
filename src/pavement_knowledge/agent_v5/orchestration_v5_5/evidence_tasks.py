"""Local comparisons on row fields and bounded user parameters. No external document access."""
from __future__ import annotations

from collections import Counter, defaultdict
from datetime import date
import re

from .diagnosis import _score, _year
from .tabular import _number, _text
from .worksheet import _replay


def _last(turns, pattern, conflict=None):
    for turn in reversed(turns):
        hits = set(re.findall(pattern, turn))
        if hits:
            return hits.pop() if len(hits)==1 else conflict
    return None


def _period(turns, rows, cards):
    period = _last(turns, r"(?:分析时段|分析周期|报告周期|分析期|引用时段)(?:改为|为|调整为|是|[:：])?(\d{4})年?(?:至|到|—|-)(\d{4})年", conflict=("", ""))
    plan = _last(turns, r"(\d{4})年(?:度)?(?:年度)?(?:路面|公路)?(?:养护)?(?:建议)?计划", conflict="冲突")
    for r, card in zip(rows,cards):
        year = _year(r)
        source = (_text(r.get("分析起年")),_text(r.get("分析止年")))
        span = period or source
        state = "周期冲突，待核" if period==("","") else "起止年待核"
        if all(re.fullmatch(r"[12]\d{3}",v) for v in span) and span[0]<=span[1]:
            lo,hi = map(int,span)
            card.update(核对起年=lo,核对止年=hi,周期依据="委托口径" if period else "原列")
            state = ("检测年待核" if not year else "早于周期" if year<lo else "晚于周期" if year>hi else "周期内")
        if period and any(v and v!=claim for v,claim in zip(source,period)):
            state = "周期冲突，核委托与原列"
        original_plan = _text(r.get("计划年度"))
        target = "冲突" if plan and original_plan and plan!=original_plan else plan or original_plan
        card["计划年度对照"] = "冲突，待核" if target=="冲突" else "仅按所列年度核差" if target else "待核"
        if plan and plan!="冲突":
            card.update(委托计划年度=int(plan),年度依据="委托条件，计划原列另核" if not original_plan else "原列与委托分别核对")
        lag = int(target)-year if year and re.fullmatch(r"[12]\d{3}",target) else None
        advice = "计划年度冲突，待核" if target=="冲突" else "核编制截止日和资料实际可用日"
        if lag is not None and lag<0:
            advice = "检测晚于计划年，不能倒作当年依据"
        elif state in ("早于周期","晚于周期"):
            advice = "周期外，仅列旁证，核报告版本和选期"
        try:
            available,cutoff = (date.fromisoformat(_text(r.get(k))) for k in ("资料可用日","编制截止日"))
            timing = "晚于截止日" if available>cutoff else "不晚于截止日，核原件"
            measured = _text(r.get("检测日期"))
            day = date.fromisoformat(measured) if measured else None
            if (year and available.year<year) or (day and (available<day or year and day.year!=year)):
                timing = "检测时点与可用日或检测年冲突"
                advice = "先核原件时点，暂不采作当期依据"
            elif available>cutoff:
                advice = "仅作事后对照，不能倒作编制依据"
        except ValueError:
            timing = "检测日期、可用日或截止日待核"
        card.update(周期对照=state,计划年减检测年=lag,可用时点对照=timing,引用意见=advice)
    ranges = Counter(c["周期对照"] for c in cards)
    lags = Counter(c["计划年减检测年"] for c in cards if c["计划年减检测年"] is not None)
    lag_note = "计划年减检测年为"+"、".join(f"{v}年{n}条" for v,n in sorted(lags.items())[:8])+"。" if lags else ""
    return "、".join(f"{v}{n}条" for v,n in ranges.items())+"。"+lag_note


def _intervals(turns,rows,cards,present):
    limit = _last(turns,r"(?:最大间隔|最长间隔|检测间隔上限|检测周期)(?:为|改为|调整为|不超过)?(\d{1,2})年")
    groups = defaultdict(lambda:defaultdict(list))
    for r,card in zip(rows,cards):
        card.update(间隔年=None,间隔对照="缺同址前期或定位字段")
        year = _year(r)
        a,b = (_number(r.get(k)) for k in ("起点m","终点m"))
        if not year or None in (a,b) or a>=b or not all(present(r,k) for k in ("路线","方向")):
            continue
        key = tuple(_text(r.get(k)) for k in ("路线","管理段","地区","方向","车道","路面","构造物","评分版本","检测方法"))
        if present(r,"检测日期"):
            try:
                if date.fromisoformat(_text(r["检测日期"])).year!=year:
                    raise ValueError
            except ValueError:
                card["间隔对照"] = "检测日期无效或与检测年冲突，暂停配对"
        groups[key,a,b][year].append((r,card))
    for years in groups.values():
        previous = None
        for year,batch in sorted(years.items()):
            if len(batch)!=1:
                for _,card in batch:
                    card["间隔对照"] = "同年重复，先核批次"
                previous = None
                continue
            r,card = batch[0]
            if card["间隔对照"].startswith("检测日期"):
                previous = None
                continue
            if previous:
                gap = year-_year(previous)
                state = "未给间隔上限" if not limit or int(limit)==0 else ("超委托间隔" if gap>int(limit) else "在委托间隔内")
                card.update(前期行号=previous.get("行号"),间隔年=gap,间隔对照=state)
                for k in ("PCI","RQI","RDI","PQI"):
                    basis = k+"口径"
                    if basis in previous or basis in r:
                        if not all(present(x,basis) for x in (previous,r)) or _text(previous[basis])!=_text(r[basis]):
                            card[k+"对照"] = "口径变化或缺失，不算变化率"
                            continue
                    start,end = _score(previous,k),_score(r,k)
                    if None not in (start,end):
                        card[k+"年均变化分"] = round((end-start)/gap,6)
            previous = r
    return f"同址可核年度间隔{sum(c['间隔年'] is not None for c in cards)}条，超委托间隔{sum(c['间隔对照']=='超委托间隔' for c in cards)}条。"


def _location(rows,cards):
    for r,card in zip(rows,cards):
        a,b,x = (_number(r.get(k)) for k in ("起点m","终点m","病害桩号m"))
        state = "缺有效区间或病害点位，待核"
        if None not in (a,b,x) and a<b:
            state = "端点边界，核归属" if x in (a,b) else "区间内，核同向同车道" if a<x<b else "区间外，复核定位"
        card["定位核对"] = state
    return f"可定位到区间内部{sum(c['定位核对'].startswith('区间内') for c in cards)}条。"


def _reviewers(turns,cards):
    for card in cards:
        card["签认条件"] = "核复核资格及有效期、签认范围和回避关系，独立复验后再审采信"
    notes = []
    for label in "甲乙丙丁":
        mention = _last(turns,rf"(?:复核人(?:员)?|候选人|审核人){label}([^。；\n]{{0,80}})")
        if not mention:
            continue
        part = re.split("复核人|候选人|审核人",mention)[0]
        extra = re.search(r"(?:增加|多用|多需|多花|另需)(?:约)?([一二两三四五六七八九十\d]{1,3})个?工作日",part)
        note = "核其参与记录与利益关系"
        if re.search("自检|巡检|本段|同段",part):
            note = "可协助定位；若参与原自检则回避独立复核"
        elif re.search("外段|相邻|异地|其他管理段",part):
            note = "异段并不保证独立，核回避、授权与原始资料移交"
        notes.append(label+"："+note+(f"，按委托另计{extra[1]}个工作日" if extra else "")+"。")
    if notes:
        notes.append("优先核资格有效、无角色冲突且可复验原始记录者；若均未核实，暂缓采信并另请独立复核。")
    return "".join(notes)


def _registered(row, field, values):
    """No free text, staff names or document identifiers in the returned status."""
    value = _text(row.get(field))
    if not value or value in {"-","—","未知","空白"}:
        return "未提供"
    return value if value in values and not row.get("_conflict") else "原件待核"


def registered_status(row):
    return {
        "审批登记状态": _registered(row,"审批状态",{"待审批","审批中","退回","已批准","待补正","未提交","未通过","已撤回"}),
        "在途变更状态": _registered(row,"在途变更",{"无","有","待复核","待提交","已提交","审批中","已撤回","已生效","已办结"}),
    }


def _handover(rows,cards,present):
    refs = Counter(_text(r.get("行号")) for r in rows)
    for r,card in zip(rows,cards):
        ref = _text(r.get("行号"))
        linked = (present(r,"行号") and refs[ref]==1 and present(r,"交付对应行号")
                  and ref==_text(r["交付对应行号"]))
        versions = ("变更前版本","变更后版本","交付引用版本")
        for k,label in zip((*versions,"变更依据"),("前版登记","后版登记","引用登记","依据登记")):
            card[label] = "有登记，待核原件" if present(r,k) else "缺项"
        if not linked:
            result, action = "映射待核","交付岗核唯一行映射，不按清单顺序配对"
        elif not all(present(r,k) for k in versions):
            result, action = "版本未齐","档案岗补齐前版、后版及交付引用原件"
        else:
            before,after,used = (_text(r[k]) for k in versions)
            if before==after:
                result, action = "前后版未区分","计划岗核版本标识及修订记录"
            elif used==before:
                result, action = "引用前版","计划岗核生效时点，确需更新时由交付岗更正并追踪下游清单"
            elif used==after:
                result, action = "引用后版","计划岗核变更生效日期及适用范围"
            else:
                result, action = "均不匹配","档案岗追溯中间版本和引用来源"
        card.update(registered_status(r))
        approval, progress = card["审批登记状态"], card["在途变更状态"]
        todo = [action, "审批经办岗核批件与适用范围" if approval=="已批准" else "审批经办岗核流程节点及待补事项"]
        if progress!="无":
            todo.append("计划岗核在途变更单及影响范围")
        if not present(r,"变更依据"):
            todo.append("计划岗补变更依据")
        if not present(r,"交接签收依据"):
            todo.append("接收岗补签收凭证")
        card.update(引用对照=result,岗位动作=action,交接待办="；".join(todo))
    return "、".join(f"{v}{n}条" for v,n in Counter(c["引用对照"] for c in cards).items())+"。"


def enrich(name,requests,rows,cards,present):
    if name=="计划变更与交接":
        return _handover(rows,cards,present)
    if name not in {"引用时效","检测间隔","病害定位","独立签认"}:
        return ""
    turns = _replay(requests[0],requests[1:]).splitlines() if requests else []
    if name=="引用时效":
        return _period(turns,rows,cards)
    if name=="检测间隔":
        return _intervals(turns,rows,cards,present)
    if name=="病害定位":
        return _location(rows,cards)
    return _reviewers(turns,cards)
