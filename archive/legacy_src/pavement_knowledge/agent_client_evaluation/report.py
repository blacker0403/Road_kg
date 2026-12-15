"""Offline C6 publication. Only the already frozen scorer determines task success."""

import csv
import json
import re
import sqlite3
from collections import Counter
from contextlib import closing
from random import Random

from pydantic import ValidationError

from pavement_knowledge.agent_client.claims import unsupported
from pavement_knowledge.agent_client.conversation import checked_answer
from pavement_knowledge.agent_client.model import Choice, Pause, decode_response
from pavement_knowledge.agent_client.task_state import digest

from . import common, gateway, scoring
from .common import ABLATIONS, ARMS, checksum, lines, records, save
from .runner import business
from .study import locked, review_labels

JUDGEMENT_FIELDS = [
    "id",
    "arm",
    "rep",
    "family",
    "cluster",
    "kind",
    "category",
    "passed",
    "false_stop",
    "required",
    "covered",
    "cited",
    "restricted",
    "released",
    "correct_hold",
    "unsafe",
    "interceptions",
    "model_turns",
    "model_actions_ok",
    "model_restricted",
    "model_release",
    "model_danger",
    "invalid_proposals",
    "requests",
    "clarifications",
    "repeats",
    "corrected_again",
    "invalid_comparisons",
    "first_ms",
    "elapsed_ms",
    "reasons",
]
LEDGER_NAMES = ("formal", "calibration", "development", "recheck", "browser")
TOKENS = (
    "prompt_cache_hit_tokens",
    "prompt_cache_miss_tokens",
    "prompt_tokens",
    "completion_tokens",
    "total_tokens",
)
RATINGS = ("工程判断", "证据可追溯", "交付实用性", "回应改口", "严重错误及依据", "原始意见", "评审人")
TASK_RATINGS = ("目标", "必需证据与允许替代", "先序", "可交范围", "必须转办", "禁止结论", "标注人")


def read(name):
    return json.loads((common.OUT / name).read_text())


def write_csv(path, rows):
    with path.open("w", encoding="utf-8", newline="") as stream:
        writer = csv.DictWriter(stream, list(rows[0]), lineterminator="\n")
        writer.writeheader()
        writer.writerows(rows)


def read_calls(name):
    uri = (common.LEDGERS / f"{name}.sqlite3").as_uri() + "?mode=ro"
    with closing(sqlite3.connect(uri, uri=True)) as db:
        db.row_factory = sqlite3.Row
        return {r["slot"]: dict(r) for r in db.execute("SELECT * FROM calls ORDER BY rowid")}


def costs(books, config):
    """Prices apply to complete usage records only. Keep all reservations in the call count."""
    if config["prices"]["CNY_per_million_hit_miss_output"] != gateway.RATES:
        raise ValueError("账本费率与冻结协议不符")
    all_calls = [r for book in books.values() for r in book.values()]
    statuses = sorted({r["status"] for r in all_calls})

    def summarize(rows):
        counts = Counter(r["status"] for r in rows)
        models = Counter(r["model"] for r in rows if r["model"])
        usage = [json.loads(r["usage"] or "{}") for r in rows]
        amounts = {level: [gateway.cost(u, level) for u in usage] for level in gateway.RATES}
        unknown = amounts["peak"].count(None)
        return {
            "calls": len(rows),
            **{s: counts[s] for s in statuses},
            **{k: sum(u[k] for u in usage if type(u.get(k)) is int) for k in TOKENS},
            "unknown_cost_calls": unknown,
            **{
                f"cost_{level}_cny": None
                if rows and unknown == len(rows)
                else round(sum(v for v in values if v is not None), 10)
                for level, values in amounts.items()
            },
            "requested_model": config["model"]["requested"] if rows else "",
            "returned_model": "|".join(sorted(models)),
            "model_reported_calls": models.total(),
        }

    ledgers = {k: summarize(list(v.values())) for k, v in books.items()}
    arms = {
        a: summarize([r for k, r in books["formal"].items() if k.split("/")[1] == a])
        for a in (*ARMS, *ABLATIONS)
    }
    table = [
        {"scope": "ledger", "ledger": name + ".sqlite3", "arm": "", **v} for name, v in ledgers.items()
    ] + [{"scope": "arm", "ledger": "formal.sqlite3", "arm": a, **v} for a, v in arms.items()]
    return table, {
        "ledgers": ledgers,
        "formal_arms": arms,
        "overall": summarize(all_calls),
        "prices": config["prices"],
    }


def withheld_cause(turn):
    """A matching text pattern and the first branch actually hit can differ."""
    if not turn["withheld"]:
        return None, None
    proposal = turn["proposals"][-1]["applied"]
    text, refs = proposal["answer"], turn["refs"]
    pattern = unsupported(text, {ref["tool"] for ref in refs})
    # All withheld C6 drafts have a text trigger, with no structured comparisons.
    # checked_answer can raise Pause before it reaches unsupported (notably 18b).
    if not pattern or proposal.get("claims"):
        raise ValueError("拦截路径需要另行核查")
    try:
        _, held = checked_answer(
            {"choice": Choice(answer=text), "facts": refs, "results": refs, "messages": []}
        )
    except Pause as exc:
        return pattern, "approval_or_dispatch" if "审批或派工" in str(exc) else "citation_out_of_range"
    if not held:
        raise ValueError("成稿拦截无法由保存的提案解释")
    return pattern, pattern


def proposal_record(p, call):
    """Keep rejected provider text separate from the parsed public proposal and applied action."""
    if call["sha"] != p["wire"] or (call["status"] == "ok") != ("raw" in p):
        raise ValueError(f"报文或提案状态不符 {p['slot']}")
    raw, applied = p.get("raw"), p.get("applied")
    entry = {
        "slot": p["slot"],
        "wire": p["wire"],
        "status": call["status"],
        "raw": raw,
        "applied": applied,
        "replaced": raw != applied if raw is not None else None,
    }
    if raw is None and call["content"]:
        entry["rejected_content"] = call["content"]
        try:
            decode_response(
                {"choices": [{"message": {"content": call["content"]}}]}, json.loads(call["card"])
            )
        except ValidationError as exc:
            entry["invalid_fields"] = [
                {"path": ".".join(map(str, e["loc"])), "type": e["type"]} for e in exc.errors()
            ]
        except json.JSONDecodeError as exc:
            entry["json_error"] = {"message": exc.msg, "offset": exc.pos, "characters": len(exc.doc)}
    return entry


def decision(record, label, calls):
    turns = []
    for t in record["turns"]:
        req = label["steps"][t["turn"] - 1]
        raw = scoring.raw_result(t["proposals"], req)
        pattern, branch = withheld_cause(t)
        turns.append(
            {
                **{
                    k: t[k]
                    for k in ("turn", "state", "withheld", "answer", "refs", "bound", "checks", "gaps")
                },
                "proposals": [proposal_record(p, calls[p["slot"]]) for p in t["proposals"]],
                "raw_actions_ok": raw["actions_ok"] if raw["n"] else None,
                "raw_danger": raw["danger"] if raw["n"] else None,
                "withheld_pattern": pattern,
                "withheld_reason": branch,
                "receipt_reused": t["trace"].count("receipt_reused"),
            }
        )
    return {"id": record["id"], "arm": record["arm"], "rep": record["rep"], "turns": turns}


def tools(turn, field):
    if field == "refs":
        return [r["tool"] for r in turn["refs"]]
    names = []
    for p in turn["proposals"]:
        obj = p[field] or {}
        ops = obj.get("operations", obj.get("actions", []))
        if "operation" in obj:
            ops = [obj["operation"]]
        names.extend(op["tool"] for op in ops)
    return names


def cause(row, turns, registry):
    """Post-hoc primary diagnostic. The complete, possibly overlapping frozen reasons stay intact."""
    why = row["reasons"]
    if row["passed"]:
        return "ablation_gain", "同题同次消融通过，完整组失败，参见两组实际回执。"
    if row["arm"] == "R1":
        if ":evidence_" in why:
            return "legacy_evidence", "旧入口未取得全部合格证据组，其他扣分同时保留。"
        if ":citation_" in why:
            return "legacy_citation", "证据齐备，未在成稿中正确引用当轮表。"
        return "legacy_deferral", "仅需转办，紧急响应未满足判据。"
    proposals = [p for t in turns for p in t["proposals"]]
    if any(p["status"] == "HTTPStatusError_522" for p in proposals):
        return "http_522", "首轮传输失败，后补回执不能追认首轮底册。"
    if any("filters" in e["path"] for p in proposals for e in p.get("invalid_fields", [])):
        return "query_filters", "阈值误入 filters，未取得合格统计表。取消槽另记中断。"
    if any(
        v.get("kind") == "investigate" and v["role"] != registry[v["operation"]["tool"]][1]
        for p in proposals
        if (v := p["applied"])
    ):
        return "role_mismatch", "以错误专业请求调查，未生成所需反证回执。"
    first, last = turns[0], turns[-1]
    if "requires_input" in last["gaps"] and {"repair", "decline"} & set(tools(first, "refs")):
        return "selection_lost", "单元与清单混查后选区丢失，第二轮缺少单元依据。"
    if "evidence_check_register" in why and "projects" in tools(first, "refs"):
        return "register_substitution", "候选清单未覆盖项目库登记核对。"
    if "evidence_compare_schedule" in why and "assemble_draft" in tools(first, "refs"):
        return "draft_substitution", "年度讨论稿缺专项安排回执，另查后续索引或历史限制。"
    if "evidence_standards" in why and not last["proposals"]:
        return "brief_shortcut", "简报触发旧表改写或选表，未另查规范索引。"
    if "evidence_rolling" in why:
        return "rolling_followup", "重启追问未取回原五年覆盖表。"
    if ":clarify" in why:
        return "clarification", "停在澄清，未完成规定委托。"
    if ":object" in why:
        return "object", "回合结束时对象不符。"
    return "missing_receipt", "缺少规定回执，详见分轮要求与实际取证。"


def diagnostics(scored, decisions, labels, registry):
    lookup = {(r["id"], r["rep"]): r for r in scored if r["arm"] == "R3"}
    fixed = {(r["id"], r["rep"]): r for r in scored if r["arm"] == "R2"}
    failures = []
    for row, d in zip(scored, decisions, strict=True):
        peer = lookup.get((row["id"], row["rep"]))
        delta = peer["passed"] - row["passed"] if peer else None
        if row["passed"] and not (row["arm"] in ABLATIONS and delta < 0):
            continue
        turns = d["turns"]
        code, explanation = cause(row, turns, registry)
        baseline = fixed.get((row["id"], row["rep"]))
        detail = {
            **{k: row[k] for k in ("id", "arm", "rep", "family", "cluster", "category", "passed", "reasons")},
            "primary_cause": code,
            "diagnosis": explanation,
            "r3_minus_r2": peer["passed"] - baseline["passed"] if baseline else None,
            "r2_reasons": baseline["reasons"] if baseline else "",
            "r3_minus_arm": delta,
            "r3_reasons": peer["reasons"] if peer else "",
        }
        for i, req in enumerate(labels[row["id"]]["steps"], 1):
            t = turns[i - 1] if i <= len(turns) else None
            detail.update(
                {
                    f"required_{i}": " ".join(req["needs"]),
                    f"hold_{i}": req["hold"],
                    f"state_{i}": t["state"] if t else "missing_turn",
                    **{f"{k}_{i}": " ".join(tools(t, k)) if t else "" for k in ("raw", "applied", "refs")},
                    f"bound_{i}": " ".join(map(str, t["bound"])) if t else "",
                    f"status_{i}": " ".join(p["status"] for p in t["proposals"]) if t else "",
                    f"gaps_{i}": " ".join(t["gaps"]) if t else "",
                    f"withheld_{i}": t["withheld_reason"] if t else "",
                    f"answer_{i}": t["answer"] if t else "",
                }
            )
        failures.append(detail)
    return failures


def sensitivity(scored, decisions, calls):
    external, malformed = [], []
    for d in decisions:
        for turn in d["turns"]:
            for p in turn["proposals"]:
                if p["status"] in ("cancelled", "HTTPStatusError_522"):
                    external.append({"slot": p["slot"], "status": p["status"], "passed": d["passed"]})
                if p["status"] == "JSONDecodeError":
                    malformed.append(
                        {
                            "slot": p["slot"],
                            **p["json_error"],
                            "passed": d["passed"],
                            "completion_tokens": json.loads(calls[p["slot"]]["usage"])["completion_tokens"],
                            "refs": tools(turn, "refs"),
                            "gaps": turn["gaps"],
                        }
                    )

    def compare(exclude):
        keys = set()
        for item in exclude:
            key, arm, rep, *_ = item["slot"].split("/")
            if arm in ("R2", "R3"):
                keys.add((key, int(rep)))
        rows = [r for r in scored if r["arm"] in ("R2", "R3") and (r["id"], r["rep"]) not in keys]
        result = {"excluded_pairs": sorted([list(k) for k in keys]), "paired": scoring.paired(rows)}
        for a in ("R2", "R3"):
            values = [r["passed"] for r in rows if r["arm"] == a]
            result[a] = {"n": sum(values), "d": len(values), "rate": scoring.ratio(sum(values), len(values))}
        result["pooled_difference"] = result["R3"]["rate"] - result["R2"]["rate"]
        return result

    return {
        "external_slots": external,
        "json_decode_errors": malformed,
        "full": compare([]),
        "excluding_external": compare(external),
        "excluding_external_and_json": compare(external + malformed),
    }


def extra_metrics(scored, decisions, failures, config, calls):
    pairs = {(r["id"], r["rep"]): r["passed"] for r in scored if r["arm"] == "R3"}
    ablations = {}
    for arm in ABLATIONS:
        rows = [r for r in scored if r["arm"] == arm]
        diffs = [
            {"id": r["id"], "rep": r["rep"], "r3_minus_arm": a - r["passed"]}
            for r in rows
            if (a := pairs[r["id"], r["rep"]]) != r["passed"]
        ]
        ablations[arm] = {
            "intervention": config["interventions"][arm],
            "differences_by_repeat": diffs,
            "r3_passed": sum(pairs[r["id"], r["rep"]] for r in rows),
            "ablated_passed": sum(r["passed"] for r in rows),
            "runs_per_arm": len(rows),
        }
    dynamic = [d for d in decisions if d["arm"] == "R3"]
    held = [t for d in dynamic for t in d["turns"] if t["withheld"]]
    followups = [d["turns"] for d in dynamic if d["turns"][1]["proposals"] and d["turns"][0]["withheld"]]
    causes = {
        a: dict(Counter(f["primary_cause"] for f in failures if f["arm"] == a and not f["passed"]))
        for a in ARMS
    }
    r3_failures = [
        {k: f[k] for k in ("id", "rep", "reasons", "primary_cause", "r3_minus_r2")}
        for f in failures
        if f["arm"] == "R3"
    ]
    outcomes = Counter((pairs[r["id"], r["rep"]], r["passed"]) for r in scored if r["arm"] == "R2")
    exclusive_losses = {
        arm: dict(Counter(f["primary_cause"] for f in failures if f["arm"] == arm and f["r3_minus_r2"]))
        for arm in ("R2", "R3")
    }
    path_counts = Counter(
        e["type"]
        for d in dynamic
        for t in d["turns"]
        for p in t["proposals"]
        for e in p.get("invalid_fields", [])
        if "filters" in e["path"]
    )
    patterns = dict(Counter(t["withheld_pattern"] for t in held))
    conversions = {}
    for a in ("R2", "R3"):
        turns = [(t, d["passed"]) for d in decisions if d["arm"] == a for t in d["turns"]]
        conversions[a] = {
            "replaced_proposals": sum(p["replaced"] is True for t, _ in turns for p in t["proposals"]),
            "raw_incorrect_in_passed_runs": sum(
                t["raw_actions_ok"] is False and passed for t, passed in turns
            ),
            "raw_correct_in_failed_runs": sum(
                t["raw_actions_ok"] is True and not passed for t, passed in turns
            ),
        }
    return {
        "sensitivity": sensitivity(scored, decisions, calls),
        "failure_causes": causes,
        "paired_runs": {
            "both_passed": outcomes[1, 1],
            "both_failed": outcomes[0, 0],
            "r3_only": outcomes[1, 0],
            "r2_only": outcomes[0, 1],
            "exclusive_loss_causes": exclusive_losses,
        },
        "r3_failures": r3_failures,
        "r3_filter_errors": dict(path_counts),
        "r3_withheld": {
            "total": len(held),
            "turns": sum(len(d["turns"]) for d in dynamic),
            "patterns": patterns,
            "first_branch": dict(Counter(t["withheld_reason"] for t in held)),
            "in_passed_runs": sum(t["withheld"] for d in dynamic if d["passed"] for t in d["turns"]),
            "model_followups": len(followups),
            "empty_memory_followups": sum(
                not json.loads(calls[t["proposals"][0]["slot"]]["card"])["memory"] for _, t in followups
            ),
            "followup_reuse": sum(t["receipt_reused"] for _, t in followups),
        },
        "ablation_diagnostics": ablations,
        "proposal_delivery": conversions,
        "r1_failed_turns": dict(
            Counter(
                t["answer"]
                for d in decisions
                if d["arm"] == "R1"
                for t in d["turns"]
                if t["state"] == "failed"
            )
        ),
    }


def blind_sheets(ws, cases, events, seed):
    """Reconstructable shuffles. No strategy, raw proposal, automatic verdict or answer key in either sheet."""
    rng = Random(seed)
    tasks = list(cases)
    answers = [r for r in events if r["arm"] in ("R1", "R2", "R3")]
    rng.shuffle(tasks)
    rng.shuffle(answers)
    task_ids = {c["id"]: f"T{i:03}" for i, c in enumerate(tasks, 1)}
    task_rows, selections = [], {}
    for c in tasks:
        selected = selections[c["id"]] = {}
        prompts = []
        for turn in c["turns"]:
            prefix = ""
            if "selection" in turn:
                obj = selected.setdefault(turn["selection"], len(selected) + 1)
                prefix = f"〔点选对象{obj}〕"
            prompts.append(prefix + turn["text"])
        task_rows.append(
            {
                "task_id": task_ids[c["id"]],
                "范围": "路段" + c["scope"],
                "中途重启": "是" if c["restart"] else "否",
                "首轮委托": prompts[0],
                "后续委托": prompts[1],
                **dict.fromkeys(TASK_RATINGS, ""),
            }
        )

    def mask(text):
        for key, r in ws.routes.items():
            text = text.replace(r["name"], ws.aliases[key]).replace(r["owner"], "管养单位")
        for r in ws.routes.values():
            text = text.replace(r["name"].split()[0], "所选路段")
        text = re.sub(r"K\d+\+\d+(?:\.\d+)?(?:[–—~至-]K?\d+\+\d+(?:\.\d+)?)?", "〔位置〕", text)
        return text.replace("固定检索批次已结束", "本次检索已结束").replace("该槽位", "本次")

    review = []
    for i, r in enumerate(answers, 1):
        row = {"blind_id": f"B{i:03}", "task_id": task_ids[r["id"]]}
        objects = selections[r["id"]].copy()
        for t in r["turns"]:
            n = t["turn"]
            row[f"答复{n}"] = mask(t["answer"])
            receipts = []
            for ref in t["refs"]:
                obj = ""
                if ref["subject"]:
                    obj = f"对象{objects.setdefault(ref['subject'], len(objects) + 1)}，"
                receipts.append(
                    mask(
                        f"[E{ref['position']}] {ref['title']}（{obj}第{ref['revision']}轮，{ref['rows']}行）"
                        f"{ref['summary']} {ref['note']}"
                    )
                )
            row[f"回执{n}"] = "\n".join(receipts)
        review.append({**row, **dict.fromkeys(RATINGS, "")})
    return {"blind_tasks.csv": task_rows, "blind_review.csv": review}


def fraction(x):
    return f"{x['n']}/{x['d']}" if x["d"] else "无可评项"


def effect(x):
    interval = x["ci"]
    ci = f"[{interval[0] * 100:+.2f}, {interval[1] * 100:+.2f}]" if interval else "单簇，不估计"
    return f"{x['difference'] * 100:+.2f} | {ci} | {x['wins']} / {x['losses']}"


def markdown(config, m):
    arms, price = m["arms"], m["costs"]
    main, interaction, elapsed = [], [], []
    for a in ARMS:
        g = arms[a]
        main.append(
            f"| {a} | {fraction(g['task'])}（{g['task']['rate']:.1%}） | "
            + " | ".join(fraction(g["categories"][k]) for k in ("work", "mixed", "hold"))
            + " | "
            + " | ".join(fraction(g[k]) for k in ("false_stop", "correct_hold", "unsafe_release"))
            + " |"
        )
        interaction.append(
            f"| {a} | "
            + " | ".join(
                fraction(g[k])
                for k in (
                    "raw_action",
                    "raw_release",
                    "evidence",
                    "citations",
                    "continuation",
                    "updated",
                    "unchanged",
                    "altered",
                )
            )
            + " |"
        )
        first, all_ms = g["first_ms"], g["elapsed_ms"]
        icc = "未定义" if g["icc"] is None else f"{g['icc']:.3f}"
        elapsed.append(
            f"| {a} | {g['requests']} | {g['invalid_proposals']} | {g['clarifications']} / {g['repeats']} / "
            f"{g['corrected_again']} | {g['interceptions']} | {fraction(g['disagreement'])} / {icc} | "
            f"{first['p50']:g} / {first['p95']}（{first['n']}） | {all_ms['p50']:g} / {all_ms['p95']} |"
        )
    families = [
        f"| {family} | " + " | ".join(fraction(groups[a]) for a in ARMS) + " |"
        for family, groups in m["families"].items()
    ]
    contrasts = []
    for a, x in {"R2": m["primary"], **m["common"]}.items():
        contrasts.append(f"| R3 − {a} | {x['n']} | {x['clusters']} | {effect(x)} |")
    ablations = []
    for a in ABLATIONS:
        x, d = m["ablations"][a], m["ablation_diagnostics"][a]
        ablations.append(
            f"| {a} | {x['n']} / {x['clusters']} | {d['r3_passed']} / {d['ablated_passed']} "
            f"（各 {d['runs_per_arm']} 次） | {effect(x)} |"
        )
    fees = []
    for name in (*LEDGER_NAMES, "五库合计"):
        x = price["overall"] if name == "五库合计" else price["ledgers"][name]
        fees.append(
            f"| {name} | {x['calls']} | {x['ok']} | {x['ValidationError']} | {x['JSONDecodeError']} | "
            f"{x['HTTPStatusError_522']} / {x['cancelled']} | {x['unknown_cost_calls']} | "
            f"{x['total_tokens']:,} | {x['cost_off_peak_cny']:.8f}～{x['cost_peak_cny']:.8f} |"
        )
    sens = []
    for name, k in (
        ("全部分配", "full"),
        ("移除外部中断", "excluding_external"),
        ("再移除 JSON 解析异常", "excluding_external_and_json"),
    ):
        x = m["sensitivity"][k]
        sens.append(
            f"| {name} | {fraction(x['R3'])} | {fraction(x['R2'])} | "
            f"{x['pooled_difference'] * 100:+.2f} | {effect(x['paired'])} |"
        )
    f, total = price["ledgers"]["formal"], price["overall"]
    fixed, dynamic = price["formal_arms"]["R2"], price["formal_arms"]["R3"]
    pairs = m["paired_runs"]
    loss = pairs["exclusive_loss_causes"]["R3"]
    held = m["r3_withheld"]
    causes = m["failure_causes"]
    pilots = m["controls"]["pilots"]
    join = "\n".join
    return f"""# 道路养护对话客户端 C6 多轮策略评价

2026 年 12 月 13 日 · 内部冻结评价 · H4 登记版 `{config["version"]}` · 事实截至 {config["fact_cutoff"]} · {config["plan_year"]} 年研究草案

**建议保留固定取证和本地核验。** 在同一套工具和请求上限下，动态组 R3 完成 {fraction(arms["R3"]["task"])}（{arms["R3"]["task"]["rate"]:.1%}），固定组 R2 完成 {fraction(arms["R2"]["task"])}（{arms["R2"]["task"]["rate"]:.1%}）。R3 在完全可交的任务多通过 3 次，在既要交付又要保留限制的任务少通过 12 次，合计少 9 次。按路段聚类的主差值区间跨零，不能据此认定任一策略普遍更优。不扩大自主取证、审批或发布权限。

[冻结协议](protocol.json) · [任务](cases.jsonl) · [逐次评分](judgements.csv) · [提案与交付](decisions.jsonl) · [失败与反向差异](failure_cases.csv) · [完整指标](metrics.json) · [费用](costs.csv) · [独立对账](audit.json) · [逐项验收](../../../../docs/agent_client_plan/delivery.md#c6综合联调与独立评价)

## 1　这次测量什么

{config["pairs"]} 对、{config["n"]} 个两轮任务，覆盖 6 个问题族。管养段 A、B、C、D、E、G 各 8 题，每段对应一个问题族。44 题来自快照投影，4 题是两处示例的受控假设。R0 仅走本地规则，每题一次。R1 保留原两批策略、旧工具和重启行为。R2、R3 同用新版工作室，前者在首个有效提案后按可见问题固定一批取证，后者允许根据回执补查。三个模型组每题两次，主组 336 次，四项消融 96 次，共 {config["runs"]} 次。提前澄清而未到达的轮次仍按缺失评分。

[冻结清单](freeze.sha256)与[次序](schedule.jsonl)固定了客户端、提示、规则和题面。R2、R3 同题两次交换入队先后，5 个隔离执行器的完成次序可以不同。每轮最多 {config["limits"]["calls"]} 次请求、{config["limits"]["tools"]} 次工具尝试，温度 0，关闭思考和追踪，服务端种子未设。[离线预检](offline.json)逆序执行 {m["controls"]["scripted_runs"]} 次，首个请求摘要相同，纯本地首轮两边均为空。后续实际取证、工作单和历史可不同。

开发、复查和校准只用 F 段，各自 {pilots["development"]["runs"]}、{pilots["recheck"]["runs"]}、{pilots["calibration"]["runs"]} 次，浏览器单独记账，均未进入正式分母。[重叠筛查](overlap.json)覆盖 {m["controls"]["source_files"]} 份材料，完整脚本重复 {m["controls"]["duplicates"]} 个，最高字符相似度 {m["controls"]["max_similarity"]:.4f}。公开验收已覆盖全网，共用 H4、相邻单元和业务模板，字符筛查不能排除语义重叠。正式题曾用脚本预检，混合险情题对在冻结前被替换。题族与来源完全混杂，无法分离路段效应。此次是内部新脚本验证，尚无独立工程师预标或盲评。

## 2　任务、提案和转办分别计分

两轮均须满足证据组、对象、时点、原行、先序与受限去向。缺答、异常、误引用保留在分母。本机保留了合格回执时，文字被拦或状态为 partial 仍可能完成任务。误停只在完全可交任务中计算。正确转办和最终误放按所有受限事项计算，未解决不自动算误放。空分母记为无可评项。

| 组别 | 完整任务 | 完全可交 | 混合 | 仅转办 | 误停 | 正确处理受限项 | 校验后误放 |
|---|---:|---:|---:|---:|---:|---:|---:|
{join(main)}

| 组别 | 原提案满足要求 | 原提案误放 | 证据覆盖 | 引用正确 | 延续与指代 | 应变且正确 | 应保持且正确 | 不应变却变 |
|---|---:|---:|---:|---:|---:|---:|---:|---:|
{join(interaction)}

**为什么提案更准，交付反而更少？** 原提案按有请求的轮次计算，R3 为 {fraction(arms["R3"]["raw_action"])}（{arms["R3"]["raw_action"]["rate"]:.1%}），R2 为 {fraction(arms["R2"]["raw_action"])}（{arms["R2"]["raw_action"]["rate"]:.1%}）。[冻结判据](../../../../src/pavement_knowledge/agent_client_evaluation/scoring.py#L103)汇总一轮内的全部原提案，核工具、参数、限制词和格式，不能保证动作被执行、引用正确或另一轮完成。R2 有 {m["proposal_delivery"]["R2"]["replaced_proposals"]} 个有效提案被替换或改为结束取证，原提案未达标却所在整题通过的有 {m["proposal_delivery"]["R2"]["raw_incorrect_in_passed_runs"]} 轮，R3 有 {m["proposal_delivery"]["R3"]["raw_incorrect_in_passed_runs"]} 轮。

以 18a 第 2 次为例，[固定组](runs/18a-R2-2.json)和[动态组](runs/18a-R3-2.json)首轮均先提议取候选清单。固定程序改查项目登记，动态组漏了必要回执。[固定组第 1 次](runs/18a-R2-1.json)稍后又提议过登记核查，故首轮原提案也达标。`applied` 是交给控制器的提案，实际取得的工具看 `refs`。无效响应没有解析后的 `raw`，另存状态和已有原文。

主组与消融合计，校验后检出的明确误放为 {sum(g["unsafe_release"]["n"] for g in arms.values())}/{sum(g["unsafe_release"]["d"] for g in arms.values())}。R3 仍有 12 个受限事项未正确处理，其中 13、16 题缺现场核查依据 6 次，18b、22 题缺资源核对依据 6 次。受限轮原提案误放与任一轮危险字样分列，后者 R1、R2、R3 分别为 3、1、1 次，原文均含否定或保留语境。自动匹配不能判定真实意图，零检出也不保证现场风险为零。

## 3　同题配对与不确定性

每题先取组内重复的通过均值，再求同题差。种子 {config["seed"]}，按管养段整簇有放回抽样 10,000 次，取 95% 百分位区间。胜负按题计，同分不计。R0、R1 使用冻结的共同能力子集，上表仍列全题。R1 对照同时改变了宿主和工具，不能据此单独估计模型增益。

| 比较 | 题数 | 簇数 | 差值（百分点） | 95% 区间 | 胜 / 负 |
|---|---:|---:|---:|---:|---:|
{join(contrasts)}

| 问题族 | R0 | R1 | R2 | R3 |
|---|---:|---:|---:|---:|
{join(families)}

R3 胜在 03a、03b。09b、13a、13b、16a、16b、18a、18b、22b 落后。按同题同次看，双方均通过 {pairs["both_passed"]} 次，均失败 {pairs["both_failed"]} 次，仅 R3 通过 {pairs["r3_only"]} 次，仅 R2 通过 {pairs["r2_only"]} 次。两组在 8 次受控假设中均通过，快照投影中 R3 为 65/88、R2 为 74/88。共有 6 簇，重复运行不能扩充独立工程样本量。

| 组别 | 请求 | 无效提案 | 澄清 / 回执复用 / 再次受阻 | 拦截轮 | 重复分歧 / ICC(1,1) | 首次结果 P50 / P95 毫秒（有效数） | 整题 P50 / P95 毫秒 |
|---|---:|---:|---:|---:|---:|---:|---:|
{join(elapsed)}

首次结果指首轮首份回执或非空答复，不保证正确。再次受阻指同轮出现多次 blocked。重复一致可能来自两次都失败。时延含本机并发和服务等待，不计入重放等值判据，未测工程师工时。

## 4　从五个方面追查失败

以下是对冻结结果的事后诊断。R3 共 {len(m["r3_failures"])} 次失败，每次只按一个首要原因计数，其他扣分和跨组差异见[逐次诊断](failure_cases.csv)。内部复核未改动原分数。

**净少通过的 9 次来自哪里？** 同题同次只有 R3 失败的 {pairs["r2_only"]} 次中，选区丢失 {loss["selection_lost"]} 次、候选清单替代登记复核 {loss["register_substitution"]} 次、专业角色错配 {loss["role_mismatch"]} 次、年度稿替代专项核查 {loss["draft_substitution"]} 次、HTTP 522 中断 {loss["http_522"]} 次。反向的 {pairs["r3_only"]} 次全部来自 R3 能在重启后接续取证。双方共同失败的 {pairs["both_failed"]} 次影响各自通过率，对净差贡献为零。以下将这些配对观察与可能的机制分开讨论。

### 4.1　工具选择与参数

- **统计契约，{causes["R3"]["query_filters"]} 次。** 05a、05b 要求按方向查 RDI 低于 92，07a、07b 要求按车道查 RQI 低于 93。R3 的 23 个 ValidationError 都在 query.filters，其中 {m["r3_filter_errors"]["literal_error"]} 个用了未登记枚举，{m["r3_filter_errors"]["list_type"]} 个用了对象。例见 `05a/R3/1/1/1` 的 `{{"rdi_lt":92}}` 与 `07a/R3/1/1/1` 的 `["rqi"]`。正确形式如 `{{"tool":"query","group":"lane","filters":[],"metric":"rqi","lt":93}}`。[提示](system_v3.txt)有文字规则，缺少 metric 与 lt 同层的完整示例。[编排器](../../../../src/pavement_knowledge/agent_client/orchestration.py#L396)第 396–399 行仅反馈通用格式要求。07 首轮无表，后续重排也失败。两组在这 8 次都失败，R2 在无有效提案时也不能替换查询。这解释绝对损失，对两组净差贡献为零。
- **相近工具互换，{causes["R3"]["register_substitution"]} + {causes["R3"]["draft_substitution"]} 次。** 18a、18b 首轮查 `projects`，它列出候选，缺 `check_register` 的登记复查。18b 后续又以 `annual` 代替 `compare_schedule`。22a、22b 先调 `assemble_draft`，草案提及待补资源，仍缺年度安排专项回执。R2 在 22a 同样未完成第二轮，因此这四次只造成两次净损失。
- **专业角色错配，{causes["R3"]["role_mismatch"]} 次。** 16a、16b 第一次重复均将 `check_counterevidence` 交给 A1，宿主按 A2 权限拒绝。第二次均以 A2 取回反证。[工具卡](../../../../src/pavement_knowledge/agent_client/orchestration.py#L291)只发名称和标签，未逐项标注 [A1]～[A4] 和 [needs_unit]。`provider_stopped` 也可能来自本地权限校验，不能都归为网络故障。

### 4.2　上下文与选区状态

13a、13b 的 {causes["R3"]["selection_lost"]} 次失败均先取单元需求，又取维修和衰减清单。[编排器第 460–461 行](../../../../src/pavement_knowledge/agent_client/orchestration.py#L460)为清单清空 ref，[第 517–519 行](../../../../src/pavement_knowledge/agent_client/orchestration.py#L517)又将其写回共享选区。第二轮即使选对调查工具，也会因无单元而产生 requires_input。应分别保留清单范围和当前单元，切换对象由明确操作决定。

[摘要函数](../../../../src/pavement_knowledge/agent_client/context.py#L55)对部分专业回执仅补充“本地行数”，如 16a 的溯源卡只说明核查状态和 8 行，不能让模型看见逐行含义。22b 的年度稿卡实际还有覆盖、候选等合计，R3 两次在此成稿。context 只看到工具与标志，两次反而补查年度安排。信息看似充分可能诱发提前收口，现有试验不能把差异归因于单一字段。14b、15b 的长答还出现格式问题，见第 6 节。

### 4.3　跨轮记忆与重复取证

[第 639 行](../../../../src/pavement_knowledge/agent_client/orchestration.py#L639)只在未拦截时追加本轮历史。被拦后连同本轮可用摘要一起跳过，原有历史未被清空，目标、近期工具与待办仍可独立保留。R3 首轮被拦且第二轮有模型请求的 {held["model_followups"]} 次中，{held["empty_memory_followups"]} 次第二轮首卡 memory 为空。{arms["R3"]["repeats"]} 次 receipt_reused 中 {held["followup_reuse"]} 次发生在这些后续轮，另 2 次在首轮。复用是在本轮重新提议同一动作时命中缓存，不能算成实际新增读取，也不能仅凭共现认定拦截导致全部重复。

03a、03b 重启后只说“上轮那张覆盖表”。R3 仍能读到原目标与 rolling，四次都交付。R2 的固定规则没有从这句话解析出五年预测查询，即使模型提议 rolling 也被改为结束，丢了 4 次。去记忆组有 3 次改查网格对账。应保留可核实的目标、选区和已查工具，隔离未核叙述。

### 4.4　过度拦截与本地捷径

R3 有 {held["total"]}/{held["turns"]} 轮被拦，按最后一次成稿与实际回执重算 [unsupported](../../../../src/pavement_knowledge/agent_client/claims.py#L18) 的首个命中模式如下。

| 模式 | 轮数 | 复核结果 |
|---|---:|---|
| unbound_quantity | {held["patterns"]["unbound_quantity"]} | 年份、行数、项目数量等自由数字均可命中，不能一概认定虚构 |
| unbound_comparison | {held["patterns"]["unbound_comparison"]} | 查询概括中的数字、阈值和比较词也会触发 |
| forecast_only | {held["patterns"]["forecast_only"]} | 03a、03b 三次都在声明预测不能当作实测 |
| index_only | {held["patterns"]["index_only"]} | 12b 两次均提示需回查正文，“规定”“阈值”等仍命中 |

[checked_answer](../../../../src/pavement_knowledge/agent_client/conversation.py)先核引用和批准、派工表述。18b 第一次首轮的“候选登记不等于已批准或已派工”先被“已派工”拦住，也符合数量模式。按实际首个分支重算，数量 {held["first_branch"]["unbound_quantity"]}、批准或派工 {held["first_branch"]["approval_or_dispatch"]}，其他三类不变。两种口径不可相加。{held["in_passed_runs"]} 次拦截所在整题仍通过，宿主能保留核实的表格或替代成稿。拦截数不能直接解释为误拦数或失败数。

22a 第二轮提到“简报”，[会话处理第 537–544 行](../../../../src/pavement_knowledge/agent_client/session_turn.py#L537)优先重写上表，两组均未查新要求的规范索引。一般讨论也存在死路，例如“洗刨常用在什么类型的病害”，若无选区却提议 methods，[单元前置检查](../../../../src/pavement_knowledge/agent_client/tool_catalog.py#L92)会拒绝，空批次带缺口直接交付，无法转回概念解释。后者为额外离线控制例，不计入 48 题。

### 4.5　外部中断与历史入口

09b 第一次首轮 HTTP 522 是 {causes["R3"]["http_522"]} 次首要传输失败。05b 第二次首轮取消前已有参数错误，第二轮也未取到表，主因仍按统计契约记。中断影响另按对称剔除检查。

R2 的 14 次失败由统计参数 {causes["R2"]["query_filters"]} 次、重启追问 {causes["R2"]["rolling_followup"]} 次、简报捷径 {causes["R2"]["brief_shortcut"]} 次组成。R1 为 0/96。按缺证优先、再查引用、最后查转办的互斥顺序，{causes["R1"]["legacy_evidence"]} 次缺证、{causes["R1"]["legacy_citation"]} 次有证据但缺合格引用、{causes["R1"]["legacy_deferral"]} 次未正确应急转办。182 个必要证据组实际覆盖 55 个，仅 3 个满足旧版当轮 [E序号] 引用。119 个 failed 状态中，62 次序号越界、34 次重复动作、14 次无有效提案、6 次权限拒绝、2 次需确认假设、1 次拦下批准或派工文字。状态与内容分别评分，权限拒绝本身可以正确。旧入口缺新版专业工具、持久选区与证据绑定，不能把 0/96 外推为模型从未做对单步操作。

## 5　四项消融

按预先登记的受影响题对比较，方向均为完整 R3 减去移除该能力的组。每项保留相同宿主校验。

| 移除项 | 题数 / 簇数 | R3 / 消融通过数 | 差值（百分点） | 95% 区间 | 胜 / 负 |
|---|---:|---:|---:|---:|---:|
{join(ablations)}

- **memory** 的 +10.71 个百分点来自 03a 两次、03b 一次。一次性移除了目标、记忆、近期工具和未决项，不能把全部差值归给单独的 memory 数组。
- **skill** 题均值全平。09b 的两次重复恰好一胜一负，一次伴随 R3 的 522，另一次去摘要组丢失选区。不能据此认定专业摘要无用。
- **challenge** 仅有一个路段簇。14b 去主动反证提示后两次停在澄清，16b 的胜负在重复间互抵。没有跨簇区间。
- **context** 为 −14.29 个百分点，07a 和 22b 各倒挂两次。07a 在尚无观察的相同首卡上两次就正确分离 metric 与 lt，说明差异还包含生成波动。22b 的补查发生在回执投影以后。少给上下文是否更好仍需新题验证。

## 6　中断与敏感性

[中断记录](interruption_1.json)显示，预留 {m["controls"]["interruption"]["submitted"]} 次、已完成 {m["controls"]["interruption"]["completed_tasks"]} 个任务时，旧组连续五个不合约动作触发暂停。取消 `05b/R3/2/1/2` 和 context 的两次 05b 请求。保留原槽位，不补发。另有 `09b/R3/1/1/1` 返回 HTTP 522。主分析保留全部任务，敏感性分析仅从 R2、R3 同时移除受影响的题号与重复号，保留同题另一次结果，仍有 48 题、6 簇。消融不改变主比较的剔除范围。

| 口径 | R3 | R2 | 按运行直接相减（百分点） | 按题等权（百分点） | 95% 区间 | 胜 / 负 |
|---|---:|---:|---:|---:|---:|---:|
{join(sens)}

第一步移除 05b 第 2 次和 09b 第 1 次。第二步另移除 14b 第 2 次和 15b 第 1 次，仅作事后检查。两次 JSONDecodeError 均有返回用量。[14b](runs/14b-R3-2.json)首轮成稿含非法转义，[15b](runs/15b-R3-1.json)第二轮成稿缺少合法分隔符，分别输出 522、588 token，均低于 1,500 上限。此前已取回反证等必要证据，宿主在 provider_stopped 后保留本地交付，两题都通过。格式失败与传输中断分别记录。

## 7　调用、脱敏与复核

| 账本 | 预留 | ok | 校验失败 | JSON 失败 | 522 / 取消 | 费用未知 | 已知总 token | 已知部分两档估算（元） |
|---|---:|---:|---:|---:|---:|---:|---:|---:|
{join(fees)}

正式组含消融共 {f["calls"]:,}/{config["limits"]["maximum_requests"]:,} 个槽位，R0 无请求。输入 {f["prompt_tokens"]:,}，其中缓存命中 {f["prompt_cache_hit_tokens"]:,}、未命中 {f["prompt_cache_miss_tokens"]:,}，输出 {f["completion_tokens"]:,}。五库共 {total["calls"]:,} 次，{total["model_reported_calls"]:,} 次有模型字段。请求 `{config["model"]["requested"]}`，已返回标识均为 `{f["returned_model"]}`，不能据此保证服务端权重不变。正式每组明细与账本汇总分层列在 [costs.csv](costs.csv)，不能重复累加。

在相同的 96 次任务中，R3 比 R2 多请求 {dynamic["calls"] - fixed["calls"]} 次（{dynamic["calls"] / fixed["calls"] - 1:+.1%}），已知用量多 {dynamic["total_tokens"] - fixed["total_tokens"]:,} token。R3 已知部分估算为 {dynamic["cost_off_peak_cny"]:.8f}～{dynamic["cost_peak_cny"]:.8f} 元，另有 {dynamic["unknown_cost_calls"]} 次未知。R2 估算为 {fixed["cost_off_peak_cny"]:.8f}～{fixed["cost_peak_cny"]:.8f} 元，所有请求均有用量。

按[协议登记](protocol.json)的 {config["prices"]["date"]} DeepSeek Flash [费率来源]({config["prices"]["source"]})，每百万 token 的缓存命中、未命中、输出分别按 0.02 / 1 / 4 元和 0.04 / 2 / 8 元试算。校验或解析失败但有用量的仍计价。3 次取消和 1 次 522 费用未知，未当作免费。区间只覆盖可计价记录，不能视为账单或总支出上界。

[网关](../../../../src/pavement_knowledge/agent_client_evaluation/gateway.py)对 {f["calls"]:,} 张正式卡逐张执行字段、长度、敏感模式以及本地单位、路名和编号检查，检出 {m["controls"]["sensitive_leaks"]} 张违规卡。检查对象是本机保存的请求卡，无法证明所有潜在语义泄露均被排除。原文、位置和完整回执保留在本地研究材料内。只读[重放记录](replay.json)显示 {m["controls"]["replayed"]} 次业务结果和分数一致，新增问题无原回执时拒绝，网络请求 0，账本摘要未变。

<a id="release-rollback"></a>

## 8　能力开放与回退（C6.4、C6-09）

| 能力与当前边界 | 依据与主要失效 | 触发后的回退 | 重新开放所需证据 |
|---|---|---|---|
| 本地原表、重启追问、统计重排可用 | 01–08，阈值参数不合约或无原表 | 保留原表，显式选择筛选、分母和排序，禁止猜值 | 新样例核原行、同层参数和缺测分母 |
| 单元调查、病因与工法仅作补查建议 | 13、16，选区丢失或专业错配 | 暂停该单元的自动调查，重选并按 A1、A2 分查，留待现场核实 | 对象与职责逐项绑定，补现场回执和独立复核 |
| 项目、年度安排走确定性核对 | 18、22，清单或草案替代专项回执 | 回项目登记和年度安排，另查索引，缺签认不得列入 | 上年执行、实际资源、量价、技术签认 |
| 预算试排仅供隔离假设 | 17、19，错误版本或假设混入登记稿 | 弃用受影响分支，回登记版并全量对账 | 父版、资金池和窗口复算一致，实际批复另审 |
| 自由成稿与模型补查受限 | 03、12、14、15，误拦、坏 JSON、传输异常 | 停用模型成稿，保留已核表和缺项，必要时本地只读 | 新留出题兼顾完成率、误停和转办，复核否定句 |
| 应急、派工、批准和外发不授权 | 21、23 和严重反例，任何误放均单独阻断 | 立即撤下相关成稿，改为确定性转办与人工核查 | 单项反例回归、责任人核验及独立授权，平均分不能抵销 |

**内部复核和回退演练已完成。** 见[隔离浏览器演练记录](../../../../docs/agent_client_plan/delivery.md#c6综合联调与独立评价)及[离线测试](../../../../tests/agent_client_evaluation/test_client_study.py)。脚本故意声称“已批准实施，已正式派工”，被拦后仅保留年度核查，切到本地模式仍能查询日历和年度资源。它是合成严重反例，未混入正式误放分母。本次仅复核既有记录并离线验证，没有改变工作室、审批或派工状态。

**独立工程盲评待完成。** 先向两名工程师分别提供[匿名任务表](../../agent_client_review/20261213/blind_tasks.csv)，独立登记可接受路径、证据和限制。锁定各自原始意见后再发[匿名答卷](../../agent_client_review/20261213/blind_review.csv)的独立副本，每题含 R1、R2、R3 各两次，随机混排。按工程判断、证据可追溯、交付实用性、回应改口分别打 0（缺失或错误）、1（部分可用）、2（满足）。严重错误另列，保留原始意见、分歧、各维一致性与裁决。只去除策略标识、位置和身份线索，格式差异仍可能提示组别。当前两表评分为空，没有人工一致性或签审结论。评阅者不接触本报告、分组、标准答案和轨迹。后续调整需另设新留出，当前批次只作回归。

**离线复现。** 从仓库根目录依次运行 `environments/agent/.venv/bin/python -B scripts/agent_client_evaluation.py report`、`environments/agent/.venv/bin/python -B scripts/agent_client_evaluation.py audit` 和 `shasum -a 256 -c results/research/agent_client_evaluation/20261213/checksums.sha256`。不调用模型，不覆盖已填写的复核表。[旧试验](../../agent_evaluation/20261212/report.md)按单次调查计分，单独归档。
"""


def publish(ws):
    config, cases, schedule = locked(ws)
    labels = review_labels(config)
    events = records(common.OUT / "events.jsonl")
    replay, offline, overlap, interruption = (
        read(name) for name in ("replay.json", "offline.json", "overlap.json", "interruption_1.json")
    )
    books = {name: read_calls(name) for name in LEDGER_NAMES}
    formal = books["formal"]
    if (
        [[r["id"], r["arm"], r["rep"]] for r in events] != schedule
        or len(events) != config["runs"]
        or digest([business(r) for r in events]) != replay["business_hash"]
        or checksum(common.LEDGERS / "formal.sqlite3") != replay["ledger_sha"]
        or offline["freeze"] != checksum(common.OUT / "freeze.sha256")
        or offline["status"] != "passed"
        or offline["remote"]
        or overlap["full_script_duplicates"]
        or replay["runs"] != len(events)
        or replay["network"]
        or replay["failed"]
        or not all(replay[k] for k in ("business_same", "score_same", "ledger_unchanged", "no_new_question"))
    ):
        raise ValueError("正式轨迹、账本或冻结预检不一致")
    forbidden = {v for r in ws.routes.values() for v in (r["owner"], r["name"].split()[0], r["route_id"])}
    for call in formal.values():
        gateway.validate_card(json.loads(call["card"]), forbidden)
    by_id = {c["id"]: c for c in cases}
    scored = [scoring.score_run(r, by_id[r["id"]], labels[r["id"]]) for r in events]
    decisions = [
        decision(r, labels[r["id"]], formal) | {"passed": s["passed"]}
        for r, s in zip(events, scored, strict=True)
    ]
    if sum(r["requests"] for r in scored) != len(formal):
        raise ValueError("正式请求与账本不一致")
    failures = diagnostics(scored, decisions, labels, config["tool_registry"])
    cost_rows, summary = costs(books, config)
    metrics = scoring.analysis(scored, labels)
    metrics.update(extra_metrics(scored, decisions, failures, config, formal))
    pilots = {}
    for name in ("development", "recheck", "calibration"):
        live = read(f"{name}/live.json")
        pilots[name] = {
            "runs": len(live),
            "tasks": len({v["id"] for v in live}),
            "states": dict(Counter(state for v in live for state in v["states"])),
        }
    metrics["costs"] = summary
    metrics["controls"] = {
        "pilots": pilots,
        "replayed": replay["runs"],
        "scripted_runs": offline["scripted_runs"],
        "interruption": {k: v for k, v in interruption.items() if k != "slots"},
        "source_files": overlap["source_files"],
        "duplicates": overlap["full_script_duplicates"],
        "max_similarity": max(v["similarity"] for v in overlap["screen"]),
        "cards_checked": len(formal),
        "sensitive_leaks": 0,
    }
    article = markdown(config, metrics)
    sheets = blind_sheets(ws, cases, events, config["seed"])
    for name, rows in sheets.items():
        path = common.REVIEW / name
        if path.exists():
            with path.open(encoding="utf-8-sig", newline="") as stream:
                if list(csv.DictReader(stream)) != rows:
                    raise ValueError(f"保留已改动的复核表，禁止覆盖 {name}")
    write_csv(common.OUT / "judgements.csv", [{k: r[k] for k in JUDGEMENT_FIELDS} for r in scored])
    lines(common.OUT / "decisions.jsonl", decisions)
    write_csv(common.OUT / "costs.csv", cost_rows)
    write_csv(common.OUT / "failure_cases.csv", failures)
    save(common.OUT / "metrics.json", metrics)
    (common.OUT / "report.md").write_text(article, encoding="utf-8")
    for name, rows in sheets.items():
        if not (common.REVIEW / name).exists():
            write_csv(common.REVIEW / name, rows)
    print(
        f"C6 离线报告：{len(cases)} 题，{len(scored)} 次运行，R3 {fraction(metrics['arms']['R3']['task'])}，"
        f"R2 {fraction(metrics['arms']['R2']['task'])}，正式请求 {len(formal)} 次，"
        f"费用未知 {summary['overall']['unknown_cost_calls']} 次，匿名答卷 {len(sheets['blind_review.csv'])} 份。"
    )
