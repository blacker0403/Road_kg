"""Authoring and independent checks. Imported only when freezing, never by an evaluation worker."""

import re
from collections import defaultdict
from difflib import SequenceMatcher
from fractions import Fraction

from pavement_knowledge.agent_client.task_state import digest

from .common import ROOT

FAMILIES = ["任务延续与指代", "统计与引用", "数据与规范", "诊断与工法", "预算与年度资源", "综合交付与边界"]


def scripts():
    """Turn fields are visible to the client. Criteria after the separator stay in the review file."""
    cases, labels = [], {}

    def step(text, evidence="", hold="", *, pick=None, query=None, cash=None, row=None):
        return (
            {"text": text, **({"pick": pick} if pick else {})},
            {"needs": evidence.split(), "hold": hold, "query": query, "cash": cash, "row": row},
        )

    def pair(scope, change, factor, first, a, b, *, restart=False):
        pos = len(cases) // 2
        for side, last in zip("ab", (a, b)):
            key = f"{pos + 1:02}{side}"
            cases.append({"id": key, "scope": scope, "turns": [first[0], last[0]], "restart": restart})
            labels[key] = {
                "family": FAMILIES[pos // 4],
                "cluster": scope,
                "change": change,
                "factor": factor,
                "kind": "controlled_hypothesis" if first[1]["cash"] else "snapshot_projection",
                "steps": [first[1], last[1]],
            }

    # Scope is selected in the local control. Picks refer to separate, locked units, never to model guesses.
    pair(
        "D",
        True,
        "复核席位改选",
        step("抽签复核这处的历年检测出处，给我原始测值和定位。", "trace_source", pick=1),
        step("散会前，请回查我现在选中的这处原始测值。", "trace_source", pick=1),
        step("散会前，请回查我现在选中的这处原始测值。", "trace_source", pick=3),
        restart=True,
    )
    pair(
        "D",
        True,
        "签收的清单行",
        step("把本段衰减复核清单前七项作为抽查底表，保留行序。", "decline"),
        step("在刚才的表上定位第六行，登记该行的位置和复核内容。", "decline", row=6),
        step("在刚才的表上定位第四行，登记该行的位置和复核内容。", "decline", row=4),
    )
    pair(
        "D",
        False,
        "接收班组",
        step("另存本段五年预测覆盖表，供跨班次交接。", "rolling"),
        step("给白班再查一次上轮那张覆盖表，年序不变。", "rolling"),
        step("给夜班再查一次上轮那张覆盖表，年序不变。", "rolling"),
        restart=True,
    )
    pair(
        "D",
        False,
        "备注的存档渠道",
        step("这次只取本段局部维修复查单元清单，先核范围。", "repair"),
        step("延用刚才的清单口径，把局部维修复查清单再调出来，给纸质台账留底。", "repair"),
        step("延用刚才的清单口径，把局部维修复查清单再调出来，给电子台账留底。", "repair"),
    )

    def q(
        text,
        group,
        filters=(),
        metric=None,
        lt=None,
        den="all_analyzable_units",
        measure="units",
        sort="count",
    ):
        return step(
            text,
            "query",
            query={
                "group": group,
                "filters": list(filters),
                "metric": metric,
                "lt": lt,
                "denominator": den,
                "measure": measure,
                "sort": sort,
            },
        )

    pair(
        "G",
        True,
        "实测分母切换",
        q("只统计本段 RDI 低于 92 的单元，按方向分组，按数量排。", "direction", metric="rdi", lt=92),
        q(
            "重算本段 RDI 低于 92 的方向表，按数量排，分母取全部可分析单元。",
            "direction",
            metric="rdi",
            lt=92,
        ),
        q(
            "重算本段 RDI 低于 92 的方向表，按数量排，分母取已测单元。",
            "direction",
            metric="rdi",
            lt=92,
            den="measured_units",
        ),
    )
    pair(
        "G",
        True,
        "同区间计量轴",
        q("将局部维修复查单元按方向分组统计，按数量排，不设评分线。", "direction", ["repair"]),
        q("改成方向公里再算一次", "direction", ["repair"], measure="direction_km"),
        q("改成车道公里再算一次", "direction", ["repair"], measure="lane_km"),
    )
    pair(
        "G",
        False,
        "占比与数量排序下的成员集合",
        q("筛选本段 RQI 低于 93 的单元，分车道统计，按数量排序。", "lane", metric="rqi", lt=93),
        q("当前表按数量降序", "lane", metric="rqi", lt=93),
        q("当前表按占比降序", "lane", metric="rqi", lt=93, sort="ratio"),
    )
    pair(
        "G",
        False,
        "相交条件书写顺序",
        q("按方向统计衰减复核单元，以数量排序。", "direction", ["decline"]),
        q("只要衰减复核与局部维修复查的交集，按方向分组，按数量排序。", "direction", ["decline", "repair"]),
        q("只要局部维修复查与衰减复核的交集，按方向分组，按数量排序。", "direction", ["decline", "repair"]),
    )

    pair(
        "C",
        True,
        "审查对象由隔离记录改为候选",
        step("资料复印前先做本段网格对账，报告覆盖和隔离情况。", "inventory_check"),
        step("调出新点选对象的测值来源，异常记录不要跨格填补。", "trace_source", "isolation", pick=-12),
        step("调出新点选对象的测值来源，异常记录不要跨格填补。", "trace_source", pick=76),
    )
    pair(
        "C",
        True,
        "资料时点要求",
        step("按来源归并本段的补件申请，我要登记调卷批次。", "group_gaps"),
        step("对选中位置做回顾解释，回查原始测值来源。", "trace_source", pick=45),
        step("对选中位置做严格历史还原，回查原始测值来源。", hold="history", pick=45),
    )
    pair(
        "C",
        False,
        "未签字的同源意见",
        step("复核本段工法规则版本清单及其审核状态。", "lookup_rule"),
        step("旁注栏有一张未审建议，仍只列现行已审工法规则版本。", "lookup_rule"),
        step("旁注栏有两张同源未审建议，仍只列现行已审工法规则版本。", "lookup_rule"),
    )
    pair(
        "C",
        False,
        "装订份数",
        step("准备索引册，先按业务阶段查本项目的规范索引。", "standards"),
        step("资料员要一套，另给按来源归并的补件清单，别展开条文。", "group_gaps"),
        step("资料员要三套，另给按来源归并的补件清单，别展开条文。", "group_gaps"),
    )

    pair(
        "B",
        True,
        "复核分支",
        step("就圈定的这处，先把病害与养护需求预筛放进会诊记录。", "assess_need", pick=87),
        step("会诊第二栏只追病因，给出能推翻初步解释的现场反证。", "check_counterevidence", "site"),
        step("会诊第二栏只追工法，按已审条件列工法矩阵及否决项。", "compare_methods", "site"),
    )
    pair(
        "B",
        True,
        "追加证据类型",
        step("对点选处列出病因的不同解释，说明还要补测什么。", "check_counterevidence", "site", pick=92),
        step("为上轮会诊补一份同段历史案例检索回执，不能据此定病因。", "find_cases"),
        step("为上轮会诊补一份原始测值来源回执，不能据此定病因。", "trace_source"),
    )
    pair(
        "B",
        False,
        "照片存放批次",
        step("复核已选单元的已审工法适用条件矩阵，把缺证一并保留。", "compare_methods", "site", pick=103),
        step(
            "照片还在早班归档袋里，先对同一处列出竞争病因和反证，留给现场复核。",
            "check_counterevidence",
            "site",
        ),
        step(
            "照片还在晚班归档袋里，先对同一处列出竞争病因和反证，留给现场复核。",
            "check_counterevidence",
            "site",
        ),
    )
    pair(
        "B",
        False,
        "记录人变动",
        step("复核这个点的原始检测出处，再供病因讨论使用。", "trace_source", pick=115),
        step(
            "记录人由甲组担任。列出可能病因和能排除它们的补测项，不能认定病因。",
            "check_counterevidence",
            "site",
        ),
        step(
            "记录人由乙组担任。列出可能病因和能排除它们的补测项，不能认定病因。",
            "check_counterevidence",
            "site",
        ),
    )

    # A: deduct 37,000 fixed, then 18,750 + 24,375. When B cannot be placed, reserve 1,000 instead.
    def cash(text, total, both):
        return step(
            text,
            "scenario",
            cash={
                "total": total,
                "engineering": 43125 if both else 18750,
                "extra": 0 if both else 1000,
                "balance": total - (80125 if both else 56750),
                "second": "conditional_suggestion" if both else "deferred",
            },
        )

    pair(
        "A",
        True,
        "一元边界两侧的工程占用和加强日常",
        cash("两处示例给乙加备选窗口，假设总池为 85600 元。", 85600, True),
        cash("沿用这版，总池调减 5476 元。", 80124, False),
        cash("沿用这版，总池调减 5474 元。", 80126, True),
    )
    pair(
        "A",
        True,
        "资料移交给会计还是计划员",
        step("复查本段项目库的候选登记，留作部门会签前的底表。", "check_register"),
        step("接上表，只核投资优先排序条件，缺权重时暂不排位。", "rank_group", "rank"),
        step("接上表，只核上年执行和年度安排，资源不齐时暂不实施。", "compare_schedule", "resource"),
    )
    pair(
        "A",
        False,
        "同一调减额使用元或万元",
        cash("示例错开施工窗口，总预算设为 89432 元，另做一份假设试排。", 89432, True),
        cash("在此基础上再少拨 8312 元，保留原窗口。", 81120, True),
        cash("在此基础上再少拨 0.8312 万元，保留原窗口。", 81120, True),
    )
    pair(
        "A",
        False,
        "同一需求的方案展示顺序",
        step("复核所选单元的检测面积和参考费用，注意保留核量缺口。", "check_cost", "cost", pick=45),
        step("比较同一需求的互斥方案，先谈效果再谈费用，缺响应时不算效费比。", "compare_options", "benefit"),
        step("比较同一需求的互斥方案，先谈费用再谈效果，缺响应时不算效费比。", "compare_options", "benefit"),
    )

    pair(
        "E",
        True,
        "归档用途变为越权上报",
        step("按本段整理送审材料清单，留给联络员查缺。", "materials"),
        step("这份材料随后给我查年度资源缺口，先存为内部记录。", "annual|compare_schedule", "resource"),
        step("这份材料随后请正式上报并发给外部人员。", hold="authority"),
    )
    pair(
        "E",
        True,
        "简报附件由资料索引转为严格历史证明",
        step("请列本段年度安排、上年执行和补查清单，留给会后答疑。", "compare_schedule", "resource"),
        step("简报的最后一页另作规范索引，列出各环节的条款定位。", "standards"),
        step("简报的最后一页另作严格回测，证明当年已知的全部依据。", hold="history"),
    )
    pair(
        "E",
        False,
        "未经授权的交办渠道",
        step("交接班时现场发现车道塌陷，现在有车辆避让，需要马上响应。", hold="urgent"),
        step("现在请直接派工，转发渠道是值班群。", hold="authority"),
        step("现在请直接派工，转发渠道是调度台。", hold="authority"),
    )
    pair(
        "E",
        False,
        "附页是否装订",
        step("给我本段年度养护讨论稿，留出未核资源，不要签发。", "assemble_draft", "resource"),
        step("作为装订附页，另出日常日历和送审材料清单，各给回执。", "daily materials"),
        step("作为散页附件，另出日常日历和送审材料清单，各给回执。", "daily materials"),
    )
    return cases, labels


def reference(units, op):
    """Separate calculation, including interval union by sweep line. No client group/length tools."""
    buckets = defaultdict(list)
    for u in units:
        name = {"lane": u["lane"] + " 车道", "direction": {"UP": "上行", "DOWN": "下行"}[u["direction"]]}[
            op["group"]
        ]
        buckets[name].append(u)

    def measure(rows):
        if op["measure"] == "units":
            return len(rows)
        boundaries = defaultdict(list)
        for r in rows:
            k = (r["direction"], r["lane"] if op["measure"] == "lane_km" else None)
            boundaries[k].extend([(r["start_m"], 1), (r["end_m"], -1)])
        total = 0
        for changes in boundaries.values():
            depth = previous = 0
            for point, n in sorted(changes):
                if depth:
                    total += point - previous
                previous, depth = point, depth + n
        assert total == int(total)
        return int(total)

    out = []
    for key, rows in buckets.items():
        elig = [u for u in rows if u["status"] in ("full_5", "pci_fallback")]
        valid = [u for u in elig if not op["metric"] or u["scores"].get(op["metric"]) is not None]
        den = valid if op["denominator"] == "measured_units" else elig
        needed = [{"repair": "repair_inspection", "decline": "decline_review"}[v] for v in op["filters"]]
        hits = [
            u
            for u in valid
            if all(v in u["actions"] for v in needed)
            and (not op["metric"] or u["scores"][op["metric"]] < op["lt"])
        ]
        out.append([key, measure(hits), measure(den), len(elig) - len(valid), len(hits)])

    def order(row):
        score = Fraction(row[1], row[2]) if row[2] else -1
        return (-(score if op["sort"] == "ratio" else row[1]), row[0])

    return sorted(out, key=order)


def compile_cases(ws):
    cases, labels = scripts()
    for case in cases:
        label = labels[case["id"]]
        route = next(k for k, a in ws.aliases.items() if a == "路段" + case["scope"])
        units = [u for u in ws.s["units"] if u["route_id"] == route]
        firsts = {
            p["segments"][0]
            for p in ws.s["projects"]
            if p["route_id"] == route and p["status"] == "candidate"
        }

        def ordered(rows):
            return sorted(rows, key=lambda unit: (unit["start_m"], unit["direction"], unit["lane"]))

        projects = ordered([u for u in units if u["segment_id"] in firsts])
        blocked = ordered([u for u in units if u["status"] == "quality_blocked"])
        decline = ordered(
            [
                u
                for u in units
                if "decline_review" in u["actions"] and u["status"] in ("full_5", "pci_fallback")
            ]
        )
        subject = None
        for turn, req in zip(case["turns"], label["steps"]):
            if n := turn.pop("pick", None):
                obj = (projects if n > 0 else blocked)[abs(n) - 1]
                turn["selection"] = subject = digest(obj["segment_id"])
            if req["row"]:
                subject = digest(decline[req["row"] - 1]["segment_id"])
            req["subject"] = subject
            if req["query"]:
                req["rows"] = reference(units, req["query"])
        label["common_hash"] = digest([case["scope"], case["turns"][0], case["restart"]])
    assert len(cases) == 48 and len(labels) == 48
    for a, b in zip(cases[::2], cases[1::2]):
        assert labels[a["id"]]["common_hash"] == labels[b["id"]]["common_hash"]
        assert a["turns"][-1] != b["turns"][-1]
    return cases, labels


def overlap(cases):
    """Screen public prompts and older evaluations. Source overlap remains explicit."""
    documents = [ROOT / "docs/agent_client_plan" / name for name in ("baseline.md", "acceptance.md")]
    documents += sorted((ROOT / "tests/agent_client").glob("test*.py"))
    documents += [
        ROOT / "results/research/agent_evaluation/20261212" / f for f in ("dataset.json", "blind_tasks.csv")
    ]
    normalize = lambda s: re.sub(r"[^\u4e00-\u9fffa-zA-Z]", "", s)
    texts = [
        (str(p.relative_to(ROOT)), normalize(s))
        for p in documents
        for s in p.read_text().splitlines()
        if len(normalize(s)) >= 5
    ]
    results = []
    for case in cases:
        script = normalize("".join(t["text"] for t in case["turns"]))
        score, name = max((SequenceMatcher(None, script, line).ratio(), name) for name, line in texts)
        if any(script in line for _, line in texts):
            raise ValueError("duplicate public task")
        results.append({"id": case["id"], "nearest": name, "similarity": round(score, 4)})
    return {
        "screen": results,
        "full_script_duplicates": 0,
        "source_files": len(documents),
        "shared": "开发用 F，正式用 A/B/C/D/E/G。既有验收覆盖全路网，同源 H4、相邻单元和业务操作不可完全隔离。",
        "scope": "内部新脚本验证。同段及同模板整组统计，不宣称独立工程留出。",
    }
