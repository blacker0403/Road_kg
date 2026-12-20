"""Local deltas between validated tool outputs. Only counts leave this module as evidence."""
from __future__ import annotations

from collections import Counter

_LIMIT = 200
_TITLES = {"跨期基准与外部条件复核","跨年与成因核查","工作单与情景试算","指标与原表核查","分项复核顺序","基准与假设对照",
           "跨资料核对底稿","数量台账差异","点位与区间距离", "逐段资料核对与回执草稿",
           "分段费用与方案对照","逐项证据对照","分段判断与复核依据","委托假设核验",
           "委托事项逐段核验","跨期变化与情景取舍","通行与施工安排对照","病害事件与调查率核对",
           "逐段判据与分向需求","现场排查与处置约束","养护等待期轨迹与累计损失",
           "逐项追档与补测队列","抗滑介入时点与折现对照","年度资金约束与分配",
           "预测指标覆盖与检测条件复核","空间覆盖与插补核查","同址病害与指标跟踪","可行方案分项差距","事件范围与原表交集","工法与分期条件对照","补充陈述与原表对照","项目取舍与分期核查","主项逐段复核"}
_GROUP = ("分组统计", "年度汇总", "地区明细")
_AREA = ("年份", "路线", "管理段", "地区", "方向", "车道")
_SPAN = ("起点m", "终点m")
_ROW = ("行号", "原表行号", *_AREA, *_SPAN)
_PRIORITY = ("资源上限", "负担上限", "年度上限万元", "每日班组上限", "目标优选", "用户点选", "比较重点", "指定基准",
             "余额", "余量", "核验", "当年核验", "整套核验", "先核指标", "核对状态")
_KIND = {"changed":"值变化", "added":"范围新增", "removed":"范围移出", "introduced":"新增列",
         "dropped":"移除列", "unpaired":"未配对", "membership":"组内范围变化"}


def _key(title, row):
    """Return named identity fields. Never use output position as a key."""
    kind = row.get("类型")
    if title == "跨资料核对底稿" and row.get("核查事项")=="签认异常登记":
        return (("核查事项",row["核查事项"]),("事项序号",row["事项序号"]),("异常类型",row["异常类型"]))
    if title in ("分项复核顺序","点位与区间距离","跨资料核对底稿") or kind in ("逐行核查","分段明细"):
        if not (row.get("行号") or row.get("原表行号") or all(row.get(k) is not None for k in _SPAN)):
            return ()
    if title == "工作单与情景试算":
        if "组合" in row:
            fields = ("组合",)
        elif "项目" in row and "调整年度" in row:
            fields = ("方案","项目") if row["项目"] else ("方案","来源","调整年度")
        elif "方案" in row:
            fields = ("方案","年度","首年","次年")
        elif "安排" in row:
            fields = ("安排","年度")
        elif "情景" in row:
            fields = ("情景","指标","基期年份","情景年份","年份","来源")
        else:
            fields = ("来源","范围","指标","基期年","情景年份","计费月天数",*_AREA,"起点米","终点米")
    elif title == "预测指标覆盖与检测条件复核":
        fields = ("核查项","来源","情景","基期年份","前期年份","指标",*_ROW)
    elif title == "年度资金约束与分配":
        fields = ("核查项","方案","类别","排序指标","来源",*_ROW)
    elif title == "抗滑介入时点与折现对照":
        fields = ("核查项","候选介入年","分析年")
    elif title in ("空间覆盖与插补核查","逐项追档与补测队列"):
        fields = ("核查项","指标",*_ROW)
    elif title == "现场排查与处置约束":
        fields = ("核查项","路径",*_ROW)
    elif title == "逐段判据与分向需求":
        fields = ("核查项","判据指标",*_ROW)
    elif title == "主项逐段复核":
        fields = ("核查项","指标",*_ROW)
    elif title == "项目取舍与分期核查":
        fields = ("核查项","方案","来源","安排","情景","指标","保留方案","待加入")
    elif title == "补充陈述与原表对照":
        fields = ("核查项","陈述年份","指标","行号","原表行号",*_AREA[1:],*_SPAN,"指代范围")
    elif title in ("跨年与成因核查","同址病害与指标跟踪"):
        fields = ("核查项","前期行号","前期年份","本期年份","指标",*_ROW)
    elif title == "养护等待期轨迹与累计损失":
        fields = ("核查项","来源","指标","基期年","推演年",*_ROW)
    elif title == "跨期基准与外部条件复核":
        fields = ("类型","设施","陈述年份",*_ROW)
    elif title == "基准与假设对照":
        fields = ("方案","情景","推演年","核查项","来源","指标","年份","检测年","基期年","末年","安排")
    elif title == "工法与分期条件对照":
        fields = ("核查项","方案","候选",*_ROW)
    elif title in ("跨资料核对底稿","逐段资料核对与回执草稿"):
        fields = ("核查事项",*_ROW)
    elif title == "分段费用与方案对照":
        fields = ("核查项","方案","分项","来源","计价方向",*_ROW)
    elif title == "可行方案分项差距":
        fields = ("方案",)
    elif title == "事件范围与原表交集":
        fields = ("核查事项","目标起点m","目标终点m",*_AREA)
    elif title == "委托事项逐段核验":
        fields = ("核查事项",*_ROW)
    elif title in ("跨期变化与情景取舍","通行与施工安排对照"):
        fields = ("核查项","来源","方案","情景","指标","安排","年度","推演年","顺序","病害",*_ROW)
    elif title == "委托假设核验":
        fields = ("核查项","指标","路面类型","路面","来源","区间","方案")
    elif title in ("逐项证据对照","分段判断与复核依据","病害事件与调查率核对"):
        fields = _ROW
    elif title == "数量台账差异":
        fields = (*_AREA,*_SPAN,"指标")
    elif title in ("分项复核顺序","点位与区间距离"):
        fields = _ROW
    elif title == "指标与原表核查":
        if kind in _GROUP:
            fields = ("类型",*_AREA,"路面")
        elif kind == "假设长度加权":
            fields = ("类型","指标")
        elif kind in ("段落台账","连续记录范围"):
            fields = ("类型",*_AREA,*_SPAN)
        elif kind == "桩号对照":
            fields = ("类型","前期年份","后期年份",*_AREA,*_SPAN)
        else:
            fields = ("类型",*_ROW,"对照行号","指标","指标名称","分界桩m")
    else:
        return ()
    key = tuple((k,row[k]) for k in fields if row.get(k) not in (None,""))
    if not any(k not in ("类型","核查事项","核查项") for k,_ in key):
        return ()
    return key


def _index(title, rows):
    index = {}
    for row in rows:
        key = _key(title,row)
        index[key] = row if key and key not in index else None
    return index


def _unit(field, row):
    for prefix in ("资源","负担","效果","参数","指标"):
        if field.startswith(prefix) or (prefix,field) in (("资源","余量"),("参数","当年参数")):
            return row.get(prefix+"单位","")
    if field in ("余额","支出","可用","转入","新增","累计支出"):
        return row.get("金额单位") or row.get("单位","")
    if field == "单位资源效果":
        return row.get("效率单位","")
    if field == "工程量":
        return row.get("单位","")
    if field == "单价元":
        return row.get("单价单位","")
    return next((v for k,v in row.items() if k.endswith("单位") and k!="单位" and field.startswith(k[:-2])), "")


def _clip(value, size=120):
    if isinstance(value,str) and len(value)>size:
        return value[:size-1]+"…"
    return value


def _members(value):
    return sorted(str(value or "").split("、"))


def compare_turns(before: dict[str,list[dict]], after: dict[str,list[dict]]) -> dict:
    """Report local changes without inferring that an instruction was applied."""
    rows = []
    counts = Counter()
    examples = {}
    columns = set()
    # A horizon repeats the same offer for each year to keep CSV rows self-contained.
    # Report each change of those terms once. Yearly scores retain their own keys.
    offers = set()
    terms = {"每公里初投万元","计价长度米","初始费用万元","简单年均万元","年度上限万元",
             "首年余额万元","首年可承担","基期分","实施年","实施起点分","实施前年衰减分","年衰减分"}

    def emit(category, field="", old=None, new=None, unit=""):
        label_key = key
        if category == "changed" and dict(key).get("核查项") == "假设年度递推" and field in terms:
            label_key = tuple(pair for pair in key if pair[0] != "推演年")
            event = label_key, field, old, new
            if event in offers:
                return
            offers.add(event)
        counts[category] += 1
        if len(rows) >= _LIMIT and category != "changed":
            return
        if len(rows) >= _LIMIT and len(examples) >= 3:
            return
        label = _clip("，".join(f"{k}={v}" for k,v in label_key), 150)
        if category == "changed" and field not in examples and len(examples)<3:
            def show(v):
                return "缺值" if v is None else ("是" if v else "否") if isinstance(v,bool) else str(_clip(v,16))
            suffix = "" if unit in ("未明示","混合待核") else unit or ""
            examples[field] = f"{_clip(label,24)} {field} {show(old)}→{show(new)}{suffix}"
        if len(rows)<_LIMIT:
            rows.append({"表名":title,"对象":label,"变化":_KIND[category],"字段":field,
                         "上轮":_clip(old),"本轮":_clip(new),"单位":unit or ""})

    for title in dict.fromkeys((*before,*after)):
        if title not in _TITLES:
            continue
        left = _index(title,before.get(title,()))
        right = _index(title,after.get(title,()))
        for key, a in left.items():
            if not key or a is None or (key in right and right[key] is None):
                emit("unpaired","行键缺失或不唯一")
                continue
            if key not in right:
                emit("removed")
                continue
            b = right[key]
            if "组合" in a and a.get("来源")!=b.get("来源"):
                emit("unpaired","组合来源不同")
                continue
            fields = a.keys() | b.keys()
            if any(a.get(k)!=b.get(k) for k in fields if k.endswith(("单位","口径"))):
                emit("unpaired","单位或口径不同")
                continue
            skip = {k for k,_ in key} | {"算式","桥梁算式","纯路基算式","随件合并行号","统一编号"}
            if a.get("核查项") == "假设年度递推" and all(
                    r.get("分析年") == 0 and r.get("当期初投万元") == r.get("初始费用万元") for r in (a, b)):
                skip.add("当期初投万元")
            if a.get("类型") in (*_GROUP,"假设长度加权","段落台账","连续记录范围","桩号对照"):
                for k in ("行号","纯路基行号","前期行号","后期行号"):
                    skip.add(k)
                    if _members(a.get(k))!=_members(b.get(k)):
                        emit("membership",k,a.get(k),b.get(k))
            counts["paired"] += 1
            for field in dict.fromkeys((*_PRIORITY,*a,*b)):
                if field not in fields or field in skip:
                    continue
                if field == "目标优选" and "组合" in a:
                    old,new = a.get(field,False),b.get(field,False)
                elif field not in a or field not in b:
                    category = "introduced" if field in b else "dropped"
                    marker = title,a.get("类型"),category,field
                    if marker not in columns:
                        columns.add(marker)
                        emit(category,field)
                    continue
                else:
                    old,new = a[field],b[field]
                if old!=new or isinstance(old,bool)!=isinstance(new,bool):
                    emit("changed",field,old,new,_unit(field,b))
        for key,b in right.items():
            if key not in left:
                emit("added") if key and b is not None else emit("unpaired","行键缺失或不唯一")
    evidence = {k:counts[k] for k in (*_KIND,"paired")}
    evidence["omitted"] = sum(counts[k] for k in _KIND)-len(rows)
    summary = ""
    if rows:
        summary = "与上轮相比，"+"、".join(f"{v}{counts[k]}项" for k,v in _KIND.items() if counts[k])+"。"
        if evidence["omitted"]:
            summary += f"明细仅列前{_LIMIT}项。"
        for example in examples.values():
            if len(summary)+len(example)<300:
                summary += example+"。"
    return {"summary":summary, "rows":rows, "evidence":evidence}
