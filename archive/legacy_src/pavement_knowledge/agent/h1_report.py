"""Versioned local H1 exports. Review state remains live in the separate H0 database."""

from collections import Counter
import csv
from datetime import date
import json
from pathlib import Path
import re
from tempfile import TemporaryDirectory

from pavement_knowledge.audits.manifest_guard import sha256

from .h1 import local_session
from .inventory import raw_path
from .tools import Rejected, digest

REPORTS = Path("results/research/agent_h1")
CHECKPOINTS = Path("databases/agent/h1.sqlite3")
FILES = {"units.jsonl", "context_sources.jsonl", "members.csv", "fixed_groups.csv",
         "tasks.json", "tasks.csv", "routes.csv", "tickets.json", "report.md"}


def _json(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, allow_nan=False)


def _write_json(path, value):
    path.write_text(json.dumps(value, ensure_ascii=False, indent=2, sort_keys=True, allow_nan=False)
                    + "\n", encoding="utf-8")


def _csv(path, records):
    with path.open("w", encoding="utf-8-sig", newline="") as stream:
        writer = csv.DictWriter(stream, fieldnames=list(records[0]))
        writer.writeheader()
        for record in records:
            writer.writerow({k: _json(v) if isinstance(v, (list, tuple, dict)) else v
                             for k, v in record.items()})


def _route_row(route):
    counts = route["units_by_status"]
    lengths = route["lane_m_by_status"]
    row = {"路段": route["display_name"], "路线ID": route["route_id"],
           "路线公里": route["route_length_km"], "登记车道数": route["lane_count"],
           "网格车道数": route["lanes_in_grid"], "网格单元数": route["grid_units"],
           "网格车道公里": route["grid_lane_m"]/1000, "历史变体": route["variants"],
           "车道范围待核": route["scope_review"]}
    for status, name in (("full_5", "五项齐备"), ("pci_fallback", "仅PCI趋势"),
                         ("quality_blocked", "隔离"), ("other_pavement", "其他路面"),
                         ("uncovered", "缺检测映射"), ("outside_snapshot", "无运营快照"),
                         ("source_conflict", "来源冲突")):
        row[name+"单元数"] = counts.get(status, 0)
        row[name+"车道公里"] = lengths.get(status, 0)/1000
    return row


def _markdown(session, state):
    data, check = state["inventory"], state["audit"]
    routes, tasks, units = data["routes"], state["groups"]["tasks"], data["units"]
    n = sum(r["grid_units"] for r in routes)
    km = sum(r["route_length_km"] for r in routes)
    lane_km = sum(r["grid_lane_m"] for r in routes)/1000
    counts = check["dispositions"]
    lines = [
        "# 路网底册与补证清单",
        "",
        f"事实截止日 {session.a1.fact_cutoff}　决策情景日 {session.a1.decision_date}　修订 {session.revision}",
        "",
        f"**{len(routes)} 个管养路段，{n:,} 个主网格单元，{len(tasks)} 组待办。** "
        f"路线资料合计 {km:,.3f} km，可见网格合计 {lane_km:,.3f} 车道公里。"
        f"另列 {check['reconciled']-n} 个历史边界变体，未重复累计。本表用于追索资料，不判定养护需求。",
        "",
        "## 路段对账",
        "",
        "| 路段 | 路线 km | 登记 / 网格车道数 | 网格车道 km | 单元 | 五项齐备 | 仅 PCI 趋势 | 隔离 | 水泥 | 其他待核 |",
        "|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|",
    ]
    for r in routes:
        c = r["units_by_status"]
        numbers = [c.get(k, 0) for k in ("full_5", "pci_fallback", "quality_blocked", "other_pavement")]
        lines.append(f"| {r['display_name']} | {r['route_length_km']:.3f} | {r['lane_count']} / "
                     f"{r['lanes_in_grid']} | {r['grid_lane_m']/1000:.3f} | {r['grid_units']} | "
                     + " | ".join(map(str, numbers)) + f" | {r['grid_units']-sum(numbers)} |")
    scopes = "、".join(r["display_name"] for r in routes if r["scope_review"])
    if scopes:
        lines += ["", f"**优先核对委托范围**　{scopes}。车道数或覆盖区间存在差异，不能据此推定漏检。"]
    lines += [
        "", "需用正式委托与考核清单确认应评范围。网格里程按车道累计，不能直接作为路线里程或考核分母。"
        "五项齐备仅指同一行有值。分项实际覆盖、检测日期及入档时间仍需凭据。",
        "", "## 应追查哪些资料", "",
    ]
    gaps = Counter(tuple(u["missing_components"]) for u in units if u["status"] == "pci_fallback")
    for fields, count in gaps.most_common():
        lines.append(f"- {count:,} 个单元缺 {'、'.join(x.upper() for x in fields)}。"
                     "先查原始分项成果与交付范围，缺失成因待核。")
    if counts.get("quality_blocked"):
        lines.append(f"- {counts['quality_blocked']:,} 个单元在本期质量清单中，仅供异常定位。")
    if counts.get("other_pavement"):
        lines.append(f"- {counts['other_pavement']:,} 个水泥路面单元转专业流程。")
    lines += [
        f"- {sum(u.get('thickness_conflict', False) for u in units):,} 个单元有结构厚度冲突标记，"
        f"{sum(u.get('maintenance_conflict', False) for u in units):,} 个有养护历史冲突标记，需调阅关联档案。",
        "", "## 归并核验", "",
        f"逐条检查 {check['required']:,} 条对象与问题关联。按方向和车道固定分组得到 "
        f"{check['fixed_groups']} 组，按相同管理范围、来源文件、工作表和证据要求归并为 {len(tasks)} 组。"
        "两种分组展开后，单元、缺项与引用逐项一致。同文件只代表可合并调阅，不证明同一合同或相同缺失原因。",
        "",
        f"S1 分页 {data['pages']} 次，原工作簿逐行核对 {state['verification']['verified_rows']:,} 条。"
        "本轮自动检查没有外发申请、调用外部模型或生成正式养护计划。",
        "",
        "[路段及各类车道里程](routes.csv) · [补证待办](tasks.csv) · [逐单元映射](members.csv) · "
        "[固定分组](fixed_groups.csv) · [底册](units.jsonl) · [档案来源](context_sources.jsonl) · [版本与核验](manifest.json)",
    ]
    return "\n".join(lines) + "\n"


def publish(root, session, state):
    parent = root / REPORTS
    parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    target = parent / session.run_id
    data, groups = state["inventory"], state["groups"]
    with TemporaryDirectory(dir=parent) as temp:
        out = Path(temp)
        for name, rows in (("units", data["units"]), ("context_sources", data["context_sources"].values())):
            with (out / (name + ".jsonl")).open("w", encoding="utf-8") as stream:
                for row in rows:
                    stream.write(_json(row) + "\n")
        for table in ("members", "fixed_groups"):
            _csv(out / (table + ".csv"), groups[table])
        _csv(out / "routes.csv", [_route_row(r) for r in data["routes"]])
        _csv(out / "tasks.csv", [
            {"待办ID": t["task_id"], "路段": t["route_id"], "问题": t["kind"],
             "责任单位": t["owner"], "建议复核角色": t["reviewer"], "涉及对象数": t["member_count"],
             "车道公里": t["lane_m"]/1000, "缺项": "、".join(t["gaps"]),
             "调阅材料": t["request"], "影响": t["impact"], "来源文件": "、".join(t["source_files"])}
            for t in groups["tasks"]
        ])
        _write_json(out / "tasks.json", groups["tasks"])
        _write_json(out / "tickets.json", state["tickets"])
        (out / "report.md").write_text(_markdown(session, state), encoding="utf-8")
        manifest = dict(run_id=session.run_id, revision=session.revision,
                        decision_date=session.a1.decision_date.isoformat(),
                        cutoff=session.a1.fact_cutoff.isoformat(), time_mode=session.a1.time_mode,
                        routes=data["routes"], snapshot=data["snapshot"], raw_files=data["raw_files"],
                        pages=data["pages"], verification=state["verification"], audit=state["audit"],
                        skill=session.skill, cloud_calls=0, policy_version=session.a1.policy_version,
                        files={name: sha256(out / name) for name in sorted(FILES)})
        _write_json(out / "manifest.json", manifest)
        if target.exists():
            for name in (*FILES, "manifest.json"):
                if sha256(target / name) != sha256(out / name):
                    raise Rejected("existing_run_differs")
        else:
            out.rename(target)
    return target


def open_run(root, run_id, principal):
    if not re.fullmatch("[a-f0-9]{24}", run_id):
        raise Rejected("invalid_run_id")
    directory = root / REPORTS / run_id
    manifest = json.loads((directory / "manifest.json").read_text())
    session = local_session(root, principal, [r["route_id"] for r in manifest["routes"]],
                            date.fromisoformat(manifest["decision_date"]), revision=manifest["revision"],
                            cutoff=date.fromisoformat(manifest["cutoff"]), time_mode=manifest["time_mode"])
    if (manifest["run_id"] != run_id or session.run_id != run_id or session.skill != manifest["skill"]
            or digest(manifest["snapshot"]) != session.a1.artifact_manifest
            or manifest["policy_version"] != session.a2.policy_version
            or set(manifest["files"]) != FILES):
        raise Rejected("stale_run")
    for name, expected in manifest["files"].items():
        if sha256(directory / name) != expected:
            raise Rejected("report_hash_mismatch")
    for name, expected in manifest["raw_files"].items():
        if sha256(raw_path(root, name)) != expected:
            raise Rejected("source_hash_mismatch")
    return directory, session, manifest
