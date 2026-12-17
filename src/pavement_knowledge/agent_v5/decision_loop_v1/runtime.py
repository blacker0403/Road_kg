"""Request-local progress and transient handoff to the workbench. No rows enter agent state."""
from contextvars import ContextVar
from dataclasses import dataclass


@dataclass
class Run:
    stage: str = ""
    preview: tuple | None = None


active = ContextVar("regional_decision_run", default=None)


def report(stage):
    if run := active.get():
        run.stage = stage
