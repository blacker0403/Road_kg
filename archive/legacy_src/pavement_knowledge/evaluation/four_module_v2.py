"""Additive evidence and answer protocol for the four-module v2 evaluation."""
from __future__ import annotations

from collections import Counter, defaultdict
from copy import deepcopy
from itertools import pairwise
import json
import os
from pathlib import Path
import re
import sqlite3
from time import perf_counter
import unicodedata

import yaml

from pavement_knowledge.alignment.temporal import filter_records_as_of
from pavement_knowledge.evaluation.evaluation_privacy import EvaluationPrivacy
from pavement_knowledge.evaluation.four_module import (
    METHODS, EvidenceRunner, canonical, fingerprint, visible_request,
)
from pavement_knowledge.reasoning import derived_rules, rule_engine
from pavement_knowledge.retrieval.normative_index_v2 import _clause_allowed_v2
from pavement_knowledge.retrieval.query_parser import norm
from pavement_knowledge.retrieval.structured import facts, resolve_segments, rows

METHODS_V2 = METHODS | {"H1": [1], "H12": [1, 2]}
ANSWER_PROMPT_V2 = """你是道路养护知识助手。按题目限定范围逐项作答，在每个数值、工程事实和规范判断旁引用[E编号]。
区分原表空白、实测零、评定年份、检测日、入档日与施工日，保留来源粒度、单位、冲突和规范的应、宜、可。
派生卡说明证据间的关系，观测差值不支持因果。历史案例仅供调阅，按养护前相似处和差异解释。
已审核规则卡仅支持卡片标明的标准、工法、范围和条件。通用工法匹配的候选规则、桥隧等专项核查各保留其范围。
题目如果只要求核查受控输入，直接采用题面设定的数值与元数据；受控属性本身不构成信息缺失。
只有题问范围内确有关键证据缺失时才给信息不足。单项满足而总体条件未满足时，明确区分单项结果和总体结论。
正文末句用“本题结论：适用/不适用/信息不足/冲突”中的一个状态总结题问范围，JSON字段state必须与这句完全一致。
只问事实、条文或历史案例而无需四态判断时，state填null。输出JSON对象，answer为中文全文，state为四态之一或null。"""

METRICS = ("pqi", "pci_standard", "pci_repaired", "rqi", "rdi", "sri", "pssi", "mqi", "dr_standard_pct")
SCOPE_FIELDS = ("route_id", "direction_code", "lane_code", "start_stake_m", "end_stake_m",
                "pavement_type", "structure_category", "base_category", "available_date")
FACT_FIELDS = {
    "inspection_history": (
        "evaluation_year", "inspection_date", "pci_domain", *METRICS, "maintenance_history_raw",
    ),
    "structures": (
        "surface_thickness_cm", "parsed_surface_layers_sum_cm", "base_thickness_cm",
        "surface_layer_thickness_cm",
        "parsed_base_layers_sum_cm", "cushion_thickness_cm", "parsed_cushion_layers_sum_cm",
        "total_thickness_cm", "has_thickness_conflict", "thickness_conflict_detail",
    ),
    "traffic": ("traffic_year", "natural_traffic_veh_per_day", "heavy_vehicle_veh_per_day",
                "heavy_vehicle_ratio_pct", "traffic_metric_unit"),
    "maintenance_history": ("event_id", "reported_year", "raw_measure_name", "start_date", "end_date",
                            "thickness_cm", "conflict_reason"),
}
STATUS_FIELDS = ("source_table_type", "spatial_granularity", "available_time_status",
                 "effective_time_status", "date_precision", "lane_status", "maintenance_history_status",
                 "distress_observation_status", "event_status", "confidence_status", "quality_flags")
STRUCTURES = {"桥梁": "bridge", "桥面": "bridge", "隧道": "tunnel", "路基": "subgrade"}
STANDARD_PATTERN = re.compile(r"(?<![A-Z0-9])JTG\s*(/T)?\s*([A-Z]?\d+(?:\s*[-—–]\s*\d{2})?)\s*[-—–]\s*(\d{4})", re.I)
STAKE = r"K\s*\d+\s*\+\s*\d{1,3}(?:\.\d+)?"
STAKE_PATTERN = re.compile(rf"{STAKE}(?:\s*[-–—~至到]\s*{STAKE})?", re.I)
ARCHIVE_SCOPE = re.compile(
    r"回顾\s*\d{4}\s*年(?:\s*(?:档案|资料))?"
    r"|截至\s*\d{4}\s*年\s*\d{1,2}\s*月\s*\d{1,2}\s*日(?:\s*,?\s*当时)?"
    r"|^\s*\d{4}\s*年\s*(?:档案|资料)"
)
LANE_SCOPE = re.compile(r"上行|下行|(?<![A-Z0-9])[A-Z]\s*车道|车道\s*[A-Z](?![A-Z0-9])", re.I)
TABLE_CUE = re.compile(r"表\s*(?:[A-Z]\s*\.?\s*)?\d+(?:\s*\.\s*\d+)*(?:-\d+)?", re.I)
YEAR_PAIR = re.compile(r"(?<!\d)((?:19|20)\d{2})\s*年?\s*(和|与|及|、|至|到|[-—–~])\s*((?:19|20)\d{2})\s*年")
OPPOSITE_COMPARISON = re.compile(r"另一方向|两个方向|两方向|相反方向|对向(?:记录|检测|数据)")
STATES = ("不适用", "信息不足", "冲突", "适用")


def load_v2_config(root, path="configs/research/four_module_v2.yaml"):
    return yaml.safe_load((root / path).read_text(encoding="utf-8"))


def select_simplified_method_v2(question, routing=None):
    """Return H1 for archive extraction, H12 for mixed/normative work, or None for case retrieval."""
    if routing is None:
        routing = load_v2_config(Path(__file__).resolve().parents[3],
                                 "configs/research/simplified_routing_v2.yaml")
    text = unicodedata.normalize("NFKC", question)
    if re.search(routing["case_requests"], text):
        return None
    if re.search(routing["normative_judgment"], text, re.I):
        return "H12"
    return "H1" if re.search(routing["archive_extraction"], text) else "H12"


def normative_search_query(question, routes):
    query = STAKE_PATTERN.sub(" ", unicodedata.normalize("NFKC", question))
    query = ARCHIVE_SCOPE.sub(" ", query)
    terms = {
        value for route in routes
        for value in (route["route_code"], route["route_id"], route.get("raw_route_name"),
                      (route.get("display_name") or "").split(" ", 1)[0])
        if value
    }
    if terms:
        patterns = [
            rf"(?<![A-Z0-9]){re.escape(term)}(?![A-Z0-9])" if term.isascii() else re.escape(term)
            for term in sorted(terms, key=lambda value: (-len(value), value))
        ]
        query = re.sub("|".join(patterns), " ", query, flags=re.I)
    query = LANE_SCOPE.sub(" ", query)
    return re.sub(r"\s+", " ", query).lstrip(" ,，。;；:：、-–—").rstrip()


def match_treatments(question, taxonomy, aliases, active_ids):
    """Match longest mentions at each position. Generic matches keep candidate scope."""
    query = norm(question)
    generic = {norm(term): ids for term, ids in aliases["generic"].items()}
    specific = {
        norm(term): item["id"] for item in taxonomy if item["id"] in active_ids
        for term in (item["id"], item["standard_name"], *item["aliases"])
    }
    specific.update({norm(term): rid for term, rid in aliases["specific"].items()})
    terms = {term: ([rid], False) for term, rid in specific.items()}
    terms.update({term: (ids, True) for term, ids in generic.items()})
    terms.update({norm(term): ([], False) for term in aliases["uncovered"]})
    if not terms:
        return {}
    matches = {}
    for match in re.finditer("|".join(map(re.escape, sorted(terms, key=lambda s: (-len(s), s)))), query):
        ids, candidate_only = terms[match[0]]
        for rid in ids:
            if rid in active_ids:
                previous = matches.get(rid)
                if previous is None or previous["candidate_only"] and not candidate_only:
                    matches[rid] = {"mention": match[0], "candidate_only": candidate_only}
    return matches


def compact_fact_card(kind, row, distress=()):
    """Serialize a source row with its actual measurement domain and diagnostic nulls."""
    nullable = {"lane_code", "available_date"}
    if kind == "inspection_history":
        nullable.add("maintenance_history_raw")
        table = row.get("source_table_type")
        if table in (None, "PQI"):
            nullable.update(("pssi", "mqi"))
        elif table == "MQI":
            nullable.add("mqi")
    status = {key: row[key] for key in STATUS_FIELDS if row.get(key)}
    if kind == "structures":
        status["spatial_granularity"] = "direction_interval"
    if row.get("lane_code") and status.get("lane_status") == "observed_lane_code":
        del status["lane_status"]
    if (status.get("spatial_granularity") == "lane_segment"
            and status.get("confidence_status") == "verified_lane_unit"):
        del status["confidence_status"]
    if status.get("quality_flags") in ("[]", "{}"):
        del status["quality_flags"]
    card = {
        "module": 1, "source_id": row["source_record_id"],
        "locator": row.get("source_locator") or row.get("sample_source_locator"),
        "kind": kind,
    }
    if status:
        card["status"] = status
    card.update({key: row.get(key) for key in (*SCOPE_FIELDS, *FACT_FIELDS[kind])
                 if key in nullable or row.get(key) is not None and row.get(key) != ""})
    items = [
        {k: d[k] for k in ("distress_code", "distress_name_cn", "severity", "measured_value",
                           "unit", "is_patch_trace", "source_locator") if d.get(k) is not None}
        for d in distress if d.get("measured_value") not in (None, 0)
    ]
    if items:
        # The row already carries the file/sheet. Retain each measurement's cell.
        for item in items:
            if item.get("source_locator", "").rsplit("!", 1)[0] == card["locator"].rsplit("!", 1)[0]:
                item["cell"] = item.pop("source_locator").rsplit("!", 1)[1]
        card["distress"] = items
    return card


def pack_evidence(priority_cards, quotas, budget=6000, background_cap=None):
    """Reserve channel quotas, then apply the soft cap to background cards."""
    selected = {}
    channel_chars = Counter()
    total = 2  # JSON array delimiters

    def add(index, *, reserved):
        nonlocal total
        priority, card = priority_cards[index]
        module = card["module"]
        numbered = dict(card, id=f"E{len(selected) + 1}")
        size = len(canonical(numbered)) + bool(selected)
        cap = budget
        if background_cap is not None and priority >= 3:
            cap = min(budget, background_cap)
        quota_applies = reserved or (module == 1 and priority >= 3)
        if total + size > cap or (quota_applies and channel_chars[module] + size > quotas[module]):
            return False
        selected[index] = numbered
        total += size
        channel_chars[module] += size
        return True

    def packing_order(index):
        priority, card = priority_cards[index]
        preferred = priority == 1 and card.get("kind") in ("approved_rule", "historical_case")
        return priority, not preferred

    order = sorted(range(len(priority_cards)), key=packing_order)
    for index in order:
        if priority_cards[index][0] < 3:
            add(index, reserved=True)
    for index in order:
        if index not in selected:
            add(index, reserved=False)
    return list(selected.values())


def _conclusion_state(answer, controlled):
    text = re.sub(r"\[E\d+\]|[*#]", "", answer)
    sentences = [s.strip() for s in re.split(r"[。！？；\n]", text) if s.strip()]
    scoped = []
    for sentence in sentences:
        if controlled:
            sentence = re.split(r"(?:但|故|因此|因记录性质)[^。；]{0,20}(?:真实工程|真实现场|受控测试输入|不作为|不满足替代条件)",
                                sentence, maxsplit=1)[0]
            if re.search(r"真实(?:工程|现场|RQI|施工)|开工批准|不作为.*实测", sentence):
                scoped_text = re.search(r"(?:受控输入|对象匹配|受控单元)[^，,；]*[：:][^，,；]+", sentence)
                sentence = scoped_text[0] if scoped_text else ""
        if sentence and not re.match(r"^(?:如果|若|假如|即使|一旦|除非)", sentence):
            scoped.append(sentence)
    overall = re.compile(r"(?:本题结论|总体结论|结论|因此)[：:\s]*(?:为|是)?[：:\s]*"
                         r"(不适用|信息不足|冲突|适用)(?=$|[，,（(。])")
    for sentence in reversed(scoped):
        if match := overall.search(sentence):
            return match[1], "explicit_scoped_conclusion"

    negative = re.compile(r"^(?:不满足|不符合)$|(?:条件|要求)(?:均|并|确实)?(?:不满足|未满足|不符合)|"
                          r"不(?:满足|符合)(?:该|所列|施工|温度|本题|两项)?(?:条件|要求)|"
                          r"(?<!并非)(?<!不是)不适用(?:$|[，,。]|于)|不能(?:放行|签认)|"
                          r"方向(?:与车道)?不匹配")
    positive = re.compile(r"条件(?:均|全都|全部|都)?满足|满足(?:本题|上述|两项|全部|所有)(?:的)?(?:条件|要求)|"
                          r"(?<!不)(?:可|可以)(?:直接)?(?:报告|签认|放行)|(?:方向|车道|厚度|对象)[^，,]{0,16}(?<!不)(?:一致|匹配)|"
                          r"(?:受控输入记录内|受控记录中)[^，,]*唯一值|(?:两项|所有)条件均满足")
    insufficient = re.compile(r"(?:现有|当前|已有)?(?:证据|资料|信息)不足(?:以|$|[，,])|"
                              r"不能(?:据此)?(?:判断|确认)(?:是否|该|本题)|缺少[^，,]{0,20}(?:条件|证据)|"
                              r"(?:没有可|无可|无法|不能)(?:直接)?报告|(?:字段|单元格)[^，,]{0,7}(?:空白|null)")
    conflict = re.compile(r"存在(?:明确|口径)?冲突|(?:厚度|记录|数值)[^，,]{0,10}不一致")
    # A positive sub-check does not override a blocker or an explicit conflict.
    if any(conflict.search(s) and "不存在" not in s for s in scoped):
        return "冲突", "text_reports_conflict"
    if any(negative.search(s) and not re.search(r"并非不|不存在.{0,8}不满足", s) for s in scoped):
        return "不适用", "text_reports_failed_condition"
    if any(insufficient.search(s) for s in scoped):
        return "信息不足", "text_reports_missing_evidence"
    if any(positive.search(s) and "不能确认" not in s for s in scoped):
        return "适用", "text_reports_condition_met"
    if controlled and any(re.search(r"(?:早于|不晚于|未超过)截止日", s) and
                          re.search(r"(?:PQI|RQI|PCI|RDI|SRI|PSSI)\D{0,7}\d", s, re.I) for s in scoped):
        return "适用", "controlled_value_available_at_cutoff"
    return None, "no_deterministic_conclusion"


def _valid_reply(reply):
    return (isinstance(reply, dict) and isinstance(reply.get("answer"), str)
            and bool(reply["answer"].strip()) and "state" in reply and reply["state"] in (*STATES, None))


class EvaluationReplyError(ValueError):
    """The provider returned a response that cannot be scored as structured JSON."""


def validate_and_repair_state_consistency(reply, *, question="", controlled=False, repair=None):
    """Check a decoded answer, optionally allowing one focused repair of JSON/text."""
    if not _valid_reply(reply):
        raise EvaluationReplyError("Invalid v2 answer and state")
    controlled = controlled or "受控" in question
    raw_state = reply["state"]
    inferred, reason = _conclusion_state(reply["answer"], controlled)
    # Factual replies can describe a matching field while legitimately omitting an overall state.
    mismatch = inferred is not None and inferred != raw_state and (
        raw_state is not None or reason == "explicit_scoped_conclusion"
    )
    final = dict(reply)
    repaired = False
    if mismatch and repair is None:
        final["state"] = inferred
        repaired = True
    elif mismatch:
        try:
            candidate = repair(dict(reply), inferred, reason)
            check, _ = (_conclusion_state(candidate["answer"], controlled)
                        if _valid_reply(candidate) else (None, None))
            if check is not None and check == candidate["state"]:
                final = dict(candidate)
                repaired = True
            else:
                reason += ":repair_unresolved"
        except EvaluationReplyError as exc:
            reason += f":repair_error_{type(exc).__name__}"
    final["consistency_check"] = {
        "mismatch_detected": mismatch, "repaired": repaired, "raw_state": raw_state,
        "final_state": final["state"], "reason": reason,
    }
    return final


def _value(fields, key):
    distinct = {row[key] for row in fields if row.get(key) not in (None, "", "unknown")}
    return next(iter(distinct)) if len(distinct) == 1 else None


def _excerpt(text, limit):
    if len(text) <= limit:
        return text
    head = text[:limit - 1]
    boundary = max(head.rfind("\n"), head.rfind("。"))
    return (head[:boundary + 1].rstrip() if boundary > limit // 2 else head) + "…"


def _derived_card(assertion):
    return {"module": 3, "kind": "derived_knowledge_rule", **{
        k: assertion[k] for k in ("rule_id", "rule_version", "predicate", "value", "unit",
                                  "premise_ids", "source_ids", "derivation_status", "time_scope",
                                  "knowledge_time_mode", "reason", "is_causal_effect_claimed")
    }}


def _gap_card(check, records, value, scope, *, strict=False):
    return {
        "module": 3, "kind": "derived_knowledge_rule", "check_id": check, "value": value,
        "source_ids": sorted({r["source_record_id"] for r in records if r.get("source_record_id")}),
        "time_scope": scope, "knowledge_time_mode": "strict_as_of" if strict else "retrospective",
    }


class EvidenceRunnerV2(EvidenceRunner):
    """Use isolated copies of the existing indexes. The authoritative DuckDB opens read-only."""

    def __init__(self, root: Path, work: Path, *, cache_dir: Path | None = None):
        self.config = load_v2_config(root)
        self.aliases = load_v2_config(root, self.config["aliases"])
        self.quotas = self.config["channel_quotas"]
        if sum(self.quotas.values()) > self.config["evidence_budget"] - 2:
            raise ValueError("Protected evidence quotas exceed the budget")
        previous = os.environ.get("PK_RETRIEVAL_INDEX_DIR")
        try:
            super().__init__(root, work)
        finally:
            if previous is None:
                os.environ.pop("PK_RETRIEVAL_INDEX_DIR", None)
            else:
                os.environ["PK_RETRIEVAL_INDEX_DIR"] = previous
        # The reviewed YAML is authoritative. Draft packets are outside this path.
        self.approved_rules = []
        for r in load_v2_config(root, "ontology/rules/verified_standard_rules.yaml")["rules"]:
            standard = self.index.standards.get(r["standard_id"], {})
            if r["review_status"] == "active" and r["synthetic"] is False and standard.get("review_status") == "approved":
                self.approved_rules.append(dict(r, available_date=standard.get("publish_date"),
                                                superseded_year=standard.get("superseded_year")))
        self.active_treatment_ids = {r["treatment_id"] for r in self.approved_rules}
        self.dk_versions = {k: r["version"] for k, r in derived_rules.load_dk_registry(root).items()}
        self.clause_chunks = defaultdict(list)
        for chunk in self.index.chunks:
            self.clause_chunks[chunk.parent_clause_id].append(chunk)
        default_cache = root / self.config.get("disk_cache_dir", "results/research/four_module_evaluation_v2/cache")
        self.cache_dir = Path(cache_dir) if cache_dir is not None else default_cache
        self.cache_dir.mkdir(parents=True, exist_ok=True)
        self.cache_db_path = self.cache_dir / "retrieval_cache_v2.sqlite"
        self._cache_conn = sqlite3.connect(str(self.cache_db_path), timeout=30.0)
        self._cache_conn.execute("PRAGMA journal_mode=WAL")
        self._cache_conn.execute(
            "CREATE TABLE IF NOT EXISTS retrieval_cache (cache_key TEXT PRIMARY KEY, kind TEXT NOT NULL, value_json TEXT NOT NULL)"
        )
        self._cache_conn.commit()
        v2_manifest = self.index.directory / "manifest.json"
        v1_manifest = work / "indexes/p7_index/manifest.json"
        self.norm_index_sha = fingerprint(json.loads(v2_manifest.read_text("utf-8"))) if v2_manifest.is_file() else "no_v2_manifest"
        self.case_index_sha = fingerprint(json.loads(v1_manifest.read_text("utf-8"))) if v1_manifest.is_file() else "no_v1_manifest"
        self.edge_adj_sha = fingerprint(
            {k: [e["edge_id"] for e in v] for k, v in sorted(self.adj.items())}
        )
        self.cache_stats = {
            "norm_hits": 0,
            "norm_misses": 0,
            "case_vec_hits": 0,
            "case_vec_misses": 0,
        }

    def close(self):
        if getattr(self, "_cache_conn", None) is not None:
            self._cache_conn.close()
            self._cache_conn = None
        super().close()

    def _disk_cache_get(self, cache_key: str):
        row = self._cache_conn.execute(
            "SELECT value_json FROM retrieval_cache WHERE cache_key = ?", (cache_key,)
        ).fetchone()
        return json.loads(row[0]) if row is not None else None

    def _disk_cache_put(self, cache_key: str, kind: str, value) -> None:
        self._cache_conn.execute(
            "INSERT OR REPLACE INTO retrieval_cache (cache_key, kind, value_json) VALUES (?, ?, ?)",
            (cache_key, kind, canonical(value)),
        )
        self._cache_conn.commit()

    def request(self, question):
        question = unicodedata.normalize("NFKC", question)
        req = visible_request(question, self.engine.routes, self.engine.taxonomy, self.engine.concepts)
        explicit_years = set(req["parsed"]["years"])
        for first, joiner, last in YEAR_PAIR.findall(question):
            a, b = sorted((int(first), int(last)))
            explicit_years.update((a, b))
            if joiner in "至到-—–~":
                explicit_years.update(range(a, b + 1))
        req["years"] = req["parsed"]["years"] = sorted(explicit_years)
        codes = list(dict.fromkeys(
            f"JTG{'/T' if suffix else ''} {re.sub(r'\s*[-—–]\s*', '-', number.upper())}-{year}"
            for suffix, number, year in STANDARD_PATTERN.findall(question)
        ))
        req["standard"] = codes[0] if len(codes) == 1 else None
        req["standard_cues"] = codes
        req["treatment_matches"] = match_treatments(
            question, self.engine.taxonomy, self.aliases, self.active_treatment_ids)
        req["parsed"]["treatment_ids"] = list(req["treatment_matches"])
        req["needs_cases"] = req["needs_cases"] or bool(re.search("可比工程|历史工程", question))
        req["opposite_comparison"] = bool(OPPOSITE_COMPARISON.search(question))
        req["structure_requested"] = bool(re.search("结构|构造物|厚度|分层", question))
        parsed = req["parsed"]
        req["summary_indicators_only"] = bool(
            parsed["indicators"] and not parsed["distresses"]
            and not re.search("PCI|破损|损坏|病害|裂缝|修补|明细", question, re.I)
        )
        return req

    def _fact_data(self, req):
        parsed = req["parsed"]
        key = canonical([parsed["route_ids"], parsed["route_ambiguous"], parsed["directions"], parsed["lane"],
                         parsed["stakes"], req["years"], req["cutoff"], req["opposite_comparison"]])
        if key in self.fact_cache:
            return self.fact_cache[key]
        segments = [] if parsed["route_ambiguous"] else resolve_segments(self.engine.db, parsed, None, 5)
        cutoff_year = int(req["cutoff"][:4]) if req["strict"] else 9999
        through_year = min(max(req["years"], default=9999), cutoff_year)
        data = facts(self.engine.db, segments, through_year, req["years"])
        if req["opposite_comparison"] and len(segments) == 1 and len(parsed["directions"]) == 1:
            segment = segments[0]
            types = {"PQI"}
            if "MQI" in parsed["indicators"]:
                types.add("MQI")
            if any(v.startswith("PCI") for v in parsed["indicators"]):
                types.update(("asphalt_PCI", "cement_PCI"))
            comparison = rows(self.engine.db, """select i.*, null as segment_id,
                'opposite_direction_comparison_only' as confidence_status
                from inspections i where route_id=? and direction_code=? and start_stake_m=? and end_stake_m=?
                and source_table_type in (select unnest(?)) and evaluation_year<=?
                and (not ? or evaluation_year in (select unnest(?::BIGINT[])))
                order by evaluation_year, source_table_type, lane_code, inspection_id""",
                [segment["route_id"], {"UP": "DOWN", "DOWN": "UP"}[segment["direction_code"]],
                 segment["start_stake_m"], segment["end_stake_m"], sorted(types), through_year,
                 bool(req["years"]), req["years"]])
            data["inspection_history"].extend(comparison)
        ids = sorted({r["source_record_id"] for r in data["inspection_history"]})
        categories = {}
        if ids:
            categories = dict(self.engine.db.execute(
                """select source_record_id, json_extract_string(raw_values_json, '$.构造物')
                   from source_records where source_record_id in (select unnest(?))""", [ids]
            ).fetchall())
        for row in data["inspection_history"]:
            row["structure_category"] = STRUCTURES.get(categories.get(row["source_record_id"]))
        structure_ids = sorted({r["structure_id"] for r in data["structures"]})
        if structure_ids:
            layers = defaultdict(list)
            for structure, role, thickness in self.engine.db.execute(
                """select structure_id, horizon_role, parsed_thickness_cm from structure_layers
                   where horizon_group='surface' and parsed_thickness_cm is not null
                   and structure_id in (select unnest(?)) order by structure_id, layer_order""",
                [structure_ids],
            ).fetchall():
                layers[structure].append([role, thickness])
            for row in data["structures"]:
                if layers.get(row["structure_id"]):
                    row["surface_layer_thickness_cm"] = layers[row["structure_id"]]
        for event in data["maintenance_history"]:
            # Locate the original sample row of the normalized candidate event.
            loc = event["sample_source_locator"]
            if loc and "!" in loc:
                sheet, cell = loc.rsplit("!", 1)
                row_number = re.fullmatch(r"[A-Z]+(\d+)", cell)
                if row_number:
                    refs = rows(self.engine.db, "select source_record_id from source_records where source_locator=?",
                                [f"{sheet}!R{row_number[1]}"])
                    if len(refs) == 1:
                        event["source_record_id"] = refs[0]["source_record_id"]
        excluded = []
        if req["strict"]:
            clocks = {
                "inspection_history": ("evaluation_year", "inspection_date"),
                "structures": ("effective_year", "effective_date"),
                "traffic": ("traffic_year", "traffic_date"),
                "maintenance_history": ("reported_year", "start_date"),
                "distress": ("evaluation_year", "inspection_date"),
            }
            for key_name, (year, date) in clocks.items():
                data[key_name], blocked = filter_records_as_of(
                    data[key_name], cutoff_year, req["cutoff"], valid_year_field=year, valid_date_field=date,
                    available_date_field="available_date",
                )
                excluded.extend(blocked)
        self.fact_cache[key] = (segments, data, excluded)
        return segments, data, excluded

    def facts(self, req):
        segments, data, excluded = self._fact_data(req)
        target_ids = {s["segment_id"] for s in segments}
        distress = defaultdict(list)
        for item in data["distress"]:
            distress[item["inspection_id"]].append(item)
        by_source = {}
        for kind in FACT_FIELDS:
            for row in data[kind]:
                if not row.get("source_record_id"):
                    continue
                card = compact_fact_card(kind, row, distress[row.get("inspection_id")])
                target = not req["years"] or row.get("evaluation_year") in req["years"]
                if kind == "structures":
                    priority = 0 if req["structure_requested"] or row["has_thickness_conflict"] else 3
                elif row.get("confidence_status") == "opposite_direction_comparison_only":
                    priority = 0
                elif kind == "inspection_history" and target and row.get("segment_id") in target_ids:
                    table = row.get("source_table_type")
                    if table in ("asphalt_PCI", "cement_PCI") and req["summary_indicators_only"]:
                        priority = 3
                    elif row.get("lane_code") and row.get("coverage_ratio", 0) >= 1:
                        priority = 0
                    elif table == "MQI" and "MQI" not in req["parsed"]["indicators"]:
                        priority = 4
                    else:
                        priority = 2
                else:
                    priority = 3 if kind == "maintenance_history" else 4
                key = (kind, card["source_id"])
                if key not in by_source or priority < by_source[key][0]:
                    by_source[key] = priority, card
        if req["strict"]:
            by_source["availability"] = (0, {"module": 1, "kind": "availability_filter",
                "source_id": None, "locator": None, "status": "strict_as_of",
                "text": f"截至{req['cutoff']}仅使用当时有可核实入档证据的资料。",
                "excluded_source_count": len({b["record"].get("source_record_id") for b in excluded} - {None}),
            })
        return list(by_source.values()), segments, data, excluded

    def norms(self, question, req, clause_adj=None):
        query = normative_search_query(question, self.engine.routes)
        limit = self.config["normative_candidate_limit"]
        use_adj = clause_adj is not None
        key = (query, req["standard"], req["cutoff"], req["strict"], use_adj)
        if key not in self.norm_cache:
            disk_key = fingerprint({
                "kind": "norm_search_v2",
                "index_sha": self.norm_index_sha,
                "edge_sha": self.edge_adj_sha if use_adj else None,
                "query": query,
                "standard": req["standard"],
                "cutoff": req["cutoff"],
                "strict": req["strict"],
                "limit": limit,
                "use_reranker": True,
                "include_pending_standards": False,
            })
            cached = self._disk_cache_get(disk_key)
            if cached is not None:
                self.norm_cache[key] = cached
                self.cache_stats["norm_hits"] += 1
            else:
                hits = self.index.search(query, standard=req["standard"], cutoff=req["cutoff"],
                                         strict=req["strict"], include_pending_standards=False,
                                         limit=limit, use_reranker=True,
                                         clause_adj=clause_adj, char_budget=None)
                self.norm_cache[key] = hits
                self._disk_cache_put(disk_key, "norm_search_v2", hits)
                self.cache_stats["norm_misses"] += 1
        hits = self.norm_cache[key]
        cited_tables = {norm(match[0]) for match in TABLE_CUE.finditer(query)}
        if cited_tables:
            hits = sorted(hits, key=lambda hit: norm(hit["clause_number"]) not in cited_tables)
            missing_tables = cited_tables - {norm(hit["clause_number"]) for hit in hits}
            if missing_tables and req["standard"]:
                exact = [
                    {"id": row["id"], "standard": row["standard_code"], "clause_number": row["clause_number"],
                     "locator": row["page_or_location"], "raw_text": row["raw_text"], "expansion_trace": None}
                    for row in self.index.clauses.values()
                    if row["clause_type"] == "table" and norm(row["clause_number"]) in missing_tables
                    and _clause_allowed_v2(row, self.index.standards, standard=req["standard"],
                                           cutoff=req["cutoff"], strict=req["strict"],
                                           include_pending_standards=False)
                ]
                hits = (exact + hits)[:limit]
        cards = []
        limit = self.config["normative_excerpt_chars"]
        tokens = Counter(self.index.tokenizer.tokenize(query))
        for rank, hit in enumerate(hits[:self.config["normative_card_limit"]]):
            raw_text = hit["raw_text"]
            snippet = raw_text
            if len(raw_text) > limit and self.clause_chunks[hit["id"]]:
                snippet = max(self.clause_chunks[hit["id"]], key=lambda c: sum(
                    (tokens & Counter(self.index.tokenizer.tokenize(c.text))).values()
                )).raw_excerpt
            card = {"module": 2, "kind": "normative_clause", "clause_id": hit["id"],
                    "standard": hit["standard"], "clause_number": hit["clause_number"],
                    "locator": hit["locator"], "text": _excerpt(snippet, limit)}
            if card["text"] != raw_text:
                card["is_excerpt"] = True
            if hit["expansion_trace"]:
                card["expansion_trace"] = hit["expansion_trace"]
            cards.append((1 if rank < 6 else 2, card))
        return cards, hits

    def _rule_inputs(self, question, req, segments, data):
        parsed = req["parsed"]
        public = req["public_features"]
        qualification_fields = self.settings.get("rule_qualification", {}).get("fields", {})
        values = {key: value for key, value in public.items() if key in self.engine.fields or key in qualification_fields}
        if parsed["route_ids"] and not parsed["route_ambiguous"] or "高速公路" in question:
            values.setdefault("highway_grade", "expressway")
        target_year = max(req["years"], default=0)
        target = [r for r in data.get("inspection_history", []) if r["source_table_type"] == "PQI"
                  and r.get("lane_code") and r.get("coverage_ratio", 0) >= 1
                  and r["evaluation_year"] == target_year]
        if len(segments) != 1 or not parsed["lane"] or len(parsed["directions"]) != 1:
            target = []
        aligned = data.get("structures", [])
        structures = [r for r in aligned if r.get("coverage_ratio", 0) >= 1] if len(segments) == 1 else []
        pavement = _value(target, "pavement_type") or _value(structures, "pavement_type")
        category = _value(target, "structure_category") or _value(structures, "structure_category")
        if not req["strict"]:
            scoped = question if not parsed["stakes"] else ""
            pavement = pavement or public.get("pre_pavement_type")
            if not pavement and "沥青" in scoped and "水泥" not in scoped:
                pavement = "asphalt"
            if not pavement and "水泥混凝土" in scoped and "沥青" not in scoped:
                pavement = "cement_concrete"
            category = category or public.get("pre_structure_category")
        values.update({k: v for k, v in {"pavement_type": pavement, "structure_category": category}.items()
                       if v is not None and k not in values})
        stages = [stage for term, stage in (("预防养护", "preventive"), ("功能性修复", "functional_rehab"),
                                            ("结构性补强", "structural_rehab"), ("一般养护", "general_maintenance"))
                  if term in question]
        if len(stages) == 1:
            values.setdefault("maintenance_stage", stages[0])
        thickness = re.search(r"(?:拟铺厚度(?:为)?|设计厚度(?:为)?|拟(?:加铺|铺筑|铣刨重铺))\s*"
                              r"(\d+(?:\.\d+)?)\s*(mm|cm)\b", question, re.I)
        if thickness:
            values.setdefault("treatment_thickness_cm", {"value": float(thickness[1]) /
                              (10 if thickness[2].lower() == "mm" else 1), "unit": "cm"})
        for metric in METRICS:
            column = "pci" if metric == "pci_standard" else metric
            if column not in self.engine.fields:
                continue
            metric_value = _value(target, metric)
            previous = public.get("pre_" + metric) if not req["strict"] else None
            if previous is not None and (not target or metric_value == previous):
                metric_value = previous
            if metric_value is not None:
                values.setdefault(column, {"value": metric_value, "unit": self.engine.fields[column]["unit"]})
        sources = {r["source_record_id"] for r in [*target, *structures]}
        return values, sorted(sources)

    def rules(self, question, req, segments, data):
        cards, gaps = [], []
        values, sources = self._rule_inputs(question, req, segments, data)
        q = self.settings.get("rule_qualification", {})
        time = {"cutoff": req["cutoff"], "standard": req["standard"], "strict": req["strict"],
                "qualification": q}
        for treatment, match in req["treatment_matches"].items():
            verdict = rule_engine.infer(treatment, values, self.approved_rules, self.engine.fields, **time)
            if not verdict["rules"]:
                continue
            candidate_only = match["candidate_only"] or values.get("structure_category") in ("bridge", "tunnel")
            candidate_only = candidate_only or bool(re.search("桥面|桥梁|隧道", question))
            for rule in verdict["rules"]:
                checks = [{k: c[k] for k in ("field", "operator", "actual", "expected", "unit", "reason", "result")
                           if c.get(k) is not None} for c in rule["checks"]]
                cards.append({"module": 3, "kind": "approved_rule", "treatment_id": treatment,
                              "rule_id": rule["rule_id"], "status": verdict["status"],
                              "candidate_only": candidate_only, "modality": rule["modality"],
                              "matched": rule["matched"], "missing_scope": rule["missing_scope"],
                              "standard": rule["standard"], "clause_id": rule["clause_id"],
                              "source_id": rule["source_id"], "locator": rule["locator"],
                              "premise_source_ids": sources, "checks": checks})
            gap = derived_rules.evaluate_dk07_missing_evidence(
                segments[0]["segment_id"] if len(segments) == 1 else treatment, treatment, values,
                self.approved_rules, self.engine.fields, q, as_of_date=req["cutoff"],
                standard=req["standard"], mode="strict_as_of" if req["strict"] else "retrospective",
                rule_version=self.dk_versions["DK07"],
            )
            if gap["derivation_status"] == "derived":
                gaps.append(_derived_card(gap))
        return cards, gaps

    def derive(self, question, req, segments, data, excluded):
        cards = []
        if req["strict"] and excluded:
            blocked = [b["record"] for b in excluded]
            cards.append(_gap_card("strict_availability_gate", blocked,
                                  dict(Counter(b["reason"] for b in excluded)),
                                  {"cutoff": req["cutoff"]}, strict=True))
        structures = data.get("structures", [])
        inspections = data.get("inspection_history", [])
        events = [r for r in data.get("maintenance_history", []) if r.get("source_record_id")]
        distress = defaultdict(list)
        for item in data.get("distress", []):
            if item.get("measured_value") is not None:
                distress[item["inspection_id"]].append(item)
        scope = {"mode": "strict_as_of" if req["strict"] else "retrospective",
                 "as_of_year": int(req["cutoff"][:4]) if req["strict"] else max(req["years"], default=9999),
                 "as_of_date": req["cutoff"]}
        for segment in segments:
            sid = segment["segment_id"]
            observed = [r for r in inspections if r["segment_id"] == sid]
            structure = [r for r in structures if r["segment_id"] == sid]
            history = [r for r in events if r["segment_id"] == sid]
            if re.search("PSSI|结构强度", question, re.I):
                missing = [r for r in observed if r["source_table_type"] == "PQI" and r.get("pssi") is None]
                if missing:
                    cards.append(_gap_card("pssi_field_gap", missing, {"pssi": None},
                                           {"years": req["years"]}, strict=req["strict"]))
            if re.search("车道|MQI", question, re.I):
                no_lane = [r for r in observed if not r.get("lane_code") and r["source_table_type"] == "MQI"]
                no_lane += structure if re.search("结构|台账|厚度", question) else []
                if no_lane:
                    cards.append(_gap_card("lane_field_gap", no_lane, {"lane_code": None},
                                           {"years": req["years"]}, strict=req["strict"]))
            for domain, records in (("structure_thickness", structure),
                                    ("mqi_direction", [r for r in observed if r["source_table_type"] == "MQI"]),
                                    ("maintenance_event", history)):
                if records:
                    result = derived_rules.evaluate_dk06_record_conflict(
                        sid, records, domain, **scope, rule_version=self.dk_versions["DK06"])
                    if result["derivation_status"] == "conflict" or (
                        domain == "structure_thickness" and re.search("厚度.*(?:一致|合计)|分层.*核算", question)
                    ):
                        cards.append(_derived_card(result))

            def pairs(table_types):
                by_year = defaultdict(list)
                for row in observed:
                    if row["source_table_type"] in table_types and row.get("lane_code") == segment["lane_code"]:
                        by_year[row["evaluation_year"]].append(row)
                return [(by_year[a][0], by_year[b][0]) for a, b in pairwise(sorted(by_year))
                        if len(by_year[a]) == len(by_year[b]) == 1]

            if len(req["years"]) >= 2:
                for name in req["parsed"]["indicators"]:
                    metric = name.lower()
                    if metric == "pci_std":
                        metric = "pci_standard"
                    if metric not in derived_rules.INDICATOR_META:
                        continue
                    tables = derived_rules.INDICATOR_META[metric][1]
                    candidate_pairs = pairs({"PQI"} & tables) or pairs(tables - {"MQI", "PQI"})
                    for before, after in candidate_pairs:
                        for dk, fn in (("DK01", derived_rules.evaluate_dk01_comparable),
                                       ("DK02", derived_rules.evaluate_dk02_observed_delta)):
                            cards.append(_derived_card(fn(sid, before, after, metric, **scope,
                                                          rule_version=self.dk_versions[dk])))
                if req["parsed"]["distresses"] and re.search("重复|新发|新记录|连续|变化", question):
                    for before, after in pairs({"asphalt_PCI", "cement_PCI"}):
                        for code in req["parsed"]["distresses"]:
                            for dk, fn in (("DK03", derived_rules.evaluate_dk03_repeated_distress),
                                           ("DK04", derived_rules.evaluate_dk04_newly_recorded_distress)):
                                result = fn(sid, before, after, distress[before["inspection_id"]],
                                            distress[after["inspection_id"]], code, **scope,
                                            rule_version=self.dk_versions[dk])
                                cards.append(_derived_card(result))
                if re.search("期间|之间|先后|养护前后", question):
                    for before, after in pairs({"PQI"}):
                        for event in history:
                            if before["evaluation_year"] <= event["reported_year"] <= after["evaluation_year"]:
                                result = derived_rules.evaluate_dk05_event_between(
                                    sid, before, after, event, **scope, rule_version=self.dk_versions["DK05"])
                                cards.append(_derived_card(result))
        return list({canonical(card): card for card in cards}.values())

    def case_features(self, req, data):
        """Return the query's pre-maintenance features for retrieval and blinded case review."""
        features = dict(req["public_features"])
        pqi = [r for r in data.get("inspection_history", []) if r["source_table_type"] == "PQI"]
        if pqi:
            row = max(pqi, key=lambda r: r["evaluation_year"])
            raw = self.source(row["source_record_id"])["raw"]
            features.update({
                "pre_pavement_type": row["pavement_type"],
                "pre_structure_category": {"路基": "subgrade", "桥梁": "bridge", "隧道": "tunnel"}.get(
                    raw.get("构造物"), "unknown"),
                **{"pre_" + k: row.get(k) for k in ("pci_standard", "rqi", "rdi", "sri")},
                "pre_distress_observation_status": row["distress_observation_status"],
            })
            if data.get("structures"):
                features["pre_base_category"] = data["structures"][0].get("base_category")
            ins_ids = {r["inspection_id"] for r in data["inspection_history"] if r["evaluation_year"] == row["evaluation_year"]}
            features["pre_distress_items"] = [
                {k: r.get(k) for k in ("distress_code", "severity", "unit", "measured_value", "is_patch_trace")}
                for r in data.get("distress", []) if r["inspection_id"] in ins_ids
            ]
        return features

    def cases(self, question, req, data):
        from pavement_knowledge.retrieval.similarity import search_cases
        from pavement_knowledge.retrieval.text import semantic_text

        features = self.case_features(req, data)
        if not req["needs_cases"]:
            return [], [], {"not_requested": 1}
        if not any(k.startswith("pre_") for k in features):
            return [{"module": 4, "kind": "case_search_status",
                     "text": "查询工况不足，需提供前测构造物、路面类型、指标或病害。"}], [], {"missing_query_features": 1}
        if req["strict"]:
            return [{"module": 4, "kind": "case_search_status",
                     "text": f"严格截止日{req['cutoff']}。案例库未有可核实的入档日期，未知可用性的候选已排除。"}], [], {
                "unknown_availability": len(self.engine.cases)}
        key = canonical(features)
        if key not in self.case_cache:
            phrase = semantic_text(features)
            if phrase not in self.engine.index.semantic:
                vec_key = fingerprint({"kind": "case_vec_v2", "index_sha": self.case_index_sha, "phrase": phrase})
                cached_vec = self._disk_cache_get(vec_key)
                if cached_vec is not None:
                    self.engine.index.semantic[phrase] = cached_vec
                    self.cache_stats["case_vec_hits"] += 1
                else:
                    vec = self.engine.index.vector(phrase)
                    vec_list = vec.tolist() if hasattr(vec, "tolist") else list(vec)
                    self.engine.index.semantic[phrase] = vec_list
                    self._disk_cache_put(vec_key, "case_vec_v2", vec_list)
                    self.cache_stats["case_vec_misses"] += 1
            query = {"retrospective_pre_state_features": features, "decision_time_retrieval_features": {}}
            found, skipped = search_cases(
                query, self.engine.cases.values(), self.settings,
                self.engine.index.semantic, "unit_subcase", None, "retrospective", 10, False,
            )
            self.case_cache[key] = found, skipped
        found, skipped = deepcopy(self.case_cache[key])
        cards = []
        for h in found[:5]:
            case = self.engine.cases[h["case_id"]]
            cards.append({
                "module": 4, "kind": "historical_case", "case_id": h["case_id"],
                "group": h["case_group_id"], "locator": h["locator"],
                "pre_state": {k: v for k, v in case["retrospective_pre_state_features"].items()
                              if k.startswith("pre_") or k in ("before_eval_year", "route_id", "segment_id",
                                                               "direction_code", "lane_code", "start_stake_m", "end_stake_m")},
                "source_id": case["provenance"]["primary_source_record_id"],
                "historical_measure": case["historical_action_and_post_observations"]["raw_measure_name"],
                "note": "养护标注年前测代理，非确认施工日；前测用于匹配，历史措施仅供调阅。",
            })
        if not found:
            cards.append({"module": 4, "kind": "case_search_status",
                          "text": "冻结库的当前检索条件下未找到合格候选，不能推断工程上无可比案例。"})
        return cards, found, skipped

    def source(self, rid):
        # Inherited case retrieval only requires this one source column.
        observed = rows(self.engine.db, """select json_extract_string(raw_values_json, '$.构造物') as 构造物
                                          from source_records where source_record_id=?""", [rid])
        return {"raw": observed[0]}

    def retrieve(self, item, method):
        start = perf_counter()
        question = item["question"]
        req = self.request(question)
        allowed = METHODS_V2[method]
        data, excluded, segments, hits, ranked, skips = {}, [], [], [], [], {}
        candidates = []
        if 1 in allowed:
            fact_cards, segments, data, excluded = self.facts(req)
            candidates.extend(fact_cards)
        if 2 in allowed:
            norm_cards, hits = self.norms(question, req, clause_adj=self.adj if 3 in allowed else None)
            candidates.extend(norm_cards)
        if 3 in allowed:
            rules, gaps = self.rules(question, req, segments, data)
            deductions = self.derive(question, req, segments, data, excluded) + gaps
            candidates.extend((1, card) for card in rules)
            candidates.extend((1 if i == 0 else 2, card) for i, card in enumerate(deductions))
        if 4 in allowed:
            case_data = data
            if req["opposite_comparison"] and data:
                case_data = dict(data, inspection_history=[r for r in data["inspection_history"]
                                                           if r["segment_id"] is not None])
            case_cards, ranked, skips = self.cases(question, req, case_data)
            for i, card in enumerate(case_cards[:self.config["case_card_limit"]]):
                if "pre_state" in card:
                    pre = card["pre_state"]
                    card["pre_state"] = {k: pre[k] for k in (*SCOPE_FIELDS, "before_eval_year",
                        "pre_pavement_type", "pre_structure_category", "pre_base_category",
                        "pre_pci_standard", "pre_rqi", "pre_rdi", "pre_sri", "pre_pqi",
                        "pre_distress_observation_status") if pre.get(k) is not None}
                    items = pre.get("pre_distress_items") or []
                    if items:
                        card["pre_state"]["distress_sample"] = [
                            [d["distress_code"], d["severity"], d["measured_value"], d["unit"], d["is_patch_trace"]]
                            for d in items[:3]]
                        card["pre_state"]["distress_item_count"] = len(items)
                    card.pop("group", None)
                    card["note"] = "标注年前测代理，仅供调阅"
                candidates.append((1 if i < 2 else 2, card))
        cards = pack_evidence(candidates, self.quotas, self.config["evidence_budget"],
                              self.config["background_soft_cap"])
        return {"id": item["id"], "method": method, "question": question,
                "instructions": item["instructions"], "allowed_modules": allowed, "calls": list(allowed),
                "request": req, "cards": cards, "evidence_chars": len(canonical(cards)),
                "retrieval_ms": round((perf_counter() - start) * 1000, 2),
                "clause_candidates": [{"id": h["id"], "locator": h["locator"]} for h in hits],
                "case_candidates": ranked, "case_filter_counts": skips,
                "approved_edges": sum(e["review_status"] == "approved" for e in self.edges)}


def require_deepseek_authorization(root):
    frozen = root / "results/research/four_module_evaluation"
    consent = json.loads((frozen / "external_api_authorization.json").read_text(encoding="utf-8"))
    if not (consent.get("authorized") is True and consent.get("raw_file_upload") is False
            and consent.get("provider") == "DeepSeek"):
        raise RuntimeError("DeepSeek authorization for de-identified snippets is required")
    key = (frozen / ".privacy_key").read_bytes()
    if not key:
        raise RuntimeError("The evaluation privacy key is empty")
    return key


def evaluation_model_v2(root, tokens):
    from pavement_knowledge.llm.deepseek_client import build_deepseek_chat_model

    model = build_deepseek_chat_model(root, temperature=0, timeout=90, max_tokens=tokens)
    if model is None:
        raise RuntimeError("DeepSeek is not configured")
    # Surface the first transport failure so the Stage 2 scheduler can stop.
    if getattr(model, "root_client", None) is not None:
        model.root_client.max_retries = 0
    return model.bind(response_format={"type": "json_object"}, seed=42)


def sanitize_evaluation_v2(root, body):
    privacy = EvaluationPrivacy(body, identity_key=require_deepseek_authorization(root))
    for card in body.get("evidence", []):
        if card.get("locator"):
            privacy.add(card["locator"], "来源")
    text = canonical(body)
    for ident in re.findall(r"\b(?:STR_|MEVT_|TRF_|DIST_|DRV_|SRC_)[A-Z0-9_]+", text, re.I):
        privacy.add(ident, "记录")
    sanitized = privacy.transform(body)
    return privacy, sanitized, privacy.audit(sanitized)


def invoke_evaluation_v2(root, model, body, prompt, calls, schema=None):
    """Authorize, de-identify, audit, and record one evaluation transport."""
    from langchain_core.messages import HumanMessage, SystemMessage
    from pavement_knowledge.llm.deepseek_client import _extract_json_text
    from scripts.experiments.repair_evaluation_identity_frame import restore_reply

    privacy, sanitized, audit = sanitize_evaluation_v2(root, body)
    if schema is not None:
        prompt += " 严格按此JSON Schema输出合法JSON，不用Markdown围栏。" + canonical(privacy.transform(schema))
    privacy.audit(prompt)
    start = perf_counter()
    message = model.invoke([SystemMessage(content=prompt), HumanMessage(content=canonical(sanitized))])
    calls.append({"input_sha256": fingerprint(sanitized), "privacy_audit": audit,
                  "duration_ms": round((perf_counter() - start) * 1000, 2),
                  "usage": message.usage_metadata, "model": message.response_metadata.get("model_name")})
    try:
        reply = json.loads(_extract_json_text(message.content))
    except (TypeError, json.JSONDecodeError) as exc:
        raise EvaluationReplyError(f"Invalid evaluation JSON: {exc}") from exc
    if not isinstance(reply, dict):
        raise EvaluationReplyError("Evaluation reply must be a JSON object")
    return restore_reply(privacy.transform(reply, restore=True), body)


def answer_context_v2(root, context, *, chat=None, calls=None):
    """Stage 2 only. Every request, including a repair, is audited before transport."""
    require_deepseek_authorization(root)
    if chat is None:
        model = evaluation_model_v2(root, 1100)

        def chat(body, prompt, *, tokens, calls):
            return invoke_evaluation_v2(root, model, body, prompt, calls)

    payload = {"question": context["question"], "instructions": context["instructions"],
               "evidence": context["cards"]}
    if calls is None:
        calls = []

    def repair(previous, detected_state, reason):
        return chat(payload | {"previous_reply": previous, "text_state_signal": detected_state, "check": reason},
                    ANSWER_PROMPT_V2 + " 请复核上次答复的正文与state，只修复题问范围内的矛盾。",
                    tokens=1100, calls=calls)

    raw = chat(payload, ANSWER_PROMPT_V2, tokens=1100, calls=calls)
    final = validate_and_repair_state_consistency(raw, question=context["question"],
                                                   controlled=any(c["kind"] == "controlled_input"
                                                                  for c in context["cards"]), repair=repair)
    return final | {"raw_reply": raw, "calls": calls}
