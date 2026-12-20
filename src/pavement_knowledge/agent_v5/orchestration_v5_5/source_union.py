"""Combine verified, metre-normalized source sheets without changing the input rows."""
from __future__ import annotations

from collections import Counter, defaultdict
from decimal import Decimal, InvalidOperation
import json
import re
from unicodedata import normalize

from .tabular import DIM, FIELDS, NAMES, SCORES, _key, _number, _text

_TRACE = ("原行号", "原文件", "工作表", "文件物理行号", "原表行号", "来源编号", "来源定位")
_TYPES = ("路面", "构造物", "技术等级", "结构层类型")
_MEASUREMENTS = {*FIELDS, *("原表" + f + "等级" for f in SCORES), "长度m", "交通量",
                 "重型车比例", "重车交通量", "极端低温天数", "温度", "车速",
                 "检测面积（平方米）", "路面宽度（米）", "面积", "宽度", "服役年限",
                 "评定等级", "PCI（修补）", "修补后PCI等级", "DR（%）", "DR（修补）", "病害原列", "修补痕迹原列"}
_OBSERVATIONS = _MEASUREMENTS - {"长度m", "面积", "宽度", "检测面积（平方米）", "路面宽度（米）"}
# All other populated columns (including unfamiliar business keys) must agree.
_NOT_BASIS = {*_TRACE, *DIM, "起点m", "终点m", "行号", "来源数量", "_formula_missing",
              "合并待核", "来源编号集", "桩号单位", "长度单位", *_MEASUREMENTS}
_UNKNOWN = {"未知", "不详", "待核", "未记录", "未标明", "未明确", "未填写", "未注明", "公式结果不可用"}
_GENERATED = re.compile(r"[A-Z][A-Z0-9_]*-R[0-9]+-Y(?:[0-9]{4}|NA)(?:-[0-9]+)?", re.I)
_LABEL = re.compile(r"[a-zA-Z0-9\u3400-\u9fff][a-zA-Z0-9\u3400-\u9fff_.-]{0,95}")


def _label(value):
    name = _text(value)
    if (not _LABEL.fullmatch(name) or _GENERATED.search(name)
            or re.search(r"摘[0-9]+", name) and not re.fullmatch(r"摘[0-9]+", name)
            or name in _UNKNOWN or name != normalize("NFKC", name)):
        return ""
    return name


def _prepare(info, raw, aliases, location):
    line = raw["文件物理行号"]
    if isinstance(line, bool) or not re.fullmatch("[1-9][0-9]*", str(line)):
        raise ValueError("缺少可信的文件物理行号。")
    # Do not leave a second spelling of 行号 for tabular._normalize to resolve.
    row = {}
    for key, value in raw.items():
        if key not in aliases:
            aliases[key] = NAMES.get(_key(key), (key, 1))
        name, scale = aliases[key]
        if name in {"行号", "原表行号", "文件物理行号"}:
            continue
        if name in {"冲突字段", "合并待核", "来源数量"}:
            continue
        # _read_table already converts distances and resolves metric aliases. Only
        # normalize unambiguous synonyms here, never multiply a distance again.
        if scale == 1 and name not in raw and name not in row:
            key = name
        row[key] = value
    sid = info["source_id"]
    filename, sheet = info["filename"], info.get("sheet_name")
    year = row.get("年份")
    row.update(原行号=raw.get("行号"), 原文件=filename, 工作表=sheet, 文件物理行号=line,
               原表行号=raw.get("原表行号", line), 来源编号=sid, 来源数量=1, 来源编号集=sid,
               来源定位=f"{sid} {location}!R{line}（{year}）")
    return row


def _site(row):
    place = tuple(_text(row.get(k)) for k in DIM[1:])
    if any(not v and row.get(k) is not None and str(row[k]).strip() for k, v in zip(DIM[1:], place)):
        return None
    start, end = _number(row.get("起点m")), _number(row.get("终点m"))
    if (not place[0] or not place[3] or _UNKNOWN.intersection(place)
            or start is None or end is None or not 0 <= start < end
            or not re.fullmatch(r"[0-9]{4}", str(row.get("年份")))):
        return None
    return (*place, start, end, _text(row.get("路段名称")), _text(row.get("二级单位")),
            _text(row.get("管养单位")))


def _basis(row):
    return frozenset((k, str(v).strip()) for k, v in row.items()
                     if k not in _NOT_BASIS and v is not None and str(v).strip())


def _identity(value):
    """Empty cells may yield. Explicit non-observation and formula failures are evidence."""
    raw = "" if value is None else str(value).strip()
    if not raw:
        return None
    try:
        number = Decimal(raw)
        if number.is_finite():
            return number
    except InvalidOperation:
        pass
    return raw


def _review(reviews, label, row, action, reason, field=None):
    reviews.append({**{k: row[k] for k in _TRACE}, "行号": label, "年份": row.get("年份"),
                    "处理类型": action, "字段": field, "原值": row.get(field),
                    "说明": reason})


def _components(rows):
    """Split unrelated tables without hiding a collision among the remaining sources."""
    if len(rows) == 1:
        return [rows]
    parent = list(range(len(rows)))
    first = {}

    def root(index):
        while parent[index] != index:
            parent[index] = parent[parent[index]]
            index = parent[index]
        return index

    for index, row in enumerate(rows):
        for field in row.keys() & _OBSERVATIONS:
            owner = first.setdefault(field, index)
            parent[root(index)] = root(owner)
    groups = defaultdict(list)
    for index, row in enumerate(rows):
        groups[root(index)].append(row)
    return list(groups.values())


def _merge(group, quality, reviews, compact):
    """Compare every source against the entire set of values, never a rolling winner."""
    first = group[0]
    label = first["行号"]
    fields = sorted({k for r in group for k in r if k in _MEASUREMENTS})
    signatures = defaultdict(list)
    for r in group:
        signatures[tuple((f in r, _identity(r.get(f))) for f in fields)].append(r)
    for copies in signatures.values():
        if len(copies) > 1:
            quality["duplicates"] += len(copies) - 1
            for r in copies:
                _review(reviews, label, r, "重复", "同一观测的相同记录只计一次。")
    resolved, conflicts, complementary = {}, [], []
    if len(signatures) > 1:
        for i, field in enumerate(fields):
            states = {s[i] for s in signatures}
            if len(states) == 1:
                continue
            values = {v for _, v in states if v is not None}
            if len(values) > 1:
                conflicts.append(field)
                resolved[field] = None
                action, reason = "冲突", "原值不一致，该字段不参与统计。"
            else:
                resolved[field] = next((r[field] for r in group if _identity(r.get(field)) is not None), None)
                if compact:
                    complementary.append(field)
                    continue
                action, reason = "互补", "仅保留有来源的原值。"
            for r in group:
                _review(reviews, label, r, action, reason if field in r else "原件无此列。", field)
    if complementary:
        # One typed map per source row, instead of multiplying each source by
        # every column in the other sheet. Conflicts remain separate scalar rows.
        names = "、".join(complementary)
        for r in group:
            cells = {k:r[k] for k in complementary if k in r}
            _review(reviews, label, r, "互补", "原值按列列示。未列出的字段在该来源中无对应列。")
            reviews[-1].update(字段=names,原值=json.dumps(cells,ensure_ascii=False,allow_nan=False,separators=(",",":")))
    first.update(resolved)
    if conflicts:
        first["冲突字段"] = "、".join(conflicts)
        quality["conflicts"] += len(conflicts)
    if any(r.get("_formula_missing") for r in group):
        first["_formula_missing"] = True
    first.update(来源数量=len(group), 来源编号集="、".join(r["来源编号"] for r in group),
                 来源定位="；".join(r["来源定位"] for r in group))
    quality["merged_rows"] += len(group) - 1


def combine_sources(sources, *, compact=False):
    """Return ordered observations, quality counts and a scalar audit ledger.

    input_rows counts expanded records. duplicates counts redundant copies of a
    complete signature. conflicts counts distinct observation-field pairs.
    merged_rows counts all reductions, including duplicates and reconciliations.
    pending counts retained rows requiring review of identity or comparability.
    """
    rows, reviews, aliases = [], [], {}
    labels, generated = Counter(), Counter()
    sites, digests, verified = defaultdict(list), {}, set()
    quality = dict(input_rows=0, output_rows=0, duplicates=0, conflicts=0, merged_rows=0, pending=0)
    for info, records in sources:
        sid = info["source_id"]
        if not re.fullmatch("[A-Za-z][A-Za-z0-9_]*", sid) or sid.upper() in digests:
            raise ValueError("来源编号无效或重复。")
        digests[sid.upper()] = info.get("sha256")
        location = json.dumps([info["filename"], info.get("sheet_name")], ensure_ascii=False, separators=(",", ":"))
        for raw in records:
            row = _prepare(info, raw, aliases, location)
            rows.append(row)
            labels[_text(row["原行号"]).casefold()] += 1
    quality["input_rows"] = len(rows)
    for row in rows:
        label = _label(row["原行号"])
        if not label or labels[label.casefold()] > 1:
            year = str(row.get("年份"))
            year = year if re.fullmatch("[0-9]{4}", year) else "NA"
            base = f'{row["来源编号"]}-R{row["文件物理行号"]}-Y{year}'
            # Old supporting documents may already reference a label that looks
            # generated. Reserve it even though it cannot be used as a public ID.
            while True:
                generated[base] += 1
                label = base if generated[base] == 1 else f"{base}-{generated[base]}"
                if label.casefold() not in labels:
                    break
        row["行号"] = label
        if row.pop("_repeat_verified",False):
            verified.add(label)
        site = _site(row)
        if site is None:
            if len(digests) < 2:
                continue
            # A byte-identical re-upload of the same sheet and physical row is
            # identifiable even without a direction. Never infer it from a label.
            digest = digests[row["来源编号"].upper()]
            same_bytes = digest and re.fullmatch("[a-fA-F0-9]{64}", digest)
            site = (digest if same_bytes else label, row["工作表"], row["文件物理行号"],
                    tuple(row.get(k) for k in (*DIM, "起点m", "终点m")))
            row["合并待核"] = "路线、方向、年份或桩号不完整，未按空间位置归并。"
        sites[site].append(row)

    removed = set()
    for site_rows in sites.values():
        if len(site_rows) == 1 and not site_rows[0].get("合并待核"):
            continue
        groups = defaultdict(list)
        for row in site_rows:
            groups[str(row.get("年份"))].append(row)
        changed = [k for k in _TYPES if len({_text(r.get(k)) for r in site_rows}) > 1]
        for annual in groups.values():
            cohorts = defaultdict(list)
            for row in annual:
                cohorts[_basis(row)].append(row)
            components = [chunk for cohort in cohorts.values() for chunk in _components(cohort)]
            for group in components:
                reason = group[0].get("合并待核", "")
                if changed:
                    reason += "同址" + "、".join(changed) + "变化或缺项，分开核对。"
                if len(cohorts) > 1:
                    reason += "同址同年检测口径、属性或业务信息不同，保留各原件。"
                if len(components) > len(cohorts):
                    reason += "缺少共同观测分项，不能仅凭位置拼接不同业务表。"
                if len(group) > 1:
                    origins = Counter(r["来源编号"] for r in group)
                    if any(origins[r["来源编号"]] > 1 and r["行号"] not in verified for r in group):
                        reason += "同一来源有多条同键记录，无法唯一匹配。"
                    else:
                        _merge(group, quality, reviews, compact)
                        removed.update(r["行号"] for r in group[1:])
                if reason:
                    for row in group:
                        if row["行号"] not in removed:
                            row["合并待核"] = reason
                            quality["pending"] += 1
                            _review(reviews, row["行号"], row, "待核", reason)

    output = [r for r in rows if r["行号"] not in removed]
    quality["output_rows"] = len(output)
    return output, quality, reviews
