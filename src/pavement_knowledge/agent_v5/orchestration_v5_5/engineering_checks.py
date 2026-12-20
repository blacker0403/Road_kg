"""Conditional field checks. Keep each observation, reported diagnosis and proposed test separate."""
from __future__ import annotations

from collections import Counter, defaultdict
import re

from .diagnosis import _basis, _score, _year
from .tabular import _number, _text
from .worksheet import _refs

# A named structure directs a site inspection. It never proves the fault or selects an approved method.
_INSPECTIONS = {
    "路基": ("核轴载及轮迹内外变形，比较路基、基层和面层的响应",
           "核边沟排水、路肩入渗和雨后沉陷，按干湿条件同点复测",
           "深层变形或水损伤经核实后先核排水与支承。仅浅层破损时比局部修复和表面恢复"),
    "桥": ("按桥面铺装、接缝和桥头过渡段分区，核重载冲击与差异沉降",
           "沿桥面泄水口、伸缩缝追查渗水，核防水层与层间黏结",
           "先查桥面板、接缝及防水层，排除结构异常后比铺装修补。不得将路基处治厚度套入桥面"),
    "隧道": ("分洞口与洞内核制动区磨耗、轮迹和重载作用",
           "定位渗漏、积水及洞口温差，核排水设施与抗滑记录",
           "先核渗漏源和排水，按抗滑与铺装损伤范围比局部修复和功能恢复"),
    "涵": ("核涵顶填土、台背与邻段的差异变形",
          "核进出水口冲刷、渗漏与排水通畅情况",
          "核实涵身和过渡段稳定后再定表面恢复边界"),
}
_UNCLASSIFIED = ("核分车道轴载和轮迹位置","核水损害、温度及排水状态","先核构造物边界和病害层位")
_BASE = {
    "半刚性基层": "对位横缝与基层裂缝，查反射裂缝、层间脱空与进水。若病源在下层，先核基层修复再比再生深度",
    "柔性基层": "分层核轮迹永久变形与含水状态。深层失稳时先核支承，限于可再生层时再试配",
    "刚性基层": "核板缝活动、板底支承与反射裂缝，先定位可再生层和界面",
}
_DECLARATION = re.compile(r"(摘\d+(?:[、与及和至到]摘\d+)*)(?:那段|这段|路段|的)?"
                          r"(?:基层(?:类型)?|结构类型)?(?:均|都)?(?:为|是|改为|更正为|：|:)(半刚性基层|柔性基层|刚性基层)")


def reported_bases(text, rows, warnings):
    """Bind literal claims to unique row references. A newer turn replaces only the named row."""
    counts = Counter(_text(row.get("行号")) for row in rows)
    facts = {}
    for turn in text.splitlines():
        claims = defaultdict(set)
        for match in _DECLARATION.finditer(turn):
            refs = _refs(match[1], "")
            if not refs or any(counts[x] != 1 for x in refs):
                warnings.append("基层陈述未能唯一对应原表行号，未套用。")
                continue
            for ref in refs:
                claims[ref].add(match[2])
        for k, values in claims.items():
            facts[k] = next(iter(values)) if len(values)==1 else "同轮冲突"
    if facts:
        warnings.append("基层陈述仅作复核情景，须核竣工资料、结构分界和钻芯，不更改原表。")
    return facts


def recycling(row, reported):
    base = _text(row.get("基层类型")) or None
    claim = reported.get(_text(row.get("行号")))
    conflict = claim=="同轮冲突" or (base and claim and base!=claim)
    basis = None if conflict else base or claim
    status = ("基层资料冲突，分别追查" if conflict else "补充陈述待核" if claim else
              "原表登记" if base else "基层类型待核")
    gaps = [k for k in ("RDI","PBI") if _score(row,k) is None]
    return dict(基层原列=base,基层陈述=claim,基层核对状态=status,
                基层专项核查=_BASE.get(basis,"核结构图、钻芯和材料试验，再按基层类型分区"),
                分项条件=("、".join(gaps)+"缺测或不可用，先查批次再补测" if gaps else "车辙和跳车分项有值")+
                         "，承载另核同桩荷载与弯沉",
                再生筛选="条件待核，暂不合并" if not basis or conflict else "按所列基层分组复查旧料及结构")


def field_checks(text, rows, data, notes):
    causes = any(k in text for k in ("成因","病因","机理","归因"))
    disease = "病害" in text and any(k in text for k in ("排序","先后","优先"))
    if not (causes or disease):
        return
    for row, item in zip(rows,data,strict=True):
        asset = _text(row.get("构造物"))
        matches = [v for k,v in _INSPECTIONS.items() if k in asset]
        load, weather, action = matches[0] if len(matches)==1 else _UNCLASSIFIED
        types = sorted({_text(row.get(k)) for k in ("病害类型","损坏类型","现场核实病害")} - {""})
        item.update(病害原列="、".join(types) or None,荷载核查=load,环境核查=weather,处治条件=action,
                    主因判定="多来源待对照" if len(types)>1 else "待核")
        if disease:
            item.update(病害位次=None,分层核查="先核危及通行或快速发展的部位，再核深层病源，最后核独立表层功能。"+item["复核项目"])
    if disease:
        notes.append("路段初筛批次只表明先查哪里。各病害需按位置、严重度、发展率与处治依赖另排，缺明细不赋病害位次。"
                     "同址先排即时风险，再查深层病源，最后安排表层恢复。")
    if causes:
        assets=Counter(_text(r.get("构造物")) or "未标构造物" for r in rows)
        notes.append("按原表构造物分列荷载、环境及处治条件，"+"、".join(f"{k}{n}条" for k,n in list(assets.items())[:8])+
                     "。对照同构造、不同荷载或排水条件的单元，核实病害位置和层位后再判断主因。分项评分不能单独定因。")


def performance_checks(text, rows, data, notes):
    if not (any(k in text for k in ("未达","达标","设计预期","绩效"))
            and any(k in text for k in ("材料","工艺","工序","开放交通","归因"))):
        return
    metrics=[k for k in ("PCI","RQI","PQI","RDI","PBI") if k in text]
    for row,item in zip(rows,data,strict=True):
        item.update(材料核查="按同批次定位铺筑范围，核出厂、抽样和复验，同工艺异批次对照",
                    工艺核查="核摊铺温度、压实及层间工序，按同批料不同施工段对照",
                    开放时点核查="对齐完工、养生达标与实际开放日期，核早期车辙位置和通车荷载",
                    主因判定="待核")
        for metric in metrics:
            goal=_score(row,"设计"+metric)
            score=_score(row,metric)
            item["设计"+metric]=goal
            item[metric+"实测减目标分"]=round(score-goal,8) if None not in (score,goal) else None
    notes.append("未达标幅度按同段实测减设计目标核对，须复核评价时点和评分口径。目标缺失不以首次检测替代。"
                 "材料按批次留样复验，工序保留过程检测，开放前核验条件并记录时点。三条路径分开查证，允许并存。")


def reliability_checks(rows, data, notes):
    """Full-scale runs are broken by a duplicate, missing year or changed measurement basis."""
    groups=defaultdict(lambda:defaultdict(list))
    for i,row in enumerate(rows):
        data[i]["同口径连续满分期数"]=None
        key=tuple(_text(row.get(f)) for f in ("路线","管理段","地区","方向","车道"))
        span=tuple(_number(row.get(f)) for f in ("起点m","终点m"))
        year=_year(row)
        if key[0] and key[3] and year and None not in span and span[0]<span[1]:
            groups[key+span][year].append(i)
    longest=0
    for history in groups.values():
        count=0
        previous=None
        for year,indices in sorted(history.items()):
            if len(indices)!=1:
                previous=None
                count=0
                continue
            i=indices[0]
            item=data[i]
            basis=_basis(rows[i],"PCI")
            count=(count+1 if previous==(year-1,basis) else 1) if item.get("PCI")==100 else 0
            item["同口径连续满分期数"]=count
            longest=max(longest,count)
            previous=year,basis
            if count>=2:
                item.update(判别依据="核病害原始清单、图像、设备标定与扣分轨迹。无损须同点复验，缺项或默认值先查采集流程",
                            时机意见="下周期先同桩复测。若证实无损且功能稳定则维持跟踪，若漏记先更正评定再排养护")
    if longest>=2:
        notes.append(f"同址同口径PCI最长连续{longest}期满分。需以原始病害图像和独立复测区分真实无损、漏检及默认填值。"
                     "其他指标波动不能单独证伪PCI，复核前不据满分推迟调查。")
