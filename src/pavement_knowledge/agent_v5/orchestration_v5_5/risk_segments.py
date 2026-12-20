"""Provisional, non-normative review of user-reported symptoms with explicit spans."""
import re

from .scope import _INTERVAL, _station

_PATHS = {
    "坑槽":(1,"核坑深、边缘破碎及轮迹位置，关注冲击和避让","核临时防护与局部修补需求，再查水损害和松散层"),
    "松散":(1,"核飞散颗粒、摩擦与剥落深度","核临时清理防护及局部表层修复范围"),
    "拥包":(1,"核突起高度及车辆跳动","先核临时防护，再查不稳定层及整平修复范围"),
    "车辙":(1,"量轮迹变形和积水，关注行驶轨迹偏移","核排水和变形层位，再比整平与分层修复"),
    "网裂":(2,"核裂缝贯通、渗水及结构损伤","先查承载和层位，再比局部修补与结构修复"),
    "龟裂":(2,"核块状破碎、松动及基层状况","核损坏深度后再比局部修复与结构处治"),
    "横缝":(3,"量缝宽、错台与渗水，核温度变化","无错台且仅表层开裂时复核封缝条件，贯通时另查深层"),
    "纵缝":(3,"量缝宽并核接缝与沉降","先排除不均匀沉降，再核封缝或局部修复条件"),
}
_TERMS = re.compile("|".join(_PATHS))
_ASSIGN = re.compile(r"(?:路段|段|处)?(?:主要|表面)?(?:以|为|是|出现|有|发现|存在|[:：])?(.+?)(?:为主)?$")


def provisional_queue(text):
    if "安全" not in text or not any(k in text for k in ("优先","排序","先后")):
        return None
    items={}
    for turn in text.splitlines():
        if not _INTERVAL.search(turn):
            if any(k in turn for k in ("更正","调整为","改为","撤销对象待核")):
                return None
            continue
        if any(k in turn for k in ("例示","举例","例如","假如","比如")):
            return None
        for clause in re.split(r"[，。；,;]",turn):
            spans=list(_INTERVAL.finditer(clause))
            if len(spans)!=1:
                continue
            m=spans[0]
            tail=clause[m.end():].replace("横向裂缝","横缝").replace("纵向裂缝","纵缝")
            subject=_ASSIGN.fullmatch(tail)
            if not subject or not _TERMS.fullmatch(subject[1][:2]):
                continue
            terms=list(dict.fromkeys(_TERMS.findall(subject[1])))
            if re.sub("和|及|与|加|、|伴有|并存","",_TERMS.sub("",subject[1])):
                continue
            a,u,b,v=m.groups()
            start,end=_station(a,u or v),_station(b,v or u)
            if start>=end or (start,end) in items:
                return None
            paths=[_PATHS[k] for k in terms]
            items[start,end]=dict(来源="委托口述，待核",起点m=start,终点m=end,病害线索="、".join(terms),
                              初筛批次=min(p[0] for p in paths),复核项目="。".join(p[1] for p in paths),
                              处治方向="。".join(p[2] for p in paths))
    if len(items)<2:
        return None
    queue=sorted(items.values(),key=lambda r:r["初筛批次"])
    first="、".join(f"{r['起点m']:g}至{r['终点m']:g}米" for r in queue if r["初筛批次"]==queue[0]["初筛批次"])
    return dict(applicable=True,complete=False,rows=list(items.values()),
                evidence=dict(screened=len(queue),needs_review=True),warnings=["尚缺现场严重度、暴露量和分段报价。"],
                summary=f"按口述线索先查{first}。暂按直接行驶干扰、疑似结构损坏、线状裂缝分批，同批并列。"
                        "仅为巡查假设，现场发现紧急风险应转应急复核。核实严重度、交通暴露及工程量后再定投入和工法。")
