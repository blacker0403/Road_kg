"""Read a verified local draft. Neither the model nor the browser supplies file paths."""

import json
import re
from collections import Counter
from getpass import getuser

import yaml

from pavement_knowledge.agent import h4_store
from pavement_knowledge.agent.annual_trial import AnnualTrial, simulate
from pavement_knowledge.agent.diagnosis import TASKS
from pavement_knowledge.agent.inventory import ACTIVE

from .specialists import SPECIALS

TOOLS = {
    "standards": "查养护规范与条款定位",
    "overview": "核对路网底册",
    "safety": "筛查历史安全线索",
    "repair": "核对局部维修需求",
    "decline": "筛查衰减线索",
    "blocked": "定位质量隔离单元",
    "projects": "查预防养护项目库",
    "detail": "追溯检测与复核依据",
    "methods": "比对备选工法与缺项",
    "daily": "查日常巡查窗口",
    "annual": "核对年度计划与资源",
    "rolling": "查五年预测覆盖",
    "trial": "复算施工窗口与资金",
    "materials": "整理送审材料",
    "query": "交叉筛选与分组核算",
    **{key: spec[1] for key, spec in SPECIALS.items()},
}
FILTERS = {"safety": "safety_recheck", "repair": "repair_inspection", "decline": "decline_review"}
TOPICS = {
    "safety": "安全复核",
    "repair": "局部维修复查",
    "decline": "衰减复核",
    "blocked": "质量隔离",
    "projects": "预防养护候选",
}
LISTS = set(TOPICS)
DIRECTION = {"UP": "上行", "DOWN": "下行"}
STATUS = {
    "quality_blocked": "质量隔离",
    "other_pavement": "其他路面",
    "full_5": "五项齐备",
    "pci_fallback": "仅按 PCI 评价",
}


def row(*cells, ref=None, route=None):
    return {"cells": [str(c) if c is not None else "待核" for c in cells], "ref": ref, "route": route}


def report(tool, title, answer, columns=(), rows=(), *, note="", signals=(), sources=()):
    return {
        "tool": tool,
        "title": title,
        "answer": answer,
        "columns": columns,
        "rows": list(rows),
        "note": note,
        "signals": list(signals),
        "sources": list(dict.fromkeys(s for s in sources if s)),
    }


def stake(value):
    return f"K{int(value) // 1000}+{value % 1000:03.0f}"


def location(u):
    return f"{DIRECTION[u['direction']]} {u['lane']} 车道 · {stake(u['start_m'])}–{stake(u['end_m'])}"


def clues(u):
    items = [f"{d['name']} {d['measured']:g} {d['unit'].replace('m2', '㎡')}" for d in u.get("distress", [])]
    if "safety_recheck" in u["actions"]:
        items += [
            f"{k.upper()} {v:g}" for k, v in u["scores"].items() if k in ("sri", "pwi") and v is not None
        ]
    return "、".join(items) or STATUS[u["status"]]


class Workspace:
    def __init__(self, root, series=None):
        actor = getuser()
        paths = (root / h4_store.JOURNALS).glob("*.json")
        heads = {}
        for path in paths:
            _, chain = h4_store._journal(root, path.stem)
            if chain and chain[-1]["principal"] == actor and series in (None, path.stem):
                heads[path.stem] = chain[-1]["plan_id"]
        if len(heads) != 1:
            raise ValueError("未找到唯一的本人计划版本，请通过 --series 指定已登记的系列。")
        self.root, self.series = root, next(iter(heads))
        self.folder, manifest, _ = h4_store.open_plan(root, heads[self.series], actor)
        self.bound = h4_store._rebind(root, manifest["version"], actor)
        self.h2_manifest = json.loads((self.bound["h2"] / "manifest.json").read_text())
        self.h1 = root / "results/research/agent_h1" / self.h2_manifest["version"]["h1_id"]
        self.h1_manifest = json.loads((self.h1 / "manifest.json").read_text())
        self.s = h4_store.read_snapshot(self.folder)
        self.snapshot_sha = manifest["files"]["snapshot.json"]
        self.routes = {r["route_id"]: r for r in self.s["routes"]}
        self.aliases = {k: f"路段{chr(65 + i)}" for i, k in enumerate(self.routes)}
        self.units = {u["segment_id"]: u for u in self.s["units"]}
        self.projects = {p["project_id"]: p for p in self.s["projects"] if p["status"] == "candidate"}
        self.year = self.s["years"][0]
        self.standards = []
        for n, step in [(2, "需求诊断"), (3, "投资比选"), (4, "规划与年度计划")]:
            config = yaml.safe_load((root / f"configs/agent/h{n}_reference.yaml").read_text())
            if n == 2:
                self.standards += [
                    row(step, doc, f"{loc} · {pages}") for doc, loc, pages, *_ in config["sources"]
                ]
            else:
                self.standards += [row(step, x["id"], x["location"]) for x in config["standards"]]
        base = root / "results/research/agent_h4_scenarios" / self.folder.name
        self.trials = {}
        if all((base / f"{key}.json").is_file() for key in ("conflict", "shift")):
            for key in ("conflict", "shift"):
                t = AnnualTrial.model_validate_json((base / f"{key}.json").read_text())
                if t.plan_id != self.folder.name or len(t.pools) != 1:
                    raise ValueError("试算与登记版本不符")
                self.trials[key] = t
        self.demo = {self.projects[i.project_id]["route_id"] for t in self.trials.values() for i in t.items}

    def current(self):
        _, chain = h4_store._journal(self.root, self.series)
        return bool(
            chain and chain[-1]["plan_id"] == self.folder.name and chain[-1]["principal"] == getuser()
        )

    def meta(self):
        return {
            "plan": self.folder.name,
            "cutoff": self.s["fact_cutoff"],
            "year": self.year,
            "years": self.s["years"],
            "decision": self.s["decision_date"],
            "demo": sorted(self.demo),
            "routes": [
                {
                    "id": k,
                    "name": r["name"],
                    "grid": r["grid"],
                    "valid": r["operational"],
                    "safety": r["actions"].get("safety_recheck", 0),
                    "projects": len(r["project_ids"]),
                    "repair": r["repair_items"],
                    "selected": len(r["selected"]),
                    "daily": r["calendar"],
                    "blocked": r["counts"].get("quality_blocked", 0),
                }
                for k, r in self.routes.items()
            ],
        }

    def scopes(self, text):
        text = text.upper()
        codes = set(re.findall(r"(?<![A-Z])[GS]\d{1,5}(?!\d)", text))
        if codes - {r["code"] for r in self.routes.values()}:
            return []
        by_code = {k for k, r in self.routes.items() if r["code"] in codes}
        by_name = {k for k, r in self.routes.items() if r["name"].split()[0] in text}
        if "新阳" in text and not by_name:
            by_name = {k for k, r in self.routes.items() if "新阳" in r["name"]}
        if by_name and by_code:
            common = by_name & by_code
            if {self.routes[k]["code"] for k in common} != codes or len(
                {self.routes[k]["name"].split()[0] for k in by_name}
            ) > 1:
                return sorted(by_name | by_code)
            return sorted(common)
        if by_name or by_code:
            return sorted(by_name | by_code)
        return [""] if any(w in text for w in ("全网", "全路网", "所有路段", "全部路段")) else None

    def scope(self, route):
        ids = route.split(",") if route else list(self.routes)
        if not ids or len(set(ids)) != len(ids) or not set(ids) <= self.routes.keys():
            raise ValueError("unknown_route")
        return ids

    def label(self, route):
        return "、".join(self.routes[k]["name"] for k in self.scope(route)) if route else "全路网"

    def items(self, tool, route):
        if tool == "projects":
            items = (self.units[p["segments"][0]] for p in self.projects.values())
        elif tool == "blocked":
            items = (u for u in self.units.values() if u["status"] == "quality_blocked")
        else:
            items = (
                u for u in self.units.values() if u["status"] in ACTIVE and FILTERS[tool] in u["actions"]
            )
        ids = self.scope(route)
        return sorted(
            (u for u in items if u["route_id"] in ids),
            key=lambda u: (u["route_id"], u["start_m"], u["direction"], u["lane"]),
        )

    def run(self, tool, route="", ref="", limit=0, budget=None):
        if tool not in TOOLS or tool == "query":
            raise ValueError("未知范围或工具")
        ids = self.scope(route)
        routes = [self.routes[k] for k in ids]
        label = self.label(route)
        name = lambda r: self.routes[r["route_id"]]["name"]
        total = lambda key: sum(r[key] for r in routes)
        subset = lambda key: [r for r in self.s[key] if r["route_id"] in ids]
        nproj = sum(len(r["project_ids"]) for r in routes)
        selected = sum(len(r["selected"]) for r in routes)
        if tool == "standards":
            return report(
                tool,
                "规范与条款定位",
                "按需求诊断、投资比选、规划与年度计划列出当前版本的参考依据。",
                ["环节", "文件", "核对位置"],
                self.standards,
                note="仅用于定位。请回查适用版本与条文原文，待审核条件不能作为正式判据。",
                sources=[f"configs/agent/h{n}_reference.yaml" for n in (2, 3, 4)],
            )
        if tool == "overview":
            safety = sum(r["actions"].get("safety_recheck", 0) for r in routes)
            return report(
                tool,
                label + " · 需求概览",
                f"{label}覆盖 {total('grid'):,} 个网格，{total('operational'):,} 个可用于分析。"
                f"有 {safety} 处历史安全线索需复核，{nproj} 个预防养护候选项目，{selected} 个已核验列入。",
                ["路段", "可分析 / 总数", "安全线索", "预防候选"],
                [
                    row(
                        r["name"],
                        f"{r['operational']} / {r['grid']}",
                        r["actions"].get("safety_recheck", 0),
                        len(r["project_ids"]),
                        route=r["route_id"],
                    )
                    for r in routes
                ],
                note="线索与候选可能重叠。历史检测无法反映此刻路况，需查现场和处治回执。",
                signals=["has_safety"] if safety else [],
            )
        if tool in LISTS:
            units = self.items(tool, route)
            visible = units[: limit or None]
            note = "按路段、起点、方向、车道排列，顺序不代表处治优先级。"
            if tool == "safety":
                note += "历史坑槽或抗滑线索须核对现场与处治回执，不能直接判为现存隐患。"
            if tool == "blocked":
                note += "隔离项只供追溯和复测，不参与病害或工法判断。"
            if tool == "projects":
                note += "每个项目以首个单元定位。备选工法互斥，仍需补查和签认。"

            def reason(u):
                if tool == "projects":
                    p = self.projects[u["project_id"]]
                    return f"{len(p['methods'])} 个备选 · " + p["holds"][0]
                return u["follow_up"] if tool in ("blocked", "decline") else clues(u)

            return report(
                tool,
                label + " · " + TOPICS[tool],
                f"{label}共找到 {len(units):,} 项{TOPICS[tool]}记录。"
                + (f"已列出前 {limit} 项。" if len(visible) < len(units) else "")
                + (
                    f"首项在 {name(visible[0])} {location(visible[0])}，{reason(visible[0])}。"
                    if visible
                    else ""
                ),
                ["路段", "方向与桩号", "复核提示"],
                [row(name(u), location(u), reason(u), ref=u["segment_id"]) for u in visible],
                note=note,
                signals=["has_items" if visible else "empty"],
            )
        if tool in ("detail", "methods"):
            u = self.units.get(ref)
            if not u or u["route_id"] not in ids:
                return report(
                    tool,
                    "请指定核查位置",
                    "请从当前路段的清单中点选一处，或告诉我想查第几项。",
                    signals=["need_selection"],
                )
            return self.detail(u, tool)
        if tool == "daily":
            work = [w for w in subset("daily") if w["window_start"]]
            kinds = Counter(w["task"] for w in work)
            return report(
                tool,
                f"{self.year} · 日常养护日历",
                f"{label}有 {len(work):,} 个巡查与检查窗口，另有 {total('repair_items'):,} 条局部维修复查记录。"
                + "、".join(f"{k} {v} 次" for k, v in kinds.items())
                + "。",
                ["路段", "作业", "起日", "止日", "范围"],
                [
                    dict(
                        row(name(w), w["task"], w["window_start"], w["window_end"], w["scope"]),
                        _identity=("daily_window", w["work_id"]),
                    )
                    for w in sorted(work, key=lambda w: w["window_start"])
                ],
                note="按Ⅰ级假设生成的自然周期，实际等级、工单与执行记录待核。维修记录按病害计，同一网格可有多条。",
            )
        if tool == "annual":
            return report(
                tool,
                f"{self.year} · 年度计划核查",
                f"{label}有 {nproj} 个预防养护候选，已核验列入 {selected} 个。"
                "上年执行、最新实测、补查签认与量价仍待核实。需要逐项核对以下资源，不能据此认定没有养护需求。",
                ["路段", "资源", "状态", "需要核实"],
                [row(name(r), r["kind"], r["status"], r["request"]) for r in subset("resources")],
                note="年度研究草案，尚未发布。日常养护另列，不能用预防项目数代替。",
                signals=["missing_resources"],
            )
        if tool == "materials":
            return report(
                tool,
                "送审前补证清单",
                f"{label}需复核 {len(subset('tasks'))} 份材料。先核上年批复、实际完成与结转，再核本年范围和资源。",
                ["路段", "材料", "复核角色", "核对内容"],
                [
                    dict(
                        row(name(r), r["title"], r["reviewer"], r["request"]),
                        _identity=("material", r["task_id"]),
                    )
                    for r in subset("tasks")
                ],
                note="本清单只用于组织复核，不触发签认或报送。",
            )
        if tool == "rolling":

            def span(arr):
                return f"{arr[0]:.2f}–{arr[1]:.2f}" if arr else "缺预测"

            missing = sorted({r["year"] for r in subset("rolling") if not r["scenarios"]})
            return report(
                tool,
                label + " · 五年规划",
                f"{label}规划期为 {self.year}–{self.s['years'][-1]} 年。"
                + (
                    f"{'、'.join(map(str, missing))} 年缺预测，需更新后再比较。"
                    if missing
                    else "各年均有预测情景。"
                ),
                ["路段", "年份", "PCI 均值", "PQI 均值", "情景数"],
                [
                    row(name(r), r["year"], span(r["pci"]), span(r["pqi"]), r["scenarios"])
                    for r in subset("rolling")
                ],
                note="表中为模型情景均值的最小至最大范围。PQI 仅统计五项齐备单元，不能视作实测或养护收益。",
                signals=["forecast_gap"] if missing else [],
            )
        if tool == "trial":
            return self.trial(route, budget)
        raise ValueError("unknown or permission-bound tool")

    def detail(self, u, tool):
        where = self.routes[u["route_id"]]["name"] + " " + location(u)
        sources = [u["locator"], u.get("detail_locator")] + [d["locator"] for d in u.get("distress", [])]
        if u["status"] not in ACTIVE:
            return report(
                tool,
                where,
                f"{STATUS[u['status']]}。{u['follow_up']}。该单元不可用于工法比选。",
                sources=sources,
                signals=["isolated"],
            )
        project = self.projects.get(u["project_id"])
        safety = "safety_recheck" in u["actions"]
        signals = (["has_safety"] if safety else []) + (["has_candidate"] if project else [])
        if tool == "methods":
            if not project:
                return report(
                    tool,
                    where,
                    "该单元没有在审的预防养护候选。请先查检测依据与复核要求。",
                    sources=sources,
                    signals=["no_candidate"],
                )
            atom = next(
                self.s["atoms"][m]
                for m in project["members"]
                if self.s["atoms"][m]["segment_id"] == u["segment_id"]
            )

            def trial(o):
                p = o["main_trial"]
                if not p or p["low_yuan"] is None or p["high_yuan"] is None:
                    return "缺量价"
                return (
                    f"{p['low_yuan']}–{p['high_yuan']}" if p["low_yuan"] != p["high_yuan"] else p["low_yuan"]
                )

            return report(
                tool,
                where,
                f"该单元有 {len(atom['options'])} 个互斥备选。{'。'.join(project['holds'])}。",
                ["备选工法", "主体试算（元）", "还需核实"],
                [
                    dict(
                        row(
                            o["treatment"],
                            trial(o),
                            "、".join(self.s["checks"].get(k, k) for k in o["method_gaps"]) or "仍需现场签认",
                        ),
                        _identity=("method", o["option_id"]),
                    )
                    for o in atom["options"]
                ],
                note="单元主体参考试算，未核定工程量、附加费用和结算价。不能相加或据此认定最优。",
                sources=sources,
                signals=signals,
            )
        readings = [
            row(k.upper().replace("PCI_STANDARD", "标准 PCI"), v)
            for k, v in u["scores"].items()
            if v is not None
        ]
        checks = [row(TASKS[a][0], TASKS[a][1]) for a in u["actions"] if a in TASKS]
        return report(
            tool,
            where,
            f"{where}。历史记录显示{clues(u)}。{u['follow_up']}。",
            ["检测指标 / 责任角色", "原表分值 / 复核要求"],
            readings + checks,
            note=("先核现场与处治回执。历史线索不能证明当前仍有隐患。" if safety else "")
            + "分项有效里程和最新检测日期仍需核实。",
            signals=signals,
            sources=sources,
        )

    def trial(self, route, budget):
        if not self.demo or (route and self.demo != {route}):
            return report(
                "trial",
                "缺少同范围试算输入",
                "此范围没有已绑定的试算样例。可先核年度资源，或切换到示例路段。",
                signals=["no_sample"],
            )
        rows = []
        for key, title in (("conflict", "共用分流通道"), ("shift", "增加备选窗口")):
            t = self.trials[key]
            if budget is not None:
                raw = t.model_dump()
                raw["pools"][0]["budget_yuan"] = budget
                t = AnnualTrial.model_validate(raw)
            result = simulate(t, self.s)
            (ledger,) = result["ledgers"].values()
            count = sum(i["status"] == "conditional_suggestion" for i in result["lines"].values())
            gaps = {g.split(":")[0] for i in result["lines"].values() for g in i["gaps"]}
            reason = "、".join(v for k, v in (("traffic", "分流冲突"), ("funding", "额度不足")) if k in gaps)
            rows.append(
                row(
                    title,
                    count,
                    ledger["engineering_yuan"],
                    ledger["enhanced_yuan"],
                    ledger["remaining_yuan"],
                    reason or "仍待核验",
                )
            )
        label = "、".join(self.routes[k]["name"] for k in sorted(self.demo))
        return report(
            "trial",
            label + " · 假设试排",
            f"仅试排 {label} 的 {len(t.items)} 个示例项目。假设总预算 {t.pools[0].budget_yuan:,.2f} 元，"
            f"共用通道时 {rows[0]['cells'][1]} 个具备条件，增加备选窗口后 {rows[1]['cells'][1]} 个，"
            f"后者余额 {rows[1]['cells'][4]} 元。",
            ["假设", "有条件建议", "工程费", "加强日常", "余额", "提示"],
            rows,
            note="金额单位为元。预算、费用、窗口与签认均为假设。负余额表示资金缺口，未试排其他项目，不改变年度草案。",
            signals=["hypothetical"],
        )

    def query(self, op, route):
        from .evidence import grouped_query

        return grouped_query(self, op, route)
