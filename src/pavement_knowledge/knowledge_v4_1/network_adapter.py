"""One canonical, variable-length unit schema for external networks and the H2 release."""
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date
from hashlib import sha256 as digest
import json
from math import isfinite
from pathlib import Path
from typing import Literal

import duckdb
import pandas as pd
from pydantic import ConfigDict, Field, create_model

from pavement_knowledge.core.hashing import sha256
from pavement_knowledge.core.rules_eval import OPS

from . import ROOT, load_config


def observation_schema(config):
    fields = {}
    for layer in config["layers"].values():
        for field in layer:
            if field in fields:
                raise ValueError(f"Ambiguous layer: {field}")
            bounds = {}
            if field in config["domains"]:
                typ = Literal[tuple(config["domains"][field])]
            elif field in config["boolean_fields"] or field in config["derived_comparisons"]:
                typ = bool
            else:
                typ = float
                if field not in config["signed_fields"]:
                    bounds["ge"] = 0
                if field in config["index_fields"]:
                    bounds["le"] = 100
            fields[field] = (typ | None, Field(default=None, **bounds))
    return create_model("Observations", __config__=ConfigDict(extra="forbid", strict=True, allow_inf_nan=False),
                        **fields)


def observations(raw, schema, config):
    data = config["field_defaults"] | {k: v for k, v in raw.items() if v is not None}
    facts = schema.model_validate(data).model_dump(exclude_none=True)
    for key, spec in config["derived_comparisons"].items():
        a, b = spec["field"], spec["other"]
        if a in facts and b in facts:
            result = OPS[spec["operator"]](facts[a], facts[b])
            if key in facts and facts[key] != result:
                raise ValueError(f"Conflicting observations: {key}, {a}, {b}")
            facts[key] = result
    return facts


def _row_state(row, facts, inclusive):
    state = "yes"
    for key, limits in row.items():
        if key == "skid_lt":
            results = {facts[f] < limits for f in ("sri", "pwi") if f in facts}
            if results == {False}:
                return "no"
            if len(results) > 1:
                state = "conflict"
            elif not results:
                state = "unknown"
        elif key not in facts:
            if state != "conflict":
                state = "unknown"
        elif facts[key] < limits[0] or (len(limits) == 2 and (
                facts[key] > limits[1] if inclusive else facts[key] >= limits[1])):
            return "no"
    return state


def matrix_state(facts, rows, inclusive):
    states = {_row_state(row, facts, inclusive) for row in rows}
    return next(k for k in ("yes", "conflict", "unknown", "no") if k in states)


def maintenance_triage(facts, candidate, input_mode):
    """H2 screening also applies to observations without construction geometry."""
    if candidate:
        return "preventive_candidate"
    if any(facts[k] < limit for k, limit in (("pci", 85), ("rqi", 85), ("rdi", 80)) if k in facts):
        return "rehab_review_queue"
    if input_mode == "pci_fallback" and 85 <= facts["pci"] < 90:
        return "fallback_low_pci_inspection_queue"
    return "routine_monitoring"


@dataclass(frozen=True, slots=True)
class RoadUnitRecord:
    segment_id: str
    route_id: str
    start_m: float
    end_m: float
    facts: dict
    candidate: bool
    candidate_inclusive: bool
    boundary_convention: str
    candidate_state: str
    source_record_id: str | None = None
    detail_id: str | None = None
    direction_code: str | None = None
    lane_code: str | None = None
    input_mode: str | None = None

    @property
    def maintenance_triage(self):
        """H2 expressway screening. Missing indices do not count as low measurements."""
        return maintenance_triage(self.facts, self.candidate, self.input_mode)

    @property
    def highway_grade(self):
        return self.facts["highway_grade"]

    @property
    def pavement_type(self):
        return self.facts["pavement_type"]

    @property
    def length_m(self):
        return self.end_m - self.start_m


def _identifier(value):
    if value is None or not str(value).strip():
        raise ValueError("Expected nonempty identifier")
    return str(value)


class NetworkAdapter(Sequence):
    def __init__(self, units):
        self.units = tuple(units)
        if len({u.segment_id for u in self.units}) != len(self.units):
            raise ValueError("Nonunique segment_id. Include direction/lane or provide unique segment IDs.")

    def __len__(self):
        return len(self.units)

    def __getitem__(self, index):
        return self.units[index]

    @classmethod
    def from_dataframe(cls, df, config=None, boundary_convention="strict_upper_open"):
        cfg = config or load_config()
        df = df.rename(columns=cfg["column_map"])
        required = {"route_id", "highway_grade", "pavement_type", "start_m", "end_m"}
        if not df.columns.is_unique or required - set(df.columns):
            raise ValueError(f"Ambiguous columns or missing {sorted(required - set(df.columns))}")
        canonical = required | {"source_record_id", "detail_id", "direction_code", "lane_code", "segment_id", "input_mode"}
        canonical.update(f for fields in cfg["layers"].values() for f in fields)
        data = df.loc[:, df.columns.isin(canonical)]
        rows = ({k: v for k, v in row.items() if pd.notna(v)} for row in data.to_dict(orient="records"))
        return cls._ingest(rows, cfg, boundary_convention)

    @classmethod
    def from_parquet(cls, path, config=None, boundary_convention="strict_upper_open"):
        return cls.from_dataframe(pd.read_parquet(path), config, boundary_convention)

    @classmethod
    def _ingest(cls, records, config, convention):
        if convention not in config["matrix_boundary_conventions"]:
            raise ValueError(f"Unknown boundary convention: {convention}")
        inclusive = config["matrix_boundary_conventions"][convention]["upper_inclusive"]
        matrices = {(m["pavement_type"], g): m["rows"] for m in config["matrix"] for g in m["grades"]}
        schema = observation_schema(config)
        units = []
        for row in records:
            route = _identifier(row.get("route_id"))
            a, b = row.get("start_m"), row.get("end_m")
            if any(type(x) not in (float, int) or not isfinite(x) for x in (a, b)) or a >= b:
                raise ValueError(f"Invalid interval on {route}: {a}, {b}")
            facts = observations({k: row[k] for k in schema.model_fields.keys() & row.keys()}, schema, config)
            key = facts.get("pavement_type"), facts.get("highway_grade")
            if key not in matrices:
                raise ValueError(f"No matrix for pavement and grade: {key}")
            state = matrix_state(facts, matrices[key], inclusive)
            closed = matrix_state(facts, matrices[key], True)
            meta = {k: _identifier(row[k]) for k in ("source_record_id", "detail_id", "direction_code", "lane_code", "input_mode")
                    if row.get(k) is not None}
            sid = row.get("segment_id")
            if sid is None:
                location = [route, meta.get("direction_code"), meta.get("lane_code"), float(a), float(b)]
                sid = "unit_" + digest(json.dumps(location, ensure_ascii=False).encode()).hexdigest()[:24]
            units.append(RoadUnitRecord(_identifier(sid), route, float(a), float(b), facts, state == "yes",
                                        closed == "yes", convention, state, **meta))
        return cls(units)

    @classmethod
    def load_operational_benchmark(cls, root=ROOT, boundary_convention="strict_upper_open", config=None):
        root = Path(root)
        config = config or load_config()
        spec = config["operational_benchmark"]
        release = root / spec["release"]
        manifest = json.loads((release / "manifest.json").read_text())
        path = release / "assessments.jsonl"
        if sha256(path) != manifest["files"][path.name]:
            raise ValueError("H2 assessment hash mismatch")
        year = date.fromisoformat(manifest["fact_cutoff"]).year
        with duckdb.connect(str(root / spec["database"]), read_only=True) as db:
            measured = dict(db.execute("""
                SELECT source_record_id, (inspection_id, paired_pqi_inspection_id, pssi, pavement_type, route_id)
                FROM inspections WHERE source_table_type='PQI' AND evaluation_year=?
            """, [year]).fetchall())

        def records():
            with path.open(encoding="utf-8") as stream:
                for row in map(json.loads, stream):
                    if row["status"] not in spec["statuses"]:
                        continue
                    need, detail = row["need"], row["detail"]
                    pqi, pci, pssi, pavement, route = measured[row["source_record_id"]]
                    if (need["knowledge_kind"] != "observed_comparison" or
                            (pqi, pci, route) != (detail["pqi_id"], detail["inspection_id"], row["route_id"])):
                        raise ValueError(f"Unbound H2 evidence: {row['segment_id']}")
                    obs = {config["column_map"].get(k, k): v for k, v in need["observed"].items()}
                    if detail["distress_observation_status"] in spec["evidence_statuses"]:
                        for field, patterns in spec["distress_flags"].items():
                            # Presence of distress alone cannot prove it remains untreated.
                            if not any(_matches(item, p) for item in detail["items"] for p in patterns):
                                obs[field] = False
                    yield dict(obs, segment_id=row["segment_id"], route_id=route, input_mode=row["status"],
                               source_record_id=row["source_record_id"], detail_id=detail["source_record_id"],
                               direction_code=row["direction_code"], lane_code=row["lane_code"],
                               start_m=row["start_stake_m"], end_m=row["end_stake_m"],
                               highway_grade=spec["highway_grade"], pavement_type=pavement, pssi=pssi)

        network = cls._ingest(records(), config, boundary_convention)
        if len(network) != manifest["audit"]["operational"]:
            raise ValueError("Incomplete operational coverage")
        return network


def _matches(item, pattern):
    code = item["distress_code"]
    return (not item["is_patch_trace"] and (item["measured_value"] is None or item["measured_value"] > 0)
            and code == pattern.get("code", code) and code.endswith(pattern.get("suffix", ""))
            and item["severity"] == pattern.get("severity", item["severity"]))


load_operational_benchmark = NetworkAdapter.load_operational_benchmark
