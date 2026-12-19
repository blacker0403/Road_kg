"""V5.3 capability gate plus typed local extensions. No changes to the sealed registry."""
from time import perf_counter
from typing import Literal
from unicodedata import normalize

import duckdb
from pydantic import Field, ValidationError

from ..agentic_v5_3 import CAPABILITIES as PLANNING
from ..agentic_v5_3.loop import PURPOSES
from ..capability_gate import CapabilityGate, CapabilityViolationError
from ..model_bundle import CUTOFF
from ..planning_inputs import FACTS, PREDICT, SMAA, SEARCH
from ..registry import ToolRegistryV5, parameter_model
from ..tools_prediction import ForecastUnavailable
from ..workspace_manager import records, select_rows
from .context_builder import encode
from .preflight import skills
from .privacy import matches, project_aliases, route_dictionary
from .protocol import DENIED_ARGUMENTS, ProtocolError, validation_detail
from .schemas import Closed, ToolErrorDetail
from .sql_artifact import MOUNTED_COLUMNS, MissingColumn, TableQuery, check_columns, query_project_table, standard_query
from .tracing import digest
from .verifier import observation_years, verify_assertions

TABLE, FIND = "query_project_table", "search_tools_and_skills"
CORE = {TABLE, FIND, FACTS, SEARCH, PREDICT, SMAA}
REQUIRES_MISSION = {"solve_sectional_portfolio", "preview_maintenance_library", "adapt_maintenance_program"}
PURPOSE = PURPOSES | {
    "load_skill":"需要规划步骤时加载目录中选定的一张技能卡",
    TABLE:"按原始随件或标准单元聚合全表，直接交付产物", FIND:"按任务发现低频工具与技能",
    FACTS:"查询实测事实，按区域、方向评价或核查资料完整性", SEARCH:"检索本地规范、工法和原文锚点",
    PREDICT:"预测路面性能并说明时间截断", SMAA:"按多准则可接受性进行候选排序",
    "run_deontic_screening":"核验已审核的工法适用规则", "optimize_combinatorial_voi":"比较补测组合的信息价值",
    "query_archived_forecast":"读取已封存预测包络", "analyze_treatment_lcca":"比较全寿命周期费用",
    "solve_sectional_portfolio":"按预算求解连续施工组合", "inspect_engineering_ledger":"查看已登记方案台账",
    "review_forecast_models":"核对同样本的模型回看误差", "investigate_treatment_gap":"复核单元工法与证据缺口",
    "adapt_maintenance_program":"对照原方案及调整条件", "compare_portfolio_plans":"比较两版已登记的组合方案", "preview_maintenance_library":"生成地区项目库试排预览",
}
BOUNDARY = {FACTS:"路况评价与准备度检查分开调用", TABLE:"不接受 SQL 或路径，记录长度和空间并集分列",
            PREDICT:"情景和实测分列，单个与列表范围互斥", SMAA:"不把现状初筛称为 SMAA 抽样",
            FIND:"只发现，不执行", SEARCH:"仅限已核验原文，不发送整表或规范全文"}


# Valid synthetic arguments only. Identifiers must still resolve in the active task.
EXAMPLES = {
    TABLE: {"source_view": "normalized_units", "as_of_year": 2030, "group_by": ["route_id"],
            "metrics": [{"op": "count_rows", "alias": "record_count"}]},
    FIND: {"topic": "lookup"}, "load_skill": {"skill_id": "data_triage"},
    FACTS: {"as_of_year": 2030, "readiness": True}, SEARCH: {"query": "路面状况评价"},
    PREDICT: {"as_of_year": 2030}, SMAA: {"top_k": 5},
    "query_normative_evidence": {"query": "路面状况评价"},
    "compare_portfolio_plans": {"plan_a": "A", "plan_b": "B"},
    "compare_candidate_plans": {"candidate_ids": ["C1", "C2"]},
    "compute_gap_lower_bound": {"candidate_id": "C1"},
    "investigate_treatment_gap": {"segment_id": "单元_1", "evaluation_year": 2030},
    "optimize_program_exchange": {"base_candidate_id": "C1"},
    "run_sensitivity_probe": {"candidate_id": "C1", "treatment_id": "T1"},
    "solve_constrained_variant": {"base_candidate_id": "C1"},
    "solve_sectional_portfolio": {"budget_yuan": 100000},
    "trace_unit_samples": {"candidate_id": "C1", "focus": "survey_gap"},
}


class Discovery(Closed):
    topic: Literal["planning","workflow","skills","lookup","delta"]
    query: str = Field(default="",max_length=100)


class LoadSkill(Closed):
    skill_id: str = Field(pattern="^[a-z_]{1,60}$")


def _inline(schema):
    definitions = schema.get("$defs",{})
    def expand(node):
        if isinstance(node,list):
            return [expand(v) for v in node]
        if not isinstance(node,dict):
            return node
        if "$ref" in node:
            return expand(definitions[node["$ref"].split("/")[-1]])
        return {k:expand(v) for k,v in node.items() if k not in ("title","$defs","default")}
    return expand(schema)


def _definition(name, model, *, pinned=()):
    schema = _inline(model.model_json_schema())
    properties = schema["properties"]
    def open_map(node):
        if isinstance(node,list):
            return any(open_map(v) for v in node)
        return isinstance(node,dict) and (node.get("type") == "object" and node.get("additionalProperties") is not False
                                          or any(open_map(v) for v in node.values()))
    # Free-form V5.3 override maps remain available to local typed callers only.
    for key in set(pinned) | {k for k,v in properties.items() if open_map(v)}:
        properties.pop(key,None)
    schema["required"] = [k for k in schema.get("required", []) if k in properties]
    if name == SMAA:
        properties["as_of_year"] = {"type":"integer","minimum":1900,"maximum":2099}
        for key in ("region","direction_code"):
            properties[key] = {"type":"string","minLength":1}
    planning = name in PLANNING or name == "load_skill"
    boundary = BOUNDARY.get(name, "须有已授权规划任务和前置证据" if planning or name in REQUIRES_MISSION
                            else "仅做研究预览，禁止签发或替换原件")
    duration = "随求解规模变化" if planning or name in (SMAA, PREDICT) else "随本地资料量变化"
    if name in {FIND, "load_skill"}:
        duration = "本地目录读取"
    returns = {TABLE: "artifact_id、aggregates 和交付状态，明细在本地",
               FIND: "tools 定义和 skills 目录",
               "load_skill": "skill 流程和 discovered_tools 定义"}.get(
                   name, "receipt_id、tool 和 facts" if planning else "交付状态、aggregates 和可用引用")
    form = "封闭 JSON 对象，编号须来自当前任务，金额按元" if properties else "空对象，项目和参数由执行器绑定"
    description = (f"时机为{PURPOSE[name]}。边界为{boundary}。参数采用{form}。"
                   f"返回{returns}。耗时{duration}。合成示例 {encode(EXAMPLES.get(name, {}))}")
    return {"type":"function","function":{"name":name,"description":description,"parameters":schema,"strict":True}}


def resolve_scope(text, manager, meta, *, aliases=None):
    """Only match the registered dictionary. Unresolved explicit filters require clarification."""
    raw_routes = meta.history_coverage.get("raw_attached",{}).get("route_ids",())
    terms = {r:r for r in (*meta.route_ids,*raw_routes)}
    routes, columns = route_dictionary(manager,meta)
    aliases = aliases if aliases is not None else project_aliases(manager,meta,text)
    candidates = {}
    for rid, code, name in routes:
        for term in (code,name):
            if term:
                candidates.setdefault(term,set()).add(rid)
    for key, value in terms.items():
        candidates.setdefault(key,set()).add(value)
    hits = set()
    remainder = text
    for key in sorted(candidates, key=len, reverse=True):
        if matches(remainder,key):
            hits.update(candidates[key])
            remainder = remainder.replace(key," ")
    filters = {"route_id":next(iter(hits))} if len(hits) == 1 else {}
    units = [k for k,v in aliases.items() if v.startswith("单元_") and matches(text,k)]
    if len(units)==1:
        filters["segment_id"] = units[0]
    ambiguous = len(hits)>1 or len(units)>1
    for key, values in columns.items():
        match = [v for v in values if matches(remainder,v)]
        if len(match)==1:
            filters[key] = match[0]
        if len(match)>1 and not any(k in text for k in ("按方向","分别","各方向","每个方向")):
            ambiguous = True
    group = any(w in text for w in ("每条","按路线","各路线","逐条","分路线","按方向","各方向","逐线","分组"))
    explicit = any(w in text for w in ("仅查","只查","限定路线","指定路线","筛选路线","路线编号为"))
    if not hits and any(w in text for w in ("限定路线","指定路线","筛选路线","路线编号为")):
        ambiguous = True
    mode = "ambiguous" if ambiguous or explicit and not filters else "filter" if filters else "group_by" if group else "all"
    return dict(scope_mode=mode, filters=filters)


def _problem(stage, path, hint, *, code="", columns=(), retry=False, next_step="请核对字段后重试"):
    return ToolErrorDetail(stage=stage, field_path=path, expected_hint=hint, retryable=retry, code=code,
                           available_columns=list(columns), next_step=next_step)


def _scope_columns(meta, params):
    available = MOUNTED_COLUMNS if meta.data_source=="read_only_mount" else meta.columns
    for k,col in (("region","region_name"),("direction_code","direction_code")):
        if params.get(k) and col not in available:
            raise ProtocolError(_problem("binding", k, f"项目缺少 {col}，可按已列出的字段查询",
                                         columns=available, code="missing_column", retry=True))


def _column_error(exc):
    return _problem("binding",exc.field_path,f"缺少 {exc.name}，请改用可用列或补齐原表",
                    columns=exc.columns,code="missing_column",retry=True)


def _short_history(manager, meta, params):
    origin = params["as_of_year"]
    frame = manager.units(meta.project_id, history=True, filters=[("as_of_year","=",origin)])
    routes = [params["route_id"]] if params.get("route_id") else params.get("route_ids")
    segments = [params["segment_id"]] if params.get("segment_id") else params.get("segment_ids")
    frame = select_rows(frame,routes,segments)
    for k,col in (("region","region_name"),("direction_code","direction_code")):
        if params.get(k):
            frame = frame[frame[col].eq(params[k])]
    frame = frame[frame.pci_standard_t.notna()].sort_values(["pci_standard_t","segment_id"],kind="stable")
    if frame.empty:
        raise ProtocolError(_problem("tool_exec","as_of_year","该范围在起报年没有实测 PCI",code="missing_data"))
    cols = ["segment_id","route_id","as_of_year","pci_standard_t","source_locator"]
    ranking = records(frame[[k for k in cols if k in frame]].head(params.get("limit",params.get("top_k",50))))
    for rank,item in enumerate(ranking,1):
        item["condition_rank"] = rank
    return dict(delivery_level="L1_current_condition_only",forecast_status="unavailable_insufficient_history",
                as_of_year=origin,unit_count=len(frame),rankings=ranking,samples=0,knowledge_kind="observed_screening",
                ranking_method="current_pci_ascending",history_years=[y for y in meta.years if y <= origin],
                limitation="仅按起报年实测 PCI 由低到高初筛，未作预测或 SMAA-2 抽样。")


def inner_failure(data):
    """Inspect operation envelopes, without interpreting missing values in individual observations."""
    if isinstance(data,dict):
        for field in ("status","op_status","solver_status","verify_status"):
            status = data.get(field)
            if status in ("missing_data","timeout","need_info","failed","error","solver_failed","missing_inputs",
                          "blocked_missing_data","timed_out","cancelled"):
                return status
        if data.get("ok") is False:
            return "inner_failure"
        for key in ("result","response","operation","payload","results","data"):
            if key in data and (code := inner_failure(data[key])):
                return code
    if isinstance(data,list):
        for item in data:
            if code := inner_failure(item):
                return code
    return None


def _require_success(data, path):
    if code := inner_failure(data):
        hints = {"timeout":"计算超时，请缩小范围","timed_out":"计算超时，请缩小范围",
                 "missing_data":"当前范围缺少观测","need_info":"请补充必要信息",
                 "solver_failed":"求解失败，请核对可行域和约束","missing_inputs":"请补齐工具必需的输入"}
        raise ProtocolError(_problem("tool_exec",path,hints.get(code,"工具未完成，请检查前置回执"),code=code))


def public_binding(details):
    """Echo resolved scalars and changed field names. Filters and text stay in the local receipt."""
    values = details.get("effective_params", {})
    visible = {k: v for k, v in values.items() if type(v) in (int, float, bool) and k in {
        "as_of_year", "evaluation_year", "limit", "horizon_years", "readiness", "assessment",
        "top_k", "library_years", "investment_yuan", "budget_yuan", "sample_count", "voi_budget_yuan"}}
    for k in ("source_view", "decay_model", "candidate_id", "base_candidate_id"):
        v = values.get(k)
        if isinstance(v, str) and (v in {"raw_attached_rows", "normalized_units", "markov", "modified_s",
                                        "exponential", "piecewise"} or
                                   v.startswith("C") and v[1:].isascii() and v[1:].isdigit()):
            visible[k] = v
    return dict(effective_params=visible, normalized_fields=details.get("normalized_fields", []),
                withheld_fields=sorted(values.keys() - visible.keys()))


def binding_echo(receipt, proposed):
    """Local UI metadata only. Do not pass unmasked scoped arguments to the model."""
    actual = {k:v for k,v in receipt.params.items() if k not in DENIED_ARGUMENTS and v is not None}
    fields = sorted(k for k in actual.keys() | proposed.keys() if actual.get(k)!=proposed.get(k))
    return dict(effective_params=actual, normalized_fields=fields)


class PlanningRegistry(ToolRegistryV5):
    """Keep the V5.3 ToolReceipt interface for the mission engine, including on human branches."""
    def __init__(self, projects_root, recorder):
        super().__init__(projects_root,task="agentic_v5_3")
        self.recorder = recorder

    def execute(self, tool_name, params):
        start = perf_counter()
        try:
            receipt = super().execute(tool_name,params)
            _require_success(receipt.result,tool_name+".result.status")
            self.recorder.record("tool_exec", outcome="ok", operation_sha256=digest(tool_name),
                                 e2e_ms=(perf_counter()-start)*1000)
            return receipt
        except ProtocolError as exc:
            detail = exc.detail
        except ValidationError as exc:
            detail = validation_detail(exc,"binding")
        except CapabilityViolationError:
            detail = _problem("permission","arguments","规划操作超出本次授权")
        except (ValueError, TypeError, KeyError, IndexError, RuntimeError, OSError, duckdb.Error) as exc:
            detail = _problem("tool_exec",tool_name,PURPOSE[tool_name]+"失败，请核对当前方案和前置回执",
                              code="timeout" if isinstance(exc,TimeoutError) else type(exc).__name__)
        stage = {"permission":"permission_gate","binding":"param_bind"}.get(detail.stage,"tool_exec")
        self.recorder.record(stage, outcome="failed", failure_substage=stage, failing_field_paths=[detail.field_path],
                             operation_sha256=digest(tool_name), e2e_ms=(perf_counter()-start)*1000)
        raise ProtocolError(detail) from None


def _receipt_data(receipt):
    """Keep evidence type and scenario status independent. Never correct away an upstream conflict."""
    data = dict(receipt.result)
    name = receipt.tool_name
    scenario = receipt.is_counterfactual
    if (data.get("is_counterfactual",scenario) is not scenario or
            receipt.execution_mode=="counterfactual" and not scenario):
        raise ProtocolError(_problem("verification","is_counterfactual","回执与结果的情景属性不一致"))
    data.update(summary=receipt.summary,evidence_refs=receipt.evidence_refs,unit_and_scope=receipt.unit_and_scope,
                execution_mode=receipt.execution_mode,is_counterfactual=scenario)
    if name in (PREDICT,"query_archived_forecast"):
        kind = "observed_summary" if data.get("knowledge_kind")=="observed_summary" else "model_prediction"
    elif name=="analyze_treatment_lcca":
        kind = "reference_price"
    else:
        kind = None
    if kind:
        if data.get("knowledge_kind",kind)!=kind or kind=="observed_summary" and data.get("forecasts"):
            raise ProtocolError(_problem("verification","knowledge_kind","事实类型与本次计算不一致"))
        data["knowledge_kind"] = kind
    if scenario or kind:
        data.setdefault("label","counterfactual" if scenario else kind)
        data.setdefault("adoptable",False)
    return data


class ToolAdapter:
    def __init__(self, manager, artifacts, recorder=None):
        self.manager, self.artifacts, self.recorder = manager, artifacts, recorder
        self.registry = ToolRegistryV5(manager.projects_root)
        self.gate = CapabilityGate(manager.projects_root)
        self.names = set(self.registry.tools) | {TABLE, FIND}
        self.skills = skills()

    def model(self,name):
        if name in (TABLE,FIND,"load_skill"):
            return {TABLE:TableQuery,FIND:Discovery,"load_skill":LoadSkill}[name]
        return parameter_model(self.registry.tools[name])

    def definition(self, name):
        pinned = {"route_id","library_years","metric","decay_model","as_of_year","voi_budget_yuan"} if name in PLANNING else ()
        return _definition(name,self.model(name),pinned=pinned)

    def core_tools(self):
        return [self.definition(n) for n in sorted(CORE)]

    def discover(self,topic,query=""):
        request = Discovery(topic=topic,query=query)
        topic, query = request.topic, request.query
        selected = {"planning":set(PLANNING),"workflow":self.names-PLANNING.keys()-{FIND},
                    "skills":set(),"lookup":{TABLE,FACTS},"delta":{"solve_constrained_variant","compare_candidate_plans"}}[topic]
        def relevant(key, desc):
            return not query or query.lower() in (key+" "+desc).lower()
        cards = [dict(skill_id=k,name=v["name"],trigger=v["trigger"],exclude=v["exclude"]) for k,v in sorted(self.skills.items())
                 if (topic == "skills" or topic == "planning" and v["version"] == "5.3"
                     or k == {"lookup":"tabular_lookup","delta":"constraint_delta"}.get(topic))
                 and relevant(k,v["trigger"])]
        return dict(tools=[self.definition(n) for n in sorted(selected) if relevant(n,PURPOSE.get(n,""))],skills=cards)

    def bind(self, name, args, meta, *, planning=False):
        if not isinstance(args,dict):
            raise ProtocolError(_problem("binding","arguments","参数须为键值对象",retry=True))
        if (name not in self.names or name in REQUIRES_MISSION or name in PLANNING and not planning or
                set(args) & DENIED_ARGUMENTS):
            raise ProtocolError(_problem("permission","arguments","工具或工作区超出当前授权",next_step="使用当前任务开放的只读操作"))
        current = self.manager.get_project(meta.project_id)
        if (current.data_version,current.parameter_version) != (meta.data_version,meta.parameter_version):
            raise ProtocolError(_problem("version_conflict","parameter_version","请先重新读取项目版本"))
        if name in (TABLE,FIND):
            result = self.model(name).model_validate(args)
            if name == TABLE and result.source_view=="normalized_units":
                try:
                    check_columns(result,MOUNTED_COLUMNS if meta.data_source=="read_only_mount" else meta.columns)
                except MissingColumn as exc:
                    raise ProtocolError(_column_error(exc)) from None
            return result.model_dump(exclude_none=True)
        p = dict(args)
        for field in ("route_id","segment_id","region","direction_code"):
            if isinstance(p.get(field),str):
                p[field] = normalize("NFKC",p[field]).strip()
        if name == FACTS and (p.get("region") or p.get("direction_code")) and not p.get("readiness"):
            p["assessment"] = True
        if name == FACTS and p.get("readiness") and p.get("assessment"):
            raise ProtocolError(_problem("binding","assessment","评价与准备度检查须分开执行",retry=True))
        _scope_columns(meta,p)
        origin = p.pop("as_of_year",None) if name == SMAA else None
        spatial = {k:p.pop(k) for k in ("region","direction_code") if name==SMAA and k in p}
        for key,value in spatial.items():
            if not isinstance(value,str) or not value:
                raise ProtocolError(_problem("binding",key,"使用项目内非空的范围名称",retry=True))
        if name == SMAA and origin is not None and (type(origin) is not int or not 1900 <= origin <= 2099):
            raise ProtocolError(_problem("binding","as_of_year","请输入四位检测年",retry=True))
        if name in (PREDICT,FACTS) and not p.get("as_of_year") and meta.years and p.get("as_of_year") is None:
            p["as_of_year"] = max(meta.years)
        bound = self.model(name).model_validate(p).model_dump(exclude_unset=True)
        if name == SMAA and meta.years:
            bound["as_of_year"] = origin or max(meta.years)
            bound.update(spatial)
        try:
            self.gate.validate(name,dict(project_id=meta.project_id,**bound))
        except CapabilityViolationError as exc:
            field = next((k for k in ("route_id","segment_id","as_of_year","budget_yuan") if k in str(exc)), "arguments")
            raise ProtocolError(_problem("permission",field,"所选范围或工具不属于当前项目授权")) from None
        return bound

    def execute(self,name,args,meta,*,session_id="",planning=False):
        start = perf_counter()
        p, changed, detail = {}, [], None
        try:
            p = self.bind(name,args,meta,planning=planning)
            changed = sorted(k for k in p.keys()|args.keys() if k not in p or k not in args or args[k] != p[k])
            if name == TABLE:
                data = query_project_table(self.manager,meta,p,self.artifacts,session_id=session_id)
            elif name == FIND:
                data = self.discover(**p)
            elif name==FACTS and meta.data_source=="read_only_mount" and (p.get("assessment") or p.get("readiness")):
                filters = [dict(field=k,op="eq",value=p[k]) for k in ("route_id","segment_id","direction_code")
                           if p.get(k)]
                q = standard_query(p["as_of_year"],["route_id","direction_code"],filters=filters).model_dump()
                if p.get("readiness"):
                    q["metrics"].extend(dict(op="count_null",field=k,alias=k+"_missing_count")
                                        for k in ("rqi_t","rdi_t","sri_t","pqi_t"))
                data = query_project_table(self.manager,meta,q,self.artifacts,session_id=session_id)
                data.update(knowledge_kind="observed_summary",delivery_level="L1",
                            summary=f"只读路网按路线和方向核对了 {data['record_count']} 条有效标准 PCI 记录。"
                                    "统计仅覆盖标准单元，不能推定原表缺测数或施工条件。")
            else:
                year = p.get("as_of_year")
                if name in (PREDICT,SMAA) and meta.data_source == "project_parquet" and year is not None and (
                        year < CUTOFF and len({y for y in meta.years if y <= year}) < 3):
                    data = _short_history(self.manager,meta,p)
                else:
                    supplied = p.copy()
                    if name == SMAA and year is not None:
                        if year != max(meta.years):
                            raise ProtocolError(_problem("binding","as_of_year","此排序只支持当前年，不能借用后续观测"))
                        supplied.pop("as_of_year")
                        if supplied.get("region") or supplied.get("direction_code"):
                            if meta.data_source!="project_parquet":
                                raise ProtocolError(_problem("binding","region","挂载路网只接受已登记路线和单元"))
                            frame = self.manager.units(meta.project_id,filters=[("as_of_year","=",year)])
                            frame = select_rows(frame,p.get("route_ids"),p.get("segment_ids"))
                            for k,col in (("region","region_name"),("direction_code","direction_code")):
                                if k in supplied:
                                    frame = frame[frame[col].eq(supplied.pop(k))]
                            if frame.empty:
                                raise ProtocolError(_problem("tool_exec","segment_ids","筛选范围内没有实测单元",code="missing_data"))
                            supplied["segment_ids"] = sorted(set(frame.segment_id))
                            p["segment_ids"] = supplied["segment_ids"]
                            if "segment_ids" not in changed:
                                changed.append("segment_ids")
                    receipt = self.registry.execute(name,dict(project_id=meta.project_id,**supplied))
                    if receipt.tool_name!=name or receipt.project_id != meta.project_id or (
                            name != SEARCH and receipt.input_data_version != meta.data_version):
                        raise ProtocolError(_problem("version_conflict","data_version","回执项目版本不匹配"))
                    if receipt.applicable_scope.get("parameter_version",meta.parameter_version)!=meta.parameter_version:
                        raise ProtocolError(_problem("version_conflict","parameter_version","回执与当前参数版本不匹配"))
                    # Include default values actually bound by the registry, without disclosing workspace paths.
                    p.update({k:v for k,v in receipt.params.items() if v is not None and k not in DENIED_ARGUMENTS})
                    changed = sorted(k for k in p.keys()|args.keys() if k not in p or k not in args or args[k]!=p[k])
                    data = _receipt_data(receipt)
                    anchors = [(c.get("source_locator") or "",c.get("text")) for c in data.get("cards",())
                               if c.get("anchor_verified")] if name==SEARCH else ()
                    if name==FACTS and year is not None and "available_years" in data:
                        data["available_years"] = [y for y in data["available_years"] if y<=year]
                    observed_years = observation_years(data) if name in (FACTS,PREDICT,SMAA) else ()
                    faults = verify_assertions(facts=[data],anchors=anchors,origin=year,observed_years=observed_years)
                    if faults:
                        raise ProtocolError(_problem("verification",faults[0],"回执的来源、时间或知识类型核验失败",code=faults[0]))
                    _require_success(data,"result.status")
            if self.recorder:
                self.recorder.record("tool_exec", outcome="ok", effective_params_diff_count=len(changed),
                                     operation_sha256=digest(name), e2e_ms=(perf_counter()-start)*1000)
            return dict(ok=True,tool_name=name,result=data,effective_params=p,normalized_fields=changed)
        except ProtocolError as exc:
            detail = exc.detail
        except ValidationError as exc:
            detail = validation_detail(exc,"binding")
        except CapabilityViolationError as exc:
            field = next((k for k in ("route_id","segment_id","as_of_year","budget_yuan") if k in str(exc)), "arguments")
            detail = _problem("permission",field,"所选范围或工具不属于当前项目授权")
        except FileNotFoundError:
            detail = _problem("tool_exec","source_view","没有已校验的原始随件，仍可查询标准单元",code="missing_attachment")
        except MissingColumn as exc:
            detail = _column_error(exc)
        except ForecastUnavailable:
            if meta.data_source == "project_parquet" and p["as_of_year"] < CUTOFF:
                try:
                    data = _short_history(self.manager,meta,p)
                    return dict(ok=True,tool_name=name,result=data,effective_params=p,normalized_fields=changed)
                except ProtocolError as exc:
                    detail = exc.detail
            else:
                detail = _problem("tool_exec","as_of_year","当前版本没有可用的校准预测")
        except (ValueError, TypeError, KeyError, IndexError, RuntimeError, OSError, duckdb.Error) as exc:
            if "SHA" in str(exc):
                detail = _problem("artifact_verify","source_view","文件摘要与原登记不符",code="sha_mismatch")
            elif name==TABLE and str(exc).startswith(("group_coverage","row_reconciliation","metric_reconciliation",
                                                     "future_leakage","pci_observation_status")):
                detail = _problem("verification","metrics","聚合与独立原行核算不一致",code=str(exc).split(":")[0])
            elif "缺少" in str(exc) and name == TABLE:
                detail = _problem("binding","group_by","筛选、分组或指标列不存在",columns=meta.columns,retry=True)
            else:
                detail = _problem("tool_exec",name,f"{PURPOSE.get(name,name)}未完成，请检查该操作的输入范围和前置回执",
                                  code=type(exc).__name__)
        if self.recorder:
            stage = {"binding":"param_bind","permission":"permission_gate","artifact_verify":"artifact_verify"}.get(detail.stage,"tool_exec")
            self.recorder.record(stage, outcome="failed", failure_substage=stage, failing_field_paths=[detail.field_path],
                                 operation_sha256=digest(name), e2e_ms=(perf_counter()-start)*1000)
        return dict(ok=False,tool_name=name,error=detail.model_dump(),effective_params=p,normalized_fields=changed)

