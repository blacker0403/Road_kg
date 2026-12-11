"""Serve one-year forecasts and their evidence from the local Pred-S4 release."""

from __future__ import annotations

import json
import pickle
import re
from datetime import date
from functools import cached_property
from hashlib import file_digest
from pathlib import Path
from threading import RLock
from typing import Annotated, Literal

import numpy as np
import pandas as pd
import yaml
from pydantic import BaseModel, ConfigDict, Field, StrictBool, StrictInt, model_validator

from pavement_knowledge.api.service import KnowledgeService
from pavement_knowledge.config import load_retrieval_settings
from pavement_knowledge.reasoning.rule_engine import infer
from pavement_knowledge.retrieval.query_parser import norm, parse
from pavement_knowledge.retrieval.structured import resolve_segments, rows
from pavement_knowledge.retrieval.text import read_lines
from pavement_knowledge.schemas.knowledge import Identifier, KnowledgeResponse, Pagination

from .case_priors import PRIOR_REF_COLUMNS, SIMILARITY_FEATURES, audit_case_prior_references, compute_case_priors
from .models import MODE_INDICES
from .normative import PQI_WEIGHTS, PREVENTIVE_THRESHOLDS, SUBINDICES
from .panel_builder import ADJACENT_INDICES, INDEX_COLUMNS, SHORT_NAMES, feature_columns
from .schemas import PredictionOutput, Score, Subindex

CONFIG_PATH = Path("configs/prediction/pred_s4_delivery_v1.yaml")
DATASET_PATH = Path("configs/prediction/dataset_v1.yaml")
LOCKED_TEST = Path("results/research/performance_prediction/pred_s3_locked_test")
SNAPSHOT = "operational_2025_features.parquet"
HISTORICAL_SNAPSHOT = "unscored_historical_base_features.parquet"
TRAJECTORIES = "segment_trajectories_2020_2025.parquet"
RULE_DATABASE = "databases/pavement_knowledge.duckdb"
RULE_STANDARDS = "data/processed/standards.jsonl"
RULE_FIELDS = "ontology/rules/rule_dsl_schema.yaml"
RULE_TAXONOMY = "ontology/treatment_taxonomy.yaml"
RULE_QUALIFICATION = "configs/retrieval_weights.yaml"
RULE_INPUTS = (RULE_DATABASE, RULE_STANDARDS, RULE_FIELDS, RULE_TAXONOMY, RULE_QUALIFICATION)
TRAJECTORY_COLUMNS = ("segment_id", "route_id", "direction_code", "lane_code", "start_stake_m",
                      "end_stake_m", "evaluation_year", *SUBINDICES, "pqi", "input_mode", "source_record_id")
SEGMENT_FIELDS = (*TRAJECTORY_COLUMNS[:6], "structure_category", "is_structure_boundary_t")
STRICT_MESSAGE = (
    "预测面板满足 as_of_year 年度因果截断，但原始检测表缺少经核实的实际入档可用日期"
    "（available_date），严格历史截面模式不声称当时已知。"
)
PREVIEW_DISCLAIMER = "输入为下一年度模型预测点值，非实测事实。历史采用和规范适用性均不能证明养护措施的因果效果或最优性。"
PARQUET_FEATURES = list(dict.fromkeys((
    *SEGMENT_FIELDS, "as_of_year", "input_mode", "source_record_id", "source_record_ids",
    "panel_row_id", "traffic_year", "pci_repaired_t", "spatial_block_id",
    *(key for mode in MODE_INDICES for key in feature_columns(mode, ("base", "k1", "k2"))),
    *PRIOR_REF_COLUMNS.values(),
)))


class PredictionUnavailable(RuntimeError):
    """An artifact is missing, corrupt, or inconsistent with its release."""


class PredictionServiceRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    segment_id: Identifier | None = None
    text: str | None = Field(default=None, max_length=500)
    route_id: Identifier | None = None
    page: StrictInt = Field(default=1, ge=1)
    limit: StrictInt = Field(default=10, ge=1, le=50)
    as_of_year: StrictInt = 2024
    model: str = "M3+M1-Hybrid"
    force_mode: Literal["pci_fallback"] | None = None
    overrides: dict[Subindex, Annotated[Score, Field(strict=True)] | None] | None = None
    include_rule_preview: StrictBool = True
    candidate_treatment_ids: list[Identifier] | None = None
    knowledge_time_mode: Literal["retrospective", "strict_as_of"] = "retrospective"
    as_of_date: str | None = None

    @model_validator(mode="after")
    def validate_scope(self):
        if self.knowledge_time_mode == "strict_as_of" and self.as_of_date is None:
            raise ValueError("严格历史截面需要明确 as_of_date")
        if self.as_of_date is not None:
            cutoff = date.fromisoformat(self.as_of_date)
            if cutoff.isoformat() != self.as_of_date:
                raise ValueError("as_of_date 必须使用 YYYY-MM-DD")
            if self.knowledge_time_mode == "retrospective" and cutoff.year < self.as_of_year:
                raise ValueError("as_of_date 所在年份不得早于 as_of_year")
        if self.knowledge_time_mode != "strict_as_of" and not (self.segment_id or self.text or self.route_id):
            raise ValueError("请提供路段 ID、道路与桩号描述或路线 ID")
        if self.overrides and "pci_standard" in self.overrides and self.overrides["pci_standard"] is None:
            raise ValueError("情景推演要求 PCI_standard 在 0–100 内且非空")
        return self


def _checksum(path):
    with path.open("rb") as handle:
        return file_digest(handle, "sha256").hexdigest()


def _scalar(value):
    if pd.isna(value):
        return None
    return value.item() if isinstance(value, np.generic) else value


class PredictionService:
    def __init__(self, root: Path, knowledge_service: KnowledgeService | None = None, *, artifact_dir: Path | None = None):
        self.root = root.resolve()
        self.knowledge = knowledge_service if knowledge_service is not None else KnowledgeService(self.root)
        self._artifact_dir = artifact_dir
        self._load_lock = RLock()
        self._features = {}
        self._bundles = {}
        self._reference_pools = {}
        self._verified_rules = None

    @cached_property
    def config(self):
        return yaml.safe_load((self.root / CONFIG_PATH).read_text("utf-8"))

    @cached_property
    def _directory(self):
        return self._artifact_dir if self._artifact_dir is not None else self.root / self.config["output_dir"]

    @cached_property
    def _release(self):
        try:
            release = json.loads((self._directory / "manifest.json").read_text("utf-8"))
        except (OSError, ValueError) as exc:
            raise PredictionUnavailable("Pred-S4 交付清单不可用") from exc
        if (
            not isinstance(release, dict) or release.get("stage") != "Pred-S4"
            or not isinstance(release.get("inputs_sha256"), dict)
            or not isinstance(release.get("outputs_sha256"), dict)
            or type(release.get("case_prior_top_k")) is not int
            or release["case_prior_top_k"] < 1
        ):
            raise PredictionUnavailable("Pred-S4 交付清单结构无效")
        return release

    def _verified_artifact(self, name):
        path = self._directory / name
        expected = self._release["outputs_sha256"].get(name)
        if not expected or not path.is_file() or _checksum(path) != expected:
            raise PredictionUnavailable(f"Pred-S4 制品未通过清单核验（{name}）")
        return path

    def _verified_input(self, name, *, path=None):
        path = self.root / name if path is None else path
        expected = self._release["inputs_sha256"].get(str(name))
        if not expected or not path.is_file() or _checksum(path) != expected:
            raise PredictionUnavailable(f"Pred-S4 输入未通过清单核验（{name}）")
        return path

    def figure_path(self, name: str) -> Path | None:
        if not name or Path(name).name != name:
            return None
        relative = LOCKED_TEST / "figures" / name
        if str(relative) not in self._release["inputs_sha256"]:
            return None
        return self._verified_input(relative)

    @cached_property
    def _panel_path(self):
        dataset = yaml.safe_load((self.root / DATASET_PATH).read_text("utf-8"))
        return self._verified_input(dataset["panel"])

    @cached_property
    def _historical_path(self):
        return self._verified_artifact(HISTORICAL_SNAPSHOT)

    def _year_features(self, year):
        if year not in self._features:
            if year == 2025:
                frame = pd.read_parquet(self._verified_artifact(SNAPSHOT), columns=PARQUET_FEATURES)
            else:
                filters = [("as_of_year", "==", year)]
                frame = pd.read_parquet(self._panel_path, columns=PARQUET_FEATURES, filters=filters)
                unscored = pd.read_parquet(self._historical_path, columns=PARQUET_FEATURES, filters=filters)
                if not unscored.empty:
                    frame = pd.concat([frame, unscored], ignore_index=True)
            frame = frame.sort_values(["route_id", "direction_code", "start_stake_m", "lane_code"])
            frame = frame.set_index("segment_id", drop=False)
            if not frame.index.is_unique or not frame["as_of_year"].eq(year).all():
                raise PredictionUnavailable(f"{year} 年预测快照含重复路段或年份不符")
            self._features[year] = frame
        return self._features[year]

    def _runtime_bundle(self, cutoff):
        if cutoff not in self._bundles:
            name = f"runtime_models_{cutoff}.pkl"
            try:
                with self._verified_artifact(name).open("rb") as handle:
                    models = pickle.load(handle)
                if set(models) != set(self.config["supported_models"]) or any(
                    model.latest_observed_year_ != cutoff for model in models.values()
                ):
                    raise ValueError("Unexpected model names or model cutoff")
            except (pickle.UnpicklingError, EOFError, ImportError, AttributeError, ValueError, TypeError) as exc:
                raise PredictionUnavailable(f"Pred-S4 模型制品无法加载（{name}）") from exc
            self._bundles[cutoff] = models
        return self._bundles[cutoff]

    @cached_property
    def _trajectories(self):
        frame = pd.read_parquet(self._verified_artifact(TRAJECTORIES)).sort_values("evaluation_year")
        lookup = {}
        columns = ("evaluation_year", *SUBINDICES, "pqi", "source_record_id")
        for segment, year, *values in frame[["segment_id", *columns]].itertuples(index=False, name=None):
            lookup.setdefault(segment, {})[year] = {
                "year": year, "knowledge_kind": "engineering_fact",
                **{name: _scalar(value) for name, value in zip(columns[1:], values)},
            }
        return lookup

    def _reference_pool(self, year):
        if year not in self._reference_pools:
            columns = list(dict.fromkeys((
                "panel_row_id", "as_of_year", "after_eval_year", "route_id", "spatial_block_id",
                "traffic_is_suspected_outlier", *SIMILARITY_FEATURES["full_5"],
                *(f"target_delta_{name}" for name in SUBINDICES),
            )))
            self._reference_pools[year] = pd.read_parquet(
                self._panel_path, columns=columns, filters=[("after_eval_year", "<=", year)],
            )
        return self._reference_pools[year]

    def _rule_inputs(self):
        # This is the structured rule path used by Retrieval, without initializing its indexes.
        paths = {
            RULE_DATABASE: self.knowledge.root / self.knowledge.config.paths.duckdb_path,
            RULE_STANDARDS: self.knowledge.processed / "standards.jsonl",
            RULE_FIELDS: self.root / RULE_FIELDS,
            RULE_TAXONOMY: self.root / RULE_TAXONOMY,
            RULE_QUALIFICATION: self.root / RULE_QUALIFICATION,
        }
        versions = []
        for name, path in paths.items():
            try:
                info = path.stat()
            except OSError as exc:
                raise PredictionUnavailable(f"Pred-S4 规则输入不可用（{name}）") from exc
            versions.append((path, info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns))
        # A warm request can reuse the verified rule snapshot while its inputs are unchanged.
        if self._verified_rules is not None and versions == self._verified_rules[0]:
            return self._verified_rules[1]
        for name, path in paths.items():
            self._verified_input(name, path=path)
        with self.knowledge._lock:
            rules = rows(self.knowledge.db, "SELECT * FROM applicability_rules WHERE NOT synthetic AND review_status='active' ORDER BY rule_id")
        standards = {entry["id"]: entry for entry in read_lines(paths[RULE_STANDARDS])}
        for rule in rules:
            rule["conditions_ast"] = json.loads(rule["conditions_ast_json"])
            standard = standards.get(rule["standard_id"], {})
            rule["superseded_year"] = standard.get("superseded_year")
            if standard.get("review_status") == "approved":
                rule["available_date"] = standard.get("publish_date")
        fields = yaml.safe_load(paths[RULE_FIELDS].read_text("utf-8"))["fields"]
        taxonomy = yaml.safe_load(paths[RULE_TAXONOMY].read_text("utf-8"))["treatments"]
        treatments = {row["id"]: row["standard_name"] for row in taxonomy}
        result = rules, fields, load_retrieval_settings(self.root)["rule_qualification"], treatments
        self._verified_rules = versions, result
        return result

    def _rule_preview(self, forecast, treatment_ids, cutoff, rule_inputs):
        rules, fields, qualification, treatments = rule_inputs
        notes = {rule["id"]: rule["conflict_note"] for rule in rules}
        inputs = {
            "highway_grade": "expressway", "pavement_type": "asphalt",
            **{SHORT_NAMES[name]: {"value": prediction.point, "unit": "index_0_100"}
               for name, prediction in forecast.subindex_forecasts.items()},
        }
        if forecast.pqi_forecast:
            inputs["pqi"] = {"value": forecast.pqi_forecast.point, "unit": "index_0_100"}
        for treatment in treatment_ids:
            verdict = infer(treatment, inputs, rules, fields, cutoff=cutoff, qualification=qualification)
            yield {
                "knowledge_kind": "model_prediction", "input_basis": "predicted_next_year_point_forecast",
                "advisory_only": True, "treatment_id": treatment, "treatment_name": treatments[treatment],
                "status": verdict["status"], "missing_fields": verdict["missing_fields"],
                "matched_rules": [rule | {"conflict_note": notes[rule["rule_id"]]} for rule in verdict["rules"]],
                "rule_cutoff": cutoff, "disclaimer": PREVIEW_DISCLAIMER,
            }

    def _matching_rows(self, frame, request):
        identity = request.segment_id or norm(request.text or "")
        if request.segment_id or re.fullmatch(r"[A-Za-z0-9]+(?:_[A-Za-z0-9]+){3,}", identity) or identity in frame.index:
            selection = frame.loc[[identity]] if identity in frame.index else frame.iloc[:0]
            return selection if request.route_id is None else selection.loc[selection["route_id"].eq(request.route_id)]
        with self.knowledge._lock:
            parsed = parse(request.text or "", self.knowledge.routes, self.knowledge.taxonomy, self.knowledge.concepts)
            if request.route_id:
                if parsed["route_ids"] and request.route_id not in parsed["route_ids"]:
                    return frame.iloc[:0]
                parsed["route_ids"] = [request.route_id]
                parsed["route_ambiguous"] = False
            if parsed["route_ambiguous"] or len(parsed["route_ids"]) != 1:
                return frame.iloc[:0]
            route = parsed["route_ids"][0]
            available = frame.loc[frame["route_id"].eq(route)]
            if parsed["stakes"]:
                found = resolve_segments(self.knowledge.db, parsed, None, None)
                # Resolve against the complete source master before paging the forecastable rows.
                return available.loc[available.index.isin({row["segment_id"] for row in found})]
        if len(parsed["directions"]) == 1:
            available = available.loc[available["direction_code"].eq(parsed["directions"][0])]
        if parsed["lane"]:
            available = available.loc[available["lane_code"].eq(parsed["lane"])]
        return available

    def _scenario(self, rows, request, trajectories, pool):
        changed = rows.copy()
        overrides = dict(request.overrides or {})
        if request.force_mode:
            overrides.update({name: None for name in SUBINDICES[1:]})
        for name, value in overrides.items():
            current = np.nan if value is None else value
            changed[f"{name}_t"] = current
            changed[f"mask_{SHORT_NAMES[name]}_t"] = value is not None
            changed[f"{name}_delta_prev_1y"] = current - changed[f"{name}_t_minus_1"]
            changed[f"delta_{name}_1y_t"] = changed[f"{name}_delta_prev_1y"]
            changed[f"{name}_slope_prev_2y"] = (current - changed[f"{name}_t_minus_2"]) / 2
            changed[f"{name}_spatial_residual_t"] = current - changed[f"{name}_gated_neighbor_mean_t"]
            if name in ADJACENT_INDICES:
                changed[f"{name}_lateral_difference_t"] = current - changed[f"{name}_adjacent_lane_mean_t"]
            history = pd.DataFrame(
                {year: [trajectories[segment].get(year, {}).get(name) for segment in changed.index]
                 for year in range(2020, request.as_of_year)}, index=changed.index, dtype=float,
            ).assign(current=current)
            changed[f"{name}_rolling_min_le_t"] = history.min(axis=1)
            changed[f"{name}_rolling_std_le_t"] = history.std(axis=1, ddof=0)
        if "pci_standard" in overrides:
            changed["patch_gap_t"] = changed["pci_repaired_t"] - changed["pci_standard_t"]
        changed["input_mode"] = np.where(changed[INDEX_COLUMNS].notna().all(axis=1), "full_5", "pci_fallback")
        if pool is not None:
            # Scenario-dependent inputs cannot use K2 similarity computed for the original profile.
            priors = compute_case_priors(changed, pool, top_k=self._release["case_prior_top_k"])
            changed = changed.assign(**priors)
            audit_case_prior_references(changed, pool)
        return changed

    def catalog(self):
        with self._load_lock:
            return self._catalog()

    def _catalog(self):
        config = self.config
        # Validate the release before advertising its snapshots, but load model weights on demand.
        for name in (SNAPSHOT, HISTORICAL_SNAPSHOT, TRAJECTORIES, "runtime_models_2023.pkl", "runtime_models_2024.pkl"):
            if name not in self._release["outputs_sha256"] or not (self._directory / name).is_file():
                raise PredictionUnavailable(f"Pred-S4 缺少交付制品（{name}）")
        highlights = pd.read_csv(self._verified_input(LOCKED_TEST / "test_model_comparison.csv"))
        with self.knowledge._lock:
            routes = [{key: route[key] for key in ("route_id", "display_name", "route_code")}
                      for route in self.knowledge.routes]
        samples = []
        default = self._year_features(config["default_base_year"])
        for sample in config["sample_segments"]:
            row = default.loc[sample["segment_id"]]
            modes = {}
            for year in config["supported_base_years"]:
                loaded = self._year_features(year)
                if row.name in loaded.index:
                    modes[year] = loaded.at[row.name, "input_mode"]
            samples.append(sample | {
                **{key: _scalar(row[key]) for key in SEGMENT_FIELDS[1:6]}, "modes_by_year": modes,
            })
        columns = ["model", "mode", "indicator", "n", "mae", "rmse", "picp_conformal", "winkler_conformal"]
        highlights = highlights.loc[
            highlights["regime"].eq("all_operational") & highlights["model"].isin(config["supported_models"])
            & (highlights["mode"].isin(["unified_all_pci", "pci_fallback"]) | highlights["indicator"].eq("pqi")),
            columns,
        ]
        figures = pd.read_csv(self._verified_artifact("thesis_figure_manifest.csv"))
        return KnowledgeResponse(status="ok", data={
            **{key: config[key] for key in ("default_model", "supported_models", "default_base_year", "supported_base_years")},
            "routes": routes, "sample_segments": samples, "preventive_thresholds": PREVENTIVE_THRESHOLDS,
            "normative_formula": {"standard": "JTG 5210—2018", "clause": "7.4.3", "weights": PQI_WEIGHTS,
                                  "expression": "0.35×PCI + 0.30×RQI + 0.15×RDI + 0.10×PBI + 0.10×SRI"},
            "locked_test_highlights": highlights.to_dict("records"),
            "figures": [
                {"id": key, "caption": group.iloc[0]["caption_cn"],
                 "formats": {row.format: f"/prediction/figures/{Path(row.path).name}"
                             for row in group.itertuples(index=False)}}
                for key, group in figures.groupby("figure_id", sort=False)
            ],
        })

    def predict(self, payload: PredictionServiceRequest | dict) -> KnowledgeResponse:
        request = PredictionServiceRequest.model_validate(payload)
        year = request.as_of_year
        with self._load_lock:
            config = self.config
            if year not in config["supported_base_years"]:
                raise ValueError(f"不支持基准年 {year}")
            if request.model not in config["supported_models"]:
                raise ValueError(f"不支持模型 {request.model}")
            if request.knowledge_time_mode == "strict_as_of":
                return KnowledgeResponse(status="no_data", message=STRICT_MESSAGE, data={
                    "items": [], "as_of_year": year, "as_of_date": request.as_of_date,
                    "knowledge_time_mode": request.knowledge_time_mode, "availability_date_verified": False,
                })
            frame = self._year_features(year)
        matching = self._matching_rows(frame, request)
        start = (request.page - 1) * request.limit
        selected = matching.iloc[start : start + request.limit]
        page = Pagination(page=request.page, limit=request.limit, total=len(matching),
                          has_next=start + request.limit < len(matching))
        meta = {"as_of_year": year, "target_year": year + 1, "knowledge_time_mode": "retrospective",
                "as_of_date": request.as_of_date}
        if selected.empty:
            return KnowledgeResponse(status="no_data", page=page, data=meta | {"items": []},
                                     message="该基准年未找到可预测路段。请核对路线、桩号或页码。")

        treatment_ids, rule_inputs = [], None
        if request.include_rule_preview:
            ids = config["rule_preview_treatments"] if request.candidate_treatment_ids is None else request.candidate_treatment_ids
            treatment_ids = list(dict.fromkeys(ids))
            if treatment_ids:
                with self._load_lock:
                    rule_inputs = self._rule_inputs()
                unknown = [key for key in treatment_ids if key not in rule_inputs[3]]
                if unknown:
                    raise ValueError("未知工法 ID " + "、".join(unknown))

        cutoff = min(year, 2024)
        overridden = bool(request.overrides or request.force_mode)
        with self._load_lock:
            forecaster = self._runtime_bundle(cutoff)[request.model]
            trajectories = self._trajectories
            pool = self._reference_pool(year) if request.overrides and "k2" in forecaster.point_model.groups else None
        features = self._scenario(selected, request, trajectories, pool) if overridden else selected
        batch = forecaster.predict_frame(features, allow_frozen_test=year == 2024)
        rule_cutoff = min(request.as_of_date or f"{year}-12-31", f"{year}-12-31")
        # Target-year observations are reserved for the undated retrospective evaluation view.
        through = year if overridden else min(year + 1, 2025)
        if request.as_of_date is not None:
            through = min(through, year, date.fromisoformat(request.as_of_date).year)
        items, response_ids = [], []
        for i, (segment, row) in enumerate(selected.iterrows()):
            forecast: PredictionOutput = batch.output_for(segment)
            trajectory = trajectories[segment]
            target = trajectory.get(year + 1) if through > year else None
            warnings = [name for name, value in forecast.subindex_forecasts.items() if value.preventive_warning]
            if forecast.pqi_forecast and forecast.pqi_forecast.preventive_warning:
                warnings.append("pqi")
            preview = list(self._rule_preview(forecast, treatment_ids, rule_cutoff, rule_inputs)) if rule_inputs and i < 5 else []
            items.append(forecast.model_dump(mode="json") | {
                **{name: _scalar(row[name]) for name in SEGMENT_FIELDS},
                "not_measured_fact": True, "is_overridden": overridden, "model": request.model,
                "base_year_observed": trajectory[year],
                "base_year_inputs": {name: _scalar(features.at[segment, f"{name}_t"]) for name in SUBINDICES},
                "target_year_observed": target,
                "observed_trajectory": [obs | {"is_post_base_year_ground_truth": obs_year > year}
                                        for obs_year, obs in trajectory.items() if obs_year <= through],
                "any_preventive_warning": bool(warnings), "triggered_warnings": warnings,
                "provenance": {
                    "panel_row_id": forecast.panel_row_id, "source_record_ids": forecast.source_record_ids,
                    "case_prior_ref_ids": forecast.case_prior_ref_ids, "case_prior_count": len(forecast.case_prior_ref_ids),
                    "temporal_truncation": {
                        "as_of_year": year, "model_latest_observed_outcome_year": forecaster.latest_observed_year_,
                        "traffic_year": _scalar(row["traffic_year"]), "availability_date_verified": False,
                    },
                },
                "rule_preview": preview,
            })
            response_ids.extend(forecast.source_record_ids)
            response_ids.extend(rule["source_id"] for card in preview for rule in card["matched_rules"] if rule["source_id"])
        return KnowledgeResponse(status="ok", page=page, data=meta | {"items": items},
                                 source_ids=list(dict.fromkeys(response_ids)))
