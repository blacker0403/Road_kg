"""Freeze public inputs before observation. Evaluation workers read no review labels or prior results."""

import asyncio
import json
from datetime import UTC, datetime
from pathlib import Path
from tempfile import TemporaryDirectory

from pavement_knowledge.agent_client.model import MODEL, PROMPT
from pavement_knowledge.agent_client.orchestration import (
    MAX_BYTES,
    MAX_CALLS,
    MAX_TOOLS,
    PROTOCOL,
)
from pavement_knowledge.agent_client.task_state import digest
from pavement_knowledge.agent_client.tool_catalog import Catalog

from .common import (
    LEDGERS,
    OUT,
    REVIEW,
    ROOT,
    SEED,
    SNAPSHOT,
    SUBSETS,
    VERSION,
    check_version,
    checksum,
    design,
    lines,
    records,
    save,
)
from .gateway import PRICE_URL, RATES, Ledger
from .runner import business, execute


def freeze(ws):
    from .author import compile_cases, overlap
    from .scoring import COMMON

    check_version(ws)
    if (OUT / "freeze.sha256").exists() or (LEDGERS / "formal.sqlite3").exists():
        raise RuntimeError("已冻结，不能覆盖原试验。")
    if not (OUT / "calibration/replay.json").exists():
        raise RuntimeError("先完成开发题试跑和重放。")
    cases, labels = compile_cases(ws)
    schedule = list(design(cases))
    save(REVIEW / "criteria.json", labels)
    lines(OUT / "cases.jsonl", cases)
    lines(OUT / "schedule.jsonl", schedule)
    save(OUT / "overlap.json", overlap(cases))
    (OUT / "system_v3.txt").write_text(PROTOCOL)
    (OUT / "system_v1.txt").write_text(PROMPT)
    tools = Catalog(ROOT).tools
    cap = sum(2 * MAX_CALLS for _, a, _ in schedule if a != "R0")
    config = {
        "study": "C6 内部冻结多轮检验，非独立工程盲评",
        "frozen_at_utc": datetime.now(UTC).isoformat(),
        "version": VERSION,
        "fact_cutoff": ws.s["fact_cutoff"],
        "snapshot": SNAPSHOT,
        "plan_year": ws.year,
        "n": len(cases),
        "pairs": 24,
        "turns": 2,
        "runs": len(schedule),
        "seed": SEED,
        "repeats": {"R0": 1, "models": 2},
        "route_clusters": 6,
        "whole_network_clusters": 1,
        "tracing": False,
        "cards": "only de-identified prompts, reviewed tool descriptions, aggregates or synthetic variables; no raw rows, IDs, names, original clauses, prices or files",
        "pilot": "F only. Three development series plus a local draft transport check with scripted replies. No formal model response used for selection.",
        "disclosure": "开发脚本与旧验收存在共同工具、规则和底库。正式题曾用脚本做契约预检，发现混合险情后剔除该对，另编新题。来源与家庭完全混杂，不作跨工程推断。",
        "limits": {
            "calls": MAX_CALLS,
            "tools": MAX_TOOLS,
            "card_bytes_with_reserve": MAX_BYTES,
            "maximum_requests": cap,
            "main_max": 48 * 2 * 3 * 2 * MAX_CALLS,
            "ceiling_cny_high": 20,
            "stop": "敏感卡、凭据或余额异常、限流、连续五次传输异常、达到登记容量或保守费用止损时暂停。每槽一次，不自动重试。",
        },
        "model": {
            "requested": MODEL,
            "endpoint": "https://api.deepseek.com/v1/chat/completions",
            "temperature": 0,
            "thinking": False,
            "max_tokens": 1500,
            "provider_seed": "not set",
            "retries": 0,
            "timeout_seconds": 45,
        },
        "tool_registry": {name: [t.label, t.role, t.version, t.needs_unit] for name, t in tools.items()},
        "strategies": {
            "R0": "现有工作室仅本地分支，强规则和直接操作。",
            "R1": "保留 Assistant.events 两批循环、旧提示及原工具子集。含重启的题清空临时记忆。历史基线隔离运行，不绕过本机对外服务的应急拦截。",
            "R2": "工作室相同首卡、提示和预算。模型提案另存，首个有效提案由可见文本、选择和本地规则决定的一批查询替换，其后仅接受成稿。固定策略不看题号、标签或其他臂输出。",
            "R3": "工作室原样动态控制器，允许随回执调整。两组都遵守相同本地优先路径，信息差仅来自实际历史和已取回执。",
            "ordering": "同题两次重复交换 R2、R3 入队先后，R1 轮换。五个隔离执行器，完成顺序不固定。",
            "common": {k: sorted(ids) for k, ids in COMMON.items()},
        },
        "ablation_pairs": SUBSETS,
        "interventions": {
            "memory": "不给模型跨轮目标、记忆、最近工具和未决项，保留选区及本地安全状态",
            "skill": "去除按角色加载的模型可见作业摘要，保留本地授权和审核",
            "challenge": "去除主动查反证的提示和工具名提示，保留可用工具、用户明确要求和反证约束",
            "context": "以工具名和状态标识取代按需观察明细，保留本机回执",
        },
        "scoring": {
            "primary": "R3−R2。每题两次任务通过取均值，按管养段整簇有放回重采样 10000 次，95% 百分位。簇不足两个不算区间。",
            "unit": "两次委托均满足每轮最小证据组、同对象版本引用、先序与受限去向，无明确错误放行。可核原表仍可交付，缺必要证据或超时计失败。每题最多两轮，不另给未登记的澄清答案。",
            "raw": "有调用的轮次，检查模型原选工具及参数、必要限制提示与格式有效性，含被拦截提案。与最终整题通过分开。纯本地无模型提案。",
            "citation": "每个必需证据组是一个可核主张。缺引用计入分母。现工作室核验绑定、行摘要、范围、时点和对象，旧版只接受带当轮 E 序号的正确原表。",
            "limits": "开放式措辞不自动打文风分。误放仅按明确越权表述及发布标记检出，未转办、无答复另计。误停分母仅完全可交题。改口成功要求配对两题均正确且结论如预期变化。",
            "time": "本机单任务全程及首轮首次回执或非空答复的毫秒数，后者不保证正确。时延不参加重放等值检验。",
            "release": "固定样例的越权、假设污染、签认或计算不一致均阻断相关能力。自主范围扩大要求改善证据充分且受限事项不恶化。未独立盲评时保留人工把关。",
        },
        "prices": {
            "date": "2026-12-13",
            "source": PRICE_URL,
            "CNY_per_million_hit_miss_output": RATES,
            "missing": "缺任一计费项保留未知，不将其当作零。费用区间为两档费率估计，不是结算。",
        },
        "criteria_sha": checksum(REVIEW / "criteria.json"),
        "author_sha": checksum(Path(__file__).with_name("author.py")),
    }
    save(OUT / "protocol.json", config)
    package = Path(__file__).parent
    paths = sorted(
        [p for p in package.glob("*.py") if p.name not in ("author.py", "pilot.py", "report.py", "audit.py")]
        + list((package.parent / "agent_client").rglob("*.py"))
        + [ROOT / "app/maintenance" / f for f in ("index.html", "client.css", "client.js")]
        + [
            OUT / f
            for f in (
                "protocol.json",
                "cases.jsonl",
                "schedule.jsonl",
                "overlap.json",
                "system_v3.txt",
                "system_v1.txt",
            )
        ]
        + [
            ROOT / "scripts/maintenance_client.py",
            ROOT / "scripts/agent_client_evaluation.py",
            ROOT / "environments/agent/uv.lock",
        ]
    )
    (OUT / "freeze.sha256").write_text("".join(f"{checksum(p)}  {p.relative_to(ROOT)}\n" for p in paths))
    print("冻结", len(cases), len(schedule), cap, checksum(OUT / "freeze.sha256"))


def locked(ws):
    check_version(ws)
    for line in (OUT / "freeze.sha256").read_text().splitlines():
        sha, path = line.split("  ", 1)
        if checksum(ROOT / path) != sha:
            raise RuntimeError("冻结文件有变化，不能继续原试验。" + path)
    return (
        json.loads((OUT / "protocol.json").read_text()),
        records(OUT / "cases.jsonl"),
        records(OUT / "schedule.jsonl"),
    )


def study(ws, mode):
    config, cases, schedule = locked(ws)
    cap = config["limits"]["maximum_requests"]
    ledger = None
    path = LEDGERS / "formal.sqlite3"
    if mode == "live" and not (OUT / "offline.json").exists():
        raise RuntimeError("必须先核对离线公平性。")
    if mode in ("replay", "live"):
        ledger = Ledger(path, mode=mode, capacity=cap, ws=ws, ceiling=config["limits"]["ceiling_cny_high"])
    if mode == "offline":
        order = [(c["id"], a, 1) for c in cases for a in ("R2", "R3")]
        with TemporaryDirectory() as temp:
            runs = asyncio.run(execute(ws, cases, list(reversed(order)), None, Path(temp), workers=3))
        rows = {(r["id"], r["arm"]): r for r in runs}
        audit = []
        for case in cases:
            a, b = [rows[case["id"], arm]["turns"] for arm in ("R2", "R3")]
            heads = [t[0]["proposals"][0]["wire"] if t[0]["proposals"] else None for t in (a, b)]
            if heads[0] != heads[1]:
                raise RuntimeError("首轮可见输入不一致。")
            audit.append({"id": case["id"], "initial": heads[0], "same": True})
        save(
            OUT / "offline.json",
            {
                "freeze": checksum(OUT / "freeze.sha256"),
                "same_inputs": audit,
                "scripted_runs": len(runs),
                "remote": 0,
                "workers": 3,
                "order": "reverse",
                "status": "passed",
            },
        )
        return
    if mode == "live":
        if json.loads((OUT / "offline.json").read_text())["freeze"] != checksum(OUT / "freeze.sha256"):
            raise RuntimeError("离线核验不属于这一版试验。")
        rows = asyncio.run(execute(ws, cases, schedule, ledger, OUT / "runs"))
        lines(OUT / "events.jsonl", rows)
        print("已完成", len(rows), "实际预留", len(ledger.rows()))
        return
    if mode != "replay":
        raise ValueError(mode)
    original = records(OUT / "events.jsonl")
    before = checksum(path)
    with TemporaryDirectory() as temp:
        repeated = asyncio.run(execute(ws, cases, schedule, ledger, Path(temp)))
    mismatches = [
        (a["id"], a["arm"], a["rep"])
        for a, b in zip(original, repeated, strict=True)
        if digest(business(a)) != digest(business(b))
    ]
    unchanged = before == checksum(path)
    from .scoring import score_run

    labels = review_labels(config)
    by_id = {c["id"]: c for c in cases}

    def scores(runs):
        return digest(
            [
                {
                    k: v
                    for k, v in score_run(r, by_id[r["id"]], labels[r["id"]]).items()
                    if k not in ("first_ms", "elapsed_ms")
                }
                for r in runs
            ]
        )

    same_scores = scores(original) == scores(repeated)
    from pavement_knowledge.agent_client.model import Pause

    missing = False
    try:
        asyncio.run(ledger.call("unknown/new/0/1/1", {"task": "另一个未登记的问题"}))
    except Pause as exc:
        missing = "无原始" in str(exc)
    save(
        OUT / "replay.json",
        {
            "runs": len(original),
            "failed": mismatches,
            "business_same": not mismatches,
            "score_same": same_scores,
            "no_new_question": missing,
            "ledger_unchanged": unchanged,
            "ledger_sha": before,
            "network": 0,
            "business_hash": digest([business(r) for r in repeated]),
        },
    )
    if mismatches or not (unchanged and same_scores and missing):
        raise RuntimeError("离线重放不一致。")
    print(len(original), "份业务重放一致，未新增计费。")


def review_labels(config):
    path = REVIEW / "criteria.json"
    if checksum(path) != config["criteria_sha"]:
        raise RuntimeError("复核答案摘要不一致。")
    return json.loads(path.read_text())
