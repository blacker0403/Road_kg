"""Checks on scoped observations, keeping declared assumptions separate."""
from collections import defaultdict
from decimal import Decimal, ROUND_HALF_UP
import re

from .review_scope import completed_projects
from .row_selection import POINT_UNITS
from .scope import _DIRECTION


def precision_plan(question, fields):
    """Bind a precision to the named fields in its clause."""
    result = {}
    for clause in re.split("[，,。；;\n]", question):
        precision = re.search(r"(?:四舍五入|取整|保留|精确到)(?:到|为|至)?\s*(整数|[零一二两三四五六七八九0-9]位小数|$)", clause)
        if not precision or (not precision[1] and "取整" not in clause):
            continue
        spec = precision[1]
        places = 0 if not spec or spec == "整数" else "零一二三四五六七八九".find(spec[0].replace("两", "二"))
        if places < 0:
            places = int(spec[0])
        names = [f for f in fields if f.removesuffix("原列") in clause]
        result.update(dict.fromkeys(names or fields, places))
    return result


def precision_columns(row, plan):
    for field, places in plan.items():
        raw = row.get("_raw", {}).get(field, str(row[field]) if row.get(field) is not None else None)
        row[field+"原值"] = raw
        value = None
        if row.get(field) is not None:
            rounded = Decimal(raw).quantize(Decimal(1).scaleb(-places), rounding=ROUND_HALF_UP)
            value = float(rounded) if places else int(rounded)
        row[field + (f"保留{places}位小数" if places else "整数")] = value


def direction_checks(rows, fields, dimensions, units, warnings):
    groups = defaultdict(list)
    for r in rows:
        groups[tuple(r.get(k) for k in (*dimensions, "起点m", "终点m") if k != "方向")].append(r)
    missing = set()
    paired = 0
    for key, group in groups.items():
        by_direction = {r.get("方向"):r for r in group}
        absent = {"上行", "下行"} - by_direction.keys()
        missing.update(absent)
        if absent or len(group) != 2 or any(x in (None,"") for x in (key[0], key[1], *key[-2:])):
            for r in group:
                r["双向核查"] = "缺" + "、".join(sorted(absent)) if absent else "区间或配对不唯一"
            continue
        a,b = by_direction["上行"], by_direction["下行"]
        paired += 1
        for r in group:
            r["双向核查"] = "同区间配对"
            r["对向行号"] = (a if r is b else b)["行号"]
            for f in fields:
                keys = [units[f], "路面", "构造物"] + (["PCI口径"] if f == "PCI" else [])
                valid = all(a.get(k)==b.get(k) for k in keys) and None not in (a.get(f),b.get(f))
                r[f+"上行减下行"] = round(a[f]-b[f], 8) if valid else None
                if not valid:
                    warnings.add(f"{f}双向值缺失或口径不同，未作差。")
    note = f"同年同路线、管理范围、车道及起终桩双向配对{paired}组。"
    if paired != len(groups):
        label = "缺" + "、".join(sorted(missing)) + "记录" if missing else "配对不唯一或定位不全"
        note += f"其中未配对区间{label}，仅列所见方向，不能合并编报双向需求。"
        warnings.add("双向记录未完整配对。")
    return note


def field_checks(question, data, details, fields, present, warnings):
    notes = []
    if any("方向核对" in r for r in details):
        statuses = [r["方向核对"] for r in details if "方向核对" in r]
        notes.append("方向按上行、下行、全幅核对，" +
                     "、".join(f"{s}{statuses.count(s)}条" for s in ("已识别","缺失","取值待核","来源冲突")) + "。")
        if any(s != "已识别" for s in statuses):
            warnings.add("方向缺失、冲突或未识别的记录保留原行，需对照项目字典和检测原件。")
    if completed_projects(question):
        unknown = sum(not r.get("完工状态") for r in data)
        if unknown:
            notes.append(f"{unknown}条缺完工状态，检测年份不能证明已完工，待核项目台账或验收记录。")
            warnings.add("完工依据缺失。")
        notes.append(f"明确已完工{sum(r.get('完工核查')=='已完工' for r in details)}条。")
    if "路面等级" in question or re.search("分项.{0,12}等级|等级.{0,12}分项", question):
        labels = ["路面等级"] if "路面等级" in question else []
        labels.extend("原表"+f+"等级" for f in fields if "路面等级" not in question or "原表"+f+"等级" in present)
        for k in labels:
            if k not in present:
                notes.append(f"未提供{k}列。")
                warnings.add(f"缺少{k}字段。")
            else:
                filled = sum(bool(r.get(k)) for r in data)
                notes.append(f"{k}已填{filled}条、未填{len(data)-filled}条。")
            for r in details:
                r[k+"填报"] = "未提供列" if k not in present else "已填" if r.get(k) else "未填"
        notes.append("评分有值不代表等级已填。各分项等级分别核对，不能仅凭分数差认定等级矛盾。")
    return notes


_NUMBER = r"\d+(?:\.\d+)?"
_LABEL = r"[A-Z\u4e00-\u9fff0-9-]{0,63}\d"


def paired_thresholds(question, data, fields, warnings):
    """Bind ordered hypothetical observations to explicit source IDs and verify quoted scores."""
    match = re.search(r"(桥头|结构物|桥梁)\s*([A-Z]+)分别为\s*([\d.、，,\s]+)", question)
    if not match or match[2] not in fields or "阈值" not in question:
        return [], ""
    subject, f, values = match.groups()
    scores = re.findall(_NUMBER, values)
    clause = re.split(r"[。；\n]", question[match.end():])[0]
    clause = clause.split("取", 1)[-1]
    sources = defaultdict(list)
    for row in data:
        sources[row["行号"].upper()].append(row)
    # Extract the IDs from the commission, never substitute row offsets.
    refs = re.findall(r"(?:取|为|、|，|,|^)\s*("+_LABEL+r")的\s*("+_NUMBER+")", clause)
    if len(refs) != len(scores) or len(set(k for k,_ in refs)) != len(refs):
        warnings.add("假设值和引用行未能逐项对应。")
        return [], "请核对假设值顺序与路面行号。"
    limits = {}
    for line in question.splitlines():
        local = re.findall(r"(?:[:：、，,]|^)\s*("+_LABEL+r")(?:路段|段)?阈值(?:为|改为)?\s*("+_NUMBER+")", line)
        uniform = re.findall(r"阈值(?:统一为|为|改为)\s*("+_NUMBER+")", line)
        if local:
            if "分段阈值" in line:
                limits.clear()
            limits.update(local)
        elif uniform:
            limits = dict.fromkeys((k for k,_ in refs), uniform[-1])
    output, notes = [], []
    for (label, quoted), score in zip(refs, scores):
        candidates = sources[label]
        row = candidates[0] if len(candidates)==1 else {}
        observed = row.get(f)
        limit = limits.get(label)
        valid = (observed is not None and Decimal(str(observed)) == Decimal(quoted)
                 and row.get(f+"单位") in (None, "", "分", "百分制", "分值"))
        diff = Decimal(quoted)-Decimal(score) if valid else None
        state = "待核"
        if diff is not None and limit is not None:
            state = "超过" if abs(diff)>Decimal(limit) else "低于" if abs(diff)<Decimal(limit) else "等于"
        else:
            warnings.add(f"{label}行号、引用值、单位或分段阈值待核。")
        output.append({"类型":"假设分列核验", "行号":row.get("行号",label), "路面"+f:observed,
                       "假设"+subject+f:float(score), "路面减"+subject:float(diff) if valid else None,
                       "绝对差":float(abs(diff)) if valid else None, "分列阈值":float(limit) if limit else None,
                       "阈值判定":state})
        notes.append(f"{label}绝对差{abs(diff):f}分，{state}阈值{limit}分。" if state!="待核" else f"{label}待核。")
    exceeded = any(r["阈值判定"]=="超过" for r in output)
    draft = ("建议分列，便于追溯超阈值位置，增加逐项复核工作量。" if exceeded else
             "未见可确认的超阈值项，保留分项核对表，等值边界按合同复核。")
    return output, "按委托假设试算。" + "".join(notes) + "审阅稿：" + draft + "仅列路面均值可简化审核，但会掩盖局部差异。支付前核合同与实测依据。"


def direction_field(row, record):
    """Check labels against the same vocabulary used for filters, without remapping."""
    value = row.get("方向")
    status = ("来源冲突" if "方向" in row.get("_conflict_fields", ()) else "缺失" if not value
              else "已识别" if _DIRECTION.fullmatch(value) else "取值待核")
    record["方向核对"] = status
    if status == "缺失":
        missing = [v for v in record.get("缺项", "").split("、") if v and v != "无"]
        record["缺项"] = "、".join(dict.fromkeys([*missing, "方向"]))


def _spatial_difference(data, field):
    keys = ("年份","路线","管理段","地区","方向","车道","路面","构造物","PCI口径")
    if (len(data) < 2 or any(len({r.get(k) for r in data}) != 1 for k in keys)
            or any(not data[0].get(k) for k in ("年份","路线","方向"))
            or any(r.get(field) is None or r.get("起点m") is None or r.get("终点m") is None
                   or r["起点m"] >= r["终点m"] for r in data)):
        return ""
    records = sorted(data, key=lambda r:r["起点m"])
    if any(x["终点m"] != y["起点m"] for x,y in zip(records,records[1:])):
        return ""
    values = [Decimal(str(r[field])) for r in records]
    delta = values[-1] - values[0]
    steps = [y-x for x,y in zip(values,values[1:])]
    trend = ("逐段下降" if max(steps)<0 else "逐段上升" if min(steps)>0
             else "各段相同" if max(steps)==min(steps)==0 else "有持平或波动")
    return (f"按桩号递增，{field}从{values[0]:f}到{values[-1]:f}，{trend}，"
            f"末段减首段{delta:+f}分。此处为空间对比。")


_STATED_MEAN = re.compile(r"(?<![A-Z])([A-Z]{2,5})(?:的)?(?:算术|等权)?(?:平均值|均值)"
                          r"(?:为|是|=|约为|取|改为|更正为)?\s*(\d{1,3}(?:\.\d{1,8})?)(?![\d.%％])")


def check_means(question, data, aggregates, fields, warnings):
    """Compare once at the precision of the claim, before formatting the output mean."""
    claims = {}
    for line in question.splitlines():
        current = defaultdict(set)
        for field,value in _STATED_MEAN.findall(line):
            if field in fields and field.isascii() and Decimal(value) <= 100:
                current[field].add(value)
        claims.update(current)
    notes = []
    for field, values in claims.items():
        groups = [g for g in aggregates if field+"均值" in g]
        if len(values)!=1 or len(groups)!=1 or groups[0].get("记录数")!=len(data):
            warnings.add(f"{field}口述均值未唯一对应原表分组，未合并比较。")
            continue
        numbers = [Decimal(str(r[field])) for r in data if r.get(field) is not None]
        if (not numbers or any(not 0<=n<=100 for n in numbers)
                or any(r.get(field+"单位") not in POINT_UNITS or field+"单位" in r.get("_conflict_fields",())
                       for r in data)):
            warnings.add(f"{field}缺有效分值或单位待核，未对照口述均值。")
            continue
        stated = Decimal(next(iter(values)))
        computed = (sum(numbers)/len(numbers)).quantize(stated,rounding=ROUND_HALF_UP)
        gap = computed-stated
        groups[0].update({field+"陈述均值":float(stated), field+"同精度复算":float(computed),
                          field+"复算减陈述分":float(gap)})
        notes.append(f"{field}口述均值{stated:f}，按{len(numbers)}条有效值复算{computed:f}，复算减口述{gap:+f}分。")
        if gap:
            warnings.add(f"{field}口述均值与原表复算不一致，保留原表结果。")
        if "摘要" in question and "逐段" in question:
            notes.append(f"摘要初稿　{len(data)}条记录中{field}有效{len(numbers)}条，等权均值{computed:f}分。"
                         +_spatial_difference(data,field))
            if "等级" in question:
                notes.append("等级按原列复核，未推定组合等级。")
            if any(k in question for k in ("取舍","比较","两种","选择")):
                notes.append("建议正文列均值和段间差异，附逐段表。单列均值便于快审，但会掩盖局部差异。"
                             "时间受限时先阅正文，确定处置范围前回看逐段表。")
    return notes
