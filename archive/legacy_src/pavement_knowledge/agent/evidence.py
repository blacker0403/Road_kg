"""A2: turn traceable observations into requests for evidence, never treatment decisions."""

from collections import Counter, defaultdict
from dataclasses import dataclass

from .inventory import ACTIVE
from .s1 import ORIGIN
from .tools import Rejected, digest


@dataclass(frozen=True)
class Request:
    reviewer: str
    material: str
    impact: str


REQUESTS = {
    "scope": Request("管养单位", "核对委托范围、考核分母、应评车道与桩号清单", "路网覆盖与应评里程"),
    "provenance": Request("检测资料管理人", "提供分项有效起讫桩号、检测日期和成果入档凭据，核对取样及汇总口径",
                          "决策和设计时效、同区间可比性、严格历史回放"),
    "components": Request("检测单位", "查任务书、分车道交付清单和所缺分项原始记录，区分未测、缺交与导入遗漏",
                          "分项评价与预防预筛。未查清前仅保留 PCI 趋势"),
    "structure": Request("结构档案管理人", "核对结构层竣工与变更档案、有效时点及标记冲突的厚度取值", "结构与厚度相关判断"),
    "maintenance": Request("养护档案管理人", "核验冲突标注对应的工程记录、实施时间、车道与范围", "养护事件和前后关系"),
    "quality_blocked": Request("数据质量负责人", "复核质量清单所指向的异常及原始检测凭据，核实前继续隔离", "该期实测、案例及预测引用"),
    "other_pavement": Request("管养单位", "转交水泥路面专业流程，保留交接位置", "沥青路面流程不作判定"),
    "source_conflict": Request("数据治理人员", "核对映射、原始行和运营快照。在冲突解决前停用", "单元证据引用"),
    "uncovered": Request("数据治理人员", "核对底册和缺少的检测记录", "单元覆盖"),
    "outside_snapshot": Request("预测制品管理人", "核对运营快照缺项与筛除依据", "预测用途，不能据此排除需求"),
}


def needs(unit):
    status = unit["status"]
    if status == "historical_variant":
        return
    if status not in ACTIVE:
        yield status, (status,)
        return
    gaps = ["component_extents"] if not unit["component_extents_verified"] else []
    if not unit["inspection_date"]:
        gaps.append("inspection_date")
    if unit["available_time_status"] != "verified":
        gaps.append("filing_date")
    if gaps:
        yield "provenance", tuple(gaps)
    if unit["missing_components"]:
        yield "components", tuple(unit["missing_components"])
    structure = tuple(k for k in ("structure_time_unknown", "thickness_conflict") if unit[k])
    if structure:
        yield "structure", structure
    if unit["maintenance_conflict"]:
        yield "maintenance", ("maintenance_conflict",)


def _requirements(data):
    # A route-level gap is not a synthetic lane unit.
    for route in data["routes"]:
        fields = ["assessment_scope"]
        if route["scope_review"]:
            fields.append("grid_lane_scope")
        yield route, "scope", tuple(fields), (route["source_record_id"],)
    for unit in data["units"]:
        for kind, fields in needs(unit):
            key = {"structure": "structure_refs", "maintenance": "history_refs"}.get(kind)
            refs = unit[key] if key else [unit["source_record_id"]]
            yield unit, kind, fields, tuple(sorted(ref for ref in refs if ref))


def _description(kind, fields, pwi):
    text = REQUESTS[kind].material
    if kind == "components":
        text += "。本组仅追查 " + "、".join(f.upper() for f in fields)
        if "sri" in fields:
            text += "。核对抗滑有效区间和原评定的 PWI 口径，禁止替填 SRI"
            if pwi:
                text += "。原行有 PWI"
    return text


def group_requests(data):
    """Compare a fixed lane split with file-based requests. Both preserve member references."""
    routes = {r["route_id"]: r for r in data["routes"]}
    grouped, fixed = defaultdict(list), defaultdict(list)
    members, bundles = [], {}
    for obj, kind, fields, refs in _requirements(data):
        rid = obj["route_id"]
        subject = obj.get("segment_id", rid)
        if kind in ("structure", "maintenance"):
            sources = [data["context_sources"][ref] for ref in refs]
        else:
            sources = [obj] if refs else []
        # Never infer a contract from similar values. Only bundle retrieval from identical files.
        files = sorted({(s["relative_path"], s["file_sha256"], s.get("sheet_name")) for s in sources})
        pwi = kind == "components" and obj.get("pwi") is not None
        scope = [routes[rid]["management_unit"], rid, ORIGIN, kind, fields, pwi, files or subject]
        task_id = "H1-" + digest(scope)[:20]
        bundles[task_id] = ([f[0] for f in files], pwi)
        lane_id = "L-" + digest([scope, obj.get("direction_code"), obj.get("lane_code")])[:20]
        member = dict(task_id=task_id, fixed_group_id=lane_id, route_id=rid, subject_id=subject,
                      kind=kind, gaps=fields, source_refs=refs, length_m=obj.get("segment_length_m", 0),
                      direction_code=obj.get("direction_code"), lane_code=obj.get("lane_code"))
        grouped[task_id].append(member)
        fixed[lane_id].append(member)
        members.append(member)
    tasks = []
    for task_id, rows in sorted(grouped.items()):
        first = rows[0]
        rid, kind, fields = first["route_id"], first["kind"], first["gaps"]
        spec = REQUESTS[kind]
        refs = {ref for row in rows for ref in row["source_refs"]}
        files, pwi = bundles[task_id]
        tasks.append(dict(task_id=task_id, route_id=rid, kind=kind, gaps=fields, source_files=files,
                          owner=routes[rid]["management_unit"], reviewer=spec.reviewer,
                          request=_description(kind, fields, pwi), impact=spec.impact,
                          member_count=len(rows), lane_m=sum(r["length_m"] for r in rows),
                          source_count=len(refs), evidence_hash=digest(rows)))
    baseline = [dict(fixed_group_id=key, task_id=rows[0]["task_id"], member_count=len(rows),
                     route_id=rows[0]["route_id"], kind=rows[0]["kind"], gaps=rows[0]["gaps"],
                     direction_code=rows[0]["direction_code"], lane_code=rows[0]["lane_code"],
                     evidence_hash=digest(rows)) for key, rows in sorted(fixed.items())]
    # Expand both independent partitions and compare the entire set of required citations.
    def expand(partition):
        return Counter((m["subject_id"], m["kind"], m["gaps"], m["source_refs"])
                       for rows in partition.values() for m in rows)
    actual = expand(grouped)
    if actual != expand(fixed) or any(v != 1 for v in actual.values()):
        raise Rejected("coverage_mismatch")
    return dict(tasks=tasks, fixed_groups=baseline, members=members)
