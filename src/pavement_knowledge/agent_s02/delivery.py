"""Assemble short, provenance-bound replies from checked fields, never model prose."""

from __future__ import annotations

from .journal import CHECK_VERSION, Problem, new_id


def fact_artifact(run, payload):
    return dict(
        id=new_id(),
        kind="fact",
        title=f"{payload['year']} 年 PCI 检测记录",
        project_id=run["project_id"],
        version=run["version"],
        run_id=run["run_id"],
        verified=True,
        check_version=CHECK_VERSION,
        payload=payload,
    )


def assessment_example():
    # A labelled archive example, not a completed run of a forecasting tool.
    return dict(
        id="west-V1-assessment-2025",
        kind="assessment",
        title="2025 年资料范围评估",
        project_id="west",
        version="V1",
        run_id="reviewed-example",
        verified=True,
        check_version=CHECK_VERSION,
        payload={
            "year": 2025,
            "unit_id": "all",
            "summary": "示例归档仅评估了西段 2025 年检测资料的覆盖范围，未生成五年预测表。",
        },
    )


def view(artifact, *, page=1, size=20, sort="station", direction="全部"):
    if not (
        1 <= page <= 100000
        and 1 <= size <= 100
        and direction in {"上行", "下行", "全部"}
        and sort in {"station", "asc", "desc"}
    ):
        raise Problem(422, "请检查方向、排序和分页。")
    payload = artifact["payload"]
    rows = [r for r in payload.get("rows", ()) if direction == "全部" or r["direction"] == direction]
    if sort != "station":
        sign = 1 if sort == "asc" else -1
        rows.sort(key=lambda r: (r["value"] is None, sign * (r["value"] or 0)))
    if artifact["kind"] == "fact":
        start = (page - 1) * size
        # The whole-result denominator and mean are intentionally unchanged by paging.
        artifact = artifact | {"payload": payload | {"rows": rows[start : start + size]}}
    return dict(artifact=artifact, page=page, size=size, matched=len(rows))


def source_in(facts, artifact, source_id):
    if artifact["kind"] != "fact":
        raise Problem(404, "这份成果没有检测原行。")
    data = artifact["payload"]
    row = next((r for r in data["rows"] if r["source_id"] == source_id), None)
    if row is None:
        raise Problem(404, "未在这份成果内找到原始位置。")
    try:
        source = facts.trace(artifact["project_id"], artifact["version"], source_id)
        facts.verify_source(artifact["project_id"], artifact["version"], row, data["year"], source)
    except (KeyError, ValueError, OSError):
        raise Problem(409, "原始位置无法核对，请检查对应资料版本。") from None
    return source


def facts_answer(data):
    if data["total"] == 1:
        row = data["rows"][0]
        scope = f"{data['year']} 年{row['direction']} {row['station']} {row['lane']}"
        if row["state"] != "observed":
            return f"{scope} 无可用 PCI。{row['reason']}"
        return f"{scope}的 PCI 为 {row['value']:.1f} 分。"
    valid, total = data["valid"], data["total"]
    if not valid:
        return f"{data['year']} 年 {total} 个单元均无可用 PCI，原因见明细。"
    answer = f"{data['year']} 年 {valid}/{total} 个单元有实测值，等权平均 PCI 为 {data['mean']:.2f} 分。"
    return answer + (f"另 {total - valid} 个单元未计入，原因见明细。" if valid < total else "")


def step_summary(events):
    """Describe actual receipts. A lookup miss and a failed localization are not successes."""
    phrases = {
        "B1": "查询了 PCI 实测记录",
        "check": "核对了范围和原值",
        "B4": "定位了检测原表",
        "F1": "打开了已有成果",
        "steps": "回看了工作步骤",
    }
    parts = []
    for event in events:
        step, state = event["step_id"], event["state"]
        if step in phrases and (state == "done" or (step == "check" and state == "warning")):
            parts.append(phrases[step])
        elif step == "F1" and state == "warning":
            parts.append("查找了已有成果，未找到对应记录")
        elif step == "B4" and state == "warning":
            parts.append("尚未定位到唯一原行")
        elif state == "failed":
            parts.append(event["title"] + "未通过")
        elif step in {"pause", "cancel"} and state in {"paused", "cancelled"}:
            parts.append(event["title"])
        elif step.startswith("resume-") and state == "done":
            parts.append("恢复了运行")
    return ("，".join(parts) + "。" if parts else "这轮尚无已完成的业务步骤。"), len(parts)


def compose(work):
    """Return turn state and task state independently. Only verified results reach this function."""
    plan = work["plan"]
    if not plan["actions"]:
        return "clarify", "blocked", plan["clarification"]
    if work.get("miss"):
        return "not_found", "blocked", work["miss"]
    if plan["kind"] == "steps":
        return "displayed", work["prior_status"], work["steps"]
    obj = work["artifact"]
    if obj["kind"] == "assessment":
        return "displayed", "verified", obj["payload"]["summary"]
    payload = obj["payload"]
    made = "B1" in plan["actions"]
    status = (
        "verified" if payload["valid"] == payload["total"] else "partial" if payload["valid"] else "blocked"
    )
    parts = []
    if made or "B4" not in plan["actions"]:
        answer_data = payload
        if row := work.get("focused_row"):
            answer_data = payload | dict(total=1, rows=[row])
        parts.append(facts_answer(answer_data))
    if "B4" in plan["actions"]:
        if source := work.get("source"):
            parts.append(f"原表在 {source['file']} 的“{source['sheet']}”{source['cell']}。")
        else:
            parts.append("有多条来源，请点明细中的具体路段查看原行。")
    if work.get("steps"):
        parts.append(work["steps"])
    return "answered" if made else "displayed", status, "".join(parts)
