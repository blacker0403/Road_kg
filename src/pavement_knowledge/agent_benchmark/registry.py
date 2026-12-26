from functools import lru_cache
from importlib import import_module
from pathlib import Path

import yaml
from pydantic import Field, PositiveInt, TypeAdapter, model_validator

from .schemas import Contract, EvidenceGrade, ExecutionMode

ROOT = Path(__file__).resolve().parents[3]
CONFIG = ROOT / "configs/agent_benchmark"
RESEARCH = ROOT / "results/research"
ROAD = RESEARCH / "road_benchmark"


class SuiteSpec(Contract):
    tier: int = Field(ge=1, le=3)
    task_count: PositiveInt
    adapter: str
    modes: dict[ExecutionMode, EvidenceGrade]
    caveats: list[str]
    strata: dict[str, PositiveInt] = Field(default_factory=dict)

    @model_validator(mode="after")
    def check(self):
        if self.strata and sum(self.strata.values()) != self.task_count:
            raise ValueError("strata count mismatch")
        if not self.modes or EvidenceGrade.FORMAL_HOLDOUT in self.modes.values():
            raise ValueError("no formal holdout registered")
        return self


@lru_cache
def load_registry():
    return TypeAdapter(dict[str, SuiteSpec]).validate_python(
        yaml.safe_load((CONFIG / "benchmark_registry.yaml").read_bytes()))


def get_adapter(suite):
    module, name = load_registry()[suite].adapter.split(".")
    return getattr(import_module(f".adapters.{module}", __package__), name)()
