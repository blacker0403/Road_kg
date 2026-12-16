"""Offline intent routing and shared, project-bound parameter resolution."""
from functools import lru_cache
from inspect import signature
import re

import duckdb

from pavement_knowledge.decision_v3 import load_catalog

from . import EMPTY, ROAD, mounted_database
from .data_onboarding import L1_KEYS
from .decision_inputs import settings
from .engineering_state import PlanStep, ToolCall
from .tools_prediction import ORIGIN
from .tools_prediction_v3_2 import is_ambiguous_micro_surfacing, resolve_treatment_alias

SEARCH, FACTS = "search_domain_knowledge", "query_engineering_facts"
SCREEN, VOI = "run_deontic_screening", "optimize_combinatorial_voi"
ARCHIVE, PREDICT = "query_archived_forecast", "predict_pavement_performance"
SMAA, LCCA, SOLVE = "compute_smaa_ranking", "analyze_treatment_lcca", "solve_sectional_portfolio"
INSPECT, COMPARE = "inspect_engineering_ledger", "compare_portfolio_plans"
LIBRARY = "preview_maintenance_library"
STAGES = {FACTS: "facts", ARCHIVE: "forecast", PREDICT: "forecast", SMAA: "smaa", LCCA: "lcca"}
HIR = "TRT_HOT_IN_PLACE_RECYCLING"
MONEY = re.compile(r"(?<![\d.])(\d[\d,]*(?:\.\d+)?)\s*(亿元?|万元?|元)")
YEARS = re.compile(r"(?<!\d)([一二两三四五六七八九]|\d{1,2})\s*年")
SCORE = re.compile(r"(PCI|RQI|RDI|PBI|SRI|PSSI|车辙深度)\s*(?:[=:：]|为|调到|降至|改为|到)\s*(\d+(?:\.\d+)?)", re.I)
LIBRARY_STRATEGIES = {"low_carbon": "低碳", "economy": "节约资金", "performance": "改善优先",
                      "net_benefit": "净收益优先", "quality": "优先达标", "service": "交通服务优先"}


def call(name, **params):
    return ToolCall(tool=name, params=params)


def condition_request(text):
    """A measurement query, distinct from a conceptual discussion or forecast."""
    if any(w in text for w in ("计算方法", "怎么计算", "如何计算", "如何导入", "怎么导入", "评价方法", "评价标准")):
        return False
    if any(w in text for w in ("养护需求", "路网现状", "路况评价")):
        return True
    return (any(w in text for w in ("路况", "技术状况", "路面状况", "检测结果", "PCI", "PQI", "MQI", "RQI", "RDI", "PBI", "PWI", "PSSI", "SRI"))
            and any(w in text for w in ("评价", "评估", "怎么样", "如何", "概况", "现状", "均值", "平均", "统计", "分布", "优良率", "优良路率", "优等路率")))


def library_request(text):
    text = text.upper()
    # A plain annual trial creates a versioned plan for subsequent edits and comparisons.
    if "试排" in text and not any(w in text for w in (
            "预览", "五年", "5年", "中期", "多年", "长期", "多目标", "PQI", "MQI", *LIBRARY_STRATEGIES.values()
    )) and not ("规划" in text and not any(w in text for w in ("一年", "1年", "年度"))):
        return False
    planning = any(w in text for w in ("项目库", "养护规划", "规划项目", "需求储备库", "养护计划", "养护项目"))
    medium = any(w in text for w in ("五年", "5年", "中期")) and "养护" in text
    command = any(w in text for w in ("试排", "预览", "生成", "编制", "建立", "制定", "做一", "给出", "多目标优化"))
    return ((planning and command or medium and (command or "规划" in text))
            and not any(w in text for w in ("如何", "怎么", "能否", "能不能", "不要", "不能", "为什么", "为何",
                                            "方法", "原理", "论文", "文献", "介绍", "解释")))


def readiness_request(text):
    """Ask about available observations or portfolio prerequisites, without running a solve."""
    if any(w in text for w in ("如何导入", "怎么导入", "导入模板", "按预算试排")):
        return False
    data = any(w in text for w in ("数据", "资料", "字段", "检测表"))
    check = any(w in text for w in ("齐全", "齐不齐", "完整", "够不够", "是否够", "缺失", "缺哪些", "缺什么",
                                     "还缺", "缺少哪些", "待补", "要补", "需要补", "还需补", "能否建库"))
    portfolio = any(w in text for w in ("项目库", "建库", "入库"))
    return (data and check or portfolio and (check or any(
        w in text for w in ("条件", "检查", "校验", "准备", "能否", "是否", "能不能", "可以", "能生成", "可否"))))


def regional_focus(text, meta, manager):
    """Bind only places and directions present in this project's dictionary."""
    routes, choices = manager.imported_names(meta)
    focus = {}
    text = text.upper()
    tokens = set(re.findall(r"[A-Z0-9_-]+", text))
    for field, key in (("region_name", "region"), ("direction_code", "direction_code")):
        names = [n for n in choices.get(field, ()) if (n.upper() in tokens if n.isascii() else n.upper() in text)]
        if key == "region" and not names:
            # A city name inside a route's end points is not a regional filter.
            places = text
            for _, _, route in routes:
                if route.upper() in places:
                    places = places.replace(route.upper(), " ")
            names = [n for n in choices.get(field, ()) if len(n) >= 3 and n.endswith(("市", "盟"))
                     and n[:-1] in places]
        if key == "direction_code" and not names:
            names = [code if code in choices.get(field, ()) else n for n, code in (("上行", "UP"), ("下行", "DOWN"), ("全幅", "全幅")) if n in text]
        hits = [n for n in names if not any(n != larger and n in larger for larger in names)]
        if len(hits) == 1:
            focus[key] = hits[0]
        elif len(hits) > 1:
            raise ValueError("请分别选择需要分析的政区或方向。")
    return focus


def is_identity_question(message):
    # Only standalone questions about this assistant can bypass planning.
    question = "".join(message.lower().split()).removeprefix("请问").strip("，,。？?!！")
    return question in ("你是谁", "你叫什么名字", "whatareyou", "whatmodelareyou") or bool(re.fullmatch(
        r"你(?:现在|当前)?(?:用的?|使用的?)?(?:是|基于)?(?:什么|哪[个款种])(?:大语言|语言|大)?模型"
        r"|你的(?:底层|对话)?模型是什么", question))


def wants_report(message):
    return any(word in message.upper() for word in ("年度报告", "年度建议报告", "年度养护建议", "年度养护报告",
                                                    "导出报告", "生成报告", "六张台账", "6张台账", "EXPORT REPORT"))


def _leading_unit(receipt):
    if receipt:
        for key in ("rapid_decay", "rankings"):
            if rows := receipt.result.get(key):
                return rows[0]["segment_id"]


@lru_cache(maxsize=1)
def _mounted_aliases(database):
    with duckdb.connect(str(database), read_only=True) as db:
        return db.execute("SELECT route_id, route_code, project_name FROM routes").fetchall()


def _check_routes(text, tokens, meta, aliases, ids):
    known = {r.upper() for r in meta.route_ids} | {code.upper() for _, code, _ in aliases}
    # A route designator is explicit even when its code has no digits. Check each mention,
    # including an unknown one next to a valid route or a previously selected unit.
    explicit = set(re.findall(r"([A-Z0-9][A-Z0-9_./-]*)\s*(?:路线|高速|路(?!面|网|况|段|基))", text))
    explicit.update(re.findall(r"(?:路线(?:编号|编码)?|ROUTE_ID)\s*[为=:：]?\s*([A-Z][A-Z0-9_./-]*)", text))
    explicit.difference_update({"SMAA", "SMAA-2", "LCCA", "MILP", "VOI", "PCI", "PQI", "TOP"})
    codes = {t for t in tokens if re.fullmatch(r"[A-Z][A-Z_.-]*\d+[A-Z0-9_.-]*", t)
             and not re.fullmatch(r"(?:L[123]|SMAA-2|TOP\d+|K\d+|(?:PCI|RQI|RDI|SRI|PBI|PQI)\d+|JTG[\d.-]+)", t)}
    codes.difference_update(known, (s.upper() for s in ids))
    if codes:
        codes.difference_update(_method_aliases(meta))
    unknown = (codes | explicit) - known
    if unknown:
        raise ValueError(f"当前项目找不到路线 {'、'.join(sorted(unknown))}，请核对路线编号。")
    names = known | {name for _, _, name in aliases}
    for word, suffix in re.findall(r"([\u4e00-\u9fff]{2,}?)(高速(?:公路)?|路线|路(?=的|预算|试排|预测|排序|工程事实|$))", text):
        if word.endswith(("全部", "所有", "当前", "本项目", "这条", "该条", "各条", "全网", "选择", "查询", "指定", "切换", "分析")):
            continue
        if not any(word.endswith(name) or (word + suffix).endswith(name) for name in names):
            raise ValueError("当前项目找不到该路线，请核对路线名称或编号。")


def _resolve_stake_segment(text, routes, meta, index):
    if meta.project_id != ROAD or not index:
        return []
    m = re.search(r"K(\d+)\+(\d{1,3})", text)
    if not m:
        return []
    start_m = int(m[1]) * 1000 + int(m[2])
    direction = "UP" if "上行" in text else "DOWN" if "下行" in text else None
    lane_m = re.search(r"(?<![A-Z])([A-F])\s*车道", text)
    lane = lane_m[1] if lane_m else None
    allowed = set(routes) if routes else None
    matches = []
    for sid, route in index.items():
        if allowed and route not in allowed:
            continue
        if direction and f"_{direction}_" not in sid:
            continue
        if lane and f"_{lane}_" not in sid:
            continue
        if f"_{start_m}_" in sid:
            matches.append(sid)
    return matches if len(matches) == 1 else []


PLAN_TOKEN = re.compile(r"(?<![\w-])plan_v[1-9]\d*(?![\w-])", re.I | re.ASCII)


def project_scope(text, meta, manager):
    text = PLAN_TOKEN.sub(" ", text).upper()
    token = re.compile(r"[\w-]+(?:[./][\w-]+)*", re.ASCII)
    index = manager.segment_routes(meta.project_id) if token.search(text) else {}
    if "/" in text:
        # An imported ID can itself contain a slash. Otherwise validate both sides of a list.
        exact = {s.upper() for s in (*meta.route_ids, *index) if "/" in s}
        text = token.sub(lambda m: m[0] if m[0] in exact else m[0].replace("/", "、"), text)
    tokens = set(token.findall(text))
    routes = [r for r in meta.route_ids if r.upper() in tokens or not r.isascii() and r.upper() in text]
    aliases = _mounted_aliases(mounted_database()) if meta.project_id == ROAD else []
    if meta.data_source == "project_parquet" and "route_name" in meta.columns:
        aliases, _ = manager.imported_names(meta)
        named = {r for r, _, name in aliases if len(name) >= 2 and name.upper() in text}
        if named and routes and named.isdisjoint(routes):
            raise ValueError("路线编码和路段名称不一致，请核对。")
        if named and not routes:
            if len(named) > 1:
                raise ValueError("请指定唯一的路线编码。")
            routes = sorted(named)
    if meta.project_id == ROAD and not routes:
        routes = [r for r, code, _ in aliases if code.upper() in tokens]
        named = [r for r, _, name in aliases if name in text]
        if routes and named:
            routes = list(set(routes) & set(named))
            if not routes:
                raise ValueError("路线编码和路段名称不一致，请核对。")
        elif not routes:
            routes = named
        if len(routes) > 1 and len({code for r, code, _ in aliases if r in routes and code in tokens}) < 2:
            raise ValueError("该名称对应多个管理区段，请指定完整路线编号。")
    scope = {}
    if (routes or "全网" in text or "全部路线" in text or "全项目" in text or
            meta.data_source == "project_parquet" and "当前项目" in text):
        scope.update(route_ids=routes, segment_ids=[])
    ids = []
    if tokens:
        ids = [sid for sid in index if sid.upper() in tokens]
        if ids:
            scope.update(segment_ids=ids, route_ids=routes or sorted({index[s] for s in ids}))
        elif re.search(r"(?:单元|SEGMENT_ID)\s*[=:：]?\s*[A-Z_-]+\d+", text):
            raise ValueError("当前项目找不到该单元，请核对单元 ID。")
    if not ids:
        ids = _resolve_stake_segment(text, routes, meta, index)
        if ids:
            scope.update(segment_ids=ids, route_ids=routes or sorted({index[s] for s in ids}))
    _check_routes(text, tokens, meta, aliases, ids)
    if match := re.search(r"(?:截至|基准年|基线年|起报年|AS_OF_YEAR)\s*[为=:：]?\s*((?:19|20)\d\d)", text):
        scope["as_of_year"] = int(match[1])
    elif match := re.search(r"((?:19|20)\d\d)\s*年?\s*(?:为)?(?:基线|基准|起报)", text):
        scope["as_of_year"] = int(match[1])
    elif meta.data_source == "project_parquet" and (condition_request(text) or readiness_request(text)):
        years = set(re.findall(r"(?<![A-Z0-9_+])((?:19|20)\d\d)(?![0-9_+])", text))
        if len(years) == 1 and "预测" not in text:
            scope["as_of_year"] = int(years.pop())
    return scope


@lru_cache(maxsize=1)
def treatment_names():
    catalog = load_catalog()
    labels = {"TRT_CHIP_SEAL": "碎石封层", "TRT_SLURRY_SEAL": "稀浆封层", "TRT_COMPOSITE_SEAL": "复合封层",
              "TRT_CAP_FOG_SEAL": "含砂雾封层", "TRT_FIBER_SEAL": "纤维封层", "TRT_THIN_OVERLAY": "薄层罩面",
              "TRT_SEAL_OVERLAY": "封层罩面", "TRT_OGFC_10": "OGFC-10"}
    return {tid: spec.get("name", labels.get(tid, tid)) for tid, spec in (catalog["treatments"] | catalog["unpriced"]).items()}


RESTRICTION = re.compile(r"(?P<clear>不限工法|取消工法限制)|(?P<restore>解除禁用|恢复使用|取消禁用|不再排除)|"
                         r"(?P<exclude>禁用|禁止|不用|不使用|不再用|不允许|排除|不采用|不考虑|FORBID|EXCLUDE)|"
                         r"(?P<allow>仅限|仅允许|只允许|只用|只考虑|仅采用)")


def _method_aliases(meta):
    _, catalog = settings(meta)
    names = treatment_names()
    aliases = {}
    for tid, spec in (catalog["unpriced"] | catalog["treatments"]).items():
        extra = spec.get("aliases", [])
        extra = [extra] if isinstance(extra, str) else extra
        labels = [tid, spec.get("name", names.get(tid, tid)), *extra]
        if tid == HIR:
            labels.extend(["HIR", "热再生"])
        for label in labels:
            if isinstance(label, str) and label.strip():
                aliases.setdefault(label.strip().upper(), set()).add(tid)
    return aliases


def _restriction_changes(text, state, meta):
    edits = list(RESTRICTION.finditer(text))
    if not edits:
        return {}
    aliases = _method_aliases(meta)
    labels = sorted(aliases, key=len, reverse=True)
    patch, banned = {}, set(state.excluded_treatments)
    for i, edit in enumerate(edits):
        if edit.lastgroup == "clear":
            patch.update(allowed_treatments=None, excluded_treatments=[])
            banned.clear()
            continue
        end = edits[i+1].start() if i+1 < len(edits) else len(text)
        target = re.sub(r"^\s*(?:使用|采用|工法)?[为:：\s]*", "", text[edit.end():end])
        if edit[0] == "仅限" and any(re.match(re.escape(r.upper()) + r"(?=$|[\s，,、。]|路线|高速|预算|试排)", target)
                                    for r in meta.route_ids):
            continue
        named = set()
        while True:
            target = target.lstrip(' “「"')
            label = next((k for k in labels if target.startswith(k)), None)
            if not label or len(aliases[label]) != 1:
                raise ValueError("当前项目无法唯一识别指定工法，请核对工法名称或编号。")
            named.update(aliases[label])
            tail = target[len(label):].lstrip(' ”」"')
            if tail.startswith(("、", "和", "及", "或", "/")):
                target = tail[1:]
                continue
            remainder = tail.lstrip("，, ")
            if remainder and not MONEY.match(remainder) and not remainder.startswith((
                    "。", "；", ";", "后", "再", "并", "预算", "试排", "重排", "工法", "做", "按", "重新", "路面",
                    "的", "？", "?", "改为", "优化", "请", "生成", "求解")):
                if tail.startswith(("，", ",")):
                    target = remainder
                    continue
                raise ValueError("请核对工法名称或编号，多个工法请用顿号分隔。")
            break
        if edit.lastgroup == "exclude":
            banned.update(named)
        else:
            banned.difference_update(named)
            if edit.lastgroup == "allow":
                patch["allowed_treatments"] = sorted(named)
        patch["excluded_treatments"] = sorted(banned)
    return patch


def _changes(text, state, meta):
    patch = _restriction_changes(text, state, meta)
    if "抗滑" in text or "SKID" in text:
        if any(w in text for w in ("倾斜", "优先", "提高", "加大", "TILT", "侧重", "偏向")):
            patch["skid_priority_tilt"] = state.skid_priority_tilt + .2
            patch["safety_budget_cap_ratio"] = max(.5, state.safety_budget_cap_ratio)
        if m := re.search(r"(?:抗滑权重|SKID_PRIORITY_TILT)\D{0,6}(\d+(?:\.\d+)?)", text):
            patch["skid_priority_tilt"] = float(m[1])
    if m := re.search(r"(?:安全预算|安全占比|安全上限|安全预留)\D{0,8}(\d+(?:\.\d+)?)\s*%", text):
        patch["safety_budget_cap_ratio"] = float(m[1])/100
    if m := re.search(r"(?:最小施工长度|最短施工长度|最短段长)\D{0,6}(\d+(?:\.\d+)?)", text):
        patch["min_length_override_m"] = float(m[1])
    for k, labels in (("weight_regime", {"W_uniform": "均匀权重", "W_ordinal": "序权", "W_interval": "区间权重"}),
                      ("cost_basis", {"mid": "中位价", "hi": "上限价", "lo": "下限价"}),
                      ("gap_mode", {"pure_candidates": "纯候选", "allow_gap_bridging": "允许连接"}),
                      ("safety_policy", {"mandatory_preempt": "安全优先", "unconstrained_tradeoff": "自由权衡"})):
        for value, label in labels.items():
            if label in text or (len(value) > 3 and value.upper() in text):
                patch[k] = value
    order = re.findall(r"(?<![A-Z_])(COND|PRED_RISK|TRAFFIC|AGE|EVID)(?![A-Z_])", text)
    if len(order) == 5:
        patch.update(custom_weight_order=[k.lower() for k in order], weight_intervals=None)
    elif "weight_regime" in patch:
        patch.update(custom_weight_order=None, weight_intervals=None)
    return patch


def _budgets(text, current):
    pavement = testing = None
    for m in MONEY.finditer(text):
        value = float(m[1].replace(",", "")) * {"万": 1e4, "亿": 1e8, "元": 1}[m[2][0]]
        prefix = text[:m.start()].rstrip()
        if (re.search(r"(?:VOI|补测|检测包)(?:预算|费|经费)?\s*(?:为|调至|改为|[:：])?\s*$", prefix)
                or text[m.end():].lstrip().startswith(("补测预算", "检测包预算", "VOI预算"))):
            testing = value
        elif prefix.endswith(("增加", "追加", "减少", "削减", "上调", "下调")):
            if current is None:
                raise ValueError("请先给出调整前的路面预算。")
            pavement = current + (value if prefix.endswith(("增加", "追加", "上调")) else -value)
        else:
            pavement = value
    if pavement is None and testing is None and (m := re.search(r"(?:预算|BUDGET)\D{0,5}(\d[\d,]{3,}(?:\.\d+)?)", text)):
        pavement = float(m[1].replace(",", ""))
    return pavement, testing


def requested_model(text):
    compact = "".join(text.upper().split())
    for key, names in {"markov":("马尔可夫","MARKOV"), "modified_s":("修正S","MODIFIED_S"),
                       "exponential":("负指数","EXPONENTIAL"), "piecewise":("分阶段折线","分段折线","PIECEWISE")}.items():
        if any(name in compact for name in names):
            return key


def library_parameters(text):
    """Only one explicit preview budget. A chat request cannot rewrite annual limits or settings."""
    text = text.upper()
    def has(*words):
        return any(w in text for w in words)
    years = 5 if has("五年", "5年", "中期", "长期", "多年") or has("规划") and not has("一年", "1年", "年度") else 1
    if any(y not in ("一", "1", "五", "5") for y in YEARS.findall(text)):
        raise ValueError("请选择年度或五年项目库。")
    params = {"library_years": years}
    if model := requested_model(text):
        params["decay_model"] = model
    for key, word in LIBRARY_STRATEGIES.items():
        if word in text:
            params["strategy"] = key
            break
    if has("PQI", "MQI"):
        params["metric"] = "MQI" if has("MQI") else "PQI"
    if has("PQI") and has("MQI") or re.search(r"\d\s*(?:%|％|分|吨)", text):
        raise ValueError("请在项目参数中核对分界、目标占比和排放上限，每次选择一个优化指标。")
    if amounts := MONEY.findall(text):
        if (len(amounts) != 1 or years == 5 and has("逐年", "每年", "分年", "年度上限", "年度预算")
                or has("单价", "每平", "补测", "追加", "减少", "上调", "下调", "增加", "削减")):
            raise ValueError("一次预览只接受一个总预算。逐年额度和工法单价请在项目参数中设置。")
        params["investment_yuan"] = _budgets(text, None)[0]
    return params


def offline_plan(state, meta, turn, manager):
    text = turn.message.upper()
    has = lambda *words: any(w in text for w in words)
    trace = has("六层", "6层", "溯源", "工程事实", "追溯", "历史记录", "TRACE")
    lead = trace and has("最快", "第一", "首位", "首个", "最高", "最严重")
    if turn.tool_rounds:
        completed = {r.tool_name for r in turn.receipts}
        if turn.intent == "portfolio" and state.budget_yuan and not any(a.tool == SOLVE for a in turn.tool_calls):
            return PlanStep(intent="portfolio", actions=[call(SOLVE)])
        if lead and FACTS not in completed and turn.tool_rounds == 1:
            first = next((sid for r in turn.receipts if (sid := _leading_unit(r))), None)
            if first:
                return PlanStep(actions=[call(FACTS, segment_id=first)])
            turn.diagnostics.append("未找到正降幅或排序结果，无法定位首位单元。")
        return PlanStep(intent=turn.intent)
    if meta.data_source == "project_parquet" and readiness_request(text):
        return PlanStep(actions=[call(FACTS, readiness=True, **regional_focus(text, meta, manager))],
                        updates=project_scope(text, meta, manager))
    if meta.data_source == "project_parquet" and library_request(text):
        try:
            params = library_parameters(text)
            if regional_focus(text, meta, manager):
                raise ValueError("项目库支持全项目或单条路线，请按其中一种范围预览。")
        except ValueError as exc:
            turn.diagnostics.append(str(exc))
            return PlanStep()
        return PlanStep(actions=[call(LIBRARY, **params)], updates=project_scope(text, meta, manager))
    evaluate = meta.data_source == "project_parquet" and condition_request(text)
    if has("导入", "接入数据", "需要哪些字段", "数据完整", "ONBOARD", "缺哪些列") and not evaluate:
        return PlanStep(intent="onboard")
    if has("比较", "对比", "取消原因", "取消了", "两个方案", "两版", "COMPARE") and (
            state.previous_plan_id and has("方案", "版本", "取消", "两版", "上版", "上次") or "PLAN_V" in text):
        ids = re.findall(r"plan_v[1-9]\d*", text.lower())
        return PlanStep(intent="compare", actions=[call(COMPARE, plan_a=ids[0] if ids else state.previous_plan_id,
                                                       plan_b=ids[1] if len(ids) > 1 else state.latest_plan_id)])
    cite = has("条款", "条文", "规范依据", "查规范", "引用规范", "检索", "规范要求")
    writing = has("撰写", "写一", "写段", "润色", "写作", "改写", "扩写", "精简", "技术说明", "WRITE ")
    year_pair_ask = bool(re.search(r"20\d\d\D{0,10}20\d\d", text))
    unit_in_context = (
        bool(state.segment_ids)
        or bool(re.search(r"K\d+\+\d+", text))
        or any(sid.upper() in text for sid in manager.segment_routes(meta.project_id))
        if meta.project_id == ROAD else False
    )
    evidence_ask = (
        meta.project_id == ROAD
        and unit_in_context
        and has("为什么", "为何", "原因", "怎么回事")
        and (year_pair_ask or has("升到", "只升", "回升", "条状修补", "块状修补", "纵裂", "横裂", "病害", "修补"))
    )
    discussion = writing or has("原理", "机理", "是什么", "什么是", "成因", "局限", "优缺点", "如何理解",
                                "区别", "讲讲", "介绍", "科普", "怎么用", "讨论", "EXPLAIN") or (
        has("为什么", "解释") and not evidence_ask
        and not has("需求分析", "分析需求", "重新计算", "重排", "试排", "只做", "并预测"))
    if wants_report(text) and not MONEY.search(text) and not discussion:
        return PlanStep(intent="delivery")
    if state.project_id == EMPTY and not discussion and has("需求", "路网现状", "预算", "本项目", "试排"):
        return PlanStep(intent="onboard")
    if discussion or cite or state.project_id == EMPTY:
        return PlanStep(intent="chat", actions=[call(SEARCH, query=turn.message)] if cite else [])
    scope = project_scope(text, meta, manager)
    patch = _changes(text, state, meta)
    amount, testing = _budgets(text, state.budget_yuan)
    if amount is None and has("预算余额", "剩余预算", "预算还剩", "还剩多少预算", "还剩多少钱"):
        if not state.latest_plan_id:
            raise ValueError("当前会话还没有可核对余额的方案。")
        return PlanStep(actions=[call(INSPECT, ledger_id="06")])
    missing = has("缺", "没有", "没做", "无FWD", "无弯沉", "暂无", "未提供", "MISSING")
    voi = has("VOI", "补测", "检测包")
    scenario_tid = resolve_treatment_alias(turn.message) if meta.project_id == ROAD else None
    scenario_year_m = re.search(r"(202[6-9]|2030)\s*年", text)
    negated_intervention = bool(re.search(
        r"(?:不做|不施作|不实施|不采用|不安排|取消|放弃|排除)\s*(?:202[6-9]\s*年|2030\s*年)?[^，。；\n]{0,8}(?:NOVACHIP|超薄磨耗层|超级微表处|超级微表|普通微表处|微表处|微表面|就地热再生|热再生|HIR|OGFC|HET-P|超粘磨耗层|含砂雾封层|TRT_)",
        text,
        re.I,
    ))
    v32_scenario = (
        "high" if has("高增长", "高交通", "5%") else
        "low" if has("低增长", "低交通") else
        "baseline" if has("基准增长", "零增长", "0%增长", "0% 增长") else
        "medium"
    )
    has_unit_scope = bool(scope.get("segment_ids")) or len(state.segment_ids) == 1
    if (
        meta.project_id == ROAD
        and has_unit_scope
        and scenario_year_m is not None
        and not negated_intervention
        and not RESTRICTION.search(text)
        and not has("投资组合", "试排", "预算", "SMAA", "LCCA", "MILP")
        and is_ambiguous_micro_surfacing(turn.message)
    ):
        turn.diagnostics.append(
            "请明确指定具体养护工法：是『超级微表处 (TRT_SUPER_MICRO_SURFACING)』还是『普通微表处 (TRT_MICRO_SURFACING)』？两者历史证据与适用口径不同，系统不自动代填。"
        )
        return PlanStep(intent="analysis", actions=[])
    explicit_intervention = (
        meta.project_id == ROAD
        and scenario_tid is not None
        and scenario_year_m is not None
        and not negated_intervention
        and not RESTRICTION.search(text)
        and not has("投资组合", "试排", "预算", "SMAA", "LCCA", "MILP")
        and has_unit_scope
    )
    pci_trajectory_ask = (
        meta.project_id == ROAD
        and (bool(scope.get("segment_ids")) or len(state.segment_ids) == 1)
        and has("怎么变化", "如何变化", "变化趋势", "不养护", "无养护", "自然衰减")
        and has("PCI", "五年", "5年", "未来")
    )
    forecast = has("预测", "衰减", "衰退", "退化", "预警", "FORECAST", "PREDICT") or pci_trajectory_ask or explicit_intervention
    rank, price = has("SMAA", "排序", "排名"), has("LCCA", "寿命周期", "全寿命", "折现", "等额年费用")
    demand = has("需求", "诊断", "现状分析", "DEMAND")
    if lead and not scope and has("刚才", "上次", "上一轮", "上面"):
        key = "smaa" if rank else "forecast"
        sid = _leading_unit(state.upstream_cache.receipts.get(key))
        if not sid:
            raise ValueError("当前范围还没有对应的排序或衰减结果。")
        return PlanStep(actions=[call(FACTS, segment_id=sid)])
    assume = has("假设", "如果", "反事实", "WHAT IF", "WHAT-IF")
    only = has("只做", "仅做", "只要", "单独", "只查", "仅查", "ONLY ")
    solve = (has("投资组合", "试排", "排方案", "优化方案", "组合优化", "生成方案", "重新优化", "重排",
                 "重算方案", "MILP", "PORTFOLIO") or amount is not None and not only and (not voi or testing is not None)
             or bool(patch) and state.budget_yuan is not None and not (only or rank or price))
    if solve and amount is not None:
        patch["budget_yuan"] = amount
    if solve and testing is not None:
        patch["voi_budget_yuan"] = testing
    if forecast and (m := YEARS.search(text)):
        n = m[1].replace("两", "二")
        patch["horizon_years"] = int(n) if n.isdigit() else "一二三四五六七八九".index(n)+1
    actions = []
    if has("台账", "LEDGER") and not wants_report(text):
        m = re.search(r"(?:台账|LEDGER)\s*0?([1-6])", text)
        actions.append(call(INSPECT, ledger_id=m[1].zfill(2) if m else "01"))
    focus = regional_focus(text, meta, manager) if meta.data_source == "project_parquet" and (evaluate or forecast) else {}
    if evaluate and not (lead and (rank or forecast)):
        actions.append(call(FACTS, assessment=True, **focus))
    elif demand or evidence_ask or trace and not (lead and (rank or forecast)):
        actions.append(call(FACTS))
    overrides = {k.lower(): float(v) for k, v in SCORE.findall(text)} if assume else {}
    if "车辙深度" in overrides:
        overrides["rut_depth_mm"] = overrides.pop("车辙深度")
    if ((demand and not evaluate) or has("筛查", "适用", "初筛", "SCREEN") or (overrides and not forecast)
            or missing and not only):
        actions.append(call(SCREEN, **({"overrides": overrides} if overrides and not forecast else {})))
    if forecast:
        origin = scope.get("as_of_year", state.as_of_year)
        if explicit_intervention:
            if origin not in (None, ORIGIN):
                turn.diagnostics.append(
                    f"prediction_v3_2 隔离养护情景对照仅支持运营起点 {ORIGIN} 年，暂不支持 {origin} 年历史起点。"
                )
                return PlanStep(intent="analysis", actions=[])
            timing = "post_inspection" if has("检测后", "评定后") else "pre_inspection"
            actions.append(call(PREDICT, overrides={"v3_2_intervention": {
                "treatment_id": scenario_tid,
                "treatment_year": int(scenario_year_m[1]),
                "timing": timing,
                "scenario": v32_scenario,
            }}))
        elif state.project_id == ROAD and not overrides and origin in (None, ORIGIN) and not has("实时", "重新推理"):
            horizon = patch.get("horizon_years", state.horizon_years)
            if pci_trajectory_ask and not YEARS.search(text):
                horizon = 5
            actions.append(call(ARCHIVE, scenario=v32_scenario, target_year=ORIGIN+horizon))
        else:
            changes = {("pci_standard_t" if k == "pci" else k+"_t"): v for k, v in overrides.items()}
            options = {"overrides": changes} if changes else {}
            options.update(focus)
            if meta.data_source == "project_parquet" and not changes and (model := requested_model(text)):
                options["decay_model"] = model
            if meta.data_source == "project_parquet" and v32_scenario != "medium":
                options["traffic_scenario"] = v32_scenario
            actions.append(call(PREDICT, **options))
    if rank:
        top = re.search(r"(?:TOP|前)\s*(\d+)", text)
        actions.append(call(SMAA, **({"top_k": int(top[1])} if top else {})))
    if price:
        rate = re.search(r"折现率\D{0,5}(\d+(?:\.\d+)?)\s*%", text)
        actions.append(call(LCCA, **({"discount_rate": float(rate[1])/100} if rate else {})))
    if voi or missing and not only:
        unavailable = sorted(set(L1_KEYS).intersection(meta.missing_fields))
        if meta.input_coverage.get("l1", not unavailable) or voi:
            cap = testing if solve or testing is not None else amount
            actions.append(call(VOI, **({"budget_yuan": cap} if cap is not None else {})))
    if solve and (amount or state.budget_yuan):
        actions.append(call(SOLVE))
    if not actions and not state.budget_yuan and (solve or {"allowed_treatments", "excluded_treatments"} & patch.keys()):
        turn.diagnostics.append("请给出路面试排预算。")
        return PlanStep(intent="portfolio", updates=scope | patch)
    if not actions and scope:
        actions.append(call(FACTS))
    return PlanStep(intent="portfolio" if solve else "analysis", actions=actions, updates=scope | patch if actions else {})


def bind_call(action, state, registry):
    name, args = action.tool, action.params.copy()
    if args.pop("project_id", state.project_id) != state.project_id or "projects_root" in args:
        raise ValueError("工具不能切换当前工作区。")
    sig = signature(registry.tools[name])
    fields = sig.parameters
    context = state.constraints()
    if name == VOI:
        context["budget_yuan"] = state.voi_budget_yuan
    if name == ARCHIVE:
        context.pop("scenario")
    for key in ("route", "segment"):
        many, one = key+"_ids", key+"_id"
        ids = context.pop(many)
        if name == INSPECT and str(args.get("ledger_id", "")).zfill(2) == "06" and not args.get("sheet_name"):
            continue  # The workbook's summary sheet has no route or unit column.
        given = [args[one]] if args.get(one) is not None else args.get(many)
        if ids and given and not set(given) <= set(ids):
            raise ValueError("工具请求超出当前分析范围。")
        if ids and not given:
            args.pop(one, None)
            args.pop(many, None)
            if many in fields:
                args[many] = ids
            elif one in fields:
                if len(ids) != 1:
                    raise ValueError("该查询需逐个指定路线或单元。")
                args[one] = ids[0]
    params = {k: v for k, v in context.items() if k in fields and v is not None and (v != [] or k == "allowed_treatments")}
    if name == INSPECT:
        args.setdefault("plan_id", state.latest_plan_id or "archived")
    for k in ("plan_id", "plan_a", "plan_b"):
        if k in args and args[k] not in state.plan_registry and not (args[k] == "archived" and state.project_id == ROAD):
            raise ValueError("当前会话未登记所需方案版本。")
    if name == SOLVE:
        if not state.budget_yuan:
            raise ValueError("请给出试排预算。")
        if any(k in context and v != context[k] for k, v in args.items()):
            raise ValueError("求解参数与会话约束不一致。")
    bound = params | args | {"project_id": state.project_id}
    sig.bind(**bound)
    return call(name, **bound)
