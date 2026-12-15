"""Read-only decision boundary over the archived knowledge and prediction snapshots."""
from datetime import date
from functools import cached_property
import json
from typing import Literal

import duckdb

from pavement_knowledge.audits.manifest_guard import sha256
from .unified_core_v3 import KnowledgeCoreV3, KnowledgeRequestV3, TemporalContext
from .grounding_v3 import ABSTENTION, verify_answer_grounding_v3

TimeMode = Literal["retrospective", "strict_as_of", "operational_forecast"]
ORIGIN = 2025  # Only the 2025 release has an operational snapshot.


class DecisionKnowledgeRequest(KnowledgeRequestV3):
    knowledge_time_mode: TimeMode = "retrospective"


def temporal_context(year, mode, cutoff: date | None):
    if mode == "strict_as_of" and cutoff is None:
        raise ValueError("严格历史截面需要明确 as_of_date")
    if mode == "operational_forecast" and year != ORIGIN:
        raise ValueError("运营快照仅支持 2025 基准年")
    end = date(year, 12, 31)
    ctx = TemporalContext.resolve(min(cutoff or end, end).isoformat(), None)
    return dict(knowledge_time_mode=mode, effective_as_of_date=ctx.effective_as_of_date,
                annual_cutoff_year=ctx.annual_cutoff_year, as_of_year=year,
                availability_verified=False)


def exclusions(root):
    path = root / "data/prediction_v2/panel_manifest_v2.json"
    manifest = json.loads((root / "results/research/prediction_v2/manifest.json").read_text())
    if sha256(path) != manifest["inputs_sha256"][str(path.relative_to(root))]:
        raise OSError("Prediction quality manifest mismatch")
    audit = json.loads(path.read_text())["audit"]
    segments = frozenset(audit["dropped_guangyun_segment_ids"])
    if len(segments) != audit["dropped_guangyun_segment_count"]:
        raise OSError("Incomplete quarantine list")
    return segments


def quality(blocked):
    return dict(status="quarantined" if blocked else "not_flagged",
                reason="guangyun_2020_2025_equal_non100" if blocked else None,
                prediction_excluded=blocked, decision_evidence_excluded=blocked,
                message="原表记录存在，广云 2025 年 PCI 与 2020 年非满分值相同，待核实，已停用。" if blocked else None)


class DecisionKnowledge(KnowledgeCoreV3):
    @property
    def excluded(self):
        return exclusions(self.root)

    @cached_property
    def cases(self):
        with duckdb.connect(self.db_path, read_only=True) as db:
            affected = db.execute("""SELECT case_id,parent_case_id FROM maintenance_cases
                WHERE segment_id IN (SELECT unnest(?)) AND after_eval_year=?
                AND post_pci_standard IS NOT NULL""", [sorted(self.excluded), ORIGIN]).fetchall()
        # An affected parent's stored aggregate cannot be split back into clean contributions.
        blocked = {key for pair in affected for key in pair if key}
        return {key: case for key, case in super().cases.items() if key not in blocked}

    def _cases(self, q, ctx):
        if q.case_id and q.case_id not in self.cases:
            return [], "no_eligible_cases"
        return super()._cases(q, ctx)

    def execute(self, request):
        q = DecisionKnowledgeRequest.model_validate(request)
        mode = q.knowledge_time_mode
        if q.strict and (q.inputs or q.features):
            raise ValueError("严格历史模式不接受无入档凭据的外部条件或案例特征")
        if (q.segment_id or q.route_id or q.case_id) and 1 not in q.allowed_modules:
            raise ValueError("路段决策查询必须保留工程事实与质量核验")
        args = q.model_dump()
        if q.year and q.as_of_date:
            args["as_of_date"] = min(q.as_of_date, date(q.year, 12, 31))
        if mode == "operational_forecast":
            ctx = temporal_context(q.year or ORIGIN, mode, q.as_of_date)
            if ctx["annual_cutoff_year"] < ORIGIN:
                raise ValueError("运营快照要求基准年度已结束")
            args.update(year=ORIGIN, as_of_date=ctx["effective_as_of_date"],
                        knowledge_time_mode="retrospective")
        excluded = self.excluded
        # Resolve text/range queries with the same parser and cutoff, before rules, DK or case retrieval.
        blocked = []
        if 1 in q.allowed_modules and (not q.segment_id or q.segment_id in excluded):
            probe = super().execute(dict(args, allowed_modules=(1,), char_budget=0, inputs={}))
            blocked = [r for r in probe["engineering_facts"]["inspection_history"]
                       if r["evaluation_year"] == ORIGIN and r["segment_id"] in excluded
                       and r["source_table_type"] != "MQI"]
        if not blocked:
            result = super().execute(args)
            result["temporal_context"]["knowledge_time_mode"] = mode
            result["data_quality"] = quality(False)
            return result
        # Mixed ranges must be split by the caller before reasoning about their unaffected units.
        state = {"abstain": True}
        ctx = dict(probe["temporal_context"], knowledge_time_mode=mode)
        return dict(status="quality_blocked", temporal_context=ctx, segments=probe["segments"],
                    data_quality=quality(True), quarantined_observations=[
                        {k: r.get(k) for k in ("segment_id", "evaluation_year", "inspection_id",
                                              "source_record_id", "source_locator", "source_table_type")}
                        for r in blocked], engineering_facts={}, rule_trace=[], derived_assertions=[],
                    cases=[], case_status="quality_blocked", clauses=[], conflicts=[], allowed_cards=[],
                    missing_information=[dict(state="quality_blocked", id="inspection_history")],
                    evidence=dict(cards=[], used_chars=0, missingness={"quality_blocked": ["inspection_history"]}),
                    answer_markdown=ABSTENTION, structured_state=state, cloud_calls=0,
                    grounding=verify_answer_grounding_v3(ABSTENTION, [], structured_state=state,
                                                         privacy_mode="strict_local"),
                    snapshot_id=probe["snapshot_id"])
