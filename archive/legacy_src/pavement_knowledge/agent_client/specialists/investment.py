"""A3. Respect mutual exclusion, unpriced work and limits of untreated predictions."""

import json

from pavement_knowledge.agent.economics import amount, compare_life, evaluate, yuan
from pavement_knowledge.agent.inventory import ACTIVE
from pavement_knowledge.agent.portfolio import ledger
from pavement_knowledge.agent.ranking import rank_groups
from pavement_knowledge.agent.tools import Rejected
from pavement_knowledge.audits.manifest_guard import sha256

from ..workspace import location, report, row
from .evidence import assessment, held


def price_basis(ws):
    path = ws.bound["h3"] / "manifest.json"
    if sha256(path) != ws.bound["inputs"]["h3_hash"]:
        raise Rejected("unverified_cost_basis")
    price = json.loads(path.read_text())["price_source"]
    if sha256(ws.root / price["path"]) != price["sha256"]:
        raise Rejected("price_source_changed")
    return price


def option_cost(atom, option, price):
    """Recompute the main-works illustration only where H3 retained an area and price."""
    result = None
    checked = price["checked"].get(option["cost_ref_id"])
    if checked and not atom["area_gaps"]:
        tid, _, low, high = checked
        if tid != option["treatment_id"]:
            raise Rejected("price_method_mismatch")
        area = amount(atom["measurement"]["area_m2"])
        result = {"low_yuan": yuan(area * amount(low)), "high_yuan": yuan(area * amount(high))}
    if result != option["main_trial"]:
        raise Rejected("unbound_main_cost")
    if not result:
        return "待核"
    a, b = result["low_yuan"], result["high_yuan"]
    return a if a == b else f"{a}～{b}"


def review_finance(charges=(), alternatives=None):
    account = ledger(charges)
    economics = compare_life(alternatives) if alternatives else {"current": evaluate()}
    if account["gaps"]:
        economics = {
            name: {**evaluate(), "gaps": ["unresolved_charges", *value["gaps"]]}
            for name, value in economics.items()
        }
    return {"ledger": account, "economics": economics, "released": False}


def unit_finance(ws, rid, ref, tool):
    u = ws.units[ref]
    if u["status"] not in ACTIVE:
        return held(ws, tool, u)
    project = ws.projects.get(u["project_id"])
    if not project:
        return report(
            tool,
            "量价与投资核对 · " + location(u),
            "该单元无在审预防项目，不能借用其他位置的量价。",
            signals=["no_candidate"],
            sources=[u["locator"]],
        )
    detail = assessment(ws, rid, ref)["detail"]
    atom = next(ws.s["atoms"][k] for k in project["members"] if ws.s["atoms"][k]["segment_id"] == ref)
    m = atom["measurement"]
    if (
        m["inspection_id"] != detail["inspection_id"]
        or m["source_record_id"] != detail["source_record_id"]
        or atom["score_source"] != u["source"]
        or atom["route_id"] != rid
    ):
        raise Rejected("unbound_quantity")
    price = price_basis(ws)
    rows = []
    for opt in atom["options"]:
        cost = option_cost(atom, opt, price)
        notes = "、".join(ws.s["checks"].get(x, x) for x in opt["method_gaps"])
        rows.append(
            dict(
                row(
                    opt["treatment"],
                    cost,
                    opt["approved_quantity"],
                    opt["approved_cost_yuan"],
                    "待核",
                    "待核",
                    notes or "前置处治及签认待核",
                ),
                _identity=("option", opt["option_id"]),
                price_ref=opt["cost_ref_id"],
                screen=opt["observed_check"],
            )
        )
    area = f"{m['area_m2']:g} ㎡" if m.get("area_m2") is not None else "待核"
    explanation = f"原表检测面积为 {area}，处治量和结算量均未核准。{len(rows)} 个备选互斥，主体费用只按检测面积与参考价试算，不能相加。"
    result = report(
        tool,
        ("工程量与条件性估价" if tool == "check_cost" else "投资效益与备选比较") + " · " + location(u),
        explanation + "缺同口径干预与无措施响应、权重和全寿命费用，不能计算效费比或选出最优工法。",
        ["备选", "主体试算（元）", "核准工程量", "核准费用（元）", "效益", "效费比", "还需核实"],
        rows,
        note="核同基期量价、已含项、前置处治、交通、残值、养护和用户费用。无措施预测不能替代干预响应。",
        signals=["missing_price_or_quantity", "missing_response"],
        sources=[m["area_locator"], price["path"], u["locator"]],
    )
    return {
        **result,
        "finance": review_finance(),
        "measurement": {
            "kind": "inspection_area",
            "area_m2": m.get("area_m2"),
            "approved_quantity": None,
            "price_basis_sha256": price["sha256"],
        },
    }


def rank_group(ws, rid, ref):
    projects = [p for p in ws.projects.values() if p["route_id"] == rid]
    rows = []
    groups = []
    for p in projects:
        atoms = [ws.s["atoms"][k] for k in p["members"]]
        gaps = []
        if not p["proposed_year"] or any(not a["pool"] for a in atoms):
            gaps.append("年份或资金池待核")
        if any(a["priority_review"] == "unverified" for a in atoms):
            gaps.append("优先类别待核")
        if p["cost_yuan"] is None:
            gaps.append("量价待核")
        if not gaps and len({a["pool"] for a in atoms}) == 1:
            groups.append(
                {
                    "project_id": p["project_id"],
                    "year": p["proposed_year"],
                    "pool": atoms[0]["pool"],
                    "priority": atoms[0]["priority_review"],
                    "factors": {"lane_m": p["lane_m"], "cost_yuan": p["cost_yuan"]},
                }
            )
        rows.append(
            dict(
                row(
                    ws.label(rid),
                    location(p),
                    len(p["methods"]),
                    "、".join(gaps) or "权重依据待核",
                    "待核",
                    "、".join(p["holds"]),
                ),
                _identity=("rank", p["project_id"]),
            )
        )
    rankings = rank_groups(groups, {})
    result = report(
        "rank_group",
        "排序依据复核",
        f"{ws.label(rid)}有 {len(rows)} 项候选，尚无已核实的组内排序。",
        ["管养路段", "位置", "互斥备选", "比较前提", "名次", "补查"],
        rows,
        note="按年度和资金池比较，先核优先类别、因子、方向和权重。缺证、零极差和并列不得按编号补排名。",
        signals=["ranking_pending"],
        sources=["H3 备选与排序核对 · " + ws.s["h3_run"]],
    )
    return {**result, "ranking_groups": [v for v in rankings.values()]}
