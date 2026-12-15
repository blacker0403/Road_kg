"""Project library previews are immutable task artifacts and never issue approval tickets."""

from datetime import date

from pydantic import ValidationError

from pavement_knowledge.agent.plan_library import (
    Change,
    candidate,
    check_partition,
    revise,
)
from pavement_knowledge.agent.quantities import contiguous
from pavement_knowledge.agent.tools import Rejected, digest

from ..model import Pause
from ..workspace import location, report, row


def register_slice(ws, rid, ref):
    keys = candidate("project", ["atom"]).keys()
    register = {p["project_id"]: {k: p[k] for k in keys} for p in ws.s["projects"] if p["route_id"] == rid}
    atoms = {k: a for k, a in ws.s["atoms"].items() if a["route_id"] == rid}
    check_partition(register, atoms)
    return {"register": register, "signals": ["register_pending"]}


def render_register(ws, route, register, revision, delta=None, parent=None):
    allowed = set(ws.scope(route))
    atoms = {k: a for k, a in ws.s["atoms"].items() if a["route_id"] in allowed}
    check_partition(register, atoms)
    candidates = [
        atoms[p["members"][0]]
        for p in register.values()
        if len(p["members"]) == 1 and p["status"] == "candidate"
    ]
    runs = contiguous(candidates, possible=True)
    labels = {pid: str(i) for i, run in enumerate(runs, 1) for pid in run["project_ids"]}
    rows = []
    for key, p in register.items():
        members = sorted([atoms[k] for k in p["members"]], key=lambda x: x["start_stake_m"])
        a = members[0]
        name = ws.label(a["route_id"])
        unit = {**ws.units[a["segment_id"]], "end_m": members[-1]["end_stake_m"]}
        methods = {
            o["treatment_id"]: o["treatment"]
            for o in a["options"]
            if all(o["treatment_id"] in {v["treatment_id"] for v in member["options"]} for member in members)
        }
        info = row(
            name,
            location(unit),
            "退出保留" if p["status"] == "withdrawn" else "在审",
            len(members),
            labels.get(key, "—"),
            p["proposed_year"],
            methods.get(p["proposed_method"], "待核"),
            p["carry_from"] or "—",
            p["review_route"],
            "、".join(p["pending_findings"]) or "无",
        )
        info.update(
            _identity=("register", key),
            project=key,
            methods=methods,
            route_id=a["route_id"],
            start=a["start_stake_m"],
            status=p["status"],
        )
        rows.append(info)
    rows.sort(key=lambda r: (r["route_id"], r["start"], r["project"]))
    needs = [atoms[k]["need_id"] for p in register.values() for k in p["members"]]
    active = sum(p["status"] == "candidate" for p in register.values())
    label = "变更试验 · 未发布" if delta else "登记研究稿"
    text = f"{label}。{ws.label(route)}有 {active} 个在审项目，保留 {len(needs)} 个唯一需求。"
    if delta:
        text += f"变更后交 {delta['next_role']} 复核。旧排序、资金与资源占用、年度成稿须重新核对，原票据不能沿用。"
    result = report(
        "check_register",
        label + " · 项目库",
        text,
        ["管养路段", "位置", "状态", "需求数", "相邻组", "建议年", "拟议工法", "结转自", "复核", "补查"],
        rows,
        note="同组仅提示可以试验合并，需核边界、施工窗口、量价与共用工序。变更只保存在本地副本，不能直接登记、签认或发布。",
        signals=["register_pending"],
        sources=[ws.folder.name, "JTG/T 5310—2026 · 6.4 及附录 E"],
    )
    version = digest([ws.snapshot_sha, route, revision, register, delta, parent])
    return {
        **result,
        "register": register,
        "kind": "hypothesis_only" if delta else "research_draft",
        "released": False,
        "register_meta": {
            "version": version,
            "parent": parent,
            "active": active,
            "delta": delta,
            "needs": len(needs),
            "membership": digest(sorted(needs)),
            "merge_groups": runs,
            "years": ws.s["years"],
        },
    }


def preview_change(ws, route, parent, edit, revision):
    if (
        parent.get("tool") != "check_register"
        or parent["scope"] != route
        or parent["plan"] != ws.folder.name
        or edit.parent != parent["artifact_id"]
        or parent["register_meta"]["version"] != edit.version
        or parent["evidence"]["snapshot_sha256"] != ws.snapshot_sha
    ):
        raise Pause("变更引用的项目库版本或范围不符，原版票据不能沿用。")
    scope = ws.scope(route)
    atoms = {k: a for k, a in ws.s["atoms"].items() if a["route_id"] in scope}
    try:
        change = Change(
            action_id="local-" + str(revision),
            action=edit.operation,
            projects=tuple(edit.projects),
            reason=edit.reason,
            evidence=(edit.version,),
            year=edit.year,
            method=edit.method,
            finding=edit.finding,
        )
        new, delta = revise(
            parent["register"], atoms, change, ws.s["years"], date.fromisoformat(ws.s["decision_date"]), scope
        )
    except (Rejected, ValidationError) as exc:
        raise Pause("未通过项目状态、相邻性或范围核对。请按原版选择兼容的项目和变化原因。") from exc
    result = render_register(ws, route, new, revision, delta, edit.parent)
    if result["register_meta"]["membership"] != parent["register_meta"]["membership"]:
        raise Pause("需求成员发生丢失或重复，未保存变更。")
    return result
