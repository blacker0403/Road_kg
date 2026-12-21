"""Advisory-only schema projection. No draft mutation or capability crosses the wire."""

import sqlite3

from ..agent_v5.orchestration_v5_5 import import_advice
from ..agent_v5.orchestration_v5_5.private_qwen import InferenceError
from . import FIELDS


class AttemptCounter:
    """V5.5 increments trace only after reserving a physical call, including failed replies."""

    def __init__(self, model):
        self.model = model
        self.calls = 0

    def _send(self, body, sid, turn, expected, parse, trace):
        if self.calls >= 2:
            raise InferenceError("quota")
        try:
            return self.model._send(body, sid, turn, expected, parse, trace)
        finally:
            self.calls += trace["model_calls"]


def analyze(model, sheets, check_current):
    counter = AttemptCounter(model)
    cached, results = {}, []
    failures = 0
    for sheet in sheets:
        signature = sheet["signature"]
        status = "local"
        if sheet["locked"] or sheet["manual"] or not sheet["selectable"]:
            status = "protected"
        elif model and signature not in cached:
            if counter.calls >= 2:
                status = "limit"
            else:
                try:
                    check_current()
                    response = import_advice.analyze(counter, sheet, set(sheet["mapping"].values()))
                    cached[signature] = dict(
                        role=response["role"],
                        review=response["review"],
                        status="qwen",
                        suggestions=response["suggestions"],
                    )
                except (InferenceError, sqlite3.Error, OSError, ValueError):
                    failures += 1
                    cached[signature] = dict(status="failed")
        result = {} if status == "protected" else cached.get(signature, {})
        # Same headings can carry different types. Never transfer a suggestion
        # unless the receiving column also passes its own type constraint.
        suggestions = {
            col: field
            for col, field in result.get("suggestions", {}).items()
            if col in sheet["candidates"]
            and col not in sheet["mapping"]
            and field in FIELDS
            and field not in sheet["mapping"].values()
            and field in import_advice._allowed(col, sheet["candidates"][col])
        }
        results.append({"sheet_id": sheet["id"], "status": status, **result, "suggestions": suggestions})
    return dict(
        model_calls=counter.calls,
        failures=failures,
        sheets=results,
        fallback=not model or any(s["status"] in {"limit", "failed"} for s in results),
    )
