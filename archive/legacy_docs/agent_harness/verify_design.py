"""Read-only design probe. Real S1 calls, scripted model replies, no network server."""
from dataclasses import dataclass
from hashlib import sha256
import json
from pathlib import Path
from typing import Literal, TypedDict

from fastapi.testclient import TestClient
from langchain_core.language_models.fake_chat_models import FakeListChatModel
from langchain_core.tools import tool
from langgraph.checkpoint.memory import InMemorySaver
from langgraph.graph import END, START, StateGraph
from langgraph.runtime import Runtime
from langgraph.types import Command, interrupt
from langsmith import tracing_context
from pydantic import BaseModel, ConfigDict, ValidationError
import yaml

from pavement_knowledge.prediction_v2 import DATA
from pavement_knowledge.prediction_v2.decision_api import create_decision_app

SKILL = Path(__file__).parent / "skills/pavement-evidence-review/SKILL.md"
BASE = "/api/v2/"
S51 = "S51_YUNLUO_DOWN_B_57200_57302"
XINBO = "G0422_XINBO_DOWN_B_859800_859900"


@dataclass(frozen=True)
class Scope:
    segment: str
    mode: str = "operational_forecast"
    cutoff: str = "2025-12-31"

    def params(self):
        return dict(segment_id=self.segment, knowledge_time_mode=self.mode, as_of_date=self.cutoff)


class Choice(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    action: Literal["inspect_source", "prescreen_preventive", "defer"]
    evidence_id: str


class State(TypedDict, total=False):
    request: str
    subject: dict
    source: str
    input_mode: str
    action: str
    skill_hash: str
    result: str
    gaps: list[str]


def allowed_actions(mode):
    return ["defer", "inspect_source" if mode == "pci_fallback" else "prescreen_preventive"]


def build_graph(client, model):
    def read(route, scope, **body):
        r = client.post(BASE + route, json={**scope.params(), **body})
        r.raise_for_status()
        data = r.json()
        if data["status"] == "ok":
            t = data["temporal_context"]
            if (t["knowledge_time_mode"], t["effective_as_of_date"]) != (scope.mode, scope.cutoff):
                raise ValueError("Probe requires one exact, unchanged cutoff")
            if data["data_quality"]["status"] != "not_flagged":
                raise ValueError("Unexpected quality state")
        return data

    def check(state, runtime: Runtime[Scope]):
        scope = runtime.context
        h = client.get(BASE + "health").json()
        if not (h.get("decision_contract") == "s1" and h.get("status") == "ok"
                and h.get("artifacts", {}).get("quality_manifest") is True):
            return {"result": "service_unavailable"}
        data = read("prediction/query", scope, as_of_year=2025, limit=1, evaluation_limit=0)
        if data["status"] != "ok":
            return {"result": data["status"]}
        item, = data["items"]
        if data["total"] != 1 or item["segment_id"] != scope.segment:
            return {"result": "scope_mismatch"}
        mode = item["input_mode"]
        if mode not in ("full_5", "pci_fallback") or (
            item["decision_limits"]["pci_trend_only"] != (mode == "pci_fallback")
        ):
            return {"result": "mode_mismatch"}
        return dict(subject=scope.params(), source=item["observed_facts"]["source_record_id"],
                    input_mode=mode, result="ready")

    def propose(state):
        content = SKILL.read_text()
        _, front, instructions = content.split("---", 2)
        if yaml.safe_load(front)["name"] != SKILL.parent.name:
            raise ValueError("Skill name mismatch")
        allowed = allowed_actions(state["input_mode"])
        packet = dict(input_mode=state["input_mode"], evidence_id=state["source"],
                      task="预防养护微表处证据复核", allowed=allowed, schema=Choice.model_json_schema())
        reply = model.invoke([("system", instructions), ("human", json.dumps(packet, ensure_ascii=False))])
        try:
            choice = Choice.model_validate_json(reply.content)
        except ValidationError:
            return {"result": "invalid_proposal"}
        if choice.action not in allowed or choice.evidence_id != state["source"]:
            return {"result": "rejected"}
        return dict(action=choice.action, skill_hash=sha256(content.encode()).hexdigest(),
                    result="deferred" if choice.action == "defer" else "authorized")

    def execute(state, runtime: Runtime[Scope]):
        scope = runtime.context
        if scope.params() != state["subject"]:
            return {"result": "scope_mismatch"}
        if state["action"] not in allowed_actions(state["input_mode"]) or state["action"] == "defer":
            return {"result": "rejected"}

        @tool
        def inspect_source() -> dict:
            """Match the server-bound source to a single observation."""
            k = read("knowledge/query", scope, year=2025, allowed_modules=[1], metric="pci",
                     privacy_mode="strict_local", llm_assist=False, include_pending_standards=False)
            if k["status"] != "ok":
                return {"result": k["status"]}
            rows = [r for r in k["engineering_facts"]["inspection_history"]
                    if (r["segment_id"], r["evaluation_year"], r["source_record_id"])
                    == (scope.segment, 2025, state["source"])]
            if len(rows) != 1:
                return {"result": "source_unresolved"}
            fields = ("rqi", "rdi", "pbi", "sri", "inspection_date")
            return dict(result="pci_trend_only", gaps=[f for f in fields if rows[0][f] is None])

        @tool
        def prescreen_preventive() -> dict:
            """Check one archived preventive candidate without client-supplied field values."""
            s = read("normative/prescreen", scope, as_of_year=2025,
                     treatment_id="TRT_MICRO_SURFACING", maintenance_stage="preventive")
            if s["status"] != "ok":
                return {"result": s["status"]}
            if s["segment_id"] != scope.segment or s["input_mode"] != state["input_mode"]:
                return {"result": "scope_mismatch"}
            return dict(result=s["normative_status"], gaps=s["field_inspection_checklist"])

        registry = {t.name: t for t in (inspect_source, prescreen_preventive)}
        return registry[state["action"]].invoke({})

    def review(state, runtime: Runtime[Scope]):
        # The example accepts a simulated acknowledgement, never a decision or a measured value.
        ticket = {"request": state["request"], "scope": state["subject"],
                  "source": state["source"], "result": state["result"],
                  "gaps": state["gaps"], "skill_hash": state["skill_hash"]}
        digest = sha256(json.dumps(ticket, sort_keys=True).encode()).hexdigest()
        reply = interrupt({**ticket, "ticket_id": digest})
        if (runtime.context.params() != state["subject"] or reply != {"ack_gap": digest}
                or sha256(SKILL.read_bytes()).hexdigest() != state["skill_hash"]):
            return {"result": "stale_or_invalid_reply"}
        return {"result": "gap_recorded"}

    graph = StateGraph(State, context_schema=Scope)
    for node in (check, propose, execute, review):
        graph.add_node(node)
    graph.add_edge(START, "check")
    graph.add_conditional_edges("check", lambda s: "propose" if s["result"] == "ready" else END)
    graph.add_conditional_edges("propose", lambda s: "execute" if s["result"] == "authorized" else END)
    graph.add_conditional_edges("execute", lambda s: "review" if s.get("gaps") else END)
    graph.add_edge("review", END)
    return graph.compile(checkpointer=InMemorySaver())


def run_examples(client):
    quarantine = json.loads((DATA / "panel_manifest_v2.json").read_text())["audit"]
    g80 = quarantine["dropped_guangyun_segment_ids"][0]
    cases = [
        ("S51", Scope(S51), "inspect_source", "SREC_029040", "pci_trend_only"),
        ("Xinbo", Scope(XINBO), "prescreen_preventive", "SREC_074621", "insufficient_data"),
        ("G80", Scope(g80), None, None, "quality_blocked"),
        ("strict", Scope(S51, "strict_as_of"), None, None, "time_unavailable"),
        ("no_row", Scope("SYNTHETIC_ABSENT_SEGMENT"), None, None, "no_data"),
        ("wrong_tool", Scope(S51), "prescreen_preventive", "SREC_029040", "rejected"),
        ("wrong_ref", Scope(S51), "inspect_source", "SREC_074621", "rejected"),
        ("unknown_action", Scope(S51), "approve", "SREC_029040", "invalid_proposal"),
        ("defer", Scope(S51), "defer", "SREC_029040", "deferred"),
        ("stale", Scope(S51), "inspect_source", "SREC_029040", "pci_trend_only"),
    ]
    for label, scope, action, ref, expected in cases:
        payload = json.dumps(dict(action=action, evidence_id=ref))
        model = FakeListChatModel(responses=[payload] if action else [])
        graph = build_graph(client, model)
        config = {"configurable": {"thread_id": label}, "recursion_limit": 8}
        out = graph.invoke({"request": label}, config, context=scope)
        assert out["result"] == expected, (label, out)
        path = [snap.next[0] for snap in graph.get_state_history(config) if snap.next][::-1]
        if not action:
            assert "propose" not in path
        if expected in ("rejected", "invalid_proposal", "deferred"):
            assert "execute" not in path
        if label in ("S51", "Xinbo", "stale"):
            ticket, = out["__interrupt__"]
            if label == "Xinbo":
                assert len(ticket.value["gaps"]) == 2
            else:
                assert ticket.value["gaps"] == ["sri", "inspection_date"]
            token = "wrong-ticket" if label == "stale" else ticket.value["ticket_id"]
            final = graph.invoke(Command(resume={"ack_gap": token}), config, context=scope)
            assert final["result"] == ("stale_or_invalid_reply" if label == "stale" else "gap_recorded")
            assert not graph.get_state(config).next
            print(label, " -> ".join(path), expected, "=>", final["result"], out["gaps"])
        else:
            assert not graph.get_state(config).next
            print(label, " -> ".join(path), expected)


if __name__ == "__main__":
    with tracing_context(enabled=False), TestClient(create_decision_app()) as local:
        run_examples(local)
