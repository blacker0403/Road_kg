"""Four evidence channels and deterministic inference on the same local build."""

import hashlib
import json
import os
from datetime import date
import yaml
import duckdb

from pavement_knowledge.config import load_config
from pavement_knowledge.reasoning.rule_engine import infer
from .query_parser import parse
from .structured import facts, resolve_segments, rows
from .graph import paths
from .text import TextIndex, read_lines, semantic_text
from .similarity import search_cases


class Retrieval:
    def __init__(self, root, build=False):
        self.root = root
        cfg = load_config(root=root)
        self.settings = yaml.safe_load(
            (root / "configs/retrieval_weights.yaml").read_text("utf8")
        )
        for key, variable in (
            ("python", "PK_EMBEDDING_PYTHON"),
            ("model", "PK_EMBEDDING_PATH"),
        ):
            if os.getenv(variable):
                self.settings["embedding"][key] = os.environ[variable]
        processed = root / cfg.paths.processed_dir
        self.db = duckdb.connect(str(root / cfg.paths.duckdb_path), read_only=True)
        self.routes = rows(self.db, "select * from routes order by route_id")
        ontology = root / "ontology"
        self.taxonomy = yaml.safe_load(
            (ontology / "treatment_taxonomy.yaml").read_text("utf8")
        )["treatments"]
        self.concepts = yaml.safe_load(
            (ontology / "concept_dictionary.yaml").read_text("utf8")
        )
        self.rules = rows(self.db, "select * from applicability_rules order by rule_id")
        for r in self.rules:
            r["conditions_ast"] = json.loads(r["conditions_ast_json"])
        self.fields = yaml.safe_load(
            (ontology / "rules/rule_dsl_schema.yaml").read_text("utf8")
        )["fields"]
        self.conflicts = read_lines(root / "results/knowledge/rule_conflicts.jsonl")
        self.cases = {
            c["case_id"]: c for c in read_lines(processed / "maintenance_cases.jsonl")
        }
        for item in rows(
            self.db,
            """select c.case_id, greatest(c.after_eval_year, p.evaluation_year,
               i.evaluation_year) as outcome_year from maintenance_cases c
               left join inspections p on p.inspection_id=c.after_pqi_inspection_id
               left join inspections i on i.inspection_id=c.after_pci_inspection_id""",
        ):
            self.cases[item["case_id"]]["outcome_year"] = item["outcome_year"]
        for c in self.cases.values():
            if c["parent_case_id"] and c["outcome_year"]:
                parent = self.cases[c["parent_case_id"]]
                parent["outcome_year"] = max(
                    parent["outcome_year"] or 0, c["outcome_year"]
                )
        self.index = TextIndex(
            processed, root / cfg.paths.retrieval_index_dir, self.settings, build
        )
        for r in self.rules:
            standard = self.index.standards.get(r["standard_id"], {})
            if standard.get("review_status") == "approved":
                r["available_date"] = standard.get("publish_date")
            r["superseded_year"] = standard.get("superseded_year")

    def close(self):
        self.index.db.close()
        self.db.close()

    def query(
        self,
        text="",
        *,
        segment_id=None,
        as_of_date=None,
        knowledge_time_mode="retrospective",
        case_id=None,
        features=None,
        level="unit_subcase",
        cross_road=False,
        treatment_id=None,
        inputs=None,
        standard=None,
        hops=3,
        limit=5,
    ):
        if (
            knowledge_time_mode not in ("strict_as_of", "retrospective")
            or not 1 <= limit <= 50
        ):
            raise ValueError("invalid time mode or result limit")
        strict = knowledge_time_mode == "strict_as_of"
        parsed = parse(text, self.routes, self.taxonomy, self.concepts)
        if not as_of_date and parsed["years"]:
            as_of_date = f"{max(parsed['years']):04}-12-31"
        missing = []
        if case_id:
            query_case = self.cases[case_id]
            case_year = query_case["retrospective_pre_state_features"][
                "decision_cutoff_year"
            ]
            as_of_date = min(as_of_date or "9999-12-31", f"{case_year:04}-12-31")
            if as_of_date < f"{case_year:04}-12-31":
                query_case = dict(
                    query_case,
                    retrospective_pre_state_features={},
                    decision_time_retrieval_features={},
                )
                missing.append("查询截止日早于该案例前状态快照")
        if strict and not as_of_date:
            raise ValueError("strict_as_of requires as_of_date")
        if as_of_date:
            cutoff = date.fromisoformat(as_of_date)
            year = cutoff.year - int((cutoff.month, cutoff.day) != (12, 31))
        else:
            year = 9999
        matches = resolve_segments(self.db, parsed, segment_id, limit + 1)
        segments = matches[:limit]
        if len(matches) > limit:
            missing.append("道路单元超过返回上限，仅展示部分区间")
        if level not in {"unit_subcase", "parent_corridor_case"}:
            raise ValueError("invalid case level")
        if case_id and features is not None:
            raise ValueError("choose case_id or explicit pre-state features")
        treatments = [treatment_id] if treatment_id else parsed["treatment_ids"]
        anchors = [("Segment", s["segment_id"]) for s in segments]
        anchors += [("Treatment", t) for t in treatments] + [
            ("DistressType", d) for d in parsed["distresses"]
        ]
        if not anchors and len(parsed["route_ids"]) == 1:
            anchors = [("Route", parsed["route_ids"][0])]
        data = facts(
            self.db, segments, year, parsed["years"], as_of_date if strict else None
        )
        if parsed["route_ambiguous"]:
            missing.append("路线名称有歧义，请指定管养区段或路线编号")
        if (segment_id or parsed["stakes"]) and not segments:
            missing.append("未找到指定道路单元")
        if strict and (segments or parsed["route_ids"]) and not any(data.values()):
            missing.append("工程来源缺少核实的资料可用日期")
        refs = []
        for t in treatments:
            if not as_of_date:
                for table in ("cost_references", "life_references"):
                    refs += rows(
                        self.db,
                        f"select * from {table} where treatment_id=? order by id",
                        [t],
                    )
        if treatments and as_of_date:
            missing.append("费用与寿命参考资料可用日期未核实")
        inputs = dict(inputs or {})
        input_evidence = {}
        # Use comparable lane observations only. The most recent PCI-detail record supplies
        # standard PCI; the latest PQI record supplies non-missing PQI subindices.
        selected = [
            i
            for i in data["inspection_history"]
            if i["lane_code"] and i["confidence_status"] == "verified_lane_unit"
        ]
        if len(matches) == 1 and selected:
            latest_year = max(i["evaluation_year"] for i in selected)
            selected = [i for i in selected if i["evaluation_year"] == latest_year]
            for key, column in (
                ("pci", "pci_standard"),
                ("rqi", "rqi"),
                ("rdi", "rdi"),
                ("sri", "sri"),
            ):
                pool = [
                    i
                    for i in selected
                    if i[column] is not None
                    and (
                        i["source_table_type"].endswith("PCI")
                        if key == "pci"
                        else i["source_table_type"] == "PQI"
                    )
                ]
                if pool and key not in inputs:
                    if len({i[column] for i in pool}) > 1:
                        missing.append(
                            f"{latest_year} 年同口径 {key.upper()} 记录不一致"
                        )
                        continue
                    sample = max(
                        pool, key=lambda i: (i["evaluation_year"], i["inspection_id"])
                    )
                    inputs[key] = {"value": sample[column], "unit": "index_0_100"}
                    input_evidence[key] = sample["inspection_id"]
            latest = max(selected, key=lambda i: i["evaluation_year"])
            inputs.setdefault("pavement_type", latest["pavement_type"])
            inputs.setdefault("highway_grade", "expressway")
            if features is None and not case_id and ("案例" in text or "相似" in text):
                features = {
                    "pre_"
                    + ("pci_standard" if key == "pci" else key): inputs[key]["value"]
                    for key in input_evidence
                }
                features["pre_pavement_type"] = inputs["pavement_type"]
                features["route_id"] = segments[0]["route_id"]
                features["segment_id"] = segments[0]["segment_id"]
                pci_id = input_evidence.get("pci")
                if pci_id:
                    features["pre_distress_items"] = [
                        d for d in data["distress"] if d["inspection_id"] == pci_id
                    ]
                    features["pre_distress_observation_status"] = next(
                        i["distress_observation_status"]
                        for i in selected
                        if i["inspection_id"] == pci_id
                    )
                if data["structures"]:
                    structure = max(
                        data["structures"], key=lambda x: x["coverage_ratio"]
                    )
                    features.update(
                        pre_structure_category=structure["structure_category"],
                        pre_base_category=structure["base_category"],
                    )
                if data["traffic"]:
                    traffic = max(
                        data["traffic"],
                        key=lambda x: (x["traffic_year"], x["coverage_ratio"]),
                    )
                    features.update(
                        pre_natural_traffic_veh_per_day=traffic[
                            "natural_traffic_veh_per_day"
                        ],
                        pre_heavy_vehicle_ratio_pct=traffic["heavy_vehicle_ratio_pct"],
                    )

        clauses = []
        if (
            treatments
            or parsed["distresses"]
            or any(
                k in text.replace("规范PCI", "")
                for k in ("条款", "规范", "工法", "标准")
            )
        ):
            clauses = self.index.search(
                text or treatment_id,
                as_of_date,
                standard,
                inputs.get("pavement_type"),
                inputs.get("highway_grade", "expressway"),
                limit,
                strict,
            )
            if not clauses:
                missing.append("给定范围内未检出条款")
        retrieved = []
        skipped = {}
        if case_id or features is not None:
            if not case_id:
                query_case = {
                    "retrospective_pre_state_features": features,
                    "decision_time_retrieval_features": features,
                }
            key = (
                "decision_time_retrieval_features"
                if strict
                else "retrospective_pre_state_features"
            )
            phrase = semantic_text(query_case[key])
            if phrase and phrase not in self.index.semantic:
                self.index.semantic[phrase] = self.index.vector(phrase)
            retrieved, skipped = search_cases(
                query_case,
                self.cases.values(),
                self.settings,
                self.index.semantic,
                level,
                as_of_date,
                knowledge_time_mode,
                limit,
                cross_road,
            )
            if not retrieved:
                missing.append("在当前范围和可用性条件下无可比案例")
        proposals = treatments or list(
            dict.fromkeys(c["historical_treatment"] for c in retrieved)
        )
        if not treatments and proposals:
            anchors.extend(("Treatment", t) for t in proposals)
        if case_id or features is not None:
            prefix = (
                "decision_time_retrieval_features"
                if strict
                else "retrospective_pre_state_features"
            )
            state = query_case[prefix]
            for k in ("pci", "rqi", "rdi", "sri"):
                value = state.get("pre_pci_standard" if k == "pci" else "pre_" + k)
                if value is not None:
                    inputs.setdefault(k, {"value": value, "unit": "index_0_100"})
            if state.get("pre_pavement_type") in ("asphalt", "cement"):
                inputs.setdefault("pavement_type", state["pre_pavement_type"])
            if state.get("route_id") in {r["route_id"] for r in self.routes}:
                inputs.setdefault("highway_grade", "expressway")
        rule_trace = [
            infer(
                t,
                inputs,
                self.rules,
                self.fields,
                as_of_date,
                standard,
                strict,
                qualification=self.settings["rule_qualification"],
            )
            for t in proposals
        ]
        conflicts = []
        for r in rule_trace:
            missing.extend(r["missing_fields"])
            if not r["rules"]:
                missing.append(
                    f"{r['treatment_id']} 在所选范围内缺少可执行的已审核规则"
                )
            if r["status"] == "conflict" or not as_of_date:
                conflicts += [
                    dict(
                        c,
                        applies_to_judgment=r["status"] == "conflict"
                        and c["conflict_type"] == "cross_standard_threshold_difference",
                    )
                    for c in self.conflicts
                    if r["treatment_id"] in c["treatment_ids"].split("|")
                ]
        indicators = set(parsed["indicators"])
        preferred_inspection_types = []
        if indicators & {"PQI", "RQI", "RDI", "SRI", "PBI", "PWI", "PSSI"}:
            preferred_inspection_types.append("PQI")
        if indicators & {"PCI_STANDARD", "PCI_REPAIRED", "DR_STANDARD", "DR_REPAIRED"}:
            preferred_inspection_types.extend(("asphalt_PCI", "cement_PCI"))
        if indicators & {"MQI", "SCI", "BCI", "TCI"}:
            preferred_inspection_types.append("MQI")
        graph = (
            paths(
                self.root,
                anchors,
                hops,
                limit,
                as_of_date,
                strict,
                inspection_years=parsed["years"],
                preferred_inspection_types=preferred_inspection_types,
            )
            if anchors
            else {"status": "not_routed", "paths": []}
        )
        if graph["status"] == "service_error":
            missing.append("Neo4j 查询未执行成功")
        if not (segments or anchors or clauses or retrieved or rule_trace or missing):
            missing.append("未识别可查询的路段、工法、病害或案例，请补充名称或标识")
        elif ("案例" in text or "相似" in text) and not (
            case_id or features is not None
        ):
            missing.append("缺少能确定查询对象的案例标识或可比养护前状态")
        source_rows = [
            *data["inspection_history"],
            *data["structures"],
            *data["traffic"],
            *data["distress"],
            *clauses,
            *refs,
            *retrieved,
            *[row for t in rule_trace for row in t["rules"]],
        ]
        source_rows += [
            dict(locator=e["sample_source_locator"])
            for e in data["maintenance_history"]
        ]
        evidence = {
            (
                r.get("source_record_id") or r.get("source_id"),
                r.get("source_locator") or r.get("locator"),
            )
            for r in source_rows
        }
        route_ids = sorted(set(parsed["route_ids"]) | {s["route_id"] for s in segments})
        context = dict(
            route_ids=route_ids,
            segments=segments if not strict else [],
            structures=data.pop("structures"),
            traffic=data.pop("traffic"),
            references=refs,
        )
        if as_of_date:
            for inspection in data["inspection_history"]:
                inspection.pop(
                    "maintenance_history_raw", None
                )  # later backfills are available through the filtered event channel
        if not strict:
            context["routes"] = [r for r in self.routes if r["route_id"] in route_ids]
            evidence.update(
                (r["source_record_id"], r["source_locator"]) for r in context["routes"]
            )
        request = [
            text,
            segment_id,
            as_of_date,
            knowledge_time_mode,
            case_id,
            features,
            level,
            cross_road,
            treatment_id,
            inputs,
            standard,
            hops,
            limit,
        ]
        return dict(
            query_id=hashlib.sha256(
                json.dumps(request, sort_keys=True).encode()
            ).hexdigest()[:20],
            query=text,
            parsed=parsed,
            case_id=case_id,
            case_level=level,
            cross_road=cross_road,
            segment_id=segment_id
            or (segments[0]["segment_id"] if len(matches) == 1 else None),
            as_of_date=as_of_date,
            knowledge_time_mode=knowledge_time_mode,
            road_context=context,
            **data,
            graph=graph,
            retrieved_clauses=clauses,
            retrieved_cases=retrieved,
            case_filter_counts=skipped,
            candidate_treatments=[
                r["treatment_id"] for r in rule_trace if r["status"] == "applicable"
            ],
            excluded_treatments=[
                r["treatment_id"] for r in rule_trace if r["status"] == "not_applicable"
            ],
            rule_inputs=inputs,
            rule_input_inspections=input_evidence,
            rule_trace=rule_trace,
            missing_information=sorted(set(missing)),
            conflicts=list({c["conflict_id"]: c for c in conflicts}.values()),
            evidence_sources=[
                dict(id=k, locator=v) for k, v in sorted(evidence, key=str) if k or v
            ],
        )
