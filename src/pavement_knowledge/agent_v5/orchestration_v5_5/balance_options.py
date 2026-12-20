"""Bind each quoted quantity to its own rate. Compare exclusive uses of one balance."""
import re

from .worksheet import _fmt, _num

_N = r"\d{1,12}(?:\.\d{1,8})?"
_MONEY = rf"({_N})(万元|元)"
_CHANGE = r"(?:改为|调整为|变更为|更正为|调至|为|是|约|=)*"
_FUND = re.compile(rf"结余(?:的|养护|经费|资金|金额)*{_CHANGE}{_MONEY}(?![/每])")
_LENGTH = re.compile(rf"([一-龥]{{1,8}}?)(?:约|为)?({_N})(公里|米)[（(]([^（）()]+)[）)]")
_RATE = re.compile(rf"(?:综合)?单价{_CHANGE}{_MONEY}(?:/|每)(公里|米)")
_AMOUNT = re.compile(rf"(?:合计|总价|总额|需|费用)?{_CHANGE}{_MONEY}")
_EDIT = re.compile(r"改为|调整为|变更为|更正为|调至")


def _yuan(value,unit):
    return _num(value)*(10000 if unit=="万元" else 1)


def balance_options(text):
    """Only an explicit balance, quantity and parenthesized price bind."""
    first,*edits=text.splitlines()
    if not all(k in first for k in ("追加","结转","结余")) or not _LENGTH.search(first):
        return None
    caps={_yuan(*m.groups()) for m in _FUND.finditer(first)}
    if len(caps)!=1:
        raise ValueError("本期可用结余金额不唯一，需核定后比较。")
    cap=caps.pop()
    options={}
    for m in _LENGTH.finditer(first):
        prefix,length,unit,literal=m.groups()
        before=first[:m.start(2)]
        period="结转" if max(before.rfind(k) for k in ("结转方案","下一年度","次年","明年"))>before.rfind("追加") else "追加"
        name=re.split(r"追加|拟|可安排|安排|或|初排|计划|实施|其中|次年|明年|年度",prefix)[-1]
        if not name or period+name in options:
            raise ValueError("追加与结转方案的项目标识不唯一，请分项列示。")
        rate=_RATE.fullmatch(literal)
        total=_AMOUNT.fullmatch(literal)
        if not (rate or total):
            raise ValueError("需区分括号内单价的计量分母和该项合价。")
        metres=_num(length)*(1000 if unit=="公里" else 1)
        if not metres:
            raise ValueError("方案长度须大于零。")
        quote=rate or total
        options[period+name]=[period,metres,_yuan(quote[1],quote[2]),rate[3] if rate else ""]
    if {v[0] for v in options.values()}!={"追加","结转"}:
        raise ValueError("将追加与次年结转分开列出工程量和报价后再比较。")
    if re.search("不可结转|不得结转|不能结转|禁止结转|结转比例",text):
        raise ValueError("结转条件已受限，不能按全额转入比较，须核可结转数。")
    for edit in edits:
        changes={}
        for clause in re.split(r"[，。；,;]",edit):
            if not clause:
                continue
            if m:=_FUND.fullmatch(clause):
                key,value="结余",_yuan(*m.groups())
            elif _EDIT.search(clause) or any(k in clause for k in ("单价","结余","公里","万元")):
                keys=[k for k in options if clause.startswith(k)]
                if len(keys)!=1 or not (m:=_RATE.fullmatch(clause[len(keys[0]):])):
                    raise ValueError("金额、单价单位或变更对象未能唯一配对，暂停沿用原报价。")
                key,value=keys[0],(_yuan(m[1],m[2]),m[3])
            else:
                continue
            if key in changes and value!=changes[key]:
                raise ValueError("同轮有多个变更值，请核定后复算。")
            changes[key]=value
        for key,v in changes.items():
            if key=="结余":
                cap=v
            else:
                options[key][2:]=v
    out,notes=[],["按互斥情景核算，同一笔结余分别试算，不叠加。"]
    for label,(period,metres,price,unit) in options.items():
        cost=metres*price/(1000 if unit=="公里" else 1) if unit else price
        delta=cap-cost
        out.append(dict(核查项="结余用途",方案=label,来源="委托假设",用途=period,长度米=metres,可用结余元=cap,
                        计价分母=unit or "整项",报价元=price,占用元=cost,余量元=delta,
                        核验="超出结余" if delta<0 else "金额容纳"))
        notes.append(f"{label}占用{_fmt(cost/10000)}万元，{'缺' if delta<0 else '余'}{_fmt(abs(delta)/10000)}万元。")
    notes.append("追加先查未完量、施工窗口和验收能力，避免重复下达。若当期无法交付且次年需求明确，优先核结转资格与次年缺口。")
    return out,notes
