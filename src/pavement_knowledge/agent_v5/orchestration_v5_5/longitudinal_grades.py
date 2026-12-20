"""Compute paired, deterministic grade transitions for explicit integer-score bands."""
import re

from .scenario_checks import _count
from .worksheet import _num


def _bands(text):
    if re.search(r"[A-Z](?:≥|>=|<|为|=)?\d+\.\d|(?:至|到|~|—|-)\d+\.\d", text):
        return []
    high = re.search(r"([A-Z])(?:≥|>=)(\d+)", text)
    low = re.search(r"([A-Z])<(\d+)", text)
    if not high or not low:
        return []
    bands = [(high[1], int(high[2]), 100)]
    for label, start, end in re.findall(r"([A-Z])(?:为|=)?(\d+)(?:至|到|~|—|-)(\d+)", text):
        bands.append((label, int(start), int(end)))
    bands.append((low[1], 0, int(low[2])-1))
    if len(set(k for k,_,_ in bands)) != len(bands):
        return []
    if any(a>b for _,a,b in bands) or any(a!=b+1 for (_,a,_),(_,_,b) in zip(bands,bands[1:])):
        return []
    return bands


def compare_grades(text,out,notes,warnings):
    source = re.search(r"(\d{4})年([A-Z]{2,6})(?:依次|分别)为([\d、,，.]+)", text)
    loss = re.search(r"(?:年降幅|每年下降)(?:均为|为)?(\d+)(?:点|分)",text)
    reset = re.search(r"立即养护(?:使|后)?([A-Z]{2,6})(?:回到|恢复至|恢复到)(\d+)(?![.\d])",text)
    bands = _bands(text)
    if not (bands and source and loss and reset and reset[1]==source[2]):
        warnings.append("请核对逐段基值、年降幅、立即养护恢复值及完整连续的整数等级区间。")
        return
    initial = [_num(x,integer=True) for x in re.split("[、,，]",source[3].rstrip(",，"))]
    count = re.search(r"([一二三四五六七八九十两\d]+)段",text)
    base, metric, drop, restored = int(source[1]),source[2],int(loss[1]),int(reset[2])
    if (count and _count(count[1])!=len(initial)) or max(*initial,restored)>100:
        warnings.append("路段数或评分范围与假设不一致。")
        return
    decisions = re.findall(r"(\d{4})年为决策年",text)
    year = int(decisions[-1]) if decisions else base
    durations = re.findall(r"推迟([一二两三四五六七八九十\d]+)年",text)
    if durations and _count(durations[-1])!=1:
        warnings.append("该等级对照仅适用一年，需提供对应延期年数的评价时点和恢复假设。")
        return
    delays = re.findall(r"推迟至(\d{4})年",text)
    if not base<=year<=base+50 or (delays and int(delays[-1])!=year+1):
        warnings.append("请核对决策年和推迟一年对应的评价年。")
        return
    if min(initial)-drop*(year+1-base)<0:
        warnings.append("外推值超出评分范围，需明确下界规则。")
        return

    def grade(v):
        return next(k for k,a,b in bands if a<=v<=b)

    def path(v):
        return "→".join(f"{y}年{v-drop*(y-base)}({grade(v-drop*(y-base))})" for y in range(base,year+1))

    notes.append(f"仅按委托整数分档，以{year}年处治前为参照。比较{year+1}年推迟介入前与{year}年立即恢复后，另列恢复后再衰减一年的敏感性结果。")
    notes.append(f"每年减{drop}分，立即养护恢复至{restored}分（{grade(restored)}级）。")
    if not decisions:
        notes.append("暂以所列基年为决策年。")
    for name in ("推迟一年","立即养护"):
        count = 0
        for i,v in enumerate(initial,1):
            now = v-drop*(year-base)
            end = now-drop if name=="推迟一年" else restored
            worse = end<now and grade(now)!=grade(end)
            count += worse
            row = dict(核查项="等级变化",来源="委托假设",路段序号=i,指标=metric,方案=name,
                       基期至决策年=path(v),决策年=year,决策前分=now,决策前等级=grade(now),
                       评价年=year+int(name=="推迟一年"),结果分=end,结果等级=grade(end),降级=worse)
            if name=="立即养护" and restored>=drop:
                row.update(若再衰减一年分=restored-drop,若再衰减一年等级=grade(restored-drop))
            out.append(row)
        ratio = round(100*count/len(initial),4)
        out.append(dict(核查项="降级占比",来源="委托假设",方案=name,降级段数=count,总段数=len(initial),降级百分数=ratio))
        notes.append(f"{name}降级{count}/{len(initial)}段（{ratio:g}%）。")
    if restored>=drop:
        after = restored-drop
        declined = sum(after < v-drop*(year-base) and grade(after)!=grade(v-drop*(year-base)) for v in initial)
        notes.append(f"若恢复后仍按原降幅计算，次年为{after}分（{grade(after)}级），较决策前降级{declined}/{len(initial)}段。")
    notes.append("等权段数占比仅描述这组确定假设，不能估计总体随机滑坡概率。")
