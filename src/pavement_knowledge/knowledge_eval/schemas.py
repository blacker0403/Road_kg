from dataclasses import dataclass, field
from typing import Literal

Module = Literal["k1", "k2", "k3", "k4", "k5", "k6"]
Mode = Literal["fast-no-mps", "full-mps"]


@dataclass(frozen=True)
class HardGate:
    name: str
    module: Module
    passed: bool
    observed: object
    threshold: object
    detail: object


@dataclass
class Result:
    module: Module
    kpis: dict = field(default_factory=dict)
    tables: dict[str, list[dict]] = field(default_factory=dict)
    gates: list[HardGate] = field(default_factory=list)

    def check(self, name, observed, expected=0, detail=""):
        self.gates.append(HardGate(name, self.module, bool(observed == expected), observed, expected, detail))


@dataclass
class Governance(Result):
    module: Literal["k1"] = "k1"


@dataclass
class Normative(Result):
    module: Literal["k2"] = "k2"


@dataclass
class Tables(Result):
    module: Literal["k3"] = "k3"


@dataclass
class Documents(Result):
    module: Literal["k4"] = "k4"


@dataclass
class Cases(Result):
    module: Literal["k5"] = "k5"


@dataclass
class Continuity(Result):
    module: Literal["k6"] = "k6"


@dataclass
class DatabaseSource:
    path: str
    sha256: str
    modules: list[Module]


@dataclass
class Provenance:
    mode: Mode
    runner_sha256: str
    code_sha256: dict[str, str]
    config_sha256: dict[str, str]
    corpus_sha256: dict[str, str]
    database: DatabaseSource
    telemetry: dict
    started_utc: str
    finished_utc: str
    seed: int = 42
