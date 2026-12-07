"""Optional OpenAI assistance for the local query, with local evidence rendering."""

from dataclasses import dataclass, field
import http.client
import json
import logging
import os
from typing import Any
from urllib.parse import urlsplit

from pydantic import BaseModel, Field as PydField

from pavement_knowledge.config import read_local_env
from pavement_knowledge.llm.deepseek_client import (
    LLMUnavailableError,
    build_deepseek_chat_model,
    invoke_structured,
)
from pavement_knowledge.retrieval.query_parser import norm, parse

LOG = logging.getLogger(__name__)
QUERY_TERMS = (
    "检测", "历年", "对比", "变化", "病害", "结构", "交通量", "养护历史", "图谱", "规范",
    "条款", "工法", "标准", "案例", "相似",
    "是否适用", "能否使用", "适用条件", "排除条件", "路况阈值", "技术要求", "施工质量",
    "预防养护", "修复养护", "养护时机", "车辙填充", "交通荷载", "路面凹槽", "路面变形",
    "沥青路面", "水泥路面",
)
ARCHIVE_TERMS = {"检测", "历年", "对比", "变化", "结构", "交通量", "养护历史", "图谱"}
METRICS = {
    "PQI": "pqi", "PCI_STANDARD": "pci_standard", "PCI_REPAIRED": "pci_repaired",
    "DR_STANDARD": "dr_standard", "DR_REPAIRED": "dr_repaired", "RQI": "rqi",
    "RDI": "rdi", "SRI": "sri", "MQI": "mqi", "PSSI": "pssi", "SCI": "sci",
    "TCI": "tci", "BCI": "bci", "PBI": "pbi", "PWI": "pwi",
}
VERDICTS = {
    "applicable": "适用", "not_applicable": "不适用", "conflict": "条件冲突",
    "insufficient_information": "信息不足",
}


class AssistantUnavailable(Exception):
    pass


@dataclass(frozen=True)
class OpenAIResponses:
    base_url: str
    model: str
    api_key: str = field(repr=False)

    @classmethod
    def from_env(cls, root):
        defaults = read_local_env(root)
        key = os.getenv("OPENAI_API_KEY", defaults.get("OPENAI_API_KEY", ""))
        model = os.getenv("OPENAI_MODEL", defaults.get("OPENAI_MODEL", ""))
        base = os.getenv("OPENAI_BASE_URL", defaults.get("OPENAI_BASE_URL", ""))
        return cls(base or "https://api.openai.com/v1", model, key) if key and model else None

    def select(self, task, instructions, payload, allowed, limit):
        schema = {
            "type": "object", "properties": {"selected": {"type": "array", "items": {"type": "string"}}},
            "required": ["selected"], "additionalProperties": False,
        }
        body = {
            "model": self.model, "store": False, "instructions": instructions,
            "input": json.dumps(payload, ensure_ascii=False), "max_output_tokens": 1000,
            "text": {"format": {"type": "json_schema", "name": task, "strict": True, "schema": schema}},
        }
        try:
            endpoint = urlsplit(self.base_url)
            loopback = endpoint.hostname in {"127.0.0.1", "localhost", "::1"}
            if (
                not endpoint.hostname or endpoint.username or endpoint.password
                or endpoint.query or endpoint.fragment
            ):
                raise AssistantUnavailable("invalid_base_url")
            if endpoint.scheme == "https":
                connection_type = http.client.HTTPSConnection
            elif endpoint.scheme == "http" and loopback:
                connection_type = http.client.HTTPConnection
            else:
                raise AssistantUnavailable("invalid_base_url")
            connection = connection_type(endpoint.hostname, endpoint.port, timeout=12)
            try:
                connection.request(
                    "POST", endpoint.path.rstrip("/") + "/responses", json.dumps(body),
                    {"Authorization": f"Bearer {self.api_key}", "Content-Type": "application/json"},
                )
                response = connection.getresponse()
                if response.status != 200:
                    raise AssistantUnavailable(f"http_{response.status}")
                result = json.loads(response.read(512 * 1024))
            finally:
                connection.close()
            if result.get("status") != "completed":
                raise AssistantUnavailable("incomplete_response")
            output = "".join(
                part["text"] for item in result["output"] if item.get("type") == "message"
                for part in item["content"] if part.get("type") == "output_text"
            )
            selected = json.loads(output)["selected"]
            if not isinstance(selected, list) or any(
                not isinstance(item, str) or item not in allowed for item in selected
            ):
                raise AssistantUnavailable("invalid_selection")
            return list(dict.fromkeys(selected))[:limit]
        except (OSError, http.client.HTTPException, ValueError, AttributeError, KeyError, TypeError) as exc:
            raise AssistantUnavailable(type(exc).__name__) from None


class _SelectedItems(BaseModel):
    selected: list[str] = PydField(default_factory=list)


@dataclass(frozen=True)
class DeepSeekAssistant:
    """LangChain/DeepSeek-backed selector implementing the same contract as OpenAIResponses."""

    model: str
    chat_model: Any = field(repr=False)

    @classmethod
    def from_env(cls, root):
        chat_model = build_deepseek_chat_model(root, temperature=0.0, timeout=15.0, max_tokens=600)
        if chat_model is None:
            return None
        return cls(model=str(chat_model.model_name), chat_model=chat_model)

    def select(self, task, instructions, payload, allowed, limit):
        try:
            result = invoke_structured(
                self.chat_model,
                _SelectedItems,
                instructions,
                payload,
            )
            selected = result.selected
            if not isinstance(selected, list) or any(
                not isinstance(item, str) or item not in allowed for item in selected
            ):
                raise AssistantUnavailable("invalid_selection")
            return list(dict.fromkeys(selected))[:limit]
        except AssistantUnavailable:
            raise
        except (LLMUnavailableError, OSError, ValueError, TypeError) as exc:
            raise AssistantUnavailable(str(exc)) from None


def query_signals(request, taxonomy, concepts):
    parsed = parse(request.text, [], taxonomy, concepts)
    names = {item["id"]: item["standard_name"] for item in taxonomy}
    distress = {item["id"]: item["name_cn"] for item in concepts["distress_types"]}
    vocabulary = sorted(set(QUERY_TERMS) | set(METRICS) | set(names.values()) | set(distress.values()))
    normalized = norm(request.text)
    matches = [term for term in QUERY_TERMS if norm(term) in normalized]
    matches.extend(parsed["indicators"])
    matches.extend(names[key] for key in [*parsed["treatment_ids"], request.treatment_id] if key in names)
    matches.extend(distress[key] for key in parsed["distresses"])
    signals = {
        "terms": list(dict.fromkeys(matches)),
        "location_selected": bool(request.segment_id or request.route_id or parsed["stakes"]),
        "time_filter": bool(request.as_of_date or request.year or parsed["years"]),
        "historical_case_selected": bool(request.case_id),
    }
    return signals, vocabulary


def enhance_query(client, signals, vocabulary):
    """Choose additional clause search terms from the ontology vocabulary."""
    candidates = [term for term in vocabulary if term not in signals["terms"]]
    return client.select(
        "roadkg_query_terms",
        "你为高速公路养护规范检索选至多四个补充词。仅从 vocabulary 选择，保留问题原意。"
        "优先选择同义词或直接相关的技术条件，避免引入不同工法及工程结论。仅查档案或线索不足时返回空数组。",
        {"question": signals, "vocabulary": candidates},
        set(candidates), 4,
    )


def _cards(data, taxonomy, terms):
    cards = []
    treatment_names = {item["id"]: item["standard_name"] for item in taxonomy}

    def add(kind, sentence, refs, topics=()):
        sources = [
            dict(id=source, locator=locator)
            for source, locator in dict.fromkeys(refs) if source or locator
        ]
        if sources:
            cards.append(dict(
                id=f"E{len(cards) + 1}", kind=kind, text=sentence,
                sources=sources, topics=list(topics),
            ))

    for route in data.get("route_lengths", []):
        add(
            "路线长度", f"{route['display_name']}的档案长度为 {route['route_length_km']} km。",
            [(route["source_record_id"], route["source_locator"])],
        )

    for route in data.get("route_profiles", []):
        attributes = []
        if route.get("lane_count"):
            attributes.append(f"全线为 {route['lane_count']} 车道")
        if route.get("highway_grade"):
            attributes.append(f"公路技术等级为{route['highway_grade']}")
        if attributes:
            add("路线档案", f"{route['display_name']} 路线档案记载" + "，".join(attributes) + "。",
                [(route["source_record_id"], route["source_locator"])])

    route_history = data.get("route_maintenance", {})
    for group in route_history.get("groups", [])[:6]:
        year = f"{group['reported_year']} 年" if group["reported_year"] else "年份未明"
        note = "，该标注存在冲突" if group["event_status"] == "conflict" else ""
        add(
            "路线养护标注",
            f"{route_history['display_name']} 档案中，{year}标注有 {group['raw_measure_name']}"
            f"（{group['annotation_count']} 条区间记录）{note}。",
            [(None, group["sample_source_locator"])],
        )

    for verdict in data.get("rule_trace", []):
        state = VERDICTS.get(verdict["status"])
        if not state:
            continue
        treatment = verdict["treatment_id"]
        missing = verdict.get("missing_fields", [])
        sentence = f"{treatment_names.get(treatment, treatment)}的规则校核结果为{state}。"
        if missing:
            sentence += "待核实字段为" + "、".join(missing) + "。"
        add("规则校核", sentence, [
            (r.get("clause_id") or r.get("source_id"), r.get("locator"))
            for r in verdict.get("rules", [])
        ])

    metric_names = list((data.get("parsed") or {}).get("indicators", []))
    fields = [metric for metric in metric_names if metric in METRICS]
    fields = fields or ["PQI", "PCI_STANDARD", "RQI", "RDI", "SRI", "MQI"]
    inspections = sorted(
        data.get("inspection_history", []),
        key=lambda row: row.get("evaluation_year") or 0, reverse=True,
    )
    inspection_count = 0
    for row in inspections:
        values = [metric for metric in fields if row.get(METRICS[metric]) is not None]
        if not values:
            continue
        metrics = "、".join(f"{metric} {row[METRICS[metric]]}" for metric in values)
        year = row.get("evaluation_year")
        location = row.get("segment_id") or "所查路段"
        sentence = f"{location}在{year}年检测记录（{row.get('source_table_type') or '类型未提供'}）中，{metrics}。"
        if row.get("source_record_id") or row.get("source_locator"):
            add("检测记录", sentence, [(row.get("source_record_id"), row.get("source_locator"))], values)
            inspection_count += 1
        if inspection_count == 4:
            break

    road = data.get("road_context", {})
    for kind, rows, display_fields in (
        ("病害记录", data.get("distress", []), (
            ("年份", "evaluation_year"), ("病害", "distress_name_cn"),
            ("严重度", "severity"), ("实测量", "measured_value"), ("单位", "unit"),
        )),
        ("路面结构", road.get("structures", []), (
            ("结构", "raw_structure_category"), ("基层", "raw_base_category"),
            ("面层厚度（cm）", "surface_thickness_cm"), ("时效状态", "effective_time_status"),
        )),
        ("交通记录", road.get("traffic", []), (
            ("年份", "traffic_year"), ("交通量", "natural_traffic_veh_per_day"),
            ("单位", "traffic_metric_unit"), ("空间粒度", "spatial_granularity"),
        )),
        ("养护标注", data.get("maintenance_history", []), (
            ("标注年", "reported_year"), ("原始措施", "raw_measure_name"), ("事件状态", "event_status"),
        )),
    ):
        for row in rows[:2]:
            details = [f"{label} {row[key]}" for label, key in display_fields if row.get(key) is not None]
            if details:
                locator = row.get("source_locator") or row.get("sample_source_locator")
                add(kind, "、".join(details) + "。", [(row.get("source_record_id") or row.get("source_id"), locator)])

    for clause in data.get("retrieved_clauses", [])[:4]:
        excerpt = " ".join((clause.get("raw_text") or "").split())
        snippet = excerpt[:160] + ("…" if len(excerpt) > 160 else "")
        normalized = norm(excerpt)
        topics = [term for term in terms if norm(term) in normalized]
        add(
            "规范条款", f"{clause.get('standard') or clause['id']}：{snippet}",
            [(clause["id"], clause.get("locator"))], topics,
        )
    for case in data.get("retrieved_cases", [])[:2]:
        treatment = case.get("historical_treatment")
        sentence = f"检索到相似历史案例 {case['case_id']}。"
        if treatment:
            sentence += f"历史措施为{treatment_names.get(treatment, treatment)}。"
        add("相似案例", sentence, [(case.get("source_id"), case.get("locator"))])
    for path in data.get("graph", {}).get("paths", [])[:2]:
        chain = " → ".join(path["relations"])
        refs = [(r.get("source_id"), r.get("locator")) for r in path.get("evidence", []) if r]
        add("图谱路径", f"图谱返回的关系路径为 {chain}。", refs)
    return cards


def summarize_answer(client, signals, data, taxonomy, *, model_status="not_configured"):
    """Rank citation cards by relevance and render the exact local text and sources."""
    cards = _cards(data, taxonomy, signals["terms"])
    status = "no_evidence"
    if client:
        model_status = "no_evidence"
    selected = []
    if cards:
        status = "local"
        if client:
            try:
                selected = client.select(
                    "roadkg_answer_evidence",
                    "根据问题线索和证据卡的类型、主题，选出最多六张最相关的卡片并按回答顺序列出其 id。"
                    "优先选择能直接回答已识别意图的证据。不要补充任何事实，线索不足时可按原顺序选择。",
                    {"question": signals, "evidence": [
                        {key: card[key] for key in ("id", "kind", "topics")} for card in cards
                    ]},
                    {card["id"] for card in cards}, 6,
                )
                status = "assisted" if selected else "local"
                model_status = "completed" if selected else "no_selection"
            except AssistantUnavailable as exc:
                LOG.warning("OpenAI answer evidence selection unavailable (%s)", exc)
                model_status = "unavailable"
        required = [
            card["id"] for card in cards
            if card["kind"] in ("规则校核", "路线长度", "路线档案", "路线养护标注")
        ]
        order = dict.fromkeys(required + (selected or [card["id"] for card in cards[:6]]))
        by_id = {card["id"]: card for card in cards}
        selected = [by_id[key] for key in order]
    limitations = list(data.get("missing_information", []))
    if data.get("route_maintenance", {}).get("groups"):
        limitations.append("养护标注来自原表，施工日期和合同归属仍需台账核实。")
    if data.get("conflicts"):
        limitations.append(f"保留 {len(data['conflicts'])} 条冲突记录，以原有规则与来源为依据。")
    return {"status": status, "model_status": model_status, "items": selected, "limitations": limitations}


def assist_context(root, request, taxonomy, concepts, retrieve):
    openai_client = OpenAIResponses.from_env(root)
    if openai_client is not None and type(openai_client) is not OpenAIResponses:
        client = openai_client
    else:
        client = DeepSeekAssistant.from_env(root) or openai_client
    signals, vocabulary = query_signals(request, taxonomy, concepts)
    available = client
    enhancement = "skipped" if client else "not_configured"
    terms = []
    if client and set(signals["terms"]) - ARCHIVE_TERMS:
        try:
            terms = enhance_query(client, signals, vocabulary)
            enhancement = "suggested" if terms else "skipped"
        except AssistantUnavailable as exc:
            LOG.warning("OpenAI query enhancement unavailable (%s)", exc)
            enhancement = "unavailable"
            available = None
    reply = retrieve(tuple(terms))
    if reply.data is not None:
        answer_signals = signals | {"terms": signals["terms"] + terms}
        reply.data["llm"] = {
            "model": client.model if client else None,
            "query_enhancement": {"status": enhancement, "terms": terms},
            "answer": summarize_answer(
                available, answer_signals, reply.data, taxonomy, model_status=enhancement,
            ),
        }
    return reply
