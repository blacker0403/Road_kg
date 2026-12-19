"""One native action at a time, executed inside the sealed V5.3 mission and receipt verifier."""
from types import SimpleNamespace

from ..agentic_v5_3 import CAPABILITIES, MAX_STEPS, loop
from ..agentic_v5_3.candidate_store import CandidateStore
from ..agentic_v5_3.schemas import AgentStepDecision, HitlCheckpoint
from ..agentic_v5_3.verifier import WARNING
from ..decision_loop_v1.goal import Goal
from ..engineering_state import ToolCall
from ..llm_client_v5 import _planning_observation
from ..planning_inputs import LIBRARY_STRATEGIES, MONEY, YEARS, library_parameters, requested_model
from ..state_v5 import TurnV5
from .protocol import failure
from .schemas import HitlHandoffCard, LegacyAction, PlanningStep
from .task_ledger import remember_mission, restore_mission
from .tool_adapter import LoadSkill, binding_echo, public_binding

READ = "read_project_parameters"
MODEL = "benchmark_decay_models"
BASE = "generate_baseline_program"
EXCHANGE = "optimize_program_exchange"
VARIANT = "solve_constrained_variant"
COMPARE = "compare_candidate_plans"
GAP = "compute_gap_lower_bound"
PROBE = "run_sensitivity_probe"
TRACE = "trace_unit_samples"
DEPS = {MODEL:{READ}, BASE:{MODEL}, EXCHANGE:{BASE}, GAP:{BASE}, COMPARE:{BASE}, VARIANT:{BASE},
        PROBE:{GAP}, TRACE:{GAP}}
CONTROL = {"submit_recommendation", "request_human_checkpoint"}
BRANCH_FIELDS = ("excluded_treatments", "hold_spending_of", "investment_yuan", "priority")


def goal_for(meta, text, scope):
    if meta.data_source != "project_parquet":
        raise ValueError("自主规划需要已导入的地区项目")
    if set(scope["filters"]) - {"route_id"}:
        raise ValueError("规划仅支持完整路线，需确认规划范围")
    policy = meta.parameters.planning
    metrics = [name for name in ("PQI", "MQI") if name in text.upper()]
    strategies = [key for key, label in LIBRARY_STRATEGIES.items() if label in text]
    years = {{"一":1,"1":1,"五":5,"5":5}.get(v) for v in YEARS.findall(text)}
    if len(years)>1 or None in years:
        raise failure("binding","library_years","请明确一次年度或五年试排")
    horizon = next(iter(years),1 if any(s in text for s in ("本年度","单年","年度自主","年度规划")) else 5)
    if len(metrics) > 1 or len(strategies) > 1:
        raise failure("binding", "metric" if len(metrics) > 1 else "strategy", "请为本次试排选择一个目标")
    investment = None
    if MONEY.search(text):
        try:
            investment = library_parameters(text).get("investment_yuan")
        except ValueError:
            raise failure("binding","investment_yuan","一次只指定一项试排总额，逐年约束另行确认") from None
        if investment is None:
            raise failure("binding","investment_yuan","请区分养护试排预算和补测经费")
    return Goal(route_id=scope["filters"].get("route_id"), library_years=horizon, investment_yuan=investment,
                strategy=next(iter(strategies), policy.strategy), metric=next(iter(metrics), policy.metric),
                decay_model=requested_model(text))


def explicit_goal_fields(goal, text):
    """Distinguish user choices from project defaults, including choices equal to a default."""
    fields = {}
    if goal.route_id:
        fields["route_id"] = goal.route_id
    if YEARS.search(text) or any(s in text for s in ("本年度","年度自主","单年","年度规划")):
        fields["library_years"] = goal.library_years
    if goal.investment_yuan is not None:
        fields["investment_yuan"] = goal.investment_yuan
    if goal.metric in text.upper():
        fields["metric"] = goal.metric
    if goal.decay_model:
        fields["decay_model"] = goal.decay_model
    if LIBRARY_STRATEGIES[goal.strategy] in text:
        fields["strategy"] = goal.strategy
    return fields


def handoff(cp, mission, delivered, turn):
    choices = list(cp.choices)
    if cp.hitl_id == "HITL-1":
        choices = ["confirm_parameters"]
    limited = turn.stop_reason == "max_steps"
    reason = "达到本轮决策步数上限" if limited else ("缺少" + "、".join(cp.missing) if cp.missing else None)
    candidates = [c.candidate_id for c in turn.candidate_summaries]
    result = "已有候选 " + "、".join(candidates) if candidates else "已读取项目参数，尚未生成候选"
    if turn.recommendation:
        result += f"，本轮建议 {turn.recommendation.recommended_candidate_id}"
    return HitlHandoffCard(checkpoint_id=cp.checkpoint_id, hitl_id=cp.hitl_id,
            completed_steps=[r.tool_name for r in turn.receipts], current_result=result,
            failure_reason=reason, pending_decision=cp.prompt,
            expected_version=cp.parameter_version, mandate=mission.goal.describe(), completed=delivered,
            missing=cp.missing, choices=choices, candidate_id=cp.candidate_id,
            consequence="继续将从已保存的任务和候选恢复。" if limited else {"HITL-1":"确认时保存本次明确填写的项目参数，复读版本后开始试排。",
                         "HITL-2":"按所选分支另算候选，保留已有方案和每项证据。",
                         "HITL-3":"仅确认研究建议或查看预览，项目库另存须单独操作。"}[cp.hitl_id])


def _action(name, **kwargs):
    return AgentStepDecision(action="call_tools",tool_calls=[ToolCall(tool=name,params=kwargs)])


class PlanningDriver:
    """The skill is context discovery. The eight V5.3 decisions include the local version read."""
    def __init__(self, runtime, context, meta, *, local_only=False):
        self.runtime, self.ctx, self.meta = runtime, context, meta
        self.client = runtime.client
        self.local = local_only or self.client.mode == "offline"
        self.pending = None
        self.events = []
        self.observed = 0
        self.required_candidate = None
        self.branch_edits = {}
        self.proposals = {}

    def _check_branch(self, store, candidate_id):
        """An earlier baseline may be compared, but cannot supersede a confirmed restriction."""
        if not self.required_candidate:
            return
        bound = store.get(self.required_candidate).card
        selected = store.get(candidate_id).card
        for field in BRANCH_FIELDS:
            if getattr(bound,field) != getattr(selected,field):
                raise failure("permission",field,"推荐或继续求解必须保留最近确认的试算约束")

    def _request(self, model, turn, **kwargs):
        return self.client.request(self.ctx,model,purpose="decide_v5_3_step",session_id=turn.session_id,
                                   turn_idx=turn.turn_idx,**kwargs)

    def _flush(self,turn,mission,branch):
        receipts = turn.receipts[self.observed:]
        observations = [_planning_observation(r) | public_binding(binding_echo(r, self.proposals.get(i, {})))
                        for i, r in enumerate(receipts, start=self.observed)]
        self.observed = len(turn.receipts)
        status = {"remaining":MAX_STEPS-len(turn.thinking_trace), "confirmed":mission.confirmed,
                  "constraints":{"horizon":mission.goal.library_years,"metric":mission.goal.metric,
                                 "strategy":mission.goal.strategy}, "branch":branch}
        if self.pending:
            if len(receipts) != 1 or receipts[0].tool_name != self.pending.name:
                raise failure("dependency")
            self.ctx.tool(self.pending.id, observations[0],status=status)
            self.pending = None
        elif receipts and not self.local:
            # Mandatory local reads and explicit HITL events have no model tool_call_id.
            self.ctx.carrier(observations=observations, **status)
        self.events.extend(r.tool_name for r in receipts)
        if self.ctx.last_prompt_tokens:
            self.ctx.compact(self.ctx.last_prompt_tokens)

    def _discover(self,mission,turn):
        available = self.runtime.adapter.discover("planning")
        if self.local:
            key = "data_triage"
        else:
            self.ctx.carrier(available_skills=available["skills"],next_action="load_skill")
            def bind(call):
                key = LoadSkill.model_validate(call.arguments).skill_id
                if key not in {s["skill_id"] for s in available["skills"]}:
                    raise failure("binding","skill_id","从已公布的规划技能中选择一项")
            proposal = self._request(LegacyAction if self.client.mode == "legacy_json" else PlanningStep,turn,
                    tools=[self.runtime.adapter.definition("load_skill")],tool_choice="required",bind=bind)
            call = proposal.calls[0]
            key = LoadSkill.model_validate(call.arguments).skill_id
            self.ctx.tool(call.id,dict(skill=self.runtime.adapter.skills[key],discovered_tools=available["tools"]),
                          status={"remaining":MAX_STEPS-len(turn.thinking_trace),
                                  "available_tools": [t["function"]["name"] for t in available["tools"]]})
        mission.active_skills.append(key)
        self.events.append("load_skill")

    @staticmethod
    def _offline(turn,store,branch):
        seen = {r.tool_name for r in turn.receipts}
        cards = store.summaries()
        if not cards:
            return _action(MODEL if MODEL not in seen else BASE)
        if branch and COMPARE not in seen:
            return _action(COMPARE,**({"candidate_ids":list(store.entries)} if len(cards)>1
                                     else {"candidate_id":cards[0].candidate_id}))
        if not branch and len(cards)==1 and cards[0].selected_available:
            return _action(EXCHANGE,base_candidate_id=cards[0].candidate_id)
        primary = loop._primary(store)
        cid = primary.candidate_id
        if GAP not in seen:
            return _action(GAP,candidate_id=cid,include_budget_counterfactual=primary.strategy=="quality")
        if PROBE not in seen and primary.probe_treatments and len(turn.thinking_trace)<MAX_STEPS-1:
            return _action(PROBE,candidate_id=cid,treatment_id=primary.probe_treatments[0])
        if TRACE not in seen and len(turn.thinking_trace)<MAX_STEPS-1:
            last = cards[-1]
            return _action(TRACE,candidate_id=last.candidate_id,
                           focus="changed_unit" if last.base_candidate_id else "survey_gap")
        if not branch and "暂停确认分支" in turn.message:
            return AgentStepDecision(action="request_human_checkpoint",checkpoint_kind="mid_course_branch")
        return AgentStepDecision(action="submit_recommendation",recommended_candidate_id=cid)

    def decide_v5_3_step(self, mission, turn, registry, candidates, *, human_branch=None):
        store = CandidateStore.current(self.meta)
        self._flush(turn,mission,human_branch)
        if human_branch and human_branch["choice"] not in ("confirm_parameters","continue") and not self.branch_edits:
            # V5.3 has just executed the human-requested variant, resolving any implicit
            # sensitivity exclusion or spending cap to concrete, version-bound values.
            manual = next(r for r in turn.receipts if r.tool_name == VARIANT)
            self.required_candidate = manual.result["candidate_id"]
            card = store.get(self.required_candidate).card
            self.branch_edits = {k:getattr(card,k) for k in BRANCH_FIELDS if k in human_branch}
        if not mission.active_skills:
            self._discover(mission,turn)
        elif not self.local:
            for key in mission.active_skills:
                self.ctx.ensure_skill(self.runtime.adapter.skills[key])
        if self.local:
            branch = None if (human_branch or {}).get("choice")=="confirm_parameters" else human_branch
            decision = self._offline(turn,store,branch)
            if decision.tool_calls:
                self.proposals[len(turn.receipts)] = decision.tool_calls[0].params
            if decision.action == "submit_recommendation":
                self._check_branch(store,decision.recommended_candidate_id)
            return decision
        seen = {r.tool_name for r in turn.receipts}
        if len(store):
            seen.update({MODEL,BASE})
        def bind(call):
            if call.name in CONTROL:
                # Validate before recording an assistant call that would need a result.
                PlanningStep(action=call.name, **call.arguments)
                return
            args = call.arguments
            keys = [args.get(k) for k in ("candidate_id","base_candidate_id","hold_spending_of")]
            ids = args.get("candidate_ids",[])
            if not isinstance(ids, list) or any(not isinstance(cid, str) or cid not in store.entries
                                                for cid in [*keys, *ids] if cid is not None):
                raise failure("binding","candidate_id","仅引用本任务已有候选")
            if call.name in {EXCHANGE,VARIANT,GAP,PROBE,TRACE,COMPARE} and not len(store):
                raise failure("dependency","candidate_id")
            if call.name == VARIANT and any(k in args for k in ("investment_yuan","excluded_treatments","priority","hold_spending_of")):
                raise failure("permission","arguments","资金、工法排除和优先级由人指定")
            if call.name in (EXCHANGE,VARIANT) and args.get("base_candidate_id"):
                self._check_branch(store,args["base_candidate_id"])
            if call.name == BASE and len(store):
                raise failure("permission","arguments","已有基准，调整须另开分支")
            if set(args) & {"route_id","library_years","metric","as_of_year","decay_model","voi_budget_yuan"}:
                raise failure("permission","arguments","范围及项目参数已绑定")
            if call.name not in CAPABILITIES:
                raise failure("permission")
            if call.name==PROBE and not any(r.tool_name==GAP and r.result.get("candidate_id")==args.get("candidate_id")
                                            for r in turn.receipts):
                raise failure("dependency","candidate_id","先核对同一候选的缺口")
            proposed = ToolCall(tool=call.name,params=args)
            try:
                loop._bind(proposed,registry,store,self.meta)
            except ValueError as exc:
                from pydantic import ValidationError
                if isinstance(exc,ValidationError):
                    raise
                raise failure("permission","arguments","任务未授权或决定已被本轮候选锁定") from None
        catalog = self.runtime.adapter.discover("planning")["tools"]
        if self.client.mode == "legacy_json":
            # Legacy uses a short JSON envelope. Terminal steps are still separately validated.
            for name in sorted(CONTROL):
                catalog.append(dict(type="function",function=dict(name=name,parameters={
                    "type":"object","properties":{"candidate_id":{"type":"string"}},"additionalProperties":False})))
        result = self._request(LegacyAction if self.client.mode == "legacy_json" else PlanningStep,turn,
                               tools=catalog,bind=bind,dependencies=DEPS,completed=seen)
        if result.calls:
            call = result.calls[0]
            if call.name not in CONTROL:
                self.pending = call
                self.proposals[len(turn.receipts)] = call.arguments
                return _action(call.name,**call.arguments)
            step = PlanningStep(action=call.name,**call.arguments)
            self.ctx.tool(call.id,{"decision":step.action})
        else:
            step = result.payload
        if step.action in ("request_human_checkpoint","ask_user"):
            if not len(store):
                raise failure("dependency","candidate_id","分支确认前需要基准")
            return AgentStepDecision(action="request_human_checkpoint",checkpoint_kind="mid_course_branch")
        if step.candidate_id not in store.entries or not any(
                r.tool_name==GAP and r.result.get("candidate_id")==step.candidate_id for r in turn.receipts):
            raise failure("dependency","candidate_id","推荐前需要同一候选的本轮缺口核查")
        selected = store.get(step.candidate_id).card
        if set(step.reason_receipt_ids)-{r.receipt_id for r in turn.receipts}:
            raise failure("dependency","reason_receipt_ids","只能使用本轮已核验回执")
        self._check_branch(store,step.candidate_id)
        if not human_branch or human_branch["choice"]=="confirm_parameters":
            if selected.probe_treatments and not any(
                    r.tool_name==PROBE and r.result.get("candidate_id")==step.candidate_id for r in turn.receipts):
                raise failure("dependency","candidate_id","候选存在可检验的恢复参数，先做敏感性检验")
            if TRACE not in seen:
                raise failure("dependency","reason_receipt_ids","初次推荐前先回查原始单元证据")
        return AgentStepDecision(action="submit_recommendation",recommended_candidate_id=step.candidate_id,
                                 reason_receipt_ids=step.reason_receipt_ids)

    def run(self, ledger, text, goal, *, expected_version=None, resume=None, completed=()):
        session = self.runtime.new_state(ledger.session_id,self.meta)
        if resume:
            restore_mission(ledger,session)
            if resume.choice == "continue":
                self.required_candidate = ledger.checkpoint.candidate_id
            elif resume.choice != "confirm_parameters":
                self.proposals[1] = resume.variant()
        turn = TurnV5(session_id=ledger.session_id,project_id=self.meta.project_id,turn_idx=ledger.revision+1,
                      message=text,route_kind="agentic_v5_3",review_goal=goal)
        engine = SimpleNamespace(manager=self.runtime.manager,client=self,planning_registry=self.runtime.planning_registry,
                                 candidates=self.runtime.candidates)
        authorized = expected_version == self.meta.parameter_version and (
            self.runtime.manager.project_dir(self.meta.project_id)/"parameters.json").is_file()
        req = SimpleNamespace(meta=self.meta,resume=resume,skip_hitl_if_confirmed=authorized,
                              use_model=True,expected_version=expected_version)
        try:
            loop.run(engine,session,turn,req)
        except Exception:
            if self.pending:
                self.ctx.tool(self.pending.id,{"ok":False,"failures":["tool_exec"]})
                self.pending = None
            raise
        mission = session.v5_3_mission
        if self.pending:
            self._flush(turn,mission,None)
        if not turn.hitl_checkpoint and turn.stop_reason == "max_steps" and not turn.recommendation:
            # The sealed loop has already saved verified previews. Keep the same mission for explicit resume.
            mission.checkpoint = turn.hitl_checkpoint = HitlCheckpoint(
                kind="mid_course_branch", hitl_id="HITL-2", parameter_version=mission.parameter_version,
                prompt="本轮已达到步数上限，是否从已保存的任务继续？", choices=["continue"],
                turn_idx=turn.turn_idx, candidate_id=self.required_candidate)
        if not turn.hitl_checkpoint or turn.recommendation and not turn.verification.ok:
            raise failure("dependency","steps","尚无可交接的状态或推荐依据不足")
        if not self.events:
            self.events.extend(r.tool_name for r in turn.receipts)
        if turn.recommendation:
            self.events.append("submit_recommendation")
        remember_mission(ledger,session)
        ledger.checkpoint = handoff(turn.hitl_checkpoint,mission,list(completed),turn)
        ledger.base_candidate_id = turn.recommendation.recommended_candidate_id if turn.recommendation else None
        warnings = list(turn.recommendation.warnings) if turn.recommendation else [WARNING] if mission.high_sensitivity else []
        return turn, warnings

    def receipt_details(self, turn):
        out = []
        for i,receipt in enumerate(turn.receipts):
            echo = binding_echo(receipt,self.proposals.get(i,{}))
            self.runtime.recorder.record("param_bind",outcome="ok",
                                         effective_params_diff_count=len(echo["normalized_fields"]))
            out.append(dict(receipt_id=receipt.receipt_id,tool=receipt.tool_name,
                            is_counterfactual=receipt.is_counterfactual,adoptable=False,
                            label="counterfactual" if receipt.is_counterfactual else "advisory_only", **echo))
        return out

