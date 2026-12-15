"""A2 review packets. The host binds every selectable check and keeps the full checklist."""

from collections import defaultdict
import json
from pathlib import Path

from langchain_core.language_models import BaseChatModel
from langsmith import tracing_context
from pydantic import ValidationError

from .contracts import ActionProposal
from .tools import Rejected, digest

SKILL = Path("docs/agent_harness/skills/pavement-diagnosis/SKILL.md")
TASKS = {
    "safety_recheck": ("巡查责任人", "先查现况与处治回执。现场如有安全异常立即转责任人，跟踪处治和复查。"),
    "repair_inspection": ("日常养护工程师", "核实病害是否仍存在、范围和处治凭据，查合同及工程覆盖，再核定维修量。"),
    "rehab_review": ("路面专业工程师", "核对中及以下分项或重度病害、结构和当地修复阈值，区分功能性与结构性问题。"),
    "decline_review": ("检测与路面工程师", "复核跨年有效范围、设备、施工时序与衰减。核实异常后转专项检测。"),
    "timing_review": ("预防养护工程师", "完工后运营时间落入参考窗口，须再核实路况、交通荷载及适用技术。"),
    "preventive_review": ("预防养护工程师", "复核实测需求、竞争性病因、交通及功能、排除条件与前置处治，备选不足两项转会审。"),
    "rule_review": ("规范复核人", "核对上端点及抗滑采用口径，保留不同解释结果。"),
    "evidence": ("管养单位与检测单位", "关联 H1 缺项，核定时效、分项覆盖、地方阈值、检查等级和上次合格工程完工时间。"),
    "direction_review": ("评定工程师", "调原始方向评定、隔离范围及应评分母。核实中及以下单元，禁止用路网均值抵消。"),
    "design_review": ("设计与规范复核人", "核清 5410 表 4.3.3-1 高速 PCI 92 表注对应行及比较方向。冻结受影响设计判断。"),
}


def review_tasks(rows, directions, routes):
    groups = defaultdict(list)
    for row in rows:
        need = row.get("need")
        if not need:
            continue
        route, sid = row["route_id"], row["segment_id"]
        for kind in need["actions"]:
            if kind != "routine":
                groups[route, kind].append(sid)
        if need["design_note"] == "5410_92_review":
            groups[route, "design_review"].append(sid)
    for d in directions:
        if d["result"] in ("withheld", "below_good"):
            groups[d["route_id"], "direction_review"].append(d["inspection_id"])
    owners = {r["route_id"]: r["management_unit"] for r in routes}
    tasks = []
    for rid, kind in sorted(groups, key=lambda k: (list(TASKS).index(k[1]), k[0])):
        ids = sorted(groups[rid, kind])
        role, request = TASKS[kind]
        tasks.append(dict(task_id="H2-" + digest([rid, kind])[:20], route_id=rid, kind=kind,
                          owner=owners[rid], reviewer=role, request=request, member_count=len(ids),
                          evidence_hash=digest(ids), gaps=[kind], members=ids))
    return tasks


def investigation(need, checks, instructions, model: BaseChatModel | None = None):
    """Only a trusted host can attach a local chat model. It cannot remove a mandatory check."""
    if "safety_recheck" in need["actions"]:
        return dict(first="safety_recheck", reason="safety_first")
    choices = {"C" + str(i): k for i, k in enumerate(need["diagnosis_keys"], 1)}
    if not choices:
        return dict(first="evidence", reason="no_distress_basis")
    default = dict(first=choices["C1"], reason="deterministic")
    if model is None:
        return default
    packet = dict(issue_id="Q1", revision=1, evidence_refs=["E1"], allowed=[*choices, "defer"],
                  checks={k: checks.get(v, checks["default"]) for k, v in choices.items()})
    prompt = instructions + "\n仅输出包含 issue_id、revision、evidence_refs、option_id 的 JSON。使用提供的别名。"
    try:
        with tracing_context(enabled=False):
            reply = model.invoke([("system", prompt), ("human", json.dumps(packet, ensure_ascii=False))])
        action = ActionProposal.model_validate_json(reply.content)
    except ValidationError:
        return dict(first="defer", reason="invalid_proposal")
    except Exception:
        return {**default, "reason": "model_unavailable"}
    if (action.issue_id != "Q1" or action.revision != 1 or action.evidence_refs != ("E1",)
            or action.option_id not in packet["allowed"]):
        return dict(first="defer", reason="unauthorized_proposal")
    return dict(first=choices.get(action.option_id, "defer"), reason="model")


def explain(root, row, policy, model=None):
    if "need" not in row:
        raise Rejected("no_eligible_observation")
    checks = policy["checks"]
    need = row["need"]
    return dict(investigation=investigation(need, checks, (root / SKILL).read_text(), model),
                competing_causes={k: checks.get(k, checks["default"]) for k in need["diagnosis_keys"]},
                pending=[TASKS[k][1] for k in TASKS if k in need["actions"]])
