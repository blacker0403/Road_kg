"""Replay and read immutable V4.1 trial libraries through the existing project store."""
from __future__ import annotations

from math import fsum

from ..agent_v5.workspace_manager import records
from ..decision_v4_1.review_inventory import COUNT_KEYS
from .guardrails import valid_template_years
from .schemas import TEMPLATE_CONSTRAINTS, canonical


_CONTROLS = frozenset((*TEMPLATE_CONSTRAINTS, "metric", "strategy", "horizon_years", "decay_model",
                       "budget_yuan", "annual_caps_yuan"))
_INPUTS = _CONTROLS | {"library_years", "total_budget_yuan", "include_ancillary_cost",
                      "rate_cutoff", "funding_basis", "gradient_pqi_cutoff", "assessment_rule"}


def replay_inputs(args, scope):
    """Keep the numerical commission local. Route and locator already belong to the bound scope."""
    return {"arguments": {k: v for k, v in args.items() if k in _INPUTS},
            "inherited": {k: v for k, v in scope.items() if k in _CONTROLS}}


def check_trial(meta, scope, rows):
    m = meta.key_metrics
    panel = m["yearly_panel"]
    if (m["model"] != "rolling_unified_v4_1" or not m["advisory_only"] or not m["not_administrative_approval"]
            or m["plan_level"] not in ("L1", "L2") or m["scheduled_sections"] <= 0
            or m.get("selected_available") is False or m.get("is_counterfactual")
            or m.get("execution_mode") == "counterfactual"
            or not valid_template_years(m, scope.horizon_years)
            or m["data_version"] != meta.data_version or m["parameter_version"] != meta.parameter_version
            or len(rows) != m["total_segments"] or len(rows) != meta.row_count
            or m["scheduled_sections"] != sum(y["sections"] for y in panel)
            or m["spend_yuan"] != round(fsum(y["spend_yuan"] for y in panel), 2)
            or any(m[k] != m["template_metadata"][k] for k in (*COUNT_KEYS, "scope_inventory_units",
                                                               "include_ancillary_cost", "annual_caps_yuan"))):
        raise ValueError("无法保存未经核对的滚动试编方案。")


def replay_trial(adapter, project, meta, scope, rows, now):
    """Never accept client-supplied trial rows or recalculate from today's UI defaults."""
    m = meta.key_metrics
    check_trial(meta, scope, rows)
    source = m["replay_inputs"]
    args = source["arguments"]
    prior = {k: v for k, v in scope.summary().items() if k not in _CONTROLS} | source["inherited"]
    if source != replay_inputs(args, prior):
        raise ValueError("规划输入与绑定范围不符。")
    options = {}
    if m["solver_status"] == "time_limit_incumbent":
        from ..decision_v4_1.rolling_unified_planner import IncumbentReplay
        choices = frozenset((row["segment_id"], row["scheduled_year"] - m["origin"] - 1, row["scheduled_method_id"])
                            for row in rows if row["scheduled_year"] is not None)
        options["incumbent"] = IncumbentReplay(choices, m["mip_gap"])
    rerun = adapter.execute(meta.tool_name, args, prior, **options)
    if rerun.rows != rows or canonical(rerun.metrics) != canonical(m):
        raise ValueError("复算的金额、范围或明细与预览不一致。")
    summary = dict(m, project_id=project.project_id, route_id=scope.route, created_at=now,
                   horizon=m["horizon_years"], years=m["yearly_panel"], total_yuan=m["total_budget_yuan"],
                   unit_count=len(rows), source_artifact_id=meta.artifact_id,
                   source_parameter_version=meta.parameter_version, parameter_version=project.parameter_version)
    return summary, rows


def read_rows(frame):
    # Pandas stores nullable integer year columns as floats. Keep the exact
    # calendar type on readback, including in CSV and spreadsheet cells.
    rows = records(frame)
    for row in rows:
        for key in ("year", "scheduled_year", "demand_year"):
            if row.get(key) is not None:
                row[key] = int(row[key])
    return rows


def page(summary, frame, *, year=None, status=None, offset=0, limit=50):
    if year is not None:
        if year not in {p["year"] for p in summary["yearly_panel"]}:
            raise ValueError("所选实施年份超出本版规划期。")
        if "interventions" in frame:
            from .rolling_revision import event_rows
            events = [r for r in event_rows(read_rows(frame)) if r["scheduled_year"] == year
                      and (not status or r["status"] == status)]
            for row in events:
                if row.get("interventions"):
                    row.update(year=year, method_id=row["scheduled_method_id"], method=row["scheduled_method_name"],
                               allocated_yuan=row["nominal_yuan"], total_cost_yuan=row["nominal_yuan"])
            return dict(summary=summary,count=len(events),offset=offset,rows=events[offset:offset+limit])
        frame = frame.loc[frame.scheduled_year.eq(year)]
    if status:
        frame = frame.loc[frame.status.eq(status)]
    return dict(summary=summary, count=len(frame), offset=offset, rows=read_rows(frame.iloc[offset:offset+limit]))


def saved_template(summary, frame):
    from .decision_template import template_from_artifact
    return template_from_artifact(read_rows(frame), summary | {"years": [y["year"] for y in summary["yearly_panel"]]})
