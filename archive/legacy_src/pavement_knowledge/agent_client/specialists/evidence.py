"""A1. Match the registered H1/H2 evidence to H4 before showing local observations."""

import csv
import json
from collections import Counter, defaultdict
from functools import lru_cache

from pavement_knowledge.agent.inventory import ACTIVE, raw_path
from pavement_knowledge.agent.tools import Rejected, digest
from pavement_knowledge.audits.manifest_guard import sha256
from pavement_knowledge.knowledge_v3.decision_context import DecisionKnowledge

from ..workspace import STATUS, location, report, row


def verified(ws, stage, name):
    folder, manifest = (ws.h1, ws.h1_manifest) if stage == 1 else (ws.bound["h2"], ws.h2_manifest)
    path = folder / name
    if path.is_symlink() or sha256(path) != manifest["files"][name]:
        raise Rejected("source_snapshot_changed")
    return path


@lru_cache(maxsize=2)
def _index(path, checksum):
    grouped = defaultdict(dict)
    with path.open() as f:
        for line in f:
            item = json.loads(line)
            if item["canonical"]:
                route = grouped[item["route_id"]]
                if item["segment_id"] in route:
                    raise Rejected("duplicate_source_unit")
                route[item["segment_id"]] = item
    return grouped


def index(ws):
    path = verified(ws, 1, "units.jsonl")
    return _index(path, ws.h1_manifest["files"][path.name])


def check_match(unit, source):
    for left, right in (
        ("segment_id", "segment_id"),
        ("route_id", "route_id"),
        ("direction", "direction_code"),
        ("lane", "lane_code"),
        ("start_m", "start_stake_m"),
        ("end_m", "end_stake_m"),
        ("source", "source_record_id"),
        ("status", "status"),
        ("locator", "source_locator"),
    ):
        if unit[left] != source[right]:
            raise Rejected("unit_binding_mismatch")


def reconcile(ws, rid, pages):
    expected = index(ws)[rid]
    seen = set()
    counts = Counter()
    for page in pages:
        for u in page:
            sid = u["segment_id"]
            if sid in seen or sid not in expected:
                raise Rejected("duplicate_or_unknown_grid")
            seen.add(sid)
            source = expected[sid]
            check_match(u, source)
            if u["status"] in ACTIVE:
                if any(
                    u["scores"].get(k) != source[k]
                    for k in ("pci_standard", "pqi", "rdi", "pbi", "rqi", "sri", "pwi")
                ):
                    raise Rejected("measurement_mismatch")
                if source["evaluation_year"] > int(ws.s["fact_cutoff"][:4]):
                    raise Rejected("after_cutoff")
            elif u.get("scores") or u.get("distress"):
                raise Rejected("withheld_evidence_leak")
            counts[u["status"]] += 1
    r = ws.routes[rid]
    if seen != set(expected) or len(seen) != r["grid"] or counts != r["counts"]:
        raise Rejected("incomplete_grid")
    return {"counts": counts, "grid": len(seen), "membership": digest(sorted(seen))}


def inventory_check(ws, rid, ref):
    units = [u for u in ws.s["units"] if u["route_id"] == rid]
    audit = reconcile(ws, rid, (units[i : i + 500] for i in range(0, len(units), 500)))
    counts = audit["counts"]
    result = report(
        "inventory_check",
        "底册与覆盖对账",
        f"{ws.label(rid)}核对 {audit['grid']:,} 个网格。",
        ["管养路段", "主网格", "五项齐备", "仅 PCI", "质量隔离", "其他路面"],
        [row(ws.label(rid), audit["grid"], *(counts[k] for k in STATUS_ORDER))],
        note="五项缺测时保留 PCI 单项。隔离与其他路面另列，不能跨车道补值。历史变体不计入主网格。",
        sources=["H1 逐单元底册 · " + ws.h1.name, "H4 快照 · " + ws.snapshot_sha],
    )
    return {**result, "coverage": audit}


STATUS_ORDER = ("full_5", "pci_fallback", "quality_blocked", "other_pavement")


def group_gaps(ws, rid, ref):
    tasks = {
        t["task_id"]: t for t in json.loads(verified(ws, 1, "tasks.json").read_text()) if t["route_id"] == rid
    }
    members = defaultdict(list)
    with verified(ws, 1, "members.csv").open(encoding="utf-8-sig", newline="") as stream:
        for item in csv.DictReader(stream):
            if item["route_id"] == rid:
                members[item["task_id"]].append(item["subject_id"])
    if set(members) != set(tasks):
        raise Rejected("unbound_gap_group")
    rows = []
    for key, t in tasks.items():
        ids = members[key]
        if (
            len(ids) != len(set(ids))
            or len(ids) != t["member_count"]
            or any(x != rid and ws.units.get(x, {}).get("route_id") != rid for x in ids)
        ):
            raise Rejected("gap_coverage_mismatch")
        rows.append(
            dict(
                row(
                    ws.label(rid),
                    t["reviewer"],
                    t["request"],
                    len(ids),
                    t["impact"],
                    "、".join(t["source_files"]),
                ),
                _identity=("request", key),
                member_hash=digest(sorted(ids)),
            )
        )
    return report(
        "group_gaps",
        "按来源归并的调阅申请",
        f"{ws.label(rid)}有 {len(rows)} 组调阅申请。",
        ["管养路段", "复核角色", "材料", "涉及对象", "影响", "来源文件"],
        rows,
        note="路段级核查和单元补件分开。一个单元可涉及多项，不按申请条数累计里程。",
        signals=["evidence_gaps"],
        sources=["H1 已归并调阅申请及成员表 · " + ws.h1.name],
    )


@lru_cache(maxsize=16)
def _assessment(path, checksum, sid):
    match = None
    with path.open("rb") as stream:
        token = sid.encode()
        for line in stream:
            if token not in line:
                continue
            item = json.loads(line)
            if item["segment_id"] == sid:
                if match:
                    raise Rejected("ambiguous_observation")
                match = item
    if not match:
        raise Rejected("unbound_observation")
    return match


def assessment(ws, rid, ref):
    u = ws.units[ref]
    if u["route_id"] != rid:
        raise Rejected("outside_scope")
    path = verified(ws, 2, "assessments.jsonl")
    item = _assessment(path, ws.h2_manifest["files"][path.name], ref)
    check_match(u, item)
    source = index(ws)[rid][ref]
    check_match(u, source)
    if u["status"] in ACTIVE:
        d = item["detail"]
        if (
            d["source_locator"] != u["detail_locator"]
            or d["pqi_id"] != source["inspection_id"]
            or item["need"]["observed"] != u["scores"]
            or any(x["inspection_id"] != d["inspection_id"] for x in d["items"])
        ):
            raise Rejected("unbound_inspection")
        for original in (source, d):
            if sha256(raw_path(ws.root, original["relative_path"])) != original["file_sha256"]:
                raise Rejected("raw_source_changed")
    return item


def held(ws, key, u):
    return report(
        key,
        ws.label(u["route_id"]) + " · " + location(u),
        STATUS[u["status"]] + "。" + u["follow_up"] + "。",
        note="保留位置与核查要求，不显示受限分值，不借邻段或预测填补。",
        signals=["isolated"],
        sources=[u["locator"]],
    )


def trace_source(ws, rid, ref):
    u = ws.units[ref]
    if u["status"] not in ACTIVE:
        return held(ws, "trace_source", u)
    item = assessment(ws, rid, ref)
    src = index(ws)[rid][ref]
    d = item["detail"]
    rows = [
        row(
            "评定指标",
            name.upper().replace("PCI_STANDARD", "标准 PCI"),
            value if value is not None else "缺测",
            "分",
            u["locator"],
        )
        for name, value in u["scores"].items()
    ]
    for x in d["items"]:
        if x["measured_value"] > 0:
            rows.append(
                row(
                    "修补痕迹" if x["is_patch_trace"] else "历史病害",
                    x["distress_name_cn"],
                    x["measured_value"],
                    x["unit"].replace("m2", "㎡"),
                    x["source_locator"],
                )
            )
    return report(
        "trace_source",
        ws.label(rid) + " · " + location(u) + " · 原始依据",
        f"{src['evaluation_year']} 年评定、病害明细与同车道单元已匹配。修补痕迹 {d['patch_trace_item_count']} 条，不能证明实施日期或合同。",
        ["性质", "项目", "原记录", "单位", "定位"],
        rows,
        note="检测日、入档凭据及分项有效区间须另核。仅可回顾解释，不能证明当时已知。",
        sources=[u["locator"], u["detail_locator"], *(v["cells"][-1] for v in rows)],
        signals=["availability_unverified"],
    )


@lru_cache(maxsize=2)
def _cases(root, checksum):
    return DecisionKnowledge(root).cases


def find_cases(ws, rid, ref):
    unit = ws.units[ref]
    if unit["status"] not in ACTIVE:
        return held(ws, "find_cases", unit)
    path = "data/processed/maintenance_cases.jsonl"
    key = json.loads((ws.root / "results/research/knowledge_v3/manifest.json").read_text())["inputs_sha256"][
        path
    ]
    if sha256(ws.root / path) != key:
        raise Rejected("case_manifest_changed")
    candidates = []
    score = unit["scores"]["pci_standard"]
    cutoff = int(ws.s["fact_cutoff"][:4])
    for c in _cases(ws.root, key).values():
        f = c["retrospective_pre_state_features"]
        post = c["historical_action_and_post_observations"]
        if (
            f["route_id"] != rid
            or c["case_level"] != "unit_subcase"
            or f["pre_pavement_type"] != "asphalt"
            or not c.get("outcome_year")
            or c["outcome_year"] > cutoff
            or f["pre_pci_standard"] is None
            or f["before_eval_year"] is None
            or not post["after_eval_year"]
            or not post["can_compute_observational_delta"]
            or abs(unit["start_m"] - f["start_stake_m"]) < 1000
            or f["segment_id"] == ref
            or not c["eligible_for_formal_recommendation_retrieval"]
        ):
            continue
        candidates.append((abs(f["pre_pci_standard"] - score), c))
    chosen = []
    seen = set()
    for distance, c in sorted(candidates, key=lambda x: x[0]):
        group = c["case_group_id"]
        if group in seen:
            continue
        seen.add(group)
        chosen.append((distance, c))
        if len(chosen) == 5:
            break
    rows = []
    for distance, c in chosen:
        f = c["retrospective_pre_state_features"]
        after = c["historical_action_and_post_observations"]
        observed = after["observed_pci_delta"]
        rows.append(
            dict(
                row(
                    location(
                        {
                            "direction": f["direction_code"],
                            "lane": f["lane_code"],
                            "start_m": f["start_stake_m"],
                            "end_m": f["end_stake_m"],
                        }
                    ),
                    f"{f['before_eval_year']}–{after['after_eval_year']}",
                    f"{distance:.2f}",
                    after["treatment_standard_name"],
                    observed,
                    "变化未升" if observed is not None and observed <= 0 else "无可比增益依据",
                ),
                _identity=("case", c["case_id"]),
                source=c["provenance"]["primary_source_locator"],
            )
        )
    return report(
        "find_cases",
        ws.label(rid) + " · 历史类比与反例",
        f"按同路段沥青路面、养护前标准 PCI 接近程度，找到 {len(rows)} 组可回查的历史观察。",
        ["历史位置", "观测年", "PCI 差值绝对值", "历史措施", "前后 PCI 变化", "限制"],
        rows,
        note="只作回顾。按案例组去重，排除邻近 1 公里和隔离案例。交通、结构和干预时序尚待核实，不能覆盖规范否决或推断因果收益。",
        signals=["case_reference_only"] if rows else ["no_sample"],
        sources=[r["source"] for r in rows],
    )
