"""Request-local progress and transient handoff to the workbench. No rows enter agent state."""
from contextvars import ContextVar
from dataclasses import dataclass, field
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from ..agentic_v5_3.schemas import CandidateSummary, HitlCheckpoint, StepTrace


@dataclass
class Run:
    stage: str = ""
    preview: tuple | None = None
    steps: list["StepTrace"] = field(default_factory=list)
    active_skills: list[str] = field(default_factory=list)
    hitl: "HitlCheckpoint | None" = None
    candidates: list["CandidateSummary"] = field(default_factory=list)


active = ContextVar("regional_decision_run", default=None)


def report(stage):
    if run := active.get():
        run.stage = stage
