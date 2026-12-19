"""Standalone advisory runtime. All mutable state is under the caller's isolated directory."""
import re
from tempfile import mkdtemp
from urllib.parse import urlencode

from pydantic import ValidationError

from .. import EMPTY
from ..agentic_v5_3.schemas import Resume
from ..agentic_v5_3.tools import _selection
from ..agentic_v5_3.verifier import bound_receipt
from ..decision_loop_v1.goal import Goal
from ..llm_client_v5 import LLMBudgetExceeded
from ..orchestrator_v5 import AgentV5
from ..planning_inputs import FACTS, PREDICT, SEARCH, SMAA, condition_request, is_identity_question, readiness_request
from ..project_parameters import ParameterChange, _snapshot, save_parameters, validate_methods, version
from ..regional_materials import materials
from ..state_v5 import SessionStoreV5
from ..workspace_manager import WorkspaceManager
from .context_builder import ContextBuilder, ProjectBrief
from .planning import PlanningDriver, VARIANT, COMPARE, explicit_goal_fields, goal_for
from .preflight import asset_snapshot, isolated, load_config, preflight, state_root
from .privacy import private_payload, project_aliases, screen
from .protocol import ProtocolClientV5_4, ProtocolError, failure, select_mode, validation_detail
from .schemas import (ClarifyPayload, ConstraintDeltaPayload, ConstraintRecord, DeliverableItem, DirectAnswerPayload,
                      HitlHandoffCard, IntentEnvelope, ResumeRequest, SynthesisPayload,
                      TaskLedgerV5_4, ToolErrorDetail, TurnResult)
from .sql_artifact import ArtifactStore, TableQuery, standard_query
from .task_ledger import (CandidateIndex, LedgerStore, VersionConflict, check_resume, classify_edit, edit_target, guard_form,
                          project_constraints, relative_change, relative_ratio, remember_mission, restore_mission)
from .tool_adapter import PlanningRegistry, ToolAdapter, TABLE, FIND, REQUIRES_MISSION, resolve_scope, public_binding
from .tracing import Recorder, trace_turn
from .verifier import statuses, verify_budget

ROUTES = {"direct_explain":"direct_explain", "clarify":"direct_explain", "lookup_table":"sql_artifact_query",
          "planning_loop":"controlled_agentic_loop", "constraint_delta":"controlled_agentic_loop"}
TOOLS = {"engineering_facts":FACTS,"prediction":PREDICT,"ranking":SMAA,"data_gaps":FACTS}
ERRORS = (ValueError, TypeError, KeyError, OSError, LLMBudgetExceeded, RuntimeError)


def _intent(text):
    """Identify independent local deliverables without giving a new plan precedence over an edit."""
    definition = any(w in text for w in ("定义","有何区别","有什么区别","口径差异","如何计算"))
    lookup = any(w in text for w in ("查表","核对原表","逐条列出","按路线汇总","分组统计","汇总长度","原表行"))
    if definition and not lookup and "先列" not in text:
        return ["direct_explain"]
    change = any(w in text for w in ("下调","减少","调低","压减","降低","削减","上调","提高","增加")) and any(
        w in text for w in ("总额","总预算","预算","总投资"))
    result = []
    if lookup or not definition and "里程" in text:
        result.append("lookup_table")
    if readiness_request(text) or any(w in text for w in ("缺项","缺口","缺测","缺失","缺什么","补哪些")):
        result.append("data_gaps")
    if change:
        result.append("constraint_delta")
    elif any(w in text for w in ("自主决策","自主规划","五年规划","5年规划","试排","五年怎么安排","编制规划","规划方案")):
        result.append("planning_loop")
    if "排序" in text or "排名" in text:
        result.append("ranking")
    if "预测" in text and not any(w in text for w in ("原理","方法","介绍","定义")):
        result.append("prediction")
    if definition:
        result.append("direct_explain")
    if not result and (condition_request(text) or any(w in text for w in ("实测","工程事实","查路况"))):
        result.append("engineering_facts")
    return result or ["direct_explain"]


def _branch(call):
    if call.name == FACTS and call.arguments.get("readiness") is True:
        return "data_gaps"
    return {TABLE: "lookup_table", FACTS: "engineering_facts", PREDICT: "prediction", SMAA: "ranking"}.get(
        call.name, "workflow")


def _deliverables(selected, text):
    """Reconcile a partial choice with an explicit compound request. Clarification always wins."""
    requested = _intent(text)
    if "clarify" in selected or len(requested) == 1 and requested[0] in {"direct_explain", "engineering_facts"}:
        return selected
    if {"planning_loop", "constraint_delta"} <= set(selected + requested):
        return ["clarify"]
    return list(dict.fromkeys(selected + requested))


def _named_years(text):
    return {int(v) for v in re.findall(r"(?<!\d)((?:19|20)\d{2})\s*年",text)}


def _year(text, meta, *, raw=False):
    years = _named_years(text)
    if len(years)>1:
        raise ValueError("需明确一个统计年度")
    available = meta.history_coverage.get("raw_attached",{}).get("years",meta.years) if raw else meta.years
    return next(iter(years),max(available,default=None))


def _item(kind,summary,**data):
    return DeliverableItem(kind=kind,route=ROUTES.get(kind,"deterministic_workflow"),op_status="success",
                           verify_status="passed",delivery_status="delivered",summary=summary,**data)


def _failed(kind,detail):
    blocked = detail.code in {"missing_attachment","missing_column","missing_data"}
    verification_failed = detail.stage in ("artifact_verify", "verification")
    return DeliverableItem(kind=kind,route=ROUTES.get(kind,"deterministic_workflow"),
          op_status="success" if verification_failed else "failed",
          verify_status="failed" if verification_failed else "not_applicable",
          delivery_status="blocked_missing_data" if blocked else "failed",error=detail,
          summary=f"{detail.field_path} · {detail.expected_hint}。{detail.next_step}。")


def _exception(kind,exc):
    if isinstance(exc,ProtocolError):
        return _failed(kind,exc.detail)
    if isinstance(exc,ValidationError):
        return _failed(kind,validation_detail(exc,"binding"))
    if isinstance(exc,LLMBudgetExceeded):
        return _failed(kind,ToolErrorDetail(stage="permission",expected_hint="本批调用额度已耗尽",next_step="可继续本地只读查询"))
    message = {"planning_loop":"规划范围、前置条件或回执未通过核验", "constraint_delta":"基准、变更比例或不变条件未通过核验",
               "lookup_table":"请确认随件、统计列和年份", "data_gaps":"资料核查未完成"}.get(kind,"请核对当前动作参数")
    return _failed(kind,ToolErrorDetail(stage="tool_exec",field_path=kind,code=type(exc).__name__,expected_hint=message))


def _compact_item(item):
    keep = {"record_count","pci_missing_count","total_groups","source_view","as_of_year","forecast_status",
            "delivery_level","unit_count","classifier","spend_delta_yuan","changed_units"}
    facts = {k:v for k,v in item.details.items() if k in keep and isinstance(v,(str,int,float))}
    comparison = item.details.get("comparison")
    if isinstance(comparison,dict):
        facts.update({k:v for k,v in comparison.items() if k in keep and type(v) in (int,float)})
    return dict(kind=item.kind,delivery_status=item.delivery_status,citations=item.receipt_ids,
                artifact_id=item.artifact_id,aggregates=facts,failures=[item.error.stage] if item.error else [],
                **public_binding(item.details))


def _brief(manager,meta,aliases):
    summaries = []
    if meta.data_source == "project_parquet":
        for m in materials(manager,meta):
            if m["active"]:
                summaries.append(f"{m['kind']}，资料年 {m.get('source_year') or '待核'}，可用年 {m.get('available_year') or '待核'}")
    return ProjectBrief(routes=sorted({v for v in aliases.values() if v.startswith("线路_")}),
              years=sorted(meta.history_coverage.get("raw_attached",{}).get("years",meta.years)),
              version=meta.data_version,materials=summaries,
              dictionary={"regions":sorted({v for v in aliases.values() if v.startswith("片区_")})},
              definitions=["实测按检测年，原始随件与标准单元分列","参考价为研究输入，预测和反事实单列"])


class AgentV5_4:
    new_state = staticmethod(AgentV5._new_state)

    def __init__(self, *, db_dir=None, projects_root=None, mode=None, profile=None, transport=None,
                 session_store=None, synthesize=None, usage_scope="interactive", max_calls=None, config=None):
        self.config = load_config() if config is None else config
        self.health = preflight(config=self.config)
        self.release = asset_snapshot(self.config)
        mode = select_mode(self.config,mode,profile)
        self.root = state_root(db_dir or mkdtemp(prefix="roadkg-v54-"))
        self.root.mkdir(mode=0o700,parents=True,exist_ok=True)
        self.manager = WorkspaceManager(isolated(projects_root or self.root/"projects"))
        self.recorder = Recorder(isolated(self.root/"events_v5_4.jsonl"))
        self.artifacts = ArtifactStore(self.root/"artifacts_v5_4")
        self.adapter = ToolAdapter(self.manager,self.artifacts,self.recorder)
        self.client = ProtocolClientV5_4(mode=mode,transport=transport,config=self.config,scope=usage_scope,
                     max_calls=max_calls,ledger_path=self.root/f"{mode}_usage_v5_4.sqlite3",recorder=self.recorder,
                     core_tools=self.adapter.core_tools(), skill_index=self.adapter.discover("skills")["skills"])
        self.planning_registry = PlanningRegistry(self.manager.projects_root,self.recorder)
        self.tasks = LedgerStore(self.root/"tasks_v5_4.sqlite3")
        self.candidates = CandidateIndex(self.root/"candidates_v5_4.sqlite3")
        if session_store is not None and isolated(session_store.path).parent != self.root:
            raise ValueError("共享会话必须属于当前独立工作台")
        self.store = session_store or SessionStoreV5(self.root)
        self.owns_store = session_store is None
        self.allow_synthesis = self.config["synthesize"] if synthesize is None else synthesize

    def close(self):
        if self.owns_store:
            self.store.close()
            self.owns_store = False

    def create_session(self, project_id=EMPTY, session_id=None):
        meta = self.manager.get_project(project_id)
        return self.store.create_session(project_id,session_id,meta.data_version)

    def _meta(self,sid):
        binding = self.store.binding(sid)
        if not binding:
            raise KeyError("会话不存在")
        meta = self.manager.get_project(binding[0])
        if meta.data_version != binding[1]:
            raise VersionConflict("项目数据版本与会话不一致")
        return meta

    def _constraints(self,meta):
        saved = (meta.data_source=="project_parquet" and
                 (self.manager.project_dir(meta.project_id)/"parameters.json").is_file())
        return project_constraints(meta,confirmed=saved)

    def _load(self,sid,db=None):
        meta = self._meta(sid)
        ledger, trajectory = self.tasks.load(sid,db=db)
        if ledger is None:
            ledger = TaskLedgerV5_4(session_id=sid,project_id=meta.project_id,data_version=meta.data_version,
                                    parameter_version=meta.parameter_version,constraints=self._constraints(meta))
        if (ledger.project_id,ledger.data_version)!=(meta.project_id,meta.data_version):
            raise VersionConflict("会话项目不匹配")
        return meta,ledger,trajectory

    def ledger(self,sid):
        return self._load(sid)[1]

    def _open(self, ledger, meta):
        if ledger.parameter_version != meta.parameter_version or not ledger.mission:
            raise VersionConflict("没有与项目当前参数版本匹配的试排")
        session = restore_mission(ledger,self.new_state(ledger.session_id,meta))
        return session,self.candidates.open(session,self.manager)

    def candidate_preview(self, sid, candidate_id):
        meta, ledger, _ = self._load(sid)
        _, store = self._open(ledger,meta)
        summary, rows = store.get(candidate_id).preview
        return dict(summary=summary,rows=rows)

    def _query(self, text, meta, scope):
        groups = ["route_id"]
        if "方向" in text:
            groups.append("direction_code")
        if "按片区" in text or "按政区" in text:
            groups.append("region_name")
        if "车道" in text and any(w in text for w in ("按车道","各车道","每车道","分车道")):
            groups.append("lane_code")
        raw = (meta.data_source=="project_parquet" and meta.source_file and meta.source_sha256
               and self.artifacts.source_path(meta).is_file())
        source = "raw_attached_rows" if (raw or "原表" in text) and "标准单元" not in text else "normalized_units"
        year = _year(text,meta,raw=source=="raw_attached_rows")
        if not year:
            raise failure("binding","as_of_year","请选择已有检测表的项目")
        filters = [dict(field=k,op="eq",value=v) for k,v in scope["filters"].items()]
        return standard_query(year,groups,source=source,filters=filters)

    def _lookup(self, query, meta, sid):
        run = self.adapter.execute(TABLE,query.model_dump(),meta,session_id=sid)
        if not run["ok"]:
            return _failed("lookup_table",ToolErrorDetail.model_validate(run["error"]))
        data = run["result"]
        key = data["artifact_id"]
        table = self.artifacts.read(key)
        if len(table["rows"]) != data["total_groups"] or data["sha256"] != self.artifacts.handle(key).sha256:
            raise failure("artifact_verify","artifact_id","完整分组与登记摘要不符")
        label = "原始随件" if query.source_view=="raw_attached_rows" else "标准单元（未据此推断原表缺测行数）"
        metrics = {m.op for m in query.metrics}
        basis = ("记录长、空间去重里程和车道公里分别统计，空值不补零。"
                 if {"sum_length_m", "sum_dedup_length_m", "sum_lane_km"} <= metrics
                 else "。".join(data["metric_definition"][m.alias] for m in query.metrics) + "。")
        summary = basis + f"{label} · {query.as_of_year} 年共 {data['record_count']} 条记录、{data['total_groups']} 组。"
        if not data["record_count"]:
            summary += " 所选范围没有匹配记录，不能推定指标为零。"
        if data["mixed_pci_groups"]:
            summary += f" 有 {data['mixed_pci_groups']} 组涉及不同 PCI 口径，已保留里程，分值需分组核对。"
        return _item("lookup_table",summary,artifact_id=key,details=data | {
            "effective_params":run["effective_params"],"normalized_fields":run["normalized_fields"]})

    def _workflow(self,kind,text,scope,meta,sid, *, action=None):
        name = TOOLS.get(kind,SEARCH)
        if action:
            name,args = action
        elif name == SEARCH:
            args = {"query":text}
        else:
            args = {"region" if k=="region_name" else k:v for k,v in scope["filters"].items()}
            args["as_of_year"] = _year(text,meta)
            if kind == "data_gaps":
                args["readiness"] = True
            elif kind == "engineering_facts" and meta.data_source=="project_parquet":
                args["assessment"] = True
            elif kind == "ranking":
                for field in ("route_id","segment_id"):
                    if field in args:
                        args[field+"s"] = [args.pop(field)]
        run = self.adapter.execute(name,args,meta,session_id=sid)
        if not run["ok"]:
            return _failed(kind,ToolErrorDetail.model_validate(run["error"]))
        data = run["result"]
        summary = data.get("summary") or data.get("limitation") or "已取得本地工具回执。"
        if name == SEARCH:
            cards = [r for r in data.get("cards",[]) if r.get("anchor_verified")]
            if cards:
                summary += "\n" + "\n".join(f"{r['text']}（{r['source_locator']}）" for r in cards[:2])
            elif not data.get("catalogue"):
                return _failed(kind,ToolErrorDetail(stage="tool_exec",field_path="query",code="missing_data",
                    expected_hint="没有找到可逐字核对的依据",next_step="请补充规范编号、条款或具体工法"))
        return _item(kind,summary,artifact_id=data.get("artifact_id"),
                     details={**data, "tool":name,"effective_params":run["effective_params"],
                              "normalized_fields":run["normalized_fields"]})

    def _gaps(self,text,scope,meta,sid,lookup,*,action=None):
        raw = meta.history_coverage.get("raw_attached",{})
        if not lookup and raw:
            lookup = self._lookup(self._query(text,meta,scope),meta,sid)
        if lookup and lookup.delivery_status=="delivered" and lookup.details["as_of_year"] not in meta.years:
            return _item("data_gaps",f"原表有 {lookup.details['record_count']} 条记录，该年暂无有效 PCI，无法核查计价覆盖。",
                        artifact_id=lookup.artifact_id,details={k:lookup.details[k] for k in
                            ("pci_missing_count","pci_observation_counts","source_view","as_of_year","record_count")})
        item = self._workflow("data_gaps",text,scope,meta,sid,action=action)
        if lookup and lookup.delivery_status=="delivered" and lookup.details["source_view"]=="raw_attached_rows":
            missing = lookup.details["pci_missing_count"]
            item.artifact_id = lookup.artifact_id
            item.details.update(pci_missing_count=missing,source_view="raw_attached_rows")
            item.summary += f" 随件中标准 PCI 缺测 {missing} 行，保留原行定位。"
            if item.error:
                item.delivery_status = "partial"
                item.op_status = "partial"
        return item


    def _plan(self,ledger,ctx,meta,text,scope,done,*,expected_version=None,resume=None,local_only=False):
        if not meta.years:
            return _failed("planning_loop",ToolErrorDetail(stage="binding",field_path="pci_standard_t",
                    code="missing_data",expected_hint="没有有效实测 PCI，规划仍需补测",next_step="保留原表查验结果")),[],[],None
        if not resume and _year(text,meta,raw=True) != max(meta.years):
            raise failure("binding","as_of_year","现有规划引擎只支持当前实测起报年，历史任务保留当年只读交付")
        if resume:
            goal = Goal.model_validate(ledger.mandate)
        else:
            goal = goal_for(meta,text,scope)
        driver = PlanningDriver(self,ctx,meta,local_only=local_only)
        turn,warnings = driver.run(ledger,text,goal,expected_version=expected_version,resume=resume,completed=done)
        if not resume:
            ledger.reviewed_candidate_id = None
            ledger.mandate = goal.model_dump()
            ledger.constraints = self._constraints(meta)
            ledger.constraints.extend(ConstraintRecord(field=k,value=v,provenance="user_explicit",
                                                       unit="元" if k.endswith("yuan") else None)
                for k,v in explicit_goal_fields(goal,text).items())
        elif driver.branch_edits:
            ledger.constraints.extend(ConstraintRecord(field=k,value=v,provenance="scenario_temp",
                                      source_version=meta.parameter_version,unit="元" if k.endswith("yuan") else None)
                                      for k,v in driver.branch_edits.items())
        cp = ledger.checkpoint
        recommendation = turn.recommendation.model_dump(mode="json") if turn.recommendation else None
        details = dict(candidates=[c.model_dump(mode="json") for c in turn.candidate_summaries],
                       receipt_types=driver.receipt_details(turn), parameter_version=meta.parameter_version,
                       decision_count=len(turn.thinking_trace), price_kind="reference_price",forecast_kind="model_prediction")
        item = _item("planning_loop",turn.answer,level="L2",receipt_ids=[r.receipt_id for r in turn.receipts],details=details)
        item.hitl_status = cp.hitl_id
        if not recommendation:
            item.op_status, item.delivery_status, item.verify_status = "paused", "paused_hitl", "not_applicable"
        return item,driver.events,warnings,recommendation

    def _delta(self,ledger,ctx,meta,text,scope,local_only):
        if not ledger.mission or not ledger.base_candidate_id or ledger.mandate.get("library_years") != 5:
            return _item("clarify","请指定要调整的五年基准预览。"),[]
        session,store = self._open(ledger,meta)
        base = ledger.base_candidate_id
        if base not in store.entries:
            return _item("clarify","请选择一个有效的原五年基准。"),[]
        target = edit_target(text)
        filters = scope["filters"]
        changed_scope = any(k!="route_id" or v!=ledger.mandate.get("route_id") for k,v in filters.items())
        if target!="total_yuan" or changed_scope:
            field = "scope" if changed_scope else "budget_target"
            ledger.constraints.append(ConstraintRecord(field=field,value=filters if changed_scope else target,
                                      provenance="conflict",source_version=meta.parameter_version))
            prompt = ("新范围与基准不一致，请先确认需要重新试排的范围。" if changed_scope else
                      "请确认调整五年总额还是年度预算。逐年调整还需要明确年份和上限。")
            return _item("clarify",prompt),[]
        if self.client.mode != "offline" and not local_only:
            ctx.ensure_skill(self.adapter.skills["constraint_delta"])
            ctx.carrier(next_action="提取原文中的相对比例，禁止直接计算金额")
            ratio = relative_ratio(text)
            def bind_delta(delta):
                if delta.field != target:
                    raise failure("binding","field","本次只允许调整五年总额")
                if delta.operation != ("reduce" if ratio < 1 else "increase"):
                    raise failure("binding","operation","调整方向必须与原始委托一致")
                try:
                    matches = delta.expression in text and relative_ratio(delta.expression) == ratio
                except ValueError:
                    matches = False
                if not matches:
                    raise failure("binding","expression","原样摘取含变化方向和比例的完整短语")
            self.client.request(ctx,ConstraintDeltaPayload,purpose="delta",session_id=ledger.session_id,
                                validate_payload=bind_delta)
        original,old_rows = store.get(base).preview
        before = {k:original[k] for k in ("route_id","horizon","metric","strategy","decay_model","total_yuan")}
        before["annual_yuan"] = original["parameters"]["planning"]["annual_yuan"]
        if not before["total_yuan"]:
            return _item("clarify","原预览没有确定的五年总额，请给出调整基准。"),[]
        total = relative_change(before["total_yuan"],text)
        after = before | {"total_yuan":total}
        change = classify_edit({"total_yuan"},pruned=True)
        with store.activate():
            result = self.planning_registry.execute(VARIANT,dict(project_id=meta.project_id,
                                                   base_candidate_id=base,investment_yuan=total))
            cid = result.result["candidate_id"]
            trial,rows = store.get(cid).preview
            comparison = self.planning_registry.execute(COMPARE,dict(project_id=meta.project_id,candidate_ids=[base,cid]))
        if not all(bound_receipt(r,store.mission) for r in (result,comparison)):
            raise VersionConflict("试算回执已过期")
        try:
            verify_budget(before,after,relative_ratio(text),trial,rows,original=original)
        except ValueError:
            raise failure("verification","total_yuan","核对总额、年度上限、实际支出及其余原约束") from None
        old,new = _selection(old_rows),_selection(rows)
        changes = [dict(segment_id=k,before_method=old.get(k,(None,None))[0],before_year=old.get(k,(None,None))[1],
                        after_method=new.get(k,(None,None))[0],after_year=new.get(k,(None,None))[1])
                   for k in sorted(old.keys() | new.keys()) if old.get(k)!=new.get(k)]
        delta = comparison.result["comparisons"][0]
        if delta["changed_units"] is not None and delta["changed_units"] != len(changes):
            raise failure("verification","comparison","变更单元数与原清单不符")
        if delta["changed_units"] is None:
            changes = []  # Demand-only lists have no funded-selection delta.
        handle = self.artifacts.put(changes,meta=meta,session_id=ledger.session_id,
                 metadata=dict(base_candidate_id=base,candidate_id=cid,before=before,after=after,comparison=delta))
        session.v5_3_candidates = store.summaries()
        self.candidates.remember(store)
        remember_mission(ledger,session)
        ledger.base_candidate_id = cid
        ledger.reviewed_candidate_id = None
        ledger.constraints = [c for c in ledger.constraints if c.field not in {"scope","budget_target"} or c.provenance!="conflict"]
        ledger.constraints.append(ConstraintRecord(field="total_yuan",value=total,provenance="scenario_temp",
                                                    unit="元",source_version=meta.parameter_version))
        ledger.checkpoint = HitlHandoffCard(hitl_id="HITL-3",expected_version=meta.parameter_version,
            candidate_id=cid,mandate=store.mission.goal.describe(),completed=["constraint_delta"],missing=[],
            completed_steps=[VARIANT, COMPARE], current_result=f"候选 {cid} 的五年总额为 {total:,.2f} 元",
            pending_decision="查看情景明细，或选定该候选供人工复核",
            choices=["preview","adopt"],consequence="只确认本次情景供复核，不保存正式项目库或更改项目预算。")
        summary = (f"五年总额从 {before['total_yuan']:,.2f} 元调整到 {total:,.2f} 元，年度上限不变。"
                   + (f"重新求解后有 {len(changes)} 个单元发生变化。" if delta["changed_units"] is not None
                      else "至少一版只有需求清单，支出与调整单元数不可比。"))
        item = _item("constraint_delta",summary,level="L2",artifact_id=handle.artifact_id,hitl_status="HITL-3",
             details=dict(before=before,after=after,classifier=change,base_candidate_id=base,candidate_id=cid,
                          comparison=delta,effective_params={"investment_yuan":total},normalized_fields=["total_yuan"]))
        return item,[VARIANT,COMPARE]

    def _explain(self, kind, text, ctx, meta, sid, local_only):
        if kind=="clarify":
            if not local_only and self.client.mode != "offline":
                question = self.client.request(ctx,ClarifyPayload,purpose="clarify",session_id=sid).payload.question
            else:
                question = "请确认要查询的路线、方向或检测年度。"
            return _item(kind,question)
        if local_only:
            return _item(kind,"该消息含受保护内容，已停止外发。仍可在本地按登记项目查询汇总。")
        if self.client.mode != "offline":
            payload = self.client.request(ctx,DirectAnswerPayload,purpose="direct",session_id=sid).payload
            if not screen(payload.answer).allowed:
                raise failure("privacy")
            item = _item(kind,payload.answer)
            item.verify_status = "not_applicable"
            return item
        if "里程" in text:
            return _item(kind,"记录长逐行累加，空间里程按同路线桩号并集统计；车道公里还需方向和实测车道。")
        if any(k in text for k in ("条款","规范","工法","标准","病害")):
            return self._workflow("workflow",text,{},meta,sid,action=(SEARCH,{"query":text}))
        return _item(kind,"可按路线和方向查表、核对缺测及查看现状。规划需先确认预算，候选供人工复核。")

    def _synthesize(self, items, ctx, ledger, local_only):
        evidence = {}
        # Keep V5.3's turn-local E numbers untouched. Allocate subsequent slots to independent branches.
        for item in items:
            if item.kind != "planning_loop":
                continue
            for r in item.details.get("receipt_types",[]):
                evidence[r["receipt_id"]] = r["tool"]
        for item in items:
            # Reallocate side-branch citations on resume, since planning receipts are turn-local.
            if item.kind not in {"planning_loop", "direct_explain", "clarify"} and item.delivery_status in ("delivered","partial"):
                eid = f"E{len(evidence)+1}"
                evidence[eid] = item.kind
                item.receipt_ids = [eid]
        lines = [i.summary + (f" [{i.receipt_ids[0]}]" if i.receipt_ids and i.kind not in
                             ("planning_loop","direct_explain","clarify") else "") for i in items]
        if (not local_only and self.client.mode != "offline" and self.allow_synthesis and evidence and
                (len(items)>1 or any(i.kind=="constraint_delta" for i in items))):
            ctx.carrier(compact_receipts=[_compact_item(i) for i in items],available_citations=list(evidence),
                         instruction="只说明证据间的取舍与待核项，每项用 [E编号] 标明依据。数字由本地表格呈现。")
            def grounded(out):
                cited = set(re.findall(r"\[(E[1-9]\d*)\]",out.explanation))
                plain = re.sub(r"\[E[1-9]\d*\]","",out.explanation)
                if (cited != set(out.citations) or not cited <= evidence.keys() or re.search(r"\d",plain)
                        or not screen(out.explanation).allowed):
                    raise failure("synthesis","citations","仅引用本轮证据，数字由本地交付")
            try:
                out = self.client.request(ctx,SynthesisPayload,purpose="synthesis",session_id=ledger.session_id,
                                          validate_payload=grounded).payload
                lines.append(out.explanation)
            except (ProtocolError,LLMBudgetExceeded):
                # Exact local results are already assembled and remain independently deliverable.
                pass
        return "\n".join(lines),evidence

    def _finish(self,db,ledger,ctx,items,steps,warnings,recommendation,local_only,body=None,*,render_only=False):
        current = self._meta(ledger.session_id)
        if current.parameter_version != ledger.parameter_version:
            raise VersionConflict("处理期间项目参数发生变化")
        for item in items:
            if item.artifact_id:
                base = "/api/v5_4/artifacts/"+item.artifact_id
                params = urlencode({"sid": ledger.session_id})
                item.details.update(preview_url=base+"?format=html&"+params, download_url=base+"?format=csv&"+params)
        answer,evidence = self._synthesize(items,ctx,ledger,local_only or render_only)
        if self._meta(ledger.session_id).parameter_version != ledger.parameter_version:
            raise VersionConflict("交付前项目参数已更新")
        # A side question has its own history row. Keep the full paused mandate for its future resume.
        current_status = statuses(items,ledger.checkpoint)
        if body and not ledger.checkpoint:
            current_status.hitl_status = "resolved"
        if not ledger.checkpoint or any(i.kind in {"planning_loop","constraint_delta"} and
                                        i.hitl_status==ledger.checkpoint.hitl_id for i in items):
            ledger.deliverables = items
            ledger.last_status = current_status
        result = TurnResult(session_id=ledger.session_id,parameter_version=ledger.parameter_version,
                    answer=answer,deliverables=items,
                    checkpoint=ledger.checkpoint,recommendation=recommendation,steps=steps,warnings=warnings,
                    local_only=local_only,evidence=evidence,**current_status.model_dump())
        if not local_only:
            goal = {k: ledger.mandate[k] for k in ("library_years", "strategy", "metric", "decay_model")
                    if k in ledger.mandate}
            ctx.carrier(decisions=[i.kind for i in items],deliveries=[_compact_item(i) for i in items], goal=goal,
                        parameter_version=ledger.parameter_version, hitl_status=current_status.hitl_status,
                        checkpoint_id=ledger.checkpoint.checkpoint_id if ledger.checkpoint else None,
                        next_action=ledger.checkpoint.choices if ledger.checkpoint else [],
                        constraints={c.field:c.value for c in ledger.constraints if c.provenance not in ("unknown","conflict")
                                     and c.field in {"total_yuan","annual_yuan","budget_yuan","library_years","metric",
                                                     "strategy","decay_model","priority","hold_spending_of",
                                                     "investment_yuan","excluded_treatments"}},
                        citations=list(evidence))
            ctx.compact(ctx.last_prompt_tokens)
        if asset_snapshot(self.config)!=self.release:
            raise VersionConflict("只读挂载在会话期间发生变化，请重新执行预检")
        self.tasks.commit(db,ledger,ctx,result,body)
        self.recorder.record("delivery_check",outcome="ok" if result.delivery_status=="delivered" else "partial",
                             success_task=result.delivery_status=="delivered" and result.verify_status!="failed")
        return result


    def _guard_scope(self, name, bound, text, scope, meta):
        """A decoder may propose a query, but cannot change who or when is being measured."""
        if name == TABLE:
            q = TableQuery.model_validate(bound)
            expected = self._query(text,meta,scope)
            if q.as_of_year != expected.as_of_year:
                raise failure("binding","as_of_year","仅查询委托的检测年")
            if q.source_view != expected.source_view:
                raise failure("binding","source_view","保留委托的原表或标准表口径")
            if not set(expected.group_by) <= set(q.group_by):
                raise failure("binding","group_by","不得漏掉委托的路线、方向或车道分组")
            provided = [(f.field,f.op,f.value) for f in q.filters]
            required = [(f.field,f.op,f.value) for f in expected.filters]
            if len(provided)!=len(required) or any(f not in provided for f in required):
                raise failure("binding","filters","仅按委托指定的登记范围筛选，复杂筛选可提交明确的查表对象")
            if "里程" in text and not {"sum_length_m","sum_dedup_length_m","sum_lane_km"} <= {m.op for m in q.metrics}:
                raise failure("binding","metrics","同时返回记录长度、空间并集和车道公里")
            return
        if name not in {FACTS,PREDICT,SMAA}:
            return
        if bound.get("as_of_year") != _year(text,meta):
            raise failure("binding","as_of_year","不得改变起报年或检测年")
        for field in ("route_id","segment_id","direction_code","region_name"):
            key = "region" if field=="region_name" else field
            given = bound.get(key)
            if bound.get(key+"s") is not None:
                values = bound[key+"s"]
                if len(values)!=1:
                    raise failure("binding",key+"s","按本次授权的单一范围查询")
                given = values[0]
            if given != scope["filters"].get(field):
                raise failure("binding",key,"保留原始委托中的范围，分组不等于单项过滤")

    def _route(self,ctx,meta,sid,aliases,text,scope):
        tools = self.adapter.core_tools()
        routes = meta.history_coverage.get("raw_attached",{}).get("route_ids",meta.route_ids)
        reverse = {aliases[r]:r for r in routes if r in aliases}
        for name,mask in aliases.items():
            if mask.startswith(("片区_","单元_")):
                reverse[mask] = name
        def unmask(value):
            if isinstance(value,list):
                return [unmask(x) for x in value]
            if isinstance(value,dict):
                return {k:unmask(v) for k,v in value.items()}
            return reverse.get(value,value) if isinstance(value,str) else value
        discovered = None
        def bind(call):
            try:
                authorize(call)
            except (ProtocolError, ValidationError) as exc:
                error = exc if isinstance(exc, ProtocolError) else ProtocolError(validation_detail(exc, "binding"))
                error.branch = _branch(call)
                raise error from None

        def authorize(call):
            if discovered is not None and call.name not in discovered:
                raise failure("permission", "tool", "只可使用本次发现且已授权的工具")
            if call.name in REQUIRES_MISSION:
                raise failure("permission","tool","须从已确认的试排入口进入")
            bound = self.adapter.bind(call.name,unmask(call.arguments),meta)
            self._guard_scope(call.name,bound,text,scope,meta)
        result = self.client.request(ctx,IntentEnvelope,tools=tools,bind=bind,session_id=sid)
        if result.calls and result.calls[0].name == FIND:
            call = result.calls[0]
            info = self.adapter.discover(**call.arguments)
            restricted = {*self.planning_registry.tools, *REQUIRES_MISSION, FIND}
            info["tools"] = [t for t in info["tools"] if t["function"]["name"] not in restricted]
            discovered = {t["function"]["name"] for t in info["tools"]}
            ctx.tool(call.id, info, status={"remaining": 1, "available_tools": sorted(discovered)})
            # Keep core schemas stable for a subset. Basalt still needs newly callable names in tools.
            core = {t["function"]["name"] for t in tools}
            tools.extend(t for t in info["tools"] if t["function"]["name"] not in core)
            result = self.client.request(ctx, IntentEnvelope, tools=tools, bind=bind, purpose="workflow",
                                         tool_choice="auto" if discovered else "none", session_id=sid)
        if result.calls:
            call = result.calls[0]
            kind = _branch(call)
            kinds = _deliverables([kind], text)
            return kinds,(call.id,call.name,unmask(call.arguments),kind)
        obj = result.payload
        if obj.scope_mode=="ambiguous" or obj.scope_mode=="filter" and not scope["filters"]:
            return ["clarify"],None
        kinds = obj.deliverables or [obj.kind]
        return (_deliverables(kinds, text) if obj.kind == "deliver" else kinds), None

    @trace_turn
    def chat(self,message,*,session_id=None,project_id=None,expected_version=None,table_query=None):
        if not isinstance(message,str) or not message.strip():
            raise ValueError("请输入任务")
        sid = session_id or self.create_session(project_id or EMPTY)
        with self.tasks.transaction() as db:
            meta,ledger,trajectory = self._load(sid,db)
            if project_id and project_id != meta.project_id:
                raise VersionConflict("项目与会话不一致")
            if expected_version is not None and expected_version != meta.parameter_version:
                raise VersionConflict("参数版本已更新")
            if ledger.pending_write:
                # Independent lookups may continue without discarding the unresolved checkpoint.
                ledger.parameter_version = meta.parameter_version
                ledger.constraints = self._constraints(meta) + [c for c in ledger.constraints if c.provenance == "user_explicit"]
            elif ledger.parameter_version != meta.parameter_version:
                if ledger.mission and "constraint_delta" in _intent(message):
                    raise VersionConflict("原试排参数已变化")
                ledger.parameter_version = meta.parameter_version
                ledger.constraints = self._constraints(meta)
                ledger.checkpoint = ledger.mission = ledger.base_candidate_id = ledger.reviewed_candidate_id = None
                ledger.mandate = {}
                trajectory = None
            aliases = project_aliases(self.manager,meta,message)
            safety = screen(message,aliases)
            local_only = not safety.allowed or private_payload(safety.text)
            ctx = ContextBuilder.restore(trajectory) if trajectory else ContextBuilder(_brief(self.manager,meta,aliases))
            scope = resolve_scope(message,self.manager,meta,aliases=aliases)
            route_call = route_error = failed = None
            if not local_only:
                ctx.user(safety.text)
            tabular = not local_only and (table_query is not None or "lookup_table" in _intent(message))
            if tabular:
                ctx.ensure_skill(self.adapter.skills["tabular_lookup"])
            if table_query is None and is_identity_question(message):
                mode = self.client.mode
                note = "当前使用本地离线规则。" if mode=="offline" else (
                    f"当前使用 {self.client.profile['model']} 的 {mode} 模拟协议，没有连接推理服务。")
                identity = _item("direct_explain","我是道路养护研究助手 V5.4。" + note)
                return self._finish(db,ledger,ctx,[identity],[],[],None,local_only)
            if meta.project_id == EMPTY and (table_query is not None or _intent(message)!=["direct_explain"]):
                item = _failed("workflow",ToolErrorDetail(stage="binding",field_path="project_id",
                    code="missing_data",expected_hint="当前会话没有挂载工程数据",next_step="请先选择已有项目或导入检测表"))
                return self._finish(db,ledger,ctx,[item],[],[],None,local_only)
            if not table_query and len(_named_years(message))>1:
                ask = _item("clarify","本次查表需要一个检测年度，请确认先核对哪一年。")
                return self._finish(db,ledger,ctx,[ask],[],[],None,local_only)
            if local_only:
                self.recorder.record("privacy",failure_substage="privacy",outcome="blocked")
                kinds = [k for k in _intent(message) if k in ("lookup_table","data_gaps","engineering_facts")]
                kinds = kinds or ["direct_explain"]
            elif self.client.mode=="offline" or message.startswith("/"):
                kinds = _intent(message)
            elif table_query is None:
                try:
                    kinds,route_call = self._route(ctx,meta,sid,aliases,message,scope)
                except (ProtocolError,LLMBudgetExceeded) as exc:
                    failed = getattr(exc, "branch", "workflow")
                    requested = _intent(message)
                    unbound_denial = (isinstance(exc, ProtocolError) and not hasattr(exc, "branch")
                                      and exc.detail.stage in {"permission", "dependency", "step_limit", "privacy",
                                                               "version_conflict", "duplicate_call", "finish_length"})
                    if len(requested) < 2 or scope["scope_mode"] == "ambiguous" or unbound_denial:
                        return self._finish(db, ledger, ctx, [_exception(failed, exc)], [], [], None, local_only)
                    # A rejected action cannot be retried under local defaults. Only independent
                    # reads can proceed when the model's routing or authorization has failed.
                    route_error = exc
                    kinds = list(dict.fromkeys([*requested, failed]))
            if table_query is not None:
                kinds = ["lookup_table"]
            if scope["scope_mode"]=="ambiguous" and not table_query:
                if route_call:
                    ctx.tool(route_call[0],{"ok":False,"failures":["ambiguous_scope"]})
                    route_call = None
                kinds = ["clarify"]
            items,steps,warnings,recommendation = [],[],[],None
            lookup = None
            priority = {"lookup_table":0,"data_gaps":1,"direct_explain":3,"planning_loop":4,"constraint_delta":4}
            for kind in sorted(kinds,key=lambda k:priority.get(k,2)):
                action = route_call[1:3] if route_call and route_call[3]==kind else None
                if route_error and (kind == failed or kind not in {"lookup_table", *TOOLS}):
                    item = _exception(kind, route_error)
                    if kind == "lookup_table":
                        lookup = item
                    items.append(item)
                    continue
                try:
                    if ledger.pending_write and kind in {"planning_loop", "constraint_delta"}:
                        raise failure("permission", "checkpoint_id", "参数写入结果待核实，请用原确认卡核对")
                    if kind=="lookup_table":
                        q = table_query if table_query is not None else (
                            action[1] if action else self._query(message,meta,scope))
                        lookup = item = self._lookup(TableQuery.model_validate(q),meta,sid)
                        steps.append(TABLE)
                    elif kind=="data_gaps":
                        item = self._gaps(message,scope,meta,sid,lookup,action=action)
                        steps.append(FACTS)
                    elif kind=="planning_loop":
                        done = [i.kind for i in items if i.delivery_status=="delivered"]
                        item,events,warnings,recommendation = self._plan(ledger,ctx,meta,message,scope,done,
                                                          expected_version=expected_version,local_only=local_only)
                        steps.extend(events)
                    elif kind=="constraint_delta":
                        item,events = self._delta(ledger,ctx,meta,message,scope,local_only)
                        steps.extend(events)
                    elif kind in ("direct_explain","clarify"):
                        item = self._explain(kind,message,ctx,meta,sid,local_only)
                    else:
                        item = self._workflow(kind,message,scope,meta,sid,action=action)
                        steps.append(item.details.get("tool",TOOLS.get(kind,SEARCH)))
                except VersionConflict:
                    raise
                except ERRORS as exc:
                    item = _exception(kind,exc)
                if action:
                    ctx.tool(route_call[0],_compact_item(item),status={"ok":item.op_status=="success"})
                    route_call = None
                if lookup is not None and not local_only and not route_call and (kind=="lookup_table" or action):
                    if not tabular:
                        ctx.ensure_skill(self.adapter.skills["tabular_lookup"])
                    if not action or kind != "lookup_table":
                        ctx.carrier(observations=[_compact_item(lookup)])
                items.append(item)
            return self._finish(db,ledger,ctx,items,steps,warnings,recommendation,local_only,render_only=route_error is not None)

    def _parameter_change(self,meta,ledger,body):
        # A partial edit is merged with the current snapshot, not a new set of default parameters.
        data = meta.parameters.model_dump()
        patch = body.parameters.copy()
        planning = patch.pop("planning",{})
        if not isinstance(planning,dict):
            raise ValueError("规划参数必须为对象")
        mode = "five_year" if ledger.mandate["library_years"] == 5 else "annual"
        visible = {"total_yuan", "annual_yuan"} if mode == "five_year" else {"budget_yuan"}
        if any(patch[k] != planning[k] for k in visible & patch.keys() & planning.keys()):
            raise ValueError("同一预算字段出现互相冲突的值")
        submitted = guard_form(dict(mode=mode,mandate=ledger.mandate,scope=ledger.mandate.get("route_id")),
                               {k:v for k,v in (patch|planning).items() if k in {"total_yuan","annual_yuan","budget_yuan"}})
        # Only the visible editor branch may update its own values. Keep the stored inactive policy intact.
        for field in ("total_yuan","annual_yuan","budget_yuan"):
            patch.pop(field,None)
            planning.pop(field,None)
            if field in submitted:
                (patch if field=="budget_yuan" else planning)[field] = submitted[field]
        data["planning"].update(planning)
        data.update(patch)
        if any(data["planning"][k] != meta.parameters.planning.model_dump()[k] for k in ("metric","strategy","decay_model")):
            raise ValueError("改变目标或模型须重新提交委托")
        change = ParameterChange(expected_version=body.expected_version, parameters=data)
        p = change.parameters
        if mode=="five_year" and p.planning.total_yuan is None and all(v is None for v in p.planning.annual_yuan):
            raise ValueError("请明确五年总额或逐年上限")
        if mode=="annual" and not p.budget_yuan:
            raise ValueError("请明确年度预算")
        if submitted["mandate"] != ledger.mandate:
            raise VersionConflict("初始委托发生变化")
        validate_methods(p, meta.overrides)
        return change

    def _reserve_confirmation(self, sid, body):
        with self.tasks.transaction() as db:
            meta, ledger, _ = self._load(sid, db)
            if self.tasks.previous(db, sid, body):
                return
            check_resume(ledger, meta, body)
            if ledger.pending_write:
                return
            change = self._parameter_change(meta, ledger, body)
            current, revision = _snapshot(self.manager.project_dir(meta.project_id), meta)
            if version(meta, current, revision) != body.expected_version:
                raise VersionConflict("登记前项目参数已更新")
            target = version(meta, change.parameters, revision + 1)
            self.tasks.reserve_write(db, ledger, body, target)

    def _confirm(self, meta, ledger, body, saved):
        # A matching target includes project data, the complete parameter set and the next revision.
        # If a prior attempt already replaced the file, finish the receipt without writing it again.
        target = ledger.pending_write.target_version
        if not saved:
            change = self._parameter_change(meta, ledger, body)
            try:
                save_parameters(self.manager, meta, change)
            except (OSError, ValueError) as exc:
                raise VersionConflict("参数写入结果待核实，请用原请求复读版本") from exc
        checked = self.manager.get_project(meta.project_id)
        current, revision = _snapshot(self.manager.project_dir(meta.project_id), checked)
        if checked.parameter_version != target or version(checked, current, revision) != target:
            raise VersionConflict("参数写入结果待核实，复读版本与已登记请求不符")
        ledger.parameter_version = checked.parameter_version
        ledger.constraints = self._constraints(checked) + [c for c in ledger.constraints if c.provenance=="user_explicit"]
        return checked

    @trace_turn
    def resume_hitl(self,sid,request):
        body = ResumeRequest.model_validate(request.model_dump() if isinstance(request, ResumeRequest) else request)
        if body.choice == "confirm_parameters":
            self._reserve_confirmation(sid, body)
        with self.tasks.transaction() as db:
            # Replays are idempotent only while the original project is still accessible to this session.
            meta,ledger,trajectory = self._load(sid,db)
            if previous := self.tasks.previous(db,sid,body):
                if previous.parameter_version != meta.parameter_version:
                    raise VersionConflict("上次确认后项目参数已更新，不能重放旧结果")
                return previous
            saved = check_resume(ledger,meta,body)
            ctx = ContextBuilder.restore(trajectory)
            cp = ledger.checkpoint
            if body.choice in ("adopt","preview"):
                _, store = self._open(ledger,meta)
                chosen = store.get(cp.candidate_id)
                if chosen.card.is_counterfactual:
                    raise VersionConflict("反事实不可采纳")
                items = ledger.deliverables
                for item in items:
                    if item.kind in {"planning_loop","constraint_delta"}:
                        item.hitl_status = "resolved"
                        item.details["human_choice"] = body.choice
                        if body.choice=="adopt":
                            ledger.reviewed_candidate_id = cp.candidate_id
                            item.summary = f"已选择候选 {cp.candidate_id} 供人工复核，未保存正式项目库。"
                        else:
                            item.summary = f"已确认查看候选 {cp.candidate_id}，未保存正式项目库。"
                ledger.checkpoint = None
                return self._finish(db,ledger,ctx,items,[],[],None,False,body)
            if body.choice == "confirm_parameters":
                meta = self._confirm(meta,ledger,body,saved)
            resume = Resume(expected_version=meta.parameter_version,checkpoint_id=cp.checkpoint_id,choice=body.choice,
                            candidate_id=body.candidate_id,excluded_treatments=body.excluded_treatments,
                            priority=body.priority,investment_yuan=body.investment_yuan,
                            hold_spending_of=body.hold_spending_of)
            items = [d for d in ledger.deliverables if d.kind not in ("planning_loop","constraint_delta")]
            done = [d.kind for d in items if d.delivery_status=="delivered"]
            try:
                item,steps,warnings,rec = self._plan(ledger,ctx,meta,"",{},done,resume=resume)
            except ERRORS as exc:
                if body.choice != "confirm_parameters":
                    raise
                # A human parameter save remains effective if subsequent inference fails.
                ledger.checkpoint = ledger.mission = ledger.base_candidate_id = None
                item,steps,warnings,rec = _exception("planning_loop",exc),[],[],None
            if body.choice == "confirm_parameters":
                steps.insert(0, "reconcile_parameters" if saved else "save_parameters")
            return self._finish(db,ledger,ctx,[*items,item],steps,warnings,rec,False,body)

