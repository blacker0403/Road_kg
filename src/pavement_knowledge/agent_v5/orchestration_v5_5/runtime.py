"""Bind source scope locally, compute, ask for a constrained interpretation, then publish atomically."""
from __future__ import annotations

import math
import re

import portalocker

from .. import EMPTY
from ..orchestration_v5_4.preflight import isolated
from ..orchestration_v5_4.privacy import screen
from .anchors import analyze_anchors
from .baseline_review import TITLE as BASELINE_TITLE, analyze_baseline
from .alternatives_matrix import analyze_alternatives, declared_comparison
from .history import History, encode
from .run_trace import RunTrace
from .observation_coverage import TITLE as COVERAGE_TITLE, analyze_coverage
from .spatial_gaps import TITLE as SPATIAL_TITLE, analyze_spatial_gaps
from .tracking import TITLE as TRACK_TITLE, analyze_tracking
from .service_horizon import TITLE as SERVICE_TITLE, analyze_service_horizon
from .survey_queue import TITLE as SURVEY_TITLE, analyze_survey_queue
from .changes import compare_turns
from .claim_comparison import TITLE as CLAIM_TITLE, analyze_claims
from .delivery import compose
from .briefing import briefing
from .scope import select
from . import commission_actions, forecast_dialogue, incident_scope, tradeoffs
from .routing import label_references, route, scope_issue, selected_documents, topic
from .private_qwen import InferenceError
from .sources import Sources
from .multi_source import add_trace, public_sources
from .project_assessment import assess, followup_summary, is_observation, overview
from .workbench_tools import (ANALYSIS, FORECAST, INVENTORY, PLANNING, TITLES, Call, WorkbenchQwen,
                              assessment_advice, local_focus, local_task, record_action, selection_context)
from .tabular import analyze_table, observation_rows
from .worksheet import analyze_worksheet
from .scenario_checks import analyze_scenarios
from .reconcile import compare_registers, compare_positions
from .review import review_sources
from .resource_choices import funding_choices
from .screening import screen_needs
from .diagnosis import diagnose
from .evidence_review import review_records
from .defect_evidence import analyze_defect_evidence
from .dossiers import TITLE as DOSSIER_TITLE, analyze_dossiers
from .unit_scenarios import analyze_unit_scenarios
from .closed_scenarios import analyze_closed_scenarios
from .longitudinal import analyze_longitudinal
from . import review_actions, task_handoff
from .investigation import TITLE as INVESTIGATION_TITLE, analyze_investigation
from .criteria import TITLE as CRITERIA_TITLE, analyze_criteria
from .delay_effects import TITLE as DELAY_TITLE, analyze_delay
from .operation_windows import analyze_operations
from .decision_review import TITLE as REVIEW_TITLE, review_decision
from .program_comparison import TITLE as PROGRAM_TITLE, analyze_program
from .projection import aliases_for, project_evidence, project_text
from .constraint_audit import audit as audit_constraints
from .interpretation import plan_for, render_plan


def _validate(item):
    """Fail a single malformed computation without discarding other verified deliverables."""
    for r in item["rows"]:
        if not isinstance(r, dict) or not r:
            raise ValueError("空表行")
        for k, v in r.items():
            if (not isinstance(k, str) or not k or
                    (v is not None and type(v) not in (int, float, str, bool))
                    or (isinstance(v, float) and not math.isfinite(v))):
                raise ValueError("无效表格值")
    encode(item)
    return item


def _calculate(original, followups, rows, instructions, attachments=(), *, interval=None, provisional=False,
               table_rows=None):
    question = "\n".join([original, *followups])
    if table_rows is None:
        table_rows = rows
        rows = observation_rows(question, rows)
    active = "\n".join(dict.fromkeys([original, *followups]))
    instructions = selected_documents([original,*followups],instructions,attachments)
    plan = route([original, *followups], instructions, attachments)
    tasks = []
    if table_rows:
        # The table also needs the denominator before any explicit row selection.
        tasks.append(("指标与原表核查", analyze_table, (question, table_rows),
                      {"bound_scope": True, "bound_interval": interval, "provisional": provisional}))
    for title, tool in (("工作单与情景试算", analyze_worksheet), ("分段费用与方案对照", analyze_unit_scenarios),
                        ("年度资金约束与分配", funding_choices), (SERVICE_TITLE, analyze_service_horizon),
                        ("基准与假设对照", analyze_scenarios), ("委托假设核验", analyze_closed_scenarios),
                        (BASELINE_TITLE, analyze_baseline), ("跨期变化与情景取舍", analyze_longitudinal), (DELAY_TITLE, analyze_delay), ("通行与施工安排对照", analyze_operations),
                        ("工法与分期条件对照", analyze_alternatives), (PROGRAM_TITLE, analyze_program),
                        (DOSSIER_TITLE, analyze_dossiers), (REVIEW_TITLE, review_decision), (CLAIM_TITLE, analyze_claims),
                        (CRITERIA_TITLE, analyze_criteria), (INVESTIGATION_TITLE, analyze_investigation),
                        (SURVEY_TITLE, analyze_survey_queue),
                        (COVERAGE_TITLE, analyze_coverage), (SPATIAL_TITLE, analyze_spatial_gaps), (TRACK_TITLE, analyze_tracking),
                        ("数量台账差异", compare_registers), ("点位与区间距离", compare_positions),
                        ("跨资料核对底稿", review_sources), ("分项复核顺序", screen_needs),
                        ("跨年与成因核查", diagnose), ("逐项证据对照", review_records),
                        ("病害事件与调查率核对", analyze_defect_evidence)):
        tasks.append((title, tool, (original, rows), {"followups": followups}))
    tasks.append(("规范与随件核对", analyze_anchors, (active, rows), {}))
    bound = {analyze_table: plan.statistical, analyze_worksheet: plan.worksheet,
             analyze_anchors: plan.anchors, review_sources: instructions, analyze_dossiers: instructions}
    # One owner per price basis. Even an invalid referenced estimate cannot fall
    # back to multiplying the same quote by the full project length.
    owns_costs = False
    worksheet = None
    growth_handled = False
    for title, tool, args, extra in tasks:
        if tool is analyze_tracking:
            extra["provisional"] = provisional
        elif provisional and tool is not analyze_table:
            # A standalone budget or declared offer is independent of provisional measurements.
            if tool is not analyze_worksheet or not re.search(r"(?m)^\s*\|?\s*(?:新增额度|代号)\s*\|",plan.worksheet):
                continue
            # Retain reference keys alone. They prove neither measured extent nor eligibility.
            ids = [{"行号":r.get("行号")} for r in rows] if "候选工作" in plan.worksheet else []
            args = (original, ids)
            extra["provisional"] = True
        if plan.table_only and tool not in (analyze_table, analyze_dossiers):
            continue
        if tool is analyze_unit_scenarios and owns_costs:
            continue
        if tool in (analyze_longitudinal, analyze_delay, analyze_operations, analyze_alternatives, analyze_program, analyze_coverage):
            extra["worksheet"] = worksheet
        if tool is analyze_worksheet and (plan.ambiguous or (issue := scope_issue(plan.worksheet,rows))):
            owns_costs = True
            if plan.ambiguous:
                issue = "有多份或多类工作单符合委托。请指定一份随件的完整文件名，同一文件多类工作单请分开导入。"
            yield title,dict(applicable=True,complete=False,summary=issue,rows=[],
                             evidence={"source_conflict":plan.ambiguous,"scope_conflict":not plan.ambiguous},warnings=[issue])
            continue
        if tool is analyze_longitudinal and growth_handled:
            extra["growth_handled"] = True
        if tool is analyze_scenarios:
            extra["unit_prices_handled"] = owns_costs
        try:
            value = _validate(tool(*args, instructions=bound.get(tool, ""), **extra))
        except (ArithmeticError, ValueError, TypeError, IndexError, KeyError, OverflowError):
            value = dict(applicable=True, complete=False, rows=[], evidence={}, summary="",
                         warnings=[f"{title}未能核准输入，请检查字段、单位或范围。"])
        if value["applicable"]:
            if tool is analyze_scenarios:
                growth_handled = "假设交通情景" in value["evidence"].get("checks", ())
            if tool is analyze_worksheet:
                owns_costs = value["evidence"].get("type") == "单项估价"
                if value["rows"] and not audit_constraints([original, *followups], title, value):
                    worksheet = value
            if tool is analyze_unit_scenarios:
                owns_costs = bool(value["evidence"].get("owns_unit_costs"))
            yield title, value


def _explain_error(code):
    if code == "quota":
        return "本批模型额度已用完，仅显示本地处理结果。"
    if code == "privacy":
        return "内容含敏感信息，已保留在本地。"
    if code == "context":
        return "条件过长，请另开对话或精简委托。"
    if code == "transport" or code.startswith("http_"):
        return "内网模型当前不可用，本次只保留本地处理结果。"
    return "未取得符合格式与隐私要求的模型回复，仅保留本地处理结果。"


class Assistant(Sources):
    """A project-scoped research session. No permissioned, remote or production write tools."""
    def __init__(self, db_dir, *, projects_root=None, client=None):
        super().__init__(db_dir, projects_root)
        self.history = History(self.root)
        self.client = client

    def create_session(self, project_id=EMPTY, session_id=None):
        return self.history.create(self.metadata(project_id), session_id)

    def sessions(self, project_id):
        self.metadata(project_id)
        return self.history.list(project_id)

    def session(self, sid):
        return self.history.read(sid)

    def artifact(self, key, sid):
        return self.history.artifact(key, sid)

    def chat(self, message, *, session_id, progress=None):
        if not isinstance(message, str) or not 0 < len(message.strip()) <= 12000:
            raise ValueError("请填写不超过 12000 字的委托。")
        if not re.fullmatch(r"[a-f0-9]{32}", session_id):
            raise KeyError("无效会话编号。")
        lock = isolated(self.root/(session_id+".lock"))
        trace = RunTrace(progress)
        try:
            with portalocker.Lock(lock, mode="a", timeout=0, fail_when_locked=True):
                trace.begin("核对会话和项目版本")
                return self._answer(message.strip(), self.session(session_id), trace)
        except portalocker.exceptions.LockException:
            raise ValueError("当前会话仍在核算，请稍后刷新。") from None
        except Exception:
            trace.failed()
            raise

    def _answer(self, message, session, trace):
        sid, pid = session["session_id"], session["project_id"]
        meta, rev, instructions, attachments = self.snapshot(pid)
        if meta.data_version != session["data_version"]:
            raise ValueError("项目版本已变化，请开启新对话。")
        result = dict(session_id=sid, project_id=pid, source_revision=rev, answer="", delivery_status="partial",
                      evidence=[], artifacts=[], warnings=[], steps=[], model_used=False, local_only=False,
                      actions=[], model_calls=0, thinking_requested=False, reasoning_tokens=None)
        warnings, steps, evidence = result["warnings"], result["steps"], result["evidence"]
        if self.client is None or isinstance(self.client, WorkbenchQwen) or trace.listener:
            result["run_steps"] = trace.records
        screened = screen(message)
        if not screened.allowed:
            trace.finish("输入未通过隐私检查，未调用模型。", "blocked")
            result.update(local_only=True, delivery_status="blocked_missing_data",
                          answer="未发送或保存这段内容。请移除凭据及个人信息，原始表格或规范请通过本地导入后再提问。")
            return result
        history = [t["message"] for t in session["turns"]]
        requests = history + [message]
        if len(requests) > 32 or sum(map(len, requests)) > 18000:
            raise ValueError("本会话已达到可核对的上下文上限，请另开对话。")
        trace.finish("版本一致，已核对本轮输入。")
        trace.begin("读取检测资料")
        rows = self.read_rows(meta)
        steps.append(f"核对项目原件，共 {len(rows)} 行、{len(attachments)} 份随件。" if rows else "按本次委托核对假设。")
        all_rows = rows
        # Partition before resolving project scope and before any observation tool.
        # Preserve all labels for redaction even when a row is not a measurement.
        rows = [r for r in all_rows if is_observation(r)]
        if len(rows)<len(all_rows):
            warnings.append(f"原件中另有{len(all_rows)-len(rows)}条模型预测或补值，未计入原表实测，也未作为计价或推演基期。")
        trace.finish(f"{len(rows):,} 条原始记录，{len(attachments)} 份随件。")
        trace.begin("确认本轮范围")
        offset, requests = topic(label_references(requests,attachments))
        thread = session["turns"][offset:]
        if offset and not thread:
            steps.append("已切换问题，保留原对话，本轮重新确定范围和条件。")
        # Scoping remains local. Changing the deliverable must not silently widen a
        # previously requested route, year or lane. Explicit new topics reset both.
        previous = thread[-1]["result"] if thread else {}
        previous_task = previous.get("task")
        native = isinstance(self.client, WorkbenchQwen)
        interactive = native or self.client is None
        prior_forecast = next((t["result"] for t in reversed(thread) if t["result"].get("forecast")),None)
        forecast = interactive and forecast_dialogue.requested(requests,previous)
        scope_requests = requests
        if forecast and forecast_dialogue.all_segments(requests[-1]):
            scope_requests = [requests[-1]]
        if forecast and prior_forecast and forecast_dialogue.predicted_year_query(requests[-1],prior_forecast["forecast"]):
            scope_requests = [*requests[:-1], "查看预测结果"]
        selection = select(scope_requests, rows)
        trace.finish(f"匹配 {len(selection.rows):,} 条记录。" if rows else "本轮没有项目检测表。",
                     "blocked" if rows and not selection.rows else "done")
        if scope_requests is requests:
            requests = selection.active
        aliases = aliases_for(meta, all_rows, attachments, requests)
        fault = None
        task = FORECAST if forecast else local_task(requests[-1], previous_task)
        call = Call(task, "followup" if thread else "new", focus="show" if forecast else local_focus(requests[-1]))
        trace.begin("由 Qwen 选择工具" if native and (not rows or selection.rows) else "在本机确定任务")
        if native and (not rows or selection.rows):
            prompt = [project_text(text, aliases) for text in requests]
            try:
                proposed = self.client.choose(selection_context(prompt,previous_task,len(rows),len(attachments),
                                              forecast=forecast,prior_result=bool(prior_forecast)),
                                              sid, session["revision"]+1, result)
                result["model_used"] = True
                steps.append("Qwen 通过原生函数调用选择了"+TITLES[proposed.tool]+"。")
                if (proposed.tool==FORECAST) != forecast:
                    steps.append("模型选择与明确的任务范围不符，按本轮委托使用本机工具。")
                else:
                    call = proposed
            except InferenceError as exc:
                fault = str(exc)
                result["local_only"] = True
                warnings.append(_explain_error(fault))
                steps.append("未取得有效的模型工具调用，改用本地任务判断。")
        fallback = bool(fault or (native and result["model_used"] and not call.key))
        trace.finish(("已转为本地判断，" if fallback else "")+TITLES[call.tool], "fallback" if fallback else "done")
        is_report = call.tool in (INVENTORY, PLANNING)
        task_start = max(offset, previous.get("task_start", offset))
        changed = (previous_task != call.tool and (is_report or forecast or previous_task in (INVENTORY,PLANNING,FORECAST)))
        if thread and (changed or (call.key and call.relation == "new")):
            task_start = session["revision"]
            steps.append("按最新问题切换核算任务，保留已指定的检测范围。")
        result.update(task=call.tool, task_start=task_start)
        if is_report or task_start == session["revision"]:
            requests = [requests[-1]]
        elif task_start > offset:
            requests = select(requests[task_start-offset:] or requests[-1:], rows).active
        thread = session["turns"][task_start:]
        event = incident_scope.intersect(requests,selection.rows)
        interval = selection.constraints.get("interval")
        independent = None
        if event is not None:
            selection.rows,interval,event_report = event
        if rows:
            rows = selection.rows
            if not rows and event is None:
                if "待核" in selection.description:
                    note = f"{selection.description}。已暂停使用本轮范围，未将其他记录转入本次结果。"
                else:
                    note = f"当前原表中无匹配记录（{selection.description}）。请核对范围或另行导入对应检测表。"
                    if any("病害类型" in q for q in requests):
                        note += "逐段更正还需同方向、同车道的病害位置及现场核实类型。"
                    if thread and thread[-1]["result"].get("artifacts"):
                        note += "上轮已交付内容仍可回看，未转记为本次数据。"
                # Only a complete new statement may support an independent comparison.
                # Do not carry old values, user examples or attachment text into a new scope.
                if len(requests)==1 and "待核" not in selection.description and not route(requests,"").table_only:
                    independent = declared_comparison(requests[0], interval)
                if not independent:
                    result.update(delivery_status="blocked_missing_data", local_only=True, answer="".join(warnings)+note)
                    with self.imports.locked():
                        if self.snapshot(pid)[1] != rev:
                            raise ValueError("作答期间资料发生变化。")
                        self.history.publish(session, message, result, [])
                    return result
                warnings.append(note)
                steps.append("仅比较本轮明确陈述的情景，未借用项目实测值。")
            if selection.description:
                steps.append(f"本轮范围为{selection.description}，匹配 {len(rows)} 条。")
        gaps=list(selection.missing_years) if rows else []
        if gaps:
            missing="、".join(map(str,gaps))
            warnings.append(f"所选范围未见{missing}年的检测记录，不能计算涉及缺失年份的实测变化。口述补充只可另列条件差额。其余年度按原表保留，不补零、不插值。")
        if selection.missing_pairs:
            absent="、".join(f"{year}年{direction}" for year,direction in selection.missing_pairs)
            warnings.append(f"所选范围未见{absent}的检测记录，已保留其余组合，不以其他方向代替。")
        if selection.missing_dimensions:
            items="、".join(f"{field} {value}" for field,value in selection.missing_dimensions)
            warnings.append(f"当前范围未见{items}的原表记录。仅核算已匹配的部分，缺项不计为零。")
        scope_warnings=warnings.copy()
        if any(row.get("_formula_missing") for row in rows):
            warnings.append("存在未保存计算结果的公式单元格，已标记不可用。请在原表软件中重新计算并另存后导入。")
        if selection.scope_note:
            warnings.append(selection.scope_note)
        if forecast:
            prior_spec = prior_forecast.get("forecast") if prior_forecast else None
            plan = forecast_dialogue.request(message,prior_spec,view=call.focus if call.key else None)
            result["local_only"] = not result["model_used"]
            tables = forecast_dialogue.deliver(self,result,trace,call,fault,selection,rows,plan,
                        prior_forecast,meta,attachments,recovery=bool(not prior_forecast and
                        any(forecast_dialogue.explicit(t["message"]) for t in session["turns"][offset:])))
            return self._publish(session,message,result,tables,meta,trace)
        tools = [(incident_scope.TITLE,_validate(event_report))] if event is not None else []
        report, reused = None, False
        trace.begin(TITLES[call.tool])
        if is_report:
            # A scoped assessment is reusable only with a matching immutable receipt.
            # Never infer the scope from counts (two directions may have equal lengths).
            title = TITLES[call.tool]
            same_task = previous_task == call.tool and previous.get("source_revision")==rev
            scope = encode(selection.constraints)
            if same_task and event is None and not selection.scope_note and not gaps:
                old = next((a for a in previous.get("artifacts",[]) if a["title"]==title),None)
                if old:
                    payload = self.artifact(old["artifact_id"],sid)
                    audit = payload.get("assessment",{})
                    if audit.get("scope")==scope and audit.get("verified") and payload["source_revision"]==rev:
                        report = dict(applicable=True,complete=True,rows=payload["rows"],
                                      evidence=audit["evidence"],warnings=audit["warnings"])
                        reused = True
                        steps.append("已核验上轮结果摘要与范围，复用同一份核查表。")
            if not reused:
                report = assess(rows, planning=call.tool==PLANNING, material_count=len(attachments),
                                sources_info=public_sources(meta))
                steps.append("逐项核对有效分母、定位条件、同址相邻年记录和规划输入。")
            if reused or call.focus != "overview":
                report["summary"] = followup_summary(report,planning=call.tool==PLANNING,focus=call.focus)
            elif interactive:
                report["summary"] = overview(report,planning=call.tool==PLANNING)
            tools.append((title, _validate(report)))
        elif independent:
            tools.append(("工法与分期条件对照",_validate(independent)))
        elif rows or event is None:
            table_rows = rows
            rows = observation_rows("\n".join(requests), table_rows)
            if len(rows) != len(table_rows):
                steps.append(f"筛选条件核验后，{len(rows)}条进入逐段分析。")
            tools.extend(_calculate(requests[0], requests[1:], rows, instructions, attachments,
                                    interval=interval,provisional=bool(selection.scope_note),table_rows=table_rows))
        if rows and not tools and scope_warnings:
            # A narrowing or expansion may be meaningful even without a metric.
            # Expose only the count and the missing dimensions, never assume a score.
            from collections import Counter
            counts=Counter((r.get("年份"),r.get("路线"),r.get("方向")) for r in rows)
            coverage=[dict(年份=y,路线=r,方向=d,匹配记录数=n) for (y,r,d),n in counts.items()]
            tools.append(("范围核对",dict(complete=False,rows=coverage,evidence={"matched":len(rows)},
                          warnings=[],summary=f"已匹配 {len(rows)} 条，按年、路线和方向列出原表覆盖情况。")))
        computed = [title for title, item in tools if item["rows"]]
        if reused:
            trace.finish("已核对上轮范围、资料版本和结果摘要。", "reused")
        elif computed:
            trace.finish("、".join(computed))
        else:
            trace.finish("本轮未生成计算表。", "blocked" if rows and not tools else "done")
        trace.begin("校验计算结果")
        tables, summaries, evidence_brief = [], [], {}
        # Quarantine contradictions before they become artifacts, evidence,
        # recommendations or inputs for a future turn. Keep independent work.
        conflicts = []
        by_title = {}
        def publish_item(title, value):
            if problem := audit_constraints(requests, title, value):
                conflicts.append(f"{title}未通过独立核验，{problem}")
                steps.append(f"{title}存在冲突，未发布该表。")
                return
            warnings.extend(value["warnings"])
            summary = value["summary"]
            if summary:
                summaries.append(summary)
                by_title[title] = summary
            if not value["rows"] and not value["evidence"]:
                return
            evidence_brief[title] = {"完成子任务": value["complete"], **value["evidence"]}
            if value["rows"] or (value["complete"] and value["evidence"]):
                key = f"E{len(evidence)+1}"
                if not reused:
                    steps.append(f"{title}，生成 {len(value['rows'])} 行。")
                evidence.append(dict(id=key, title=title, summary=summary[:420], source_revision=rev,
                                     source_sha256=meta.source_sha256, material_hashes=[m["sha256"] for m in attachments]))
                if value["rows"]:
                    tables.append((title, dict(title=title, rows=value["rows"], project_id=pid, session_id=sid,
                         source_revision=rev, source_sha256=meta.source_sha256, sources=attachments,
                         source_file=meta.source_file, sheet=meta.overrides.get("sheet_name"), evidence_id=key)))
        for title, value in tools:
            publish_item(title,value)
        if report and not reused:
            for title,payload in tables:
                if title==TITLES[call.tool]:
                    payload["assessment"] = dict(scope=scope, evidence=report["evidence"], warnings=report["warnings"],
                            verified=report["complete"] and event is None and not selection.scope_note and not gaps)
        projected = [project_text(text, aliases) for text in requests]
        context = {"委托": projected[0], "已补充的用户条件（后者优先）": projected[1:],
                   "本地计算摘要（指标仅统计有效值）": project_evidence(evidence_brief),
                   "已载入检测表": bool(rows), "补充资料份数": len(attachments)}
        ready = [name for name,_ in tables if name in by_title and name in evidence_brief]
        comparison = None
        if tradeoffs.SHEET in ready and not conflicts:
            sheet_receipt = next(p for name,p in tables if name==tradeoffs.SHEET)
            comparison = tradeoffs.prepare(requests,sheet_receipt["rows"],evidence_brief[tradeoffs.SHEET])
            if comparison:
                context["比较维度"] = list(comparison.axes)
        if len(ready)>1 and not conflicts:
            context["可作主项的成果"] = ready
        if gaps:
            context["所选范围未见记录的检测年"]=gaps
        warnings.extend(conflicts)
        constraint_issue = " ".join(conflicts)
        brief = briefing(requests, evidence_brief, warnings)
        interpretation_plan = {} if constraint_issue or selection.scope_note else plan_for(requests, evidence_brief, rows)
        if interpretation_plan:
            context["判读任务"] = interpretation_plan
        may_ask = brief.ask
        if brief.choices:
            context["可选意见"] = brief.choices
        if brief.questions:
            context["备选问题"] = list(brief.questions)
        context["仍可询问"] = may_ask
        context["前轮已问"] = [project_text(t["result"]["clarification"],aliases) for t in thread
                               if t["result"].get("clarification")][-4:]
        handoff = task_handoff.Handoff()
        if (not is_report and rows and not constraint_issue and len(rows)<=50000
                and not route(requests,"").table_only):
            handoff=task_handoff.prepare(projected,rows, provisional=bool(selection.scope_note))
            handoff.describe(context)
        required_job=handoff.required
        if is_report:
            offered = assessment_advice(report, call.tool==PLANNING)
            # Keep all coverage facts and warnings. Omit optional advice already
            # delivered on this revision, even when inventory changes to planning.
            given = {t["result"].get("advice_key") for t in session["turns"][offset:]
                     if t["result"].get("source_revision")==rev}
            context["可选意见"] = {k:v for k,v in offered.items() if k=="check" or k not in given}
            context["仍可询问"] = may_ask = False
            context.pop("备选问题", None)
            context.pop("判读任务", None)
        decision = None
        trace.finish(f"核对了 {len(evidence)} 项依据。" if evidence else "没有可核验的结果表。",
                     "blocked" if conflicts else "done")
        if native and call.key and is_report and (call.focus != "overview" or len(context["可选意见"])==1):
            steps.append("已按模型所选重点完成核查，直接交付核验结果，未重复调用模型整理。")
        elif self.client and not fault and (not native or call.key):
            trace.begin("由 Qwen 核对答复重点")
            try:
                if native:
                    decision = self.client.conclude(context, sid, session["revision"]+1, result, call)
                else:
                    result["model_calls"] += 1
                    decision = self.client.decide(context, sid, session["revision"]+1)
                result["model_used"] = True
                steps.append("Qwen 根据核算摘要整理答复。")
                trace.finish("已收到模型对核算摘要的反馈。")
            except InferenceError as exc:
                trace.finish("未取得可用反馈，保留本地核算结果。", "fallback")
                fault = str(exc)
                if native and call.key:
                    warnings.append("模型已选用工具，答复整理未完成。"+_explain_error(fault))
                else:
                    warnings.append(_explain_error(fault))
                result["local_only"] = not result["model_used"]
        elif not self.client:
            result["local_only"] = True
            steps.append("离线核算，未调用模型。")
        elif not fault:
            result["local_only"] = True
            steps.append("未匹配项目原表，仅在本地核对本轮独立情景。")
        trace.begin("整理答复与表格")
        if decision and decision.primary and decision.primary in context.get("可作主项的成果",[]):
            # Order verified deliverables only. The model cannot change any cell or
            # promote a draft's status by choosing it as the main subject.
            title=decision.primary
            summaries.remove(by_title[title])
            summaries.insert(0,by_title[title])
            tables.sort(key=lambda t:t[0]!=title)
            steps.append(f"按本轮委托先列{title}，其余证据保留在后。")
        mission_issue = ""
        mission = getattr(decision,"assignment","")
        if required_job and mission!=required_job and not fault:
            mission=required_job
            steps.append("本轮明示的对照尚需逐行核查，已补入交付。")
        if mission and mission != commission_actions.DEFAULT and mission in context.get("主项工具",()):
            steps.append(f"本轮主项选用{mission}，按当前范围逐行核对。")
            try:
                if mission==commission_actions.LOTS:
                    receipt=commission_actions.fulfil(mission,rows,requests=requests)
                else:
                    receipt=commission_actions.fulfil(mission,rows)
                mission_issue = commission_actions.audit(receipt,rows,mission)
                if not mission_issue and selection.scope_note:
                    receipt["complete"]=False
                    receipt["summary"]="仅核对候选原表记录，桩号单位待核。"+receipt["summary"]
                    for entry in receipt["rows"]:
                        entry["范围状态"]="桩号单位待核"
                if not mission_issue:
                    _validate(receipt)
            except (ArithmeticError,ValueError,TypeError,IndexError,KeyError):
                mission_issue = "主项核验未能完成"
            if mission_issue:
                warnings.append(mission_issue)
                steps.append("未发布未通过核验的主项，保留独立成果。")
            else:
                title=commission_actions.TITLE
                tools.append((title,receipt))
                publish_item(title,receipt)
                if title in by_title:
                    summaries.remove(by_title[title])
                    summaries.insert(0,by_title[title])
                    tables.sort(key=lambda t:t[0]!=title)
                    steps.append(f"已核对主项与{len(rows)}条输入的逐行对应。")
        work=handoff.reviews(getattr(decision,"work",()))
        if work:
            title=review_actions.TITLE
            try:
                audit=review_actions.execute(work,rows,requests)
                review_actions.verify(audit,work,rows)
                _validate(audit)
            except (ArithmeticError,ValueError,TypeError,IndexError,KeyError):
                issue="逐段证据核验与输入不符，未发布该表"
                warnings.append(issue)
                mission_issue="。".join(filter(None,(mission_issue,issue)))
            else:
                tools.append((title,audit))
                publish_item(title,audit)
                if title in by_title:
                    steps.append("按委托核对"+"、".join(work)+"，逐项保留原值与未决依据。")
        if comparison and not conflicts:
            value=_validate(comparison.render(getattr(decision,"axis",""),sheet_receipt["evidence_id"]))
            publish_item(tradeoffs.TITLE,value)
            steps.append("先按整套约束筛选，再逐项计算各方案与可行最优值的差距。")
        record_action(result, call, fault=fault, reused=reused, complete=bool(evidence) or not rows,
                      summary="、".join(f"{title} {len(p['rows'])} 行" for title,p in tables)
                              or "没有可发布的项目结果表。")
        prior=thread[-1]["result"] if thread else None
        # Compare the same table schema in both turns, including provenance.
        # The separate source index and review ledger are never business deltas.
        if not reused:
            add_trace(self.imports, meta, rows, tables, result)
        # Deltas are a separate local view. They never become an input to later computation.
        if prior and prior.get("source_revision")!=rev:
            summaries.insert(0,"资料版本已更新，按当前原件重算。前后结果来自不同资料，不作为同源变更比较。")
        elif not is_report and prior and prior.get("artifacts") and tables:
            before=[z for z in prior["artifacts"] if z["title"] not in ("与上轮差异","检测范围来源索引","多表归并复核")]
            old={z["title"]:self.artifact(z["artifact_id"],sid)["rows"] for z in before}
            delta=compare_turns(old, {title:payload["rows"]for title,payload in tables})
            if delta["rows"]:
                title="与上轮差异"
                key=f"E{len(evidence)+1}"
                evidence.append(dict(id=key,title=title,summary=delta["summary"],source_revision=rev,
                    source_sha256=meta.source_sha256,material_hashes=[m["sha256"]for m in attachments]))
                tables.append((title, dict(title=title,rows=delta["rows"],source_revision=rev,
                    source_sha256=meta.source_sha256,sources=attachments,project_id=pid,session_id=sid,
                    source_file=meta.source_file,sheet=meta.overrides.get("sheet_name"),evidence_id=key,
                    previous_revision=session["revision"],previous_sources=[z["sha256"] for z in before])))
                summaries.insert(0,delta["summary"])
                steps.append("逐键对照上轮与本轮结果，变化项另表留存。")
        parts = []
        infeasible = any(v["evidence"].get("status") == "infeasible" for _, v in tools)
        guide = compose(decision, thread, allow_question=may_ask) if decision else None
        conditional = None
        if decision and interpretation_plan and decision.checks:
            refs = {item["title"]: item["id"] for item in evidence}
            conditional = render_plan(decision.checks, refs, interpretation_plan)
            if conditional:
                steps.append("已将模型意见限制为基于本轮证据的条件核验方案。")
        if constraint_issue:
            guide = None
        if infeasible:
            guide = None
            steps.append("全部排期未通过资金核验，只列本地验算与缺口。")
        if constraint_issue:
            parts.append("冲突表未发布，其余可核结果保留。"+constraint_issue)
        if guide and guide.question:
            parts.append(guide.question)
            result["clarification"] = guide.question
        if mission_issue:
            parts.append(mission_issue+"，本次只发布独立核准的内容。")
        if not evidence_brief and not constraint_issue:
            # No model or fallback provider can turn missing observations into a site finding.
            parts.append(brief.choices["consult"])
        elif (guide and guide.explanation and guide.explanation != context.get("可选意见",{}).get("check")
              and not (review_actions.TITLE in by_title and guide.explanation==brief.choices.get("consult"))):
            parts.append(guide.explanation)
            if is_report:
                result["advice_key"] = next((k for k,v in offered.items() if v==guide.explanation), None)
        if guide and guide.withheld:
            steps.append("数值以本地复算表为准，未引用模型生成的定量描述。")
        if selection.scope_note:
            parts.insert(0,selection.scope_note)
        parts.extend(scope_warnings)
        if conditional:
            parts.append(conditional["summary"])
        parts = [*summaries, *parts]
        if is_report and report["complete"] and not (fault or scope_warnings or selection.scope_note):
            status = "delivered"
        elif guide and guide.question:
            status = "needs_clarification"
        elif guide and (decision.outcome == "clarify" or not guide.explanation):
            status = "partial"
        elif fault or mission_issue or constraint_issue or scope_warnings or selection.scope_note or any(row.get("_formula_missing") for row in rows) or any(not v["complete"] for _, v in tools) or (decision and decision.outcome == "partial"):
            status = "partial" if evidence or decision else "blocked_missing_data"
        elif evidence and (decision or self.client is None):
            status = "delivered"
        elif decision:
            status = "partial"
        else:
            status = "blocked_missing_data"
        if not parts:
            parts.append("本次未取得可核查结果。请导入带路线、年份及桩号的检测表，或给出可计算的情景条件。")
        if reused:
            # Keep old downloads and their digests. Verify every auxiliary table too.
            for item in previous["artifacts"]:
                if item["title"] != TITLES[call.tool]:
                    prior_table = self.artifact(item["artifact_id"],sid)
                    if prior_table["source_revision"]!=rev:
                        raise ValueError("复用表与本轮资料版本不一致。")
            result["artifacts"] = previous["artifacts"]
            result["evidence"].extend(e for e in previous["evidence"] if e["title"]!=TITLES[call.tool])
            tables = []
        result.update(answer="\n\n".join(parts), delivery_status=status,
                      warnings=list(dict.fromkeys(warnings)), model_error=fault)
        trace.finish(f"已整理 {len(result['artifacts']) if reused else len(tables)} 份表格。" if evidence else "已整理本轮说明。")
        return self._publish(session,message,result,tables,meta,trace)

    def _publish(self, session, message, result, tables, meta, trace):
        trace.begin("复核来源和版本")
        with self.imports.locked():
            if self.snapshot(session["project_id"])[1] != result["source_revision"]:
                raise ValueError("作答期间资料发生变化，本轮未发布，请按最新资料重新核对。")
            self.imports.verify(meta)
            trace.finish("与本轮读取的资料一致。")
            self.history.publish(session, message, result, tables)
        return result
