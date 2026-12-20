"""Enumerate year allocations after replaying explicit project calendar revisions."""
from __future__ import annotations

import itertools
import re
from dataclasses import dataclass
from decimal import Decimal

from .worksheet import _fmt, _num


@dataclass
class Project:
    code: str
    name: str
    initial_year: int
    start: int
    end: int
    base_cost: Decimal
    fixed_year: int | None = None
    premium: Decimal = Decimal(0)
    release: tuple[int, int] | None = None
    window_end: int | None = None

    @property
    def cost(self):
        return self.base_cost + self.premium

    def update(self, clause):
        window = re.search(r"(?:窗口(?:期)?|开窗|施工期|调整至|改至|改为|调整为)[^。；\d]{0,9}(?:(\d{4})年)?(\d{1,2})月?[至到—~-](\d{1,2})月",clause)
        release = re.search(r"(\d{4})年(\d{1,2})月底[^，。；]{0,20}(?:批复|批准|图纸|审批|开工)",clause)
        duration = re.search(r"(?:工期|压缩)[^\d。；，]{0,9}(?:从\d+个月)?(?:压缩至|压缩到|缩至|调整为|改为|为|到|至)(\d+)个月",clause)
        premium = re.search(r"(?:上浮|增加|提高)(\d+(?:\.\d+)?)%(?:[，,]?即(\d+(?:\.\d+)?)万元)?",clause)
        extra = re.search(r"(?:赶工费(?:用)?|追加费用)(?:增加|为|按|计)?(\d+(?:\.\d+)?)万元",clause)
        revised = re.search(r"(?:预算|造价)(?:由[\d.]+万元)?(?:调至|改为|调整为|调整至|更新为)([\d.]+)万元",clause)
        no_extra = "无赶工费" in clause
        if no_extra and (premium or extra):
            raise ValueError("赶工费声明冲突，增量待核。")
        if no_extra:
            self.premium = Decimal(0)
        if not any((window,release,duration,premium,extra,revised,no_extra)):
            raise ValueError("项目变更待核，需明确项目代号、调整年度、起止月份、工期和费用。")
        if "赶工费" in clause and not (premium or extra or revised or "无赶工费" in clause):
            raise ValueError("赶工费待核，需明确金额、上浮比例或已包含的预算。")
        if release:
            self.release = tuple(map(int,release.groups()))
            if not 1<=self.release[1]<=12:
                raise ValueError("审批月份待核。")
        if window:
            self.start,self.end = int(window[2]),int(window[3])
            self.window_end = self.end
            self.fixed_year = int(window[1]) if window[1] else (self.release[0] if self.release else self.fixed_year or self.initial_year)
        if duration:
            months = int(duration[1])
            if not 1<=months<=12 or (window and self.end-self.start+1!=months):
                raise ValueError("工期与指定施工窗口不一致，起止月份待核。")
            self.end = self.start+months-1
            if self.window_end is not None and self.end>self.window_end:
                raise ValueError("调整工期超出已指定的施工窗口，需核对窗口或工期。")
        if not 1<=self.start<=self.end<=12:
            raise ValueError("调整窗口越过自然年或月份无效，需待核。")
        if revised:
            self.base_cost = _num(revised[1])
            self.premium = Decimal(0)
        if premium:
            self.premium = self.base_cost*_num(premium[1])/100
            stated = [v for v in (premium[2],extra[1] if extra else None) if v]
            if any(_num(v)!=self.premium for v in stated):
                raise ValueError("预算上浮比例与明示增量不一致，赶工费待核。")
        elif extra:
            self.premium = _num(extra[1])
        if re.search("待定|另定|待补|尚未明确",clause):
            raise ValueError("调整含未明确的条件，月份、工期或费用待核。")

    def permits(self, year):
        return ((self.fixed_year is None or year==self.fixed_year)
                and (self.release is None or (year,self.start)>self.release))


def _enumerate(items, budgets, conditions):
    years = sorted(budgets)
    domains = [[y for y in years if p.permits(y)] for p in items]
    size = 1
    for domain in domains:
        size *= len(domain)
    if size>100000 or len(items)>50:
        raise ValueError("排期组合过多，可调年度范围待核。")
    options = []
    for order in itertools.product(*domains):
        shifts = [y-p.initial_year for p,y in zip(items,order)]
        if "不得提前" in conditions and min(shifts)<0:
            continue
        if "不延期超过一个年度" in conditions and any(d>1 and re.search("护栏|标线|交通安全",p.name) for d,p in zip(shifts,items)):
            continue
        used = dict.fromkeys(years,0)
        for p,y in zip(items,order):
            used[y] += p.cost
        gap = sum(max(0,used[y]-budgets[y]) for y in years)
        options.append((gap,sum(abs(d) for d in shifts),sum(d>0 for d in shifts),order,used))
    return sorted(options,key=lambda x:x[:4])


def schedule(projects, text, notes, out, warnings, *, initial):
    """Evaluate only active changes. A selected schedule is a reference, never a waiver."""
    original = initial.replace("％","%")
    updates = text[len(original):].splitlines()
    items = [Project(k,n,int(y),int(a),int(b),_num(c)) for k,n,y,a,b,c in projects]
    if len({p.code for p in items})!=len(items) or any(not 1<=p.start<=p.end<=12 for p in items):
        raise ValueError("项目代号或起止月份待核。")
    budgets = {}
    funding = re.compile(r"(\d{4})年度?(?:到位资金|资金上限|维持|预算)([^。；，、\n]{1,50})")
    def financing(turn):
        found = False
        for year,clause in funding.findall(turn):
            values = re.findall(r"([−+-]?\d+(?:\.\d+)?)万元",clause)
            if not values:
                raise ValueError("年度资金金额或单位待核。")
            budgets[int(year)] = _num(values[-1])
            found = True
        return found
    financing(original)
    if not {p.initial_year for p in items} <= budgets.keys():
        raise ValueError("原排期年度资金未全部给定，各年到位金额待核。")
    base = {y:sum(p.cost for p in items if p.initial_year==y) for y in budgets}
    notes.append("原计划支出/原给定到位资金（万元）："+"，".join(f"{y}年{_fmt(base[y])}/{_fmt(budgets[y])}，余{_fmt(budgets[y]-base[y])}" for y in sorted(budgets))+"。")
    choice = None
    applied = original
    for turn in updates:
        selected = re.search(r"(?:选定|采用|选择|以|按)(?:原)?方案\s*([1-9]\d*)",turn)
        if selected:
            prior = _enumerate(items,budgets,applied)
            index = int(selected[1])-1
            if index>=len(prior) or prior[index][0]:
                raise ValueError("原选方案编号无对应可行排期，选择范围待核。")
            choice = (index+1,prior[index][3])
        funded = financing(turn)
        turn = funding.sub("",turn)
        mentions = list(re.finditer(r"(?:项目([A-Z甲乙丙丁戊己庚辛壬癸])|([A-Z甲乙丙丁戊己庚辛壬癸])(?:路段|项目))",turn))
        for j,match in enumerate(mentions):
            code = match[1] or match[2]
            project = next((p for p in items if p.code==code),None)
            if project is None:
                raise ValueError("变更项目未在原计划中找到，代号待核。")
            clause = turn[match.end():mentions[j+1].start() if j+1<len(mentions) else None]
            if re.match(r"(?:保持|仍按原定|不变|维持原)",clause):
                continue
            project.update(clause)
            notes.append(f"{code}更新后{str(project.fixed_year)+'年' if project.fixed_year else ''}{project.start}–{project.end}月，工期{project.end-project.start+1}个月，预算{_fmt(project.base_cost)}+{_fmt(project.premium)}={_fmt(project.cost)}万元。")
        if not mentions and not funded and not selected and re.search("预算|上浮|开工|施工|工期|窗口|审批|延期|资金",turn):
            raise ValueError("变更缺少明确的项目代号、年度或额度，适用范围待核。")
        applied += "\n"+turn
    plans = _enumerate(items,budgets,applied)
    if choice:
        kept = any(not gap and order==choice[1] for gap,_,_,order,_ in plans)
        notes.append(f"原选方案{choice[0]}按新条件复核，"+("年度分配仍可行。" if kept else "原年度分配已不可行。"))
        if kept:
            plans.sort(key=lambda row:row[3]!=choice[1])
    if not plans:
        warnings.append("审批时点或开窗与可调年度冲突，无可行时间安排，需重新确认工期。")
        return False
    feasible = sum(not p[0] for p in plans)
    if not feasible:
        notes.append(f"全部排期均不可行，最小年度缺口合计{_fmt(plans[0][0])}万元。仅列缺口最小的对照，不作实施建议。")
    else:
        notes.append(f"限定已给窗口，其他项目保留原月份、允许整项跨年度调序。共{feasible}种资金可行排期，优先保留可行的原选年度分配，再按移动年数和延期项数列至多两种。")
    for i,(gap,_,_,order,used) in enumerate(plans[:min(2,feasible) if feasible else 1],1):
        detail = []
        state = "不可行对照" if gap else "资金及窗口可行"
        for p,y in zip(items,order):
            detail.append(f"{p.code}安排{y}年{p.start}–{p.end}月")
            out.append(dict(来源=f"委托/{p.code}",方案=i,项目=p.code,内容=p.name,原年度=p.initial_year,调整年度=y,
                            开工月=p.start,结束月=p.end,工期月=p.end-p.start+1,基础预算万元=p.base_cost,
                            赶工增量万元=p.premium,预算万元=p.cost,当年到位万元=budgets[y],
                            当年总支出万元=used[y],当年余量万元=budgets[y]-used[y],核验=state,可行排期总数=feasible))
        for y in sorted(budgets.keys()-set(order)):
            out.append(dict(来源="年度资金",方案=i,项目="",调整年度=y,当年到位万元=budgets[y],当年总支出万元=0,
                            当年余量万元=budgets[y],核验=state,可行排期总数=feasible))
        notes.append(f"{state}{i}："+"，".join(detail)+"；"+"，".join(f"{y}年用{_fmt(used[y])}余{_fmt(budgets[y]-used[y])}万元" for y in sorted(budgets))+"。")
    warnings.append("开工须复核审批、班组和保通条件。赶工可实施性需另核。")
    return bool(feasible)
