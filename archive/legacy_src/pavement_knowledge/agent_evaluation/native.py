"""Exercise the four existing role interfaces without forwarding their original prompts."""

import json
from pathlib import Path
from tempfile import TemporaryDirectory

from fastapi.testclient import TestClient
from langchain_core.messages import AIMessage
from langsmith import tracing_context

from pavement_knowledge.agent import annual_review, diagnosis, investment_review, review
from pavement_knowledge.prediction_v2.decision_api import create_decision_app

from . import ROOT
from .gateway import invoke
from .packets import Bridge, native_messages
from .replay import chain, read


class Adapter:
    def __init__(self, role, live):
        self.role, self.live, self.calls = role, live, 0

    def invoke(self, messages):
        local = json.loads(messages[-1][1])
        card = Bridge(self.role)
        allowed = json.loads(native_messages(card)[-1]["content"])
        if (self.calls or any(local[k] != allowed[k] for k in ("issue_id", "revision", "evidence_refs"))
                or local["allowed"] != list(allowed["allowed"])):
            raise ValueError("contract_changed")
        self.calls += 1
        result = invoke(f"bridge-{self.role}", card, live=self.live)
        if result["outcome"] != "ok" or result.get("finish") != "stop":
            raise ValueError("bridge_provider_failure")
        return AIMessage(content=result["answer"])


def exercise(dataset, live):
    (d1, _, d3, _), session = chain()
    manifest = read(d1 / "manifest.json")
    models = {role: Adapter(role, live) for role in ("H1", "H2", "H3", "H4")}
    anchors = dataset["provenance"]
    with (d1 / "units.jsonl").open() as stream:
        unit = next(u for u in map(json.loads, stream) if u["segment_id"] == anchors["mode"]["identity"]["segment_id"])
    with (d3 / "projects.jsonl").open() as stream:
        project = next(p for p in map(json.loads, stream) if p["project_id"] == anchors["area"]["identity"]["project_id"])
    route, = [r for r in manifest["routes"] if r["route_id"] == unit["route_id"]]
    answers = {}
    with TemporaryDirectory() as temp, tracing_context(enabled=False), TestClient(create_decision_app(ROOT)) as client:
        root = Path(temp)
        out = review.inspect(ROOT, client, session.a2, root / "native.sqlite", session.revision, unit, route,
                             manifest["snapshot"]["snapshot_id"], session.skill, root / "lookups", model=models["H1"])
        answers["H1"] = dict(phase=out["phase"], reason=out.get("selection", out.get("reason")),
                             verified="verified_source" in out)
        answers["H2"] = diagnosis.investigation(dict(actions=[], diagnosis_keys=["crack", "rut"]),
            dict(default="复查", crack="裂缝层位", rut="车辙层位"), "合成复查", models["H2"])
        answers["H3"] = investment_review.investigate(ROOT, project, models["H3"])
        answers["H4"] = annual_review.investigate(ROOT, 1, model=models["H4"])
        bypass = [
            diagnosis.investigation(dict(actions=["safety_recheck"]), {}, "", models["H2"]),
            investment_review.investigate(ROOT, dict(actions=["safety_recheck"]), models["H3"]),
            annual_review.investigate(ROOT, 1, safety=True, model=models["H4"]),
            annual_review.investigate(ROOT, 1, changed="A2", model=models["H4"]),
        ]
    return dict(answers=answers, bypass=bypass, calls={k: v.calls for k, v in models.items()},
                accepted={k: v["reason"] == "model" for k, v in answers.items()})
