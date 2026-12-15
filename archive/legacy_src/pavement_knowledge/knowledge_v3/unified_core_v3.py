"""One offline routing, cutoff and execution path for HTTP and experiments."""

from collections import defaultdict
from dataclasses import asdict, dataclass
from functools import cached_property
import json
import re
from typing import Literal

import duckdb
from pydantic import Field, StrictBool, StrictInt
from rank_bm25 import BM25Okapi

from pavement_knowledge.evaluation.four_module_v2 import match_treatments
from pavement_knowledge.knowledge_extraction.standard_graph_sources import file_hash
from pavement_knowledge.reasoning import derived_rules as dk
from pavement_knowledge.retrieval.case_rankers import run_case_ranker
from pavement_knowledge.retrieval.chunking import DomainTokenizer
from pavement_knowledge.retrieval.normative_index_v2 import _clause_allowed_v2
from pavement_knowledge.retrieval.query_parser import parse
from pavement_knowledge.retrieval.structured import facts, resolve_segments, rows
from pavement_knowledge.retrieval.text import tokens
from pavement_knowledge.schemas.knowledge import KnowledgeRequest, Measurement, Number

from . import CONFIG, ROOT, SNAPSHOT, encode, read_jsonl, read_yaml
from .clause_relations_v3 import derive_clause_conflicts
from .evidence_packer_v3 import overlaps_request, pack_evidence_v3, unresolved_mapping
from .grounding_v3 import render_structured_answer_v3, verify_answer_grounding_v3
from .normative_snapshot_v3 import digest
from .rule_registry_v3 import evaluate_rules_v3, load_registry_v3


class KnowledgeRequestV3(KnowledgeRequest):
    allowed_modules: tuple[Literal[1, 2, 3, 4], ...] = (1, 2, 3, 4)
    include_pending_standards: StrictBool = False
    direction_code: Literal["UP", "DOWN"] | None = None
    lane_code: str | None = Field(None, pattern="^[A-Za-z0-9]+$")
    metric: str | None = Field(None, pattern="^[A-Za-z_]+$")
    char_budget: StrictInt | None = Field(None, ge=0)
    inputs: dict[str, StrictBool | Number | str | Measurement | list[Number | Measurement] | None] = Field(
        default_factory=dict, max_length=50)


@dataclass(frozen=True)
class TemporalContext:
    request_cutoff: str | None
    case_decision_cutoff: str | None
    effective_as_of_date: str
    effective_as_of_year: int
    calendar_year: int
    annual_cutoff_year: int

    @classmethod
    def resolve(cls, request_cutoff, case_year):
        case_cutoff = f"{case_year:04}-12-31" if case_year else None
        effective = min(request_cutoff or "9999-12-31", case_cutoff or "9999-12-31")
        year = int(effective[:4])
        return cls(request_cutoff, case_cutoff, effective, year, year, year - int(effective[5:] < "12-31"))

    def visible(self, row, year_field):
        dates = [str(row[k])[:10] for k in ("inspection_date", "available_date", "end_date")
                 if row.get(k) and re.fullmatch(r"\d{4}-\d{2}-\d{2}", str(row[k])[:10])]
        if dates:
            return row[year_field] <= self.calendar_year and max(dates) <= self.effective_as_of_date
        return row[year_field] <= self.annual_cutoff_year


def _redact_annotations(row, cutoff_year):
    # Free-text histories are backfilled. Keep only wholly dated, in-scope entries.
    raw = row.get("maintenance_history_raw") or ""
    entries = re.split(r"[,，;；\n]", raw)
    if all(re.match(r"^(?:19|20)\d{2}年.", entry.strip()) and int(entry.strip()[:4]) <= cutoff_year
           and not re.search(r"(?:19|20)\d{2}", entry.strip()[5:]) for entry in entries):
        return
    row.pop("maintenance_history_raw", None)
    row.pop("maintenance_history_status", None)
    flags = [flag for flag in (row.get("quality_flags") or "").split(";") if flag and not flag.startswith("maint_")]
    row.update(quality_flags=";".join(flags), has_quality_flag=bool(flags))


def _engineering_facts(db, segments, ctx, strict, target):
    cutoff = ctx.effective_as_of_date if strict else None
    data = facts(db, segments, ctx.annual_cutoff_year, [], cutoff)
    years = {"inspection_history": "evaluation_year", "traffic": "traffic_year",
             "maintenance_history": "reported_year"}
    if ctx.annual_cutoff_year < ctx.calendar_year:
        # Only precisely dated current-year records can supplement completed years.
        dated = facts(db, segments, ctx.calendar_year, [ctx.calendar_year], cutoff)
        for key, field in years.items():
            data[key].extend(r for r in dated[key] if r[field] == ctx.calendar_year and ctx.visible(r, field))
        data["distress"].extend(dated["distress"])
    for key, field in years.items():
        data[key] = [r for r in data[key] if ctx.visible(r, field) and overlaps_request(r, target)]
    data["structures"] = [r for r in data["structures"] if overlaps_request(r, target)]
    for row in data["inspection_history"]:
        row.update(source_start_m=row["start_stake_m"], source_end_m=row["end_stake_m"])
        _redact_annotations(row, ctx.annual_cutoff_year)
    ids = {r["inspection_id"] for r in data["inspection_history"]}
    data["distress"] = [r for r in data["distress"] if r["inspection_id"] in ids]
    return data


def redact_for_cloud_v3(payload, *, public_chunks=None):
    """Reconstruct from trusted snapshot text. Never forward free text or caller metadata."""
    safe = []
    for card in payload.get("cards", []):
        if card.get("privacy_scope") != "public_normative" or card.get("kind") != "normative_clause":
            continue
        if not re.fullmatch(r"E[1-9]\d*", str(card.get("id", ""))):
            continue
        chunk = (public_chunks or {}).get(card.get("chunk_id"))
        if chunk and chunk["review_status"] == "approved" and card.get("text") == chunk["text"]:
            safe.append({"id": card["id"], "text": chunk["text"], "standard_code": chunk["standard_code"],
                         "clause_number": chunk["clause_number"]})
    return {"cards": safe}


def _derived(segments, data, ctx, q, trace):
    result = []
    kw = dict(mode=q.knowledge_time_mode, as_of_year=ctx.effective_as_of_year, as_of_date=ctx.effective_as_of_date)
    for segment in segments:
        sid = segment["segment_id"]
        inspections = [i for i in data["inspection_history"] if i["segment_id"] == sid]
        lane = [i for i in inspections if i["confidence_status"] == "verified_lane_unit"]
        events = [e for e in data["maintenance_history"] if e["segment_id"] == sid]
        for table in sorted({i["source_table_type"] for i in lane}):
            history = [i for i in lane if i["source_table_type"] == table]
            if len(history) < 2:
                continue
            before, after = history[-2:]
            indicator = "pqi" if table == "PQI" else "pci_standard"
            result.append(dk.evaluate_dk01_comparable(sid, before, after, indicator, **kw))
            result.append(dk.evaluate_dk02_observed_delta(sid, before, after, indicator, **kw))
            if table == "PQI":
                for event in events:
                    result.append(dk.evaluate_dk05_event_between(sid, before, after, event, **kw))
            else:
                b, a = ([d for d in data["distress"] if d["inspection_id"] == i["inspection_id"]
                         and d["measured_value"] is not None] for i in (before, after))
                for code in sorted({d["distress_code"] for d in b + a if not d["is_patch_trace"]}):
                    for fn in (dk.evaluate_dk03_repeated_distress, dk.evaluate_dk04_newly_recorded_distress):
                        result.append(fn(sid, before, after, b, a, code, **kw))
        for domain, records in (("structure_thickness", [s for s in data["structures"] if s["segment_id"] == sid]),
                                ("mqi_direction", [i for i in inspections if i["source_table_type"] == "MQI"]),
                                ("maintenance_event", events)):
            if records:
                result.append(dk.evaluate_dk06_record_conflict(sid, records, domain, **kw))
    # Reuse the scoped verdict. Re-running the legacy aggregator would recreate
    # cross-stage conflicts and bypass the WP1 edition scope.
    for verdict in trace:
        treatment = verdict["treatment_id"]
        rules = [r for r in verdict["rules"] if r["modality"] != "recommendation"]
        gap = verdict["missing_fields"] if verdict["status"] == "insufficient_information" else []
        result.append(dk._make_assertion(
            rule_id="DK07", rule_version="1.0", subject_id=segments[0]["segment_id"] if len(segments) == 1 else treatment,
            predicate="missing_required_evidence", value=gap if rules else None, unit="field_list",
            premise_ids=[r["rule_id"] for r in rules],
            source_ids=[ref for r in rules for ref in (r["source_id"], r["clause_id"])],
            time_scope={"as_of_date": ctx.effective_as_of_date, "treatment_id": treatment},
            knowledge_time_mode=q.knowledge_time_mode,
            derivation_status=("derived" if gap else "not_applicable") if rules else "unknown",
            quality_status=("verified_normative_evidence_gap" if gap else "rule_resolved") if rules else "no_rule_in_scope",
            reason="audited_rule_requires_missing_inputs" if rules and gap else "no_required_gap_established"))
    return result


def _resolve_inputs(data, target, inputs, conflicts):
    lane = [r for r in data["inspection_history"] if r["confidence_status"] == "verified_lane_unit"
            and r["evaluation_year"] == target["year"]]
    if lane:
        inputs.setdefault("highway_grade", "expressway")
    if len({r["pavement_type"] for r in lane}) == 1:
        observed = lane[0]["pavement_type"]
        if inputs.get("pavement_type") not in (None, observed):
            conflicts.append(dict(field="pavement_type", supplied=inputs["pavement_type"], observed=observed))
        inputs["pavement_type"] = observed
    for field in ("pci", "rqi", "rdi", "sri"):
        key = "pci_standard" if field == "pci" else field
        pool = [r for r in lane if (r["source_table_type"].endswith("PCI") if field == "pci"
                                   else r["source_table_type"] == "PQI") and r[key] is not None]
        values = {r[key] for r in pool}
        if len(values) > 1:
            conflicts.append(dict(state="same_caliber_conflict", field=key, values=sorted(values),
                                  sources=[r["inspection_id"] for r in pool]))
        elif pool:
            inputs.setdefault(field, {"value": pool[0][key], "unit": "index_0_100"})
    readings = [v for s in data["structures"] if s["structure_category"] == "bridge"
                for v in (s["surface_thickness_cm"], s["parsed_surface_layers_sum_cm"]) if v is not None]
    if len(set(readings)) > 1:
        key = "original_asphalt_paving_thickness_cm"
        supplied = inputs.get(key)
        if supplied is not None:
            readings.extend(supplied if isinstance(supplied, list) else [supplied])
        inputs[key] = readings


def _answer_state(trace, cards, metric, multi_segment):
    claims = []
    for result in trace:
        if result["candidate_only"]:
            continue
        ids = [c["id"] for c in cards if c.get("treatment_id") == result["treatment_id"]]
        if ids and len(ids) == len(result["rules"]):
            status = result["status"]
            if result.get("recommendation_status") in ("met", "not_met"):
                status = result["recommendation_status"]
            claims.append(dict(treatment_id=result["treatment_id"], evidence_ids=ids, status=status))
    if claims:
        return {"claims": claims}
    if metric:
        observations = []
        for card in cards:
            if card["priority"] == 1 and card["kind"] == "inspection_history" and card.get(metric) is not None:
                if unresolved_mapping(card):
                    return {"abstain": True}
                keys = ("id", "evaluation_year", "route_id", "direction_code", "lane_code", "source_table_type",
                        "source_start_m", "source_end_m", "segment_id")
                observation = {k: card.get(k) for k in keys}
                observations.append(dict(observation, metric=metric, value=card[metric]))
        if observations:
            if multi_segment or len(observations) > 1:
                return {"observations": observations}
            return {"observation": observations[0]}
    elif not trace:
        for card in cards:
            if card["kind"] == "normative_clause":
                return {"standard_reference": {k: card[k] for k in ("id", "standard_code", "clause_number")}}
    return {"abstain": True}


class KnowledgeCoreV3:
    def __init__(self, root=ROOT):
        self.root = root
        self.config = read_yaml(root / CONFIG)
        self.registry = load_registry_v3(root)
        self.directory = root / SNAPSHOT
        self.manifest = json.loads((self.directory / "snapshot_manifest.json").read_text())
        snapshot_id = self.manifest.pop("snapshot_id")
        if digest(encode(self.manifest)) != snapshot_id or snapshot_id != self.registry["snapshot_id"]:
            raise ValueError("Snapshot and executable registry do not match")
        self.standards = self.manifest["standards"]
        self.clauses = {c["id"]: c for c in self._read("clauses_v3.jsonl")}
        self.chunks = {c["chunk_id"]: c for c in self._read("chunks_v3.jsonl")}
        self.by_parent = defaultdict(list)
        for chunk in self.chunks.values():
            self.by_parent[chunk["clause_id"]].append(chunk)
        self.taxonomy = read_yaml(root / "ontology/treatment_taxonomy.yaml")["treatments"]
        self.taxonomy.extend(dict(id=tid, standard_name=name, aliases=[])
                             for name, tid in self.config["supplemental_aliases"].items())
        self.aliases = read_yaml(root / "configs/research/treatment_aliases_v2.yaml")
        self.active_ids = {r["treatment_id"] for r in self.registry["rules"] if r["active"]}
        self.aliases["uncovered"] = [name for name in self.aliases["uncovered"]
                                     if name not in self.config["supplemental_aliases"]]
        self.concepts = read_yaml(root / "ontology/concept_dictionary.yaml")
        self.settings = read_yaml(root / "configs/retrieval_weights.yaml")
        self.profiles = read_yaml(root / "configs/research/protocol.yaml")["case_retrieval_p13"]["task_profiles"]
        self.db_path = str(root / "databases/pavement_knowledge.duckdb")

    def _read(self, name):
        path = self.directory / name
        if file_hash(path) != self.manifest["outputs_sha256"][name]:
            raise ValueError(f"Snapshot drift: {name}")
        return read_jsonl(path)

    @cached_property
    def cases(self):
        cases = {c["case_id"]: c for c in read_jsonl(self.root / "data/processed/maintenance_cases.jsonl")}
        with duckdb.connect(self.db_path, read_only=True) as db:
            years = db.execute("""SELECT c.case_id, greatest(c.after_eval_year,p.evaluation_year,i.evaluation_year)
                FROM maintenance_cases c LEFT JOIN inspections p ON c.after_pqi_inspection_id=p.inspection_id
                LEFT JOIN inspections i ON c.after_pci_inspection_id=i.inspection_id ORDER BY c.case_id""").fetchall()
        for cid, year in years:
            cases[cid]["outcome_year"] = year
        for case in cases.values():
            if case["parent_case_id"] and case["outcome_year"]:
                parent = cases[case["parent_case_id"]]
                parent["outcome_year"] = max(parent["outcome_year"] or 0, case["outcome_year"])
        return cases

    def _cases(self, q, ctx):
        if q.case_id:
            if ctx.effective_as_of_date < ctx.case_decision_cutoff:
                return [], "pre_state_unavailable"
            query = self.cases[q.case_id]
        elif q.features:
            features = q.features.model_dump(exclude_none=True)
            query = dict(retrospective_pre_state_features=features, decision_time_retrieval_features=features)
        else:
            return [], "not_requested"
        matches, _, _ = run_case_ranker(q.case_ranker, query, list(self.cases.values()), self.settings,
                                        self.profiles, {}, query_text=q.text, level=q.level,
                                        cutoff=ctx.effective_as_of_date, mode=q.knowledge_time_mode,
                                        limit=q.limit, cross_road=q.cross_road)
        for case in matches:
            case["outcome_year"] = self.cases[case["case_id"]]["outcome_year"]
        return matches, "ok" if matches else "no_eligible_cases"

    @cached_property
    def lexical_index(self):
        return tokens, BM25Okapi([tokens(c["text"]) for c in self.chunks.values()])

    @cached_property
    def domain_index(self):
        tokenize = DomainTokenizer(self.root).tokenize
        return tokenize, BM25Okapi([tokenize(c["text"]) for c in self.chunks.values()])

    @cached_property
    def adjacency(self):
        nodes = {n["id"] for n in self._read("graph_nodes_v3.jsonl")}
        adj = defaultdict(list)
        for edge in self._read("graph_edges_v3.jsonl"):
            if edge["review_status"] == "approved":
                if edge["from_clause_id"] not in nodes or edge["to_clause_id"] not in nodes:
                    raise ValueError("Dangling reviewed edge")
                adj[edge["from_clause_id"]].append(edge)
        return adj

    def _normative(self, q, ctx, inputs):
        def allowed(cid):
            return _clause_allowed_v2(self.clauses[cid], self.standards, cutoff=ctx.effective_as_of_date,
                                      standard=q.standard, pavement=inputs.get("pavement_type"),
                                      scope=inputs.get("highway_grade", "expressway"), strict=q.strict,
                                      include_pending_standards=q.include_pending_standards)
        graph = dict(status="disabled", edges=[], neighbors=[], filtered=0)
        ranked = []
        if q.text or q.standard:
            tokenize, index = self.domain_index if bool(q.use_v2_index) else self.lexical_index
            scores = index.get_scores(tokenize(q.text or q.standard))
            explicit = set(re.findall(r"表\s*\d+\.\d+\.\d+", q.text.replace(" ", "")))
            for chunk, score in zip(self.chunks.values(), scores):
                direct = chunk["clause_number"] in explicit
                if (score > 0 or direct) and allowed(chunk["clause_id"]):
                    ranked.append((not direct, -float(score), chunk["chunk_id"]))
        hits, seen = [], set()
        for _, neg, key in sorted(ranked):
            c = self.chunks[key]
            if c["clause_id"] not in seen:
                hits.append(dict(c, score=-neg))
                seen.add(c["clause_id"])
            if len(hits) == q.limit:
                break
        if q.clause_expansion_enabled and 3 in q.allowed_modules:
            try:
                frontier = sorted(seen)
                for _ in range(q.hops):
                    following = []
                    for source in frontier:
                        for edge in self.adjacency.get(source, []):
                            dest = edge["to_clause_id"]
                            if not allowed(dest):
                                graph["filtered"] += 1
                                continue
                            graph["edges"].append(edge)
                            if dest not in seen:
                                seen.add(dest)
                                following.append(dest)
                                graph["neighbors"].append(self.by_parent[dest][0])
                    frontier = following
                graph["status"] = "ok" if hits else "no_seeds"
            except (OSError, KeyError, ValueError, IndexError) as exc:
                graph = dict(status="error", error=type(exc).__name__, edges=[], neighbors=[], filtered=0)
        return hits, graph

    def execute(self, request):
        if isinstance(request, KnowledgeRequest):
            request = request.model_dump(exclude_unset=True)
        q = KnowledgeRequestV3.model_validate(request)
        modules = q.allowed_modules
        reasoning = 3 in modules and q.reasoning_enabled
        with duckdb.connect(self.db_path, read_only=True) as db:
            parsed = parse(q.text, rows(db, "SELECT * FROM routes ORDER BY route_id"), self.taxonomy, self.concepts)
            case = {}
            if q.case_id:
                found = rows(db, "SELECT decision_cutoff_year,segment_id FROM maintenance_cases WHERE case_id=?", [q.case_id])
                if not found or not found[0]["decision_cutoff_year"]:
                    raise ValueError("Case or decision cutoff unavailable")
                case = found[0]
            year = q.year or max(parsed["years"], default=None)
            ctx = TemporalContext.resolve(q.cutoff or (f"{year}-12-31" if year else None), case.get("decision_cutoff_year"))
            if q.route_id:
                parsed["route_ids"] = [q.route_id]
            if q.direction_code:
                parsed["directions"] = [q.direction_code]
            if q.lane_code:
                parsed["lane"] = q.lane_code
            sid = q.segment_id or case.get("segment_id")
            segments = resolve_segments(db, parsed, sid, q.limit) if 1 in modules else []
            if 1 in modules and not sid and len(parsed["route_ids"]) == 1 and not parsed["stakes"]:
                direction = parsed["directions"][0] if len(parsed["directions"]) == 1 else None
                segments = rows(db, """SELECT segment_id,route_id,direction_code,lane_code,start_stake_m,end_stake_m
                    FROM segment_master WHERE route_id=? AND (? IS NULL OR direction_code=?)
                    AND (? IS NULL OR lane_code=?) ORDER BY segment_id LIMIT ?""",
                    [parsed["route_ids"][0], direction, direction, parsed["lane"], parsed["lane"], q.limit])
            target = dict(segments[0]) if len(segments) == 1 else {}
            if len(parsed["route_ids"]) == 1:
                target["route_id"] = parsed["route_ids"][0]
            if len(parsed["directions"]) == 1:
                target["direction_code"] = parsed["directions"][0]
            if parsed["lane"]:
                target["lane_code"] = parsed["lane"]
            if parsed["stakes"]:
                target.update(req_start_m=min(parsed["stakes"]), req_end_m=max(parsed["stakes"]))
            data = _engineering_facts(db, segments, ctx, q.strict, target) if 1 in modules else {}
        inputs = q.model_dump(mode="json")["inputs"]
        target_year = year or ctx.annual_cutoff_year
        if year is None and (target_year == 9999 or ctx.calendar_year != target_year):
            latest = max((r["evaluation_year"] for r in data.get("inspection_history", [])), default=None)
            if target_year == 9999 or latest == ctx.calendar_year:
                target_year = latest
        metric = (q.metric or next(iter(parsed["indicators"]), "")).lower()
        if metric == "pci":
            metric = "pci_standard"
        target.update(year=target_year, metric=metric)
        missing, conflicts = [], []
        if 1 in modules and sid and not segments:
            missing.append(dict(state="retrieval_miss", id=sid))
        if segments and not data["inspection_history"]:
            missing.append(dict(state="time_unavailable" if q.strict else "source_not_present", id="inspection_history"))
        if metric and segments:
            records = [r for r in data["inspection_history"] if r["evaluation_year"] == target_year
                       and (r["source_table_type"] == "MQI" if metric in ("mqi", "sci", "bci", "tci") else r["lane_code"])]
            for row in records:
                if unresolved_mapping(row):
                    conflicts.append(dict(conflict_id=row["inspection_id"], confidence_status=row["confidence_status"],
                                          quality_flags=row["quality_flags"], source_locator=row["source_locator"],
                                          source_start_m=row["source_start_m"], source_end_m=row["source_end_m"]))
            if not records or all(r.get(metric) is None for r in records):
                state = ("time_unavailable" if q.strict or (target_year or 0) > ctx.annual_cutoff_year
                         else "source_blank" if records else "source_not_present")
                missing.append(dict(state=state, id=f"{metric}_{target_year}"))
        if len(segments) == 1:
            _resolve_inputs(data, target, inputs, conflicts)
        cases, case_status = self._cases(q, ctx) if 4 in modules else ([], "disabled")
        hits, graph = self._normative(q, ctx, inputs) if 2 in modules else (
            [], dict(status="disabled", edges=[], neighbors=[], filtered=0))
        matches = {}
        if reasoning:
            matches = ({q.treatment_id: {"mention": q.treatment_id, "candidate_only": False}} if q.treatment_id
                       else match_treatments(q.text, self.taxonomy, self.aliases, self.active_ids))
        trace = [evaluate_rules_v3(t, inputs, self.registry, cutoff=ctx.effective_as_of_date,
                                   standard=q.standard, strict=q.strict) | match for t, match in matches.items()]
        for result in trace:
            conflicts.extend(result.get("conflicts", []))
            missing.extend(dict(id=key, state="source_not_present") for key in result["missing_fields"]
                           if key not in inputs)
        assertions = _derived(segments, data, ctx, q, trace) if reasoning else []
        conflicts.extend(a for a in assertions if a["derivation_status"] == "conflict")
        clauses = hits + graph["neighbors"]
        scope = {k: inputs[k] for k in ("highway_grade", "pavement_type", "maintenance_stage") if k in inputs}
        if reasoning:
            conflicts.extend(derive_clause_conflicts(self._requirements(clauses), scope | asdict(ctx)))
        pack = pack_evidence_v3(data=data, target=target, rule_trace=trace, derived_assertions=assertions,
                                conflicts=conflicts, missingness=missing, clauses=clauses, retrieved_cases=cases,
                                char_budget=q.char_budget if q.char_budget is not None else self.config["evidence_char_budget"])
        cards = pack["cards"]
        public = redact_for_cloud_v3(pack, public_chunks=self.chunks) if q.privacy_mode != "strict_local" else {"cards": []}
        is_range = target.get("req_start_m") != target.get("req_end_m")
        state = _answer_state(trace, cards, metric, len(segments) > 1 or is_range)
        answer = render_structured_answer_v3(state)
        verification = verify_answer_grounding_v3(answer, cards, structured_state=state, privacy_mode="strict_local")
        return dict(status="partial" if graph["status"] == "error" else "ok", temporal_context=asdict(ctx),
                    segments=segments, engineering_facts=data, cases=cases, case_status=case_status,
                    target=target, allowed_modules=list(modules), missing_information=missing,
                    clauses=hits, graph=graph, rule_trace=trace, derived_assertions=assertions, conflicts=conflicts,
                    evidence=pack, structured_state=state, answer_markdown=answer, grounding=verification,
                    use_v2_index=bool(q.use_v2_index), include_pending_standards=q.include_pending_standards,
                    retrieval_backend="domain_bm25" if q.use_v2_index else "bm25", reranker_executed=False,
                    cloud_calls=0, allowed_cards=public["cards"], snapshot_id=self.registry["snapshot_id"])

    def _requirements(self, clauses):
        ids = {c["clause_id"] for c in clauses}
        for rule in self.registry["rules"]:
            if rule["source_clause_id"] not in ids or rule["rule_modality"] != "required_condition":
                continue
            if isinstance(rule["applicable_scope"], dict):
                continue  # WP1 construction conditions are not performance-index thresholds.
            scope = dict(pair.split("=", 1) for pair in rule["applicable_scope"].split(";") if "=" in pair)
            for leaf in rule["conditions_ast"]["conditions"]:
                if "unit" in leaf and "value" in leaf:
                    yield dict(clause_id=rule["source_clause_id"], treatment_id=rule["treatment_id"],
                               valid_from=rule["valid_from"], valid_to=rule["valid_to"], scope=scope,
                               indicator_caliber=leaf["field"], requirement=leaf)
