"""Check a user-supplied, two-control chainage translation without moving evidence."""
from collections import Counter, defaultdict
from decimal import Decimal, InvalidOperation

FIELDS = ("基准点编号","基准点桩号m","校核点编号","校核点桩号m","断链核验","桩号编码规则")


def _metres(value):
    try:
        x = Decimal(str(value).strip())
    except InvalidOperation:
        return None
    return x if x.is_finite() and 0<=x<10**10 and x.as_tuple().exponent>=-6 else None


def _segment(row):
    info = row.get("_station", {})
    ids = tuple(info.get(k) for k in ("基准点编号","校核点编号"))
    a,b,start,end = map(_metres,(info.get("基准点桩号m"),info.get("校核点桩号m"),
                                  row.get("起点m"),row.get("终点m")))
    if (not all(ids) or ids[0]==ids[1] or any(k in {"未知","待核","未记录"} for k in ids)
            or info.get("断链核验")!="无断链" or not info.get("桩号编码规则")
            or None in (a,b,start,end) or not a<=start<end<=b or row.get("_conflict")):
        return None
    return ids,a,b,start,end


def verify(entries, data, dimensions):
    """Keep raw matches and crosswalk suggestions separate. Do not extrapolate or fit offsets."""
    # A row may participate on both sides of an intermediate campaign.
    rows = defaultdict(list)
    for row in data:
        rows[row["行号"]].append(row)
    groups = defaultdict(list)
    for item in entries:
        item["基准核验"] = "两期基准及校核点、断链或编码规则待核"
        for side,year in (("前期","前期年份"),("后期","后期年份")):
            ref = item[side+"行号"]
            if not ref or "、" in ref or len(rows[ref])!=1:
                continue
            row = rows[ref][0]
            if row.get("年份")!=item[year] or not row.get("路线") or not row.get("方向"):
                continue
            info = row.get("_station",{})
            if not info:
                continue
            item[side+"编码规则"] = info.get("桩号编码规则") or None
            segment = _segment(row)
            if not segment:
                item["基准核验"]="控制点、区间或断链条件不全，不作平移"
                continue
            ids, a, b, start, end = segment
            scope = tuple(row.get(k) for k in dimensions[1:])
            key = (item["前期年份"],item["后期年份"],scope,ids)
            groups[key].append((side,ref,a,b,start,end,item))
    verified = 0
    for members in groups.values():
        origins = defaultdict(set)
        for side,_,a,b,_,_,item in members:
            origins[side].add((a,b,item[side+"编码规则"]))
        if set(origins)!={"前期","后期"}:
            continue
        if any(len(z)!=1 for z in origins.values()):
            for *_,item in members:
                item["基准核验"]="同一控制点组的坐标或规则冲突，不作平移"
            continue
        a,b,old_rule = next(iter(origins["前期"]))
        c,d,new_rule = next(iter(origins["后期"]))
        shift = c-a
        if shift!=d-b:
            for *_,item in members:
                item["基准核验"]="两控制点偏移不一致，不作平移"
            continue
        spans = defaultdict(list)
        for side,ref,_,_,start,end,item in members:
            moved = (start+shift,end+shift) if side=="前期" else (start,end)
            spans[moved].append((side,ref,item))
        for (start,end),links in spans.items():
            if Counter(side for side,_,_ in links)!={"前期":1,"后期":1}:
                continue
            pair = {side:ref for side,ref,_ in links}
            verified += 1
            for side,ref,item in links:
                item.update(基准核验="两点等偏移，按原列作平移候选",前期编码规则=old_rule,后期编码规则=new_rule,
                            后期减前期偏移m=float(shift))
                # A raw same-number pair may belong to two different translations.
                prefix = "前转后" if side=="前期" else "后溯前"
                dest = "后期" if side=="前期" else "前期"
                item[prefix+"行号"] = pair[dest]
                item[prefix+"起点m"] = float(start if side=="前期" else start-shift)
                item[prefix+"终点m"] = float(end if side=="前期" else end-shift)
    return verified
