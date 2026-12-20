"""A model selects local read-only joins. No model-supplied field, value, path or assertion."""
from __future__ import annotations

from collections import Counter, defaultdict
from dataclasses import dataclass
from decimal import Decimal
import re

from .diagnosis import _score
from .evidence_tasks import enrich, registered_status
from .tabular import _text

TITLE = "委托事项逐段核验"
_LOCATION = ("行号","原表行号","文件物理行号","年份","路线","管理段","地区","方向","车道","起点m","终点m","长度m")
_SCORES = ("PQI","PCI","RQI","RDI","PBI","SRI","PSSI")
_LABELS = ("路面","构造物","技术等级","原表PQI等级","原表PCI等级")
_MISSING = {"","空白","—","-","－","未提供","未记录","未知","缺测","未检测","未核","公式结果不可用"}


@dataclass(frozen=True)
class Review:
    fields: tuple[str,...]
    owner: str
    rule: str
    action: str


# Each requirement specifies evidence to inspect, not a predicate authorizing work.
REVIEWS = {
    "计划变更与交接": Review(("变更前版本","变更后版本","交付引用版本","交付对应行号","变更依据","交接签收依据","审批状态","在途变更"),"计划与交付复核岗",
        "仅按唯一行号与明确对应关系核引用。引用后版仍须核生效范围，不能据版本标签认定变更已批准或已签收。",
        "计划岗追溯前后版和变更依据，交付岗核清单引用及影响范围，接收岗核签收和未结事项。"),
    "引用时效": Review(("分析起年","分析止年","计划年度","编制截止日","资料可用日"),"计划资料岗",
        "分析周期按起止年含端点核对。检测年和标准施行日均不能代替报告选期，年差不能直接判过期。",
        "核报告原件选期、年度计划引用版本及资料实际可用日，晚于编制截止日的记录仅供后续复核。"),
    "病害定位": Review(("病害桩号m","轮迹位置","车辙深度","检测日期","检测方法"),"现场检测岗",
        "RDI和区间均值不能确定病害点、轮迹带或槽深。区间外及边界点先核桩号基准和归属。",
        "同向同车道复位轮迹断面，分列左右轮迹槽深及单位，核设备标定、横断面原始曲线与重复测量偏差。"),
    "检测间隔": Review(("检测日期","检测批次","检测方法","评分版本"),"检测计划岗",
        "按同址观测年差核对，缺年不等于漏检。没有约定间隔时不判超期。",
        "先查缺年原始批次。若超约定间隔或同口径下降持续且现场风险已核，优先加密；反之保留原周期并复查。"),
    "分项一致性": Review(("PQI","PCI","RQI","原表PQI等级","原表PCI等级"), "检测复核岗",
        "比对原列等级及分项差，综合分与分项不同不证明错评。", "复核原始病害量、评分版本和分项权重，再复算综合分。"),
    "属性更正": Review(("路面","构造物","竣工路面类型","资产构造物","现场核实单"),"资产与现场复核岗",
        "表面分数不能证实结构或构造物标错。保留原归类，未核前不据此更改工法。","对齐竣工图、桥涵台账与现场定位，核准后另立更正版本。"),
    "预防养护": Review(("PCI","RQI","现场病害类型","病害深度","结构检测结论","适用判据"),"养护技术岗",
        "表面指标只支持初筛。若结构稳定、病害浅且符合适用条件，可比较预防处治。若有深层损坏，转入修复调查。",
        "逐段核裂缝深度、变形、排水和承载，再核对候选工法的适用范围。"),
    "结构与工艺": Review(("路面","基层类型","结构层厚度","弯沉原列","结构检测结论","材料试验"),"结构检测岗",
        "面层名称不能代替基层类型。基层稳定时比较表层修复与再生材料适配，承载不足时先核补强或基层处治。",
        "分结构和接缝位置布设同桩检测，核温度、荷载及设备口径，再以钻芯、承载与材料试验复核。"),
    "寿命与处治路径": Review(("弯沉原列","车辙深度","轴载","交通量","结构检测结论","恢复幅度","衰减参数","失效界限"),"规划与结构检测岗",
        "补强路径先核承载不足和结构恢复。铣刨加铺路径先核病害是否限于面层。按同一失效界限比较达到界限的时间。",
        "先按方向核轴载和重车占比，配对历年实测弯沉、车辙及干预时间。缺多期实测和恢复参数时不报寿命差。"),
    "缺测与补测": Review(("检测批次","检测日期","原始记录编号","检测单位","复核记录"),"检测资料岗",
        "区分未测与未归档。有批次底稿先追档核值，确认未测或原记录不可恢复时列入补测。", "按同址、同向、同车道和测年核原始记录。资料岗追档，检测岗复测，复核岗确认入库。"),
    "荷载与归因": Review(("轴载","重车比例","交通量","结构类型","施工日期","养护记录","检测方法"),"交通调查与检测岗",
        "同向同结构匹配低荷载对照，比较单位时间降幅。缺轴载、同期干预及对照不能分离荷载、老化或测量影响。",
        "优先复测降幅大的分项。若荷载增长与持续超出对照的降幅同时成立，再评估加密频次。"),
    "档案与版本": Review(("档案编号","归档版本","原始记录编号","变更日期","变更依据","复核记录"),"档案岗",
        "检测年份不代表改造时间。分别查变更前后分项原件、版本、生效日期和接收记录。","按路线方向、车道和区间双向追溯，补齐缺版后再合并索引，原值独立保留。"),
    "结构清单对照": Review(("基层类型","结构层厚度","年报结构层类型","竣工图编号"),"年报复核岗",
        "面层与结构层分列。逐行核竣工图和年报基础信息，任一侧缺失均不能判一致。","按层位记录材料与厚度，核改造时间、年报版本和变更依据。"),
    "独立签认": Review(("资料来源","出具单位标识","报告编号","抽检委托依据","复核人","签认授权","复核资格","回避记录"),"质量复核岗",
        "来源或授权待核时暂不作为独立签认依据。自检与独立抽检分列。来源无法追溯、角色冲突或关键数据异常时启动独立复核。",
        "回查盖章报告、委托关系、抽样单和授权范围。由独立复核岗核实原始记录或组织同点复测。"),
    "完工与责任": Review(("项目编号","施工日期","完成状态","验收批次","验收凭证","责任条款","责任起止日"),"合同及验收岗",
        "检测年、施工年与验收年分列。缺验收和责任条款时不以检测年判完工、归属年度或费用责任。","分项目对齐验收、移交与缺陷责任期，再按发生时点和有效条款核定归属。"),
    "计划执行偏差": Review(("项目编号","计划内容","计划工期","计划起点m","计划终点m","完成内容","实际工期","验收凭证"),"计划复核岗",
        "以原计划清单为母表，按项目核内容及全区间，另列交集、计划未实施与计划外部分。","核变更单生效时间、应急任务和实际完成凭证，再区分批准调整与未解释偏离。"),
    "估算与结算": Review(("施工图预算","检测估值","工程量单位","金额单位","计量记录","变更单","支付凭证"),"造价复核岗",
        "偏差按检测估值减施工图预算，偏差率以非零同口径预算为分母。估值仅作对照，不代替支付结算。",
        "先核净工程量和单价口径。按有效变更单分出合理增减，未配对的计量与签认差异列为待核，按约定幅度复查。"),
    "资金与分期": Review(("项目编号","分配额度","实施年度","施工窗口","养护措施","措施单价","净工程量"),"资金计划岗",
        "先查分段额度和窗口。确认未获资金的项目后置，额度未知另列，不能据年度总额认定分段可用。",
        "同一作业面先核重合量和工序依赖。分开列资金缺口、计划量与覆盖量，再按年度和可实施性复核。"),
    "设计与复测": Review(("设计指标","设计目标值","验收值","验收日期","检测方法","施工日期"),"设计与验收岗",
        "按同一指标和口径比较设计、验收与复测。恢复差为复测减处治前值，设计偏差为复测减设计目标。","核时点和评分版本。只用有对应目标与可比复测值的单元计算达标率，另列未核数量。"),
    "标准适用": Review(("路面","技术等级","标准版本","适用条款","审核状态"),"规范复核岗",
        "仅作随件字段对照。节选提到调查方式或指标名，不能推出完整指标清单或工法门槛。","逐条定位版本、原文、适用对象和审核状态。缺项先核条文适用条件，再确定是否漏测。"),
    "开放通行": Review(("开放范围","开放时段","安全评估","质量复核","交通防护","应急通道","放行依据"),"现场安全复核岗",
        "按拟开放范围追查现场安全评估、质量与防护复核及放行记录。路况分和签认登记不能证明已具备开放条件。",
        "逐段对照评估时点、作业面恢复、临时防护和应急通道。关键记录缺失时标为待核，移交现场有权限人员复查，不出具放行意见。"),
    "交接条件": Review(("工序编号","交接标准","移交限值","检验批次","实测记录","接收记录"),"工序交接复核岗",
        "逐项查上道工序交接表的对象、单位、限值方向和复验记录。通用路况评分不能代替移交标准。",
        "未取到限值时先标待核。破损需核修复与基层交接，平整度需核摊铺与成品检验；确认偏差后再列返修和复验。"),
    "投入与效果": Review(("项目编号","实际投入","净工程量","施工日期","处治前评分","处治后评分","目标值"),"计划与评价岗",
        "按同段同口径比较处治前后与目标。投入强度按可核金额除以净工程量，目标偏差按复测值减目标值。",
        "先核施工与检测先后、覆盖范围及漏项，再查病害层位、荷载变化和材料质量。单期低分不能判高投入低效，缺基线时分列追查。"),
    "跨站调配": Review(("养护站","上报时间","病害位置","现场风险","检测班组","可用库存","材料需求"),"调度复核岗",
        "地区、方向不直接等同养护站。先以管辖清单映射到站，按实际有效长度汇总，站内不得重复累计方向和地区小计。",
        "检测优先核现场风险大且证据不足的段。材料优先给已核实病害、具备作业条件且库存缺口大的站。同级按上报时间，缺时间不强排。"),
    "变更与追溯": Review(("上报原值","现场核实值","复核日期","更正依据","更正版本","影响项目"),"资料复核岗",
        "保留原报值便于复原审批依据，但偏差可能传入费用和效果基线。核实后另发更正版可修正后续判断，需同步重算受影响的排序和评价。",
        "复核前并列原值和口述差异，待同桩原件核准后另立版本、登记影响项目并回查既有决定。不能把更正产生的差值当作养护改善。"),
}
FIELDS = frozenset(k for spec in REVIEWS.values() for k in spec.fields)
_IDENTITIES = {"复核人","检测单位","出具单位标识","签认授权","复核资格","回避记录"}


def work_list(raw, allowed):
    if not isinstance(raw,list) or len(raw)>2 or not all(type(k) is str and k in allowed and k in REVIEWS for k in raw):
        return ()
    return tuple(dict.fromkeys(raw))


def _present(row,key):
    if key in _SCORES:
        return _score(row,key) is not None
    return _text(row.get(key)) not in _MISSING


def _score_card(row, item):
    for metric in _SCORES:
        if metric in row:
            item[metric] = _score(row,metric)
    for left,right in (("PQI","PCI"),("RQI","PCI")):
        a,b = item.get(left),item.get(right)
        if a is not None and b is not None:
            item[left+"减"+right] = float(Decimal(str(a))-Decimal(str(b)))
    p,q = "原表PQI等级","原表PCI等级"
    different = _text(row.get(p)) != _text(row.get(q))
    item["等级对照"] = ("原列分级不同" if different else "原列分级相同") if all(
        _present(row,k) for k in (p,q)) else "原等级不齐，未反推"


def _pair(row,item,name):
    pairs = {"属性更正":(("路面","竣工路面类型"),("构造物","资产构造物")),
             "结构清单对照":(("基层类型","年报结构层类型"),)}
    for a,b in pairs.get(name,()):
        item[a+"对照"] = ("同名" if _text(row[a])==_text(row[b]) else "原列不同，核对口径") if (
            _present(row,a) and _present(row,b)) else "两侧未配齐"
    if name == "估算与结算" and all(_present(row,k) for k in ("工程量单位","施工图预算","检测估值")):
        from .tabular import _number
        budget,value = (_number(row[k]) for k in ("施工图预算","检测估值"))
        if budget is not None and value is not None and budget>=0 and value>=0 and _text(row.get("金额单位")) in {"元","万元"}:
            item["偏差"] = round(value-budget,6)
            item["金额单位"] = row["金额单位"]
            item["偏差率百分数"] = round((value-budget)*100/budget,4) if budget else None


def _corrections(requests,rows):
    """Keep a uniquely identified, bounded user statement separate from the source."""
    refs = Counter(_text(r.get("行号")) for r in rows)
    claims = defaultdict(list)
    for turn in requests[1:]:
        for clause in re.split(r"[，,；;。\n]",turn):
            if not 1<=len(clause)<=120:
                continue
            for ref in re.findall(r"摘\d+|第\d+行",clause):
                if refs[ref]==1:
                    claims[ref].append(clause)
    return claims


def execute(actions,rows,requests):
    """Return a table of audit prerequisites. Presence does not verify a document."""
    tasks = work_list(list(actions),REVIEWS)
    if not rows or not tasks:
        return None
    notes, output = [], []
    private = bool({"独立签认","计划变更与交接"}.intersection(tasks))
    corrections = {} if private else _corrections(requests,rows)
    subject = "".join(requests).upper()
    same_metric = [m for m in ("PQI","PCI") if m+"等级" in subject and
                   any(word in subject for word in ("对应","匹配","同一指标","分值与","数值与","评分与"))]
    focus = same_metric[0] if len(same_metric)==1 and not any(
        m in subject for m in ("PQI","PCI") if m not in same_metric) else ""
    for name in tasks:
        spec = REVIEWS[name]
        missing = Counter()
        different = paired = 0
        own_grade = focus if name=="分项一致性" else ""
        fields = (focus,"原表"+focus+"等级","评分版本") if own_grade else spec.fields
        for r in rows:
            item = {k:r[k] for k in (*_LOCATION,*_LABELS) if k in r}
            item.update(核查事项=name,建议复核岗位=spec.owner)
            absent = [k for k in fields if not _present(r,k)]
            if name=="缺测与补测":
                measured = [k for k in _SCORES if k in r or k in requests[0]]
                unavailable = [k for k in measured if not _present(r,k)]
                item["缺测指标"] = "、".join(unavailable) or "所核列未见空值"
                item["追查路径"] = ("先核批次原件，无法恢复时补测" if unavailable else "保留原列，核实来源")
                absent.extend(unavailable)
            for k in fields:
                if _present(r,k) and k not in _SCORES:
                    sensitive = private or k in _IDENTITIES or k.endswith(("编号","版本","依据","记录"))
                    item[k] = "有登记，权限待核" if sensitive else r[k]
            missing.update(absent)
            item.update(未核字段="、".join(absent) or "列值齐，原件待核",
                        核验状态="缺字段待核" if absent else "记录齐，待核原件",复核办法=spec.action)
            claim = corrections.get(_text(r.get("行号")))
            if claim and name not in {"独立签认","引用时效","病害定位","检测间隔"}:
                item["用户补充待核"] = "；".join(claim[-3:])
            _score_card(r,item)
            if own_grade:
                has_score, has_label = _present(r,focus), _present(r,"原表"+focus+"等级")
                item.update(核对指标=focus,等级对照="分数与原等级同列可查，分界待核" if has_score and has_label
                            else "分数缺项" if not has_score else "原等级缺项",
                            复核办法="按检测当期适用评分版本逐项核分级区间及端点，不以其他分项等级代核")
                paired += int(has_score and has_label)
            _pair(r,item,name)
            paired += item["等级对照"] in ("原列分级不同","原列分级相同")
            different += item["等级对照"]=="原列分级不同"
            output.append(item)
        headline = f"{name}逐段核验{len(rows)}条。"
        if own_grade:
            headline += f"{focus}与原表同指标等级同时有值{paired}条。"
        elif name in ("分项一致性","预防养护"):
            headline += f"原列PQI与PCI等级配对{paired}条。"
            headline += f"其中等级不同{different}条。" if paired else "不能判断等级是否一致。"
        if missing:
            headline += ("原表缺项数为" if name=="引用时效" else "待核字段及缺项数为")+"、".join(f"{k} {n}条" for k,n in missing.most_common(7))+"。"
        else:
            headline += "字段有记录，原件及适用性仍待核。"
        detail = enrich(name,requests,rows,output[-len(rows):],_present)
        if own_grade:
            notes.append(headline+"按检测当期适用的分级界线和端点逐段重核，缺少经核实的分级依据，不能认定错级。")
        else:
            notes.append(headline + detail + spec.rule + spec.action)
    return dict(applicable=True,complete=False,rows=output,summary="\n".join(notes),
                warnings=[],evidence={"row_count":len(output),"needs_review":True})


def catalogue(requests):
    """Offer only audits with an identifiable object in the active user commission."""
    subjects = {
        "计划变更与交接":("计划变更","计划修订","交接待办","交付清单","交付版本","交接底稿","计划前版","养护安排已调整"),
        "引用时效":("报告周期","分析时段","分析周期","检测年度","年度计划引用","过期数据","数据时效","过时","编制依据"),
        "病害定位":("轮迹","定位复测","同点复测","车辙位置","病害点位"),
        "检测间隔":("检测周期","加密建议","加密检测","检测频次","复测间隔"),
        "分项一致性":("综合分","分项一致","分项等级","评级","等级差","指标冲突","分项背离","等级矛盾"),
        "属性更正":("类型标注","属性更正","构造物类型","路面类型差异"),
        "预防养护":("预防性养护","预防养护","预防处治","功能性处治"),
        "结构与工艺":("承载","工艺","基层","结构强度","层位","补强","弯沉"),
        "寿命与处治路径":("设计寿命","大修阈值","提前大修","使用年限","剩余寿命"),
        "缺测与补测":("补测","缺测原因","追档","漏测","漏填"),
        "荷载与归因":("超载","轴载","归因","重载","交通量增长"),
        "档案与版本":("档案","归档","资料版本","跨版本"),
        "结构清单对照":("结构层","结构清单","竣工图"),
        "独立签认":("签认","补签","独立复核","独立检测","复核人选","复核人资格"),
        "完工与责任":("责任期","保修","缺陷责任","完工确认"),
        "计划执行偏差":("执行偏差","实际进度","计划偏差","执行情况"),
        "估算与结算":("决算","结算","计量偏差","造价偏差"),
        "资金与分期":("分期","资金归属","资金缺口","额度归属","资金节奏"),
        "设计与复测":("设计偏差","复测值","验收值","设计指标"),
        "标准适用":("标准适用","规范适用","条文适用","适用性","分级标准"),
        "开放通行":("开放通行","放行条件","恢复通行","开放交通"),
        "交接条件":("工序交接","上道工序","移交标准","交接检查"),
        "投入与效果":("投入效果","投入大","绩效偏差","效益偏差","养护效果评价"),
        "跨站调配":("跨站","各站","养护站"),
        "变更与追溯":("现场核实","上报偏差","上报数据","保留原值","更正记录"),
    }
    def grams(text):
        words = re.findall(r"[一-龥]+",text)
        return {word[i:i+2] for word in words for i in range(len(word)-1)}
    query = grams(" ".join(requests))
    docs = {name:grams(" ".join((name,*r.fields,r.rule,r.action))) for name,r in REVIEWS.items()}
    frequency = Counter(term for doc in docs.values() for term in doc)
    def relevance(name):
        subject = REVIEWS[name]
        lexical = sum(1/frequency[k] for k in query & docs[name])
        anchored = sum(len(k) for k in subject.fields if len(k)>=3 and not k.isascii() and any(k in q for q in requests))
        return lexical + anchored
    candidates=[name for name,spec in REVIEWS.items() if any(
        word in turn for turn in requests for word in (name,*subjects.get(name,()),
            *(k for k in spec.fields if len(k)>=4 and not k.isascii())))]
    return sorted(candidates,key=relevance,reverse=True)[:6]


def verify(receipt, tasks, rows):
    """Check the full (task, physical row) relation before publishing any row."""
    items=receipt.get("rows") if isinstance(receipt,dict) else None
    if not isinstance(items,list) or len(items)!=len(tasks)*len(rows) or not rows:
        raise ValueError("未逐段核验")
    for index,item in enumerate(items):
        name=tasks[index//len(rows)]
        src=rows[index%len(rows)]
        if (not isinstance(item,dict) or item.get("核查事项")!=name
                or item.get("建议复核岗位")!=REVIEWS[name].owner
                or any(item.get(key)!=src.get(key) for key in _LOCATION)
                or any(item.get(k)!=_score(src,k) for k in _SCORES if k in src)):
            raise ValueError("证据来源不匹配")
        if name=="计划变更与交接" and any(item.get(k)!=v for k,v in registered_status(src).items()):
            raise ValueError("审批或在途登记与来源不匹配")
