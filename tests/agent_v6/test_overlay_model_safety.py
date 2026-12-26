"""The audit overlay, V5 fitting views and historical case exclusions share one binding."""
from hashlib import sha256

import pandas as pd
import pytest

from pavement_knowledge.agent_v5 import ROAD, library_scenarios, project_parameters, regional_forecast
from pavement_knowledge.agent_v5.workspace_manager import WorkspaceManager
from pavement_knowledge.agent_v6 import supplemental_tables
from pavement_knowledge.agent_v6.domain_adapter import DomainAdapter
from pavement_knowledge.agent_v6.unified_project import UnifiedProjectManager, enrich_seed_panel, seed_quality_keys
from pavement_knowledge.prediction_v3_1.panel_adapter import PanelForecastAdapter
from test_supplemental_tables import inspections, project


@pytest.fixture(scope="module")
def seed(tmp_path_factory):
    manager = UnifiedProjectManager(tmp_path_factory.mktemp("seed") / "projects")
    manager.ensure_overlay(ROAD)
    return manager


def test_seed_audit_keeps_all_h1_rows_and_only_uniquely_verified_structures(seed):
    audit = seed.units(ROAD, history=True)
    current = seed.units(ROAD)
    assert len(audit) == 60346 and audit.inspection_id.is_unique
    assert len(current) == 14824 and current.as_of_year.eq(2025).all()
    assert audit.quality_blocked.dtype == current.quality_blocked.dtype == bool
    blocked = audit[audit.quality_blocked]
    assert set(zip(blocked.inspection_id, blocked.as_of_year)) == seed_quality_keys()
    assert len(blocked) == current.quality_blocked.sum() == 654
    assert blocked.route_id.eq("G80_GUANGYUN").all() and blocked.pci_standard_t.notna().all()
    # V5 trains on fit + interval. The other 43 blocked targets belong to the probability split.
    adapted = PanelForecastAdapter().adapt(blocked.assign(start_stake_m=blocked.start_m))
    assert adapted.partition.ne("prob").sum() == 611
    counts = current.structure_category.value_counts()
    assert (counts["bridge"], counts["tunnel"], counts["subgrade"]) == (1425, 574, 9684)
    verified = current.structure_category.notna()
    for field in ("seg_struct_map_id", "structure_id", "seed_structure_source_record_id", "seed_structure_locator"):
        assert current[field].notna().equals(verified)
    with seed.regional_projection(ROAD) as (manager, meta):
        # Reopen through V5 exactly as _project_paths does, bypassing the outer adapter.
        projected = WorkspaceManager(manager.projects_root)
        history = regional_forecast.observations(projected, meta, 2025)
        units = projected.units(meta.project_id)
        assert len(units) == meta.unit_count == len(current) - len(blocked)
        assert not history.quality_blocked.any() and not units.quality_blocked.any()
        assert not set(history.inspection_id).intersection(blocked.inspection_id)
        pairs = regional_forecast.annual_pairs(history)
        previous = pairs[pairs.segment_id.isin(blocked.segment_id) & pairs.as_of_year.eq(2024)]
        assert len(previous) == 654 and not previous.retained.any()
    assert seed.units(ROAD, history=True).equals(audit)


def test_only_exact_later_surveys_inherit_structure_with_provenance(seed):
    current = seed.units(ROAD)
    bridge = current[current.structure_category.eq("bridge")].iloc[0]
    fields = ("segment_id", "route_id", "direction_code", "lane_code", "start_m", "end_m")
    base = {k: bridge[k] for k in fields} | dict(inspection_id=None, as_of_year=2026, structure_category=None)
    changes = [{}, {"structure_category": "subgrade"}, {"segment_id": "other"}, {"route_id": "other"},
               {"direction_code": "other"}, {"lane_code": "other"}, {"start_m": bridge.start_m + 1},
               {"end_m": bridge.end_m + 1}]
    appended = enrich_seed_panel(pd.DataFrame([base | edit for edit in changes]))
    assert appended.structure_category[:2].tolist() == ["bridge", "subgrade"]
    assert appended.seed_structure_locator.iloc[0] == bridge.seed_structure_locator
    assert appended.structure_category[2:].isna().all() and appended.seed_structure_locator[1:].isna().all()
    assert not appended.quality_blocked.any()


@pytest.fixture
def legacy(seed, tmp_path):
    """A small private copy with the schema that predates H1 flags and seed structure fields."""
    manager = UnifiedProjectManager(tmp_path / "projects")
    root = manager.project_dir(ROAD)
    root.mkdir(parents=True)
    current = seed.units(ROAD)
    bad = current.loc[current.quality_blocked, "segment_id"].iloc[0]
    selected = current.loc[~current.quality_blocked & current.pavement_type.eq("asphalt")
                           & current.structure_category.isin(["bridge", "tunnel"])]
    special = selected.groupby("structure_category").pci_standard_t.idxmin()
    ids = [bad, *selected.loc[special, "segment_id"]]
    frame = seed.units(ROAD, history=True, filters=[("segment_id", "in", ids)])
    frame = frame.drop(columns=[k for k in frame if k.startswith("seed_structure_")] +
                       ["quality_blocked", "structure_category", "structure_id", "seg_struct_map_id"])
    units = frame[frame.as_of_year.eq(2025)]
    frame.to_parquet(root / "panel.parquet", index=False)
    units.to_parquet(root / "units.parquet", index=False)
    meta = seed.get_project(ROAD).model_copy(update={"columns": list(frame), "unit_count": len(units)})
    (root / "metadata.json").write_text(meta.model_dump_json())
    before = {f: sha256(f.read_bytes()).digest() for f in root.glob("*.parquet")}
    yield manager, ids
    assert before == {f: sha256(f.read_bytes()).digest() for f in root.glob("*.parquet")}


def test_old_overlay_filters_both_v5_fit_paths_and_marks_special_reviews(legacy, monkeypatch):
    manager, ids = legacy
    adapter = DomainAdapter("workspace", manager, ROAD)
    raw = manager.units(ROAD, columns=["segment_id", "quality_blocked", "structure_category"])
    assert raw.loc[raw.quality_blocked, "segment_id"].tolist() == ids[:1]
    assert set(raw.loc[~raw.quality_blocked, "structure_category"]) == {"bridge", "tunnel"}
    calls = []
    original = regional_forecast._project_paths

    def inspect_fit(*args, **kwargs):
        past, paths, routes, support = original(*args, **kwargs)
        prior = past[past.segment_id.eq(ids[0])]
        assert prior.as_of_year.max() == 2024 and not prior.loc[prior.as_of_year.eq(2024), "paired"].notna().any()
        if paths is not None:
            assert not paths.segment_id.eq(ids[0]).any()
        calls.append(support["training_pairs"])
        return past, paths, routes, support

    monkeypatch.setattr(regional_forecast, "_project_paths", inspect_fit)
    monkeypatch.setattr(library_scenarios, "_project_paths", inspect_fit)
    result = adapter.execute("run_performance_forecast", {"horizon_years": 1}, {})
    blocked, = [r for r in result.rows if r["segment_id"] == ids[0]]
    assert blocked["reason"] == "quality_blocked_excluded" and not blocked["yearly"]
    _, demands, _ = adapter.regional_preview({}, {"library_years": 1})
    assert len(calls) == 2 and calls[0] == calls[1]
    assert {d["structure_category"] for d in demands} == {"bridge", "tunnel"}
    assert all(not d["measurement_eligible"] and "构造物或特殊结构专项复核" in d["pending"] for d in demands)


def test_overlay_readiness_uses_saved_parameters_and_v33_cannot_fit_blocked_rows(legacy, monkeypatch):
    from pavement_knowledge.prediction_v3_3 import model_selector
    manager, ids = legacy
    meta = manager.get_project(ROAD)
    saved = project_parameters.save_parameters(manager, meta, project_parameters.ParameterChange(
        expected_version=meta.parameter_version,
        parameters=meta.parameters.model_copy(update={"budget_yuan": 800000, "width_m": 4.0})))
    adapter = DomainAdapter("workspace", manager, ROAD, forecast_version="v3_3")
    readiness = adapter.execute("assess_planning_readiness", {}, {}).metrics
    assert readiness["parameter_status"]["budget_yuan"] == readiness["parameter_status"]["width_m"] == "confirmed"
    assert "budget_yuan" not in readiness["missing"] and "width_m" not in readiness["missing"]
    summary = readiness["project_parameters_summary"]
    assert summary["parameter_version"] == saved.parameter_version and summary["annual_budget_yuan"] == 800000
    assert summary["width_m"] == 4 and readiness["quality_blocked_excluded"] == 1
    original = model_selector.regional_forecast

    def inspect_history(history, **options):
        assert history and not any(r.get("quality_blocked") for r in history)
        assert max(r["year"] for r in history if r["segment_id"] == ids[0]) == 2024
        return original(history, **options)

    monkeypatch.setattr(model_selector, "regional_forecast", inspect_history)
    result = adapter.execute("run_performance_forecast", {"horizon_years": 1}, {})
    assert next(r for r in result.rows if r["segment_id"] == ids[0])["reason"] == "quality_blocked_excluded"


def test_later_append_does_not_reopen_a_quarantined_year_by_interpolation(legacy, monkeypatch):
    manager, ids = legacy
    read = manager.units
    panel = read(ROAD, history=True)
    later = panel.loc[panel.segment_id.eq(ids[0]) & panel.as_of_year.eq(2024)].copy()
    later["as_of_year"], later["inspection_id"], later["pci_standard_t"] = 2026, None, 80.
    panel = pd.concat([panel, later], ignore_index=True)
    monkeypatch.setattr(manager, "units", lambda project_id, *, history: panel if history else later)
    with manager.regional_projection(ROAD) as (projection, meta):
        raw = projection.units(meta.project_id, history=True)
        gap = raw.loc[raw.segment_id.eq(ids[0]) & raw.as_of_year.eq(2025)]
        assert gap.knowledge_kind.tolist() == ["quality_exclusion"]
        assert gap[["inspection_id", "source_record_id", "pci_standard_t", "pqi_t"]].isna().all().all()
        observations = regional_forecast.observations(projection, meta, 2026, fill_gaps=True)
    years = set(observations.loc[observations.segment_id.eq(ids[0]), "as_of_year"])
    assert years.issuperset({2024, 2026}) and 2025 not in years


def test_segment_alone_excludes_route_and_block_from_both_case_sources(tmp_path, monkeypatch):
    route = "G0422_XINBO"
    rows = inspections(2024, start=836700)
    rows[1][0] = route
    adapter = DomainAdapter("workspace", project(tmp_path, rows), "test")
    block = f"{route}_KM836"
    path = tmp_path / "local.parquet"
    base = dict(case_origin="project_local", case_level="unit_subcase", treatment_id="TRT_MICRO_SURFACING",
                before_eval_year=2020, reported_year=2021, after_eval_year=2022, decision_cutoff_year=2020,
                is_causal_effect_claimed=False, case_quality_grade="C", pre_pavement_type="asphalt",
                pre_structure_category="subgrade", pre_pci_standard=90., observed_pci_delta=1.,
                observed_pqi_delta=1., truncation_status="right_censored_at_last_survey")
    pd.DataFrame([dict(base, case_id=str(i), route_id=r, spatial_eval_block_id=b)
                  for i, (r, b) in enumerate([(route, block), (route, "remote"), ("R2", block), ("R2", "safe")])]
                 ).to_parquet(path, index=False)
    monkeypatch.setattr(supplemental_tables, "local_cases_path", lambda *_: path)
    scope = {"segment_id": "A0"}

    def search(source, **args):
        return adapter.execute("search_historical_cases", dict(case_source=source, **args), scope)

    for source in ("project_local", "auto"):
        local = search(source)
        assert local.metrics["excluded_route_count"] == 2 and local.metrics["excluded_block_count"] == 1
        assert [r["spatial_eval_block_id"] for r in local.rows] == ["safe"]
    ref = search("reference_cohort")
    assert ref.rows and ref.metrics["excluded_route_count"] > 0
    assert all(r["route_id"] != route for r in ref.rows)
    for overrides in ({"exclude_route_id": "R2"}, {"exclude_spatial_block_id": "safe"}):
        with pytest.raises(ValueError, match="排除范围"):
            search("project_local", **overrides)
    with pytest.raises(ValueError, match="排除范围"):
        adapter.execute("search_historical_cases", {}, {"segment_id": "unknown"})
