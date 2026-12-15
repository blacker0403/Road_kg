"""Read sealed artifacts and build locally attributable receipts."""
import asyncio
import json
from collections import defaultdict
from functools import cache
from types import SimpleNamespace

import pandas as pd
import yaml
from pydantic import BaseModel, ConfigDict, Field

from pavement_knowledge.agent_client.context import summarize
from pavement_knowledge.agent_client.specialists import SPECIALS
from pavement_knowledge.agent_client.specialists.runtime import investigate
from pavement_knowledge.agent_client.task_state import digest
from pavement_knowledge.agent_client.tool_catalog import Catalog
from pavement_knowledge.agent_client.workspace import Workspace
from pavement_knowledge.audits.manifest_guard import sha256
from pavement_knowledge.knowledge_v4.verbatim_audit import check_span

from . import INPUTS, ROOT
from .capability_gate import CapabilityViolationError


class ToolReceiptV3(BaseModel):
    model_config = ConfigDict(extra="forbid")
    receipt_id: str = Field(pattern=r"^E[1-9]\d?$")
    tool_name: str
    authority_level: str
    epistemic_tags: list[str] = []
    structured_table: dict
    numeric_facts: dict = {}
    entity_row_facts: dict[str, list[dict]] = {}
    allowed_years: list[int] = []
    missing_years: list[int] = []
    provenance_sha256: str
    summary_text: str
    missing_fields: list[str] = []
    voi_recommendations: list[str] = []


@cache
def workspace():
    return Workspace(ROOT)


@cache
def load(key):
    path = INPUTS[key]
    if path.suffix == ".csv":
        return pd.read_csv(path)
    if path.suffix == ".parquet":
        return pd.read_parquet(path)
    if path.suffix == ".yaml":
        return yaml.safe_load(path.read_text())["rules"]
    if path.suffix == ".jsonl":
        return [json.loads(s) for s in path.read_text().splitlines()]
    return json.loads(path.read_text())


def records(frame):
    return frame.astype(object).where(frame.notna(), None).to_dict("records")


def aliases(ws):
    return {name: rid for rid, r in ws.routes.items()
            for name in (rid, r["name"], ws.aliases[rid], r["name"].replace(" ", ""))}


def route_id(ws, name):
    if not name or name == "全路网":
        return ""
    try:
        return ",".join(aliases(ws)[k] for k in name.split(","))
    except KeyError as exc:
        raise CapabilityViolationError("unknown_route") from exc


def entities(ws, rows):
    indexed = defaultdict(list)
    names = aliases(ws)
    for i, row in enumerate(rows, 1):
        keys = {row.get(k) for k in ("segment_id", "group", "rule_id", "edge_id", "strategy", "project_id")}
        rid = row.get("route_id") or names.get(row.get("group"))
        if rid:
            keys.update(k for k, v in names.items() if v == rid)
        if row.get("group"):
            keys.add(f"g{i}")
        for k in sorted(keys - {None, ""}):
            indexed[k].append(row)
    return dict(indexed)


@cache
def file_hash(key):
    return sha256(INPUTS[key])


def receipt(spec, q, eid, ws, rows, facts, summary, sources, *, years=(), missing=(), voi=(),
            gaps=(), extra=None, provenance=None, tags=()):
    table = {"columns": list(dict.fromkeys(k for r in rows for k in r)), "rows": rows,
             "row_count": len(rows), "parameters": q.model_dump(), **(extra or {})}
    return ToolReceiptV3(
        receipt_id=eid, tool_name=spec.tool_name, authority_level=spec.authority_level,
        epistemic_tags=[*spec.epistemic_tags, *tags], structured_table=table, numeric_facts=facts,
        entity_row_facts=entities(ws, rows), allowed_years=sorted(set(years)), missing_years=list(gaps),
        provenance_sha256=digest([q.model_dump(), {k: file_hash(k) for k in sources}, provenance]),
        summary_text=summary, missing_fields=sorted(set(missing)), voi_recommendations=list(voi))


def subset(frame, q, ws):
    if q.route_id:
        ids = ws.scope(route_id(ws, q.route_id))
        frame = frame[frame.route_id.isin(ids) if "route_id" in frame else
                      frame.segment_id.str.startswith(tuple(rid + "_" for rid in ids))]
    if getattr(q, "segment_id", None):
        frame = frame[frame.segment_id.eq(q.segment_id)]
    return frame


def evidential_screening(spec, q, eid, ws):
    frame = subset(load("matrix"), q, ws)
    if q.treatment_id:
        frame = frame[frame.treatment_id.eq(q.treatment_id)]
    fields = sorted({v for s in frame.min_verification_set.unique() for v in json.loads(s)})
    cohort = "candidates" if len(frame) and frame.candidate.all() else "operational"
    voi = load("voi")
    priorities = voi[(voi.cohort == cohort) & (voi["mode"] == "direct_pssi") & (voi.weights == "equal")
                     & (voi.prior == "empirical") & voi.field.isin(fields)].sort_values("rank").head(q.top_k_voi)
    rows = records(frame)
    for row in rows:
        row["route_id"] = row["segment_id"].rsplit("_", 4)[0]
        for key in ("observed_facts", "obstacles", "min_verification_set", "advisory_gaps", "advisory"):
            row[key] = json.loads(row[key])
    facts = {"pairs": len(rows), "units": int(frame.segment_id.nunique()),
             "region_counts": frame.region.value_counts().to_dict(), "l2_verified": int(frame.l2_verified.sum())}
    return receipt(spec, q, eid, ws, rows, facts, f"{len(rows)} 个单元工法对，L2 核验通过 {facts['l2_verified']} 对。",
                   ("matrix", "screening", "voi"), missing=fields, voi=priorities.field,
                   extra={"voi": records(priorities), "cohort_reference": next(
                       s for s in load("screening")["summaries"] if s["cohort"] == cohort and s["mode"] == "direct_pssi")})


def normative_anchor_lookup(spec, q, eid, ws):
    audit = load("audit")
    checks = {c["id"]: c for c in audit["checks"] if c["passed"] and c["binding_ok"]}
    rows, clauses = [], set()
    for r in load("rules") + load("supplements"):
        if (r["id"] not in checks or (q.rule_id and r["id"] != q.rule_id)
                or (q.standard_id and q.standard_id not in (r.get("standard_id"), r["standard_version"]))
                or (q.treatment_id and q.treatment_id != r.get("treatment_id", r.get("method")))):
            continue
        spans = [r, *r.get("source_spans", [])]
        if not all(check_span(s["source_locator"], s["raw_source_excerpt"]) for s in spans):
            raise ValueError("anchor_drift")
        clauses.add(r.get("source_clause_id"))
        rows.append({"rule_id": r["id"], "standard_id": r.get("standard_id", r["standard_version"]),
                     "treatment_id": r.get("treatment_id", r.get("method")), "passed": True,
                     **{k: r.get(k) for k in ("standard_version", "source_clause_id", "source_locator",
                                              "raw_source_excerpt", "source_spans", "rule_modality")}})
    n = len(rows)
    if q.include_edges:
        graph = load("graph")
        for edge in load("edges"):
            key = edge["edge_id"]
            if key not in checks or edge["review_status"] != "approved":
                continue
            if any((q.standard_id, q.rule_id, q.treatment_id)) and not clauses.intersection(
                    (edge["from_clause_id"], edge["to_id"])):
                continue
            triggered = graph[graph.triggered_edges.str.contains(key, regex=False, na=False)]
            rows.append({**{k: edge[k] for k in ("edge_id", "relation_type", "from_clause_id", "to_id")},
                         "locators": checks[key]["locators"], "passed": True,
                         "triggered_in": records(triggered[["query_id", "arm"]])})
    return receipt(spec, q, eid, ws, rows, {"rules": n, "edges": len(rows)-n},
                   f"已核对 {n} 条规则与 {len(rows)-n} 条关联。", ("audit", "graph", "rules", "supplements", "edges"))


def performance_forecast(spec, q, eid, ws):
    frame = subset(load("predictions"), q, ws)
    if q.mode != "all":
        frame = frame[frame.input_mode.eq(q.mode)]
    risk = "pci_standard_prob_lt90_cdf"
    frame = frame[frame[risk] >= q.risk_threshold].sort_values(risk, ascending=False, kind="stable")
    rows = records(frame.head(q.top_k))
    return receipt(spec, q, eid, ws, rows, {"matches": len(frame), "risk_threshold": q.risk_threshold},
                   f"PCI 低于 90 的概率达到筛选线共 {len(frame)} 个单元。", ("predictions",),
                   years=[int(x) for c in ("as_of_year", "target_year") for x in load("predictions")[c].unique()],
                   missing=["联合五项区间"] if any(r["input_mode"] == "pci_fallback" for r in rows) else [])


def robust_ranking(spec, q, eid, ws):
    frame = subset(load("rankings"), q, ws)
    frame = frame[(frame.scope == q.pool) & (frame.weight_regime == q.regime)]
    if q.tier != "ALL":
        frame = frame[frame.stability_top50 == q.tier]
    rows = records(frame.nsmallest(q.top_k, "expected_rank"))
    extra = {"pool_stability": load("stability")["stability"][q.pool][q.regime]}
    if q.include_dedicated_queue:
        queue = subset(load("queue"), q, ws)
        extra["dedicated_queue"] = records(queue[["segment_id", "route_id", "structure", "verification_reason"]])
    return receipt(spec, q, eid, ws, rows, {"matches": len(frame), "samples": load("stability")["samples"]},
                   f"按期望名次展示 {len(rows)} 个候选。专项队列独立列示。", ("rankings", "stability", "queue"),
                   extra=extra, missing=[r["verification_reason"] for r in rows if r["verification_reason"]])


def budget_pareto(spec, q, eid, ws):
    rows = []
    for key in (["frontier", "epistemic"] if q.include_epistemic_frontier else ["frontier"]):
        frame = load(key)
        frame = frame[(frame.budget_yuan == q.budget_yuan) & (frame.objective == q.objective)]
        if not q.include_corridor:
            frame = frame[~frame.strategy.str.contains("corridor")]
        rows.extend(records(frame))
    gaps = [] if rows else ["未计算该预算网格"]
    if q.include_epistemic_frontier and not any("epsilon" in r for r in rows):
        gaps.append("该预算或目标无证据门槛试算")
    return receipt(spec, q, eid, ws, rows, {"budget_yuan": q.budget_yuan, "options": len(rows)},
                   f"参考预算 {q.budget_yuan} 元，匹配 {len(rows)} 个组合情景。", ("frontier", "epistemic"),
                   missing=gaps)


def workspace_table(ws, q, revision=1):
    op = q.operation()
    route = route_id(ws, q.route)
    if op.tool in SPECIALS:
        if SPECIALS[op.tool][2] and ws.units.get(q.ref, {}).get("route_id") not in ws.scope(route):
            raise CapabilityViolationError("outside_scope")
        table = asyncio.run(investigate(ws, Catalog(ROOT), op.tool, route, q.ref, "offline", revision,
                                        parallel=False))
    elif op.tool == "query":
        table = ws.query(op, route)
    else:
        table = ws.run(op.tool, route, q.ref, q.limit)
    facts = summarize(ws, op, SimpleNamespace(route=route, ref=q.ref), table)
    return table, facts


def workspace_receipt(spec, q, eid, ws, table, facts):
    route = route_id(ws, q.route)
    ids = ws.scope(route)
    names = aliases(ws)
    rows = []
    for r in table["rows"]:
        cells = r["cells"]
        group = cells[0] if cells else ""
        item = dict(zip(table["columns"], cells))
        rid = r.get("route") or names.get(group) or (ids[0] if len(ids) == 1 else None)
        if rid:
            item["route_id"] = rid
        if r.get("ref"):
            item["segment_id"] = r["ref"]
        if q.tool in ("overview", "query", "inventory_check"):
            item["group"] = group
        if q.tool == "query":
            item.update(r["metrics"])
            if item["measure"] != "units":
                item["matched_length"] = item["numerator"]
        if q.tool == "overview":
            item.update(facts["按路段"][ws.aliases[rid]])
            item.update(analyzable=item["可分析"], isolated=item["质量隔离"], grid=item["网格"])
        if q.tool == "inventory_check":
            item.update({k: int(v) for k, v in zip(table["columns"][1:], cells[1:]) if str(v).isdigit()})
        rows.append(item)
    nums = {**facts, **table.get("population", {}), "plan_years": ws.s["years"],
            "cutoff": ws.s["fact_cutoff"], "row_count": len(rows)}
    if q.tool in ("overview", "annual"):
        nums["核验列入"] = sum(len(ws.routes[k]["selected"]) for k in ids)
    gaps = facts.get("缺预测年份", [])
    years = [int(ws.s["fact_cutoff"][:4]), *ws.s["years"]]
    result = receipt(spec, q, eid, ws, rows, nums, table["answer"], (), years=years, gaps=gaps,
                     missing=[*table["signals"], *facts.get("待核", [])],
                     extra={"display_columns": table["columns"], "note": table["note"], "source_tool": q.tool},
                     provenance=[ws.snapshot_sha, digest([[r["cells"], r.get("ref")] for r in table["rows"]])],
                     tags=[q.tool])
    if q.ref and q.ref in ws.units:
        result.entity_row_facts[q.ref] = rows
    if len(ids) == 1 and q.tool != "query":
        for name, rid in names.items():
            if rid == ids[0]:
                result.entity_row_facts.setdefault(name, []).append(nums)
    return result


def workspace_read(spec, q, eid, ws):
    return workspace_receipt(spec, q, eid, ws, *workspace_table(ws, q))


TOOLS = {fn.__name__: fn for fn in (evidential_screening, normative_anchor_lookup, performance_forecast,
                                    robust_ranking, budget_pareto, workspace_read)}


def run_tool(spec, q, eid, ws=None):
    return TOOLS[spec.tool_name](spec, q, eid, ws or workspace())
