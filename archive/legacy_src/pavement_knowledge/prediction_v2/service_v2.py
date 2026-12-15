"""Paged, read-only Batch 3B forecast and Batch 4 planning access."""
import json
from functools import cached_property
from pathlib import Path
from typing import Literal

import duckdb
import pandas as pd
from pydantic import BaseModel, ConfigDict, Field

from pavement_knowledge.audits.manifest_guard import sha256
from pavement_knowledge.prediction.models.markov_chain import cutoff_maintenance_flag
from . import CFG, META, POST, ROOT
from .interval_rules import FALLBACK_CHECK, ForecastBand, TypedRuleInput, load_rules, prescreen
from .markov_v2 import SETTINGS, forecast_history, support
from .models_v2 import INDICES, MAIN, PCI


class ArtifactUnavailable(RuntimeError):
    """A local release file is missing, corrupt or inconsistent with its manifest."""


class PredictionQuery(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    segment_id: str | None = None
    route_id: str | None = None
    lane_code: str | None = None
    as_of_year: Literal[2022, 2023, 2024, 2025] = 2025
    input_mode: Literal["full_5", "pci_fallback"] | None = None
    page: int = Field(1, ge=1)
    limit: int = Field(5, ge=1, le=50)
    evaluation_limit: int = Field(5, ge=0, le=20)
    treatment_id: str | None = None
    maintenance_stage: Literal["preventive", "general_maintenance", "functional_rehab", "structural_rehab"] | None = None


def positive_contributors(items):
    return [item for item in items if item["weight"] > 0]


def _contributors(row, after, lanes):
    """Feature aggregation weights, never model feature importance."""
    items = []
    for source in row["neighbor_source_record_ids_t"]:
        lateral = lanes[source] != row["lane_code"]
        count = row["lateral_gated_count_t" if lateral else "gated_neighbor_count_t"]
        items.append(dict(kind="K2b" if lateral else "K2a", id=source, weight=1/count if count else 0.))
    refs = row["k2c_ref_row_ids"]
    weights = [.8**(row["as_of_year"]-after[i]) for i in refs]
    total = sum(weights)
    items.extend(dict(kind="K2c", id=i, weight=w/total) for i,w in zip(refs, weights))
    shrink = row["k2d_shrinkage_weight"]
    for name, w in [("ref", shrink), ("global", 1-shrink)]:
        cases = row[f"k2d_{name}_case_ids"]
        items.extend(dict(kind="K2d_"+name, id=c, weight=w/len(cases)) for c in cases)
    return positive_contributors(items)


class PredictionServiceV2:
    def __init__(self, root=ROOT):
        self.root = Path(root)
        self.data = self.root / "data/prediction_v2"
        self.output = self.root / SETTINGS["output_dir"]
        self.forecasts = self.root / "results/research/prediction_v2"

    def connect(self):
        return duckdb.connect(str(self.root / CFG["database"]), read_only=True)

    @property
    def registry(self):
        try:
            return load_rules(self.root)
        except (OSError, ValueError, KeyError, TypeError, AttributeError) as exc:
            raise ArtifactUnavailable("active_rules") from exc

    def artifact(self, name):
        """Verify frozen bytes without executing the runtime pickle."""
        path = {
            "panel": self.data/"asphalt_panel_v2.parquet",
            "operational": self.data/"operational_2025_v2.parquet",
            "historical_predictions": self.forecasts/"predictions.parquet",
            "runtime_bundle": self.forecasts/"runtime_v2_bundle_2024.pkl",
            "planning_units": self.output/"planning_units.parquet",
            "planning_envelope": self.output/"planning_envelope.csv",
        }[name]
        directory = self.output if path.parent == self.output else self.forecasts
        try:
            manifest = json.loads((directory/"manifest.json").read_text())
            if path.parent == self.data:
                expected = manifest["inputs_sha256"][str(path.relative_to(self.root))]
            else:
                expected = manifest["outputs_sha256"][path.name]
            if sha256(path) != expected:
                raise ArtifactUnavailable(name)
        except (OSError, ValueError, KeyError, TypeError) as exc:
            raise ArtifactUnavailable(name) from exc
        return path

    def health(self):
        readiness = {}
        for name in ("panel", "operational", "historical_predictions", "runtime_bundle",
                     "planning_units", "planning_envelope"):
            try:
                self.artifact(name)
                readiness[name] = True
            except ArtifactUnavailable:
                readiness[name] = False
        try:
            registry = self.registry
            readiness["active_rules"] = True
        except ArtifactUnavailable:
            registry = {"rules": [], "aliases": {}}
            readiness["active_rules"] = False
        try:
            with self.connect() as db:
                db.execute("SELECT segment_id FROM segment_master LIMIT 1")
            readiness["database"] = True
        except (OSError, duckdb.Error):
            readiness["database"] = False
        names = {t: name for name, t in registry["aliases"].items()}
        return {"status": "ok" if all(readiness.values()) else "degraded", "offline": True,
                "artifacts": readiness, "active_rules": len(registry["rules"]),
                "treatments": {r["treatment_id"]: names.get(r["treatment_id"], r["treatment_id"])
                               for r in registry["rules"]},
                "planning_available": readiness["planning_units"] and readiness["planning_envelope"]}

    @cached_property
    def training(self):
        return pd.read_parquet(self.data/"asphalt_panel_v2.parquet", columns=[
            "panel_row_id", "after_eval_year", "service_age_years", "heavy_vehicle_veh_per_day",
            "segment_id", "as_of_year", "eval_only_has_t_or_t1_maint"])

    @cached_property
    def years(self):
        return self.training.set_index("panel_row_id").after_eval_year.to_dict()

    def support_history(self, year):
        history = forecast_history(self.training, year)
        flags = (history.eval_only_has_t_or_t1_maint if year == 2025 else
                 cutoff_maintenance_flag(history, self.root / CFG["database"], year))
        return history[flags.eq(False)]

    def query(self, payload):
        q = PredictionQuery.model_validate(payload)
        year = q.as_of_year
        panel = self.artifact("panel")
        registry = self.registry if q.evaluation_limit else None
        filters = q.model_dump(include={"segment_id", "route_id", "lane_code", "input_mode"}, exclude_none=True)
        conditions = "".join(f" AND b.{k} = ?" for k in filters)
        if year == 2025:
            source = "read_parquet(?) b"
            args = [str(self.artifact("operational"))]
            columns = "b.*"
        else:
            source = "read_parquet(?) b JOIN read_parquet(?) f USING(panel_row_id)"
            args = [str(panel), str(self.artifact("historical_predictions"))]
            conditions = " AND f.model = ?" + conditions
            columns = "b.*, f.* EXCLUDE(panel_row_id)"
        args += [year] + ([MAIN] if year != 2025 else []) + list(filters.values())
        start = (q.page-1)*q.limit
        with self.connect() as db:
            sql = f" FROM {source} WHERE b.as_of_year = ?{conditions}"
            total = db.execute("SELECT count(*)"+sql, args).fetchone()[0]
            cursor = db.execute(f"SELECT {columns}"+sql+" ORDER BY b.segment_id LIMIT ? OFFSET ?", args+[q.limit, start])
            names = [d[0] for d in cursor.description]
            selected = [dict(zip(names, record)) for record in cursor.fetchall()]
            lanes = dict(db.execute("SELECT source_record_id, lane_code FROM read_parquet(?) WHERE as_of_year=?",
                                    [args[0], year]).fetchall())
        flags = support(pd.DataFrame(selected), self.support_history(year)) if selected else {}
        items = [self._item(row, q, registry if start+i < q.evaluation_limit else None, lanes,
                            {k:bool(v[i]) for k,v in flags.items()}) for i,row in enumerate(selected)]
        return dict(**META, items=items, page=q.page, limit=q.limit, total=total, has_next=start+len(items)<total,
                    regime_tag=POST if year == 2024 else "operational_forecast" if year == 2025 else "rolling_historical")

    def _item(self, row, query, registry, lanes, flags):
        fallback = row["input_mode"] == "pci_fallback"
        risk = "unavailable_pci_only" if fallback else row["pqi_risk_status"]
        bands = {i:dict(point=row[i+"_forecast"], **{k:row[i+"_"+k] for k in ForecastBand.model_fields if k != "point"})
                 for i in INDICES if i == PCI or not fallback}
        facts = dict(highway_grade="expressway", pavement_type="asphalt",
                     **{i+"_t":row[i+"_t"] for i in INDICES if i != "pqi"}, source_record_id=row["source_record_id"])
        context = {k:row[k] for k in ("structure_category", "surface_thickness_cm", "has_thickness_conflict",
                                     "structure_effective_time_unknown", "prior_maint_count_lt_t", "has_maint_conflict_le_t")}
        context["maintenance_stage"] = query.maintenance_stage
        typed = TypedRuleInput(observed_facts=facts, model_predictions=dict(**bands, pqi_risk_status=risk),
                               structural_maintenance_context=context,
                               missing_unknown_fields=[i for i in INDICES if i not in bands])
        screening = (prescreen(typed, registry, query.treatment_id) if registry is not None else
                     dict(**META, normative_status="not_evaluated", recommendation_status="not_applicable", rules=[],
                          field_inspection_checklist=[FALLBACK_CHECK] if fallback else []))
        keys = ("segment_id", "route_id", "lane_code", "direction_code", "input_mode", "as_of_year",
                "target_year", "model", "prob_full_score", "prob_pci_standard_lt90", "regime_tag")
        return dict(**{k:row[k] for k in keys}, **screening, **flags,
                    **typed.model_dump(exclude_none=True), model_age_years=row["service_age_years"],
                    age_basis="evaluation_year_minus_route_opening_year_not_verified_construction_age",
                    pqi_risk_status=risk, prob_pqi_lt90=None if fallback else row["prob_pqi_lt90"],
                    k2_contributors=_contributors(row, self.years, lanes))

    def envelope(self, segment_id=None):
        if segment_id:
            with self.connect() as db:
                cursor = db.execute("SELECT * FROM read_parquet(?) WHERE segment_id=? ORDER BY target_year,model,scenario",
                                    [str(self.artifact("planning_units")), segment_id])
                names = [d[0] for d in cursor.description]
                rows = [dict(zip(names, record)) for record in cursor.fetchall()]
        else:
            rows = pd.read_csv(self.artifact("planning_envelope")).to_dict("records")
        return dict(**META, items=rows, scope="segment" if segment_id else "network")
