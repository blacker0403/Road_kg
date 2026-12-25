import json

import numpy as np
import pandas as pd
import pytest

from pavement_knowledge.agent_v5.quality_targets import EMISSIONS, TARGETS
from pavement_knowledge.decision_v3 import OUT as V3, load_catalog as old_catalog
from pavement_knowledge.decision_v4 import METHOD, ROOT, UNIT, load_catalog, load_config
from pavement_knowledge.decision_v4.copula_smaa_v4 import run_smaa
from pavement_knowledge.decision_v4.lcca_v4 import (
    carbon_account, default_options, dominance_audit, iri_from_rqi, matched_frontier, natural_paths,
    price_options, retention, user_costs, validate_catalog,
)
from pavement_knowledge.decision_v4.upstream_v4_adapter import PATHS, load_upstream


@pytest.fixture(scope="module")
def data():
    return load_upstream()


@pytest.fixture(scope="module")
def options(data):
    cfg = load_config()
    ranks, _ = run_smaa(data.pool.candidates, cfg, data.fit)
    return price_options(data, ranks, cfg, load_catalog())[0]


def test_exact_reference_cells_and_recovery_sources():
    cfg, catalog = load_config(), load_catalog()
    validate_catalog(cfg, catalog)
    assert cfg["kpi_targets"] == TARGETS
    for k, s in old_catalog()["treatments"].items():
        assert all(catalog["treatments"][k][f] == s[f] for f in
                   ("source_cell", "price_lo", "price_mid", "price_hi", "life_years"))
    assert catalog["treatments"]["TRT_HET_P"]["recovery_source_kind"] == "empirical_v3_2"
    assert catalog["treatments"]["TRT_MICRO_SURFACING"]["recovery_source_kind"] == "empirical_v3_2_proxy"
    catalog["treatments"]["TRT_UHPP"]["recovery_source_kind"] = "empirical_v3_2"
    with pytest.raises(ValueError, match="No empirical"):
        validate_catalog(cfg, catalog)


def test_all_paths_and_secants_match_parquet(options):
    assert len(options) == 2493*5*2
    row = options.iloc[0]
    subset = options[(options[UNIT] == row[UNIT]) & (options[METHOD] == row[METHOD])]
    raw = pd.read_parquet(ROOT / PATHS, filters=[(UNIT, "=", row[UNIT])])
    assert len(subset) == 10
    for (model, scenario), pair in subset.groupby(["model", "scenario"]):
        source = raw[raw.model.eq(model) & raw.scenario.eq(scenario)].sort_values("horizon")
        base = json.loads(pair.baseline_curves.unique().item())
        for k, path in base.items():
            np.testing.assert_array_equal(path[1:6], source["pci_standard" if k == "pci" else k])
            expected = path[5]+np.arange(1, 4)*(path[5]-path[0])/5
            np.testing.assert_allclose(path[6:], np.clip(expected, 0, 100))
        gains = pair.set_index("retention_mode").delta_area_pqi_m2_yr
        assert gains.nonlinear > gains.linear


def test_pci_only_natural_path(data):
    row = data.annual[data.annual.input_mode.eq("pci_fallback")].iloc[0].to_dict()
    frame = data.paths[data.paths[UNIT].eq(row[UNIT]) & data.paths.model.eq("appendix_c_modified_s_age")]
    assert set(natural_paths(dict(row, pavement_type="asphalt"), frame, load_config())) == {"pci"}
    with pytest.raises(ValueError, match="asphalt"):
        natural_paths(dict(row, pavement_type="cement"), frame, load_config())


def test_retention_monotonic_and_linear_limit():
    tau = np.linspace(0, 5, 31)
    linear, nonlinear = retention(tau, 5, 1), retention(tau, 5, 1.5)
    np.testing.assert_allclose(linear, 1-tau/5)
    assert nonlinear[0] == 1 and nonlinear[-1] == 0 and (np.diff(nonlinear) < 0).all()
    assert (nonlinear[1:-1] > linear[1:-1]).all()
    with pytest.raises(ValueError):
        retention(tau, 5, 0)


def test_ruc_separate_discounted_accounts_and_iri(options):
    cfg, catalog = load_config(), load_catalog()
    row = options.iloc[0]
    n, rate = cfg["horizon_years"], cfg["discount_rate"]
    disc = (1+rate)**-np.arange(n+1, dtype=float)
    agency = row.var_cost_yuan + np.dot(json.loads(row.renewal_cashflow_yuan), disc) - row.residual_yuan*disc[-1]
    assert row.agency_pvc_yuan == pytest.approx(agency, abs=0.01)
    assert row.ruc_pvc_yuan == pytest.approx(np.dot(json.loads(row.users_yuan), disc), abs=0.01)
    assert row.delay_pvc_yuan > 0 and row.natural_voc_pvc_yuan > row.treated_voc_pvc_yuan > 0
    ruc = catalog["ruc"]
    ruc["work_zone"]["value_yuan_per_vehicle_hour"] *= 2
    changed = user_costs(row, json.loads(row.baseline_curves), json.loads(row.treated_curves),
                         row.service_life_years, cfg, catalog)
    assert changed["delay_pvc_yuan"] == pytest.approx(2*row.delay_pvc_yuan, abs=0.02)
    assert changed["treated_voc_pvc_yuan"] == row.treated_voc_pvc_yuan
    np.testing.assert_allclose(iri_from_rqi([100/(1+0.026*np.exp(0.65*3)), 100], "expressway", ruc["voc"]),
                               [3, 0], atol=1e-12)


def test_stage_carbon_sources_and_renewals():
    catalog = load_catalog()
    for method, values in EMISSIONS.items():
        c = carbon_account(method, 375, 2, catalog)
        assert c["carbon_source_kind"] == "he_2025"
        assert c["carbon_kg_co2e_lo"] == c["carbon_kg_co2e_hi"] == pytest.approx(sum(values)*0.75)
        assert c["construction_kg_co2e_lo"] == pytest.approx(values[-1]*0.75)
    c = carbon_account("TRT_NOVACHIP", 375, 2, catalog)
    assert c["carbon_source_kind"] == "category_scenario_range"
    assert 0 < c["carbon_kg_co2e_lo"] < c["carbon_kg_co2e_hi"]


def test_selection_and_parameter_collapse(options):
    cfg = load_config()
    primary = default_options(options, cfg)
    grid = matched_frontier(primary, cfg)
    assert len(grid) == 12 and (grid.agency_spend_yuan <= grid.budget_yuan).all()
    audit = dominance_audit(primary, grid, load_catalog())
    old, new = (audit[audit.version.eq(v)].set_index(METHOD) for v in ("v3", "v4"))
    zero = {"TRT_NOVACHIP", "TRT_HIGH_TOUGHNESS_ULTRA_THIN", "TRT_UHPP"}
    frozen = pd.read_parquet(V3 / "frontier_selected_options.parquet")
    assert set(old.index) - set(frozen[METHOD]) == set(old.index[old.selected_cells.eq(0)]) == zero
    assert set(new.index[new.selected_cells.eq(0)]) == zero | {"TRT_HOT_IN_PLACE_RECYCLING"}
    assert new.loc[list(zero), "recovery_identifiability"].str.startswith("non_identifiable").all()
    assert old.at["TRT_NOVACHIP", "identical_agency_and_recovery_parameters"] == "TRT_UHPP"
    assert json.loads(old.at["TRT_NOVACHIP", "unit_dominators"])["TRT_ULTRA_BOND_WEARING"] == 310
    tough = old.loc["TRT_HIGH_TOUGHNESS_ULTRA_THIN"]
    assert json.loads(tough.section_dominators_including_setup)["TRT_HET_P"] == tough.legal_sections
