import numpy as np
import pandas as pd
import pytest
from scipy.special import ndtri

from pavement_knowledge.decision_v4 import ROOT, UNIT, load_catalog, load_config
from pavement_knowledge.decision_v4.copula_smaa_v4 import (
    compare, gaussian_percentiles, replay, run_smaa, sample_condition,
)
from pavement_knowledge.decision_v4.upstream_v4_adapter import (
    ANNUAL, COPULA, PATHS, SCREEN, load_upstream, validate_annual, verify_inputs,
)


@pytest.fixture(scope="module")
def data():
    return load_upstream()


@pytest.mark.parametrize("target", ["results/research/knowledge_v4_2/manifest.json",
                                    "results/research/prediction_v3_3/manifest.json", ANNUAL, PATHS, COPULA, SCREEN])
def test_pinned_release_rejects_tampering(tmp_path, target):
    cfg = load_config()
    files = [v["path"] for v in cfg["upstream_manifests"].values()] + [ANNUAL, PATHS, COPULA, SCREEN]
    for name in files:
        dest = tmp_path / name
        dest.parent.mkdir(parents=True, exist_ok=True)
        if name == target:
            dest.write_bytes(b"changed")
        else:
            dest.symlink_to(ROOT / name)
    with pytest.raises(ValueError, match="SHA-256 mismatch") as exc:
        verify_inputs(cfg, load_catalog(), tmp_path)
    assert str(exc.value).endswith(target)


def test_cement_isolation_and_topology(data):
    cement = data.cement
    assert (cement["pci_records"], cement["mapped_segments"], cement["unmapped_records"]) == (80, 88, 0)
    assert {x["route_id"] for x in cement["lanes"]} == {"G80_GUANGYUN"}
    assert not set(cement["segment_ids"]).intersection(data.annual[UNIT])
    assert data.pool.units.pavement_type.eq("asphalt").all()
    assert data.pool.units.is_transition.sum() == 53
    assert data.pool.candidates.is_special.sum() == 78


def test_k42_delta_against_frozen_pairs(data):
    d = data.delta
    published = pd.read_csv(ROOT / SCREEN)
    assert d["added"] == d["removed"] == []
    assert d["strict_v3"] == d["strict_v4"] == 388
    assert d["inclusive_v3"] == d["inclusive_v4"] == 389
    assert d["shared_pairs"] == len(published) == 5820
    assert d["region_changed"] == published.v41.ne(published.v42).sum() == 1936
    assert d["bel_eff_changed"] == d["bel_hard_changed"] == 341
    assert d["l2_missing_changed"] == 984
    assert d["pretreatment_v42"] - d["pretreatment_v41"] == 1936
    assert d["eligible_v42"] == d["eligible_v41"] == 4268


def test_table_d44_verbatim():
    cfg = load_config()
    lines = (ROOT / cfg["local"]["standards"]["decisions"]).read_text().splitlines()
    rows = replay(cfg)["results"]
    assert len(rows) == 10
    for i, row in enumerate(rows, 1):
        assert lines[row["source_line"]-1] == row["verbatim"]
        assert row["table_rank"] == i and float(row["from_displayed_parts"]) == row["table"]


def test_global_gaussian_not_comonotonic(data):
    rng = np.random.default_rng(42)
    p = rng.random(60000)
    z = ndtri(gaussian_percentiles(p, data.fit, rng))
    expected = data.fit["correlations"]["global"]["correlation"]
    np.testing.assert_allclose(np.corrcoef(z.T), expected, atol=0.013)
    assert np.corrcoef(z[:, 0], z[:, 1])[0, 1] < 0.1
    assert np.corrcoef(p, p)[0, 1] == pytest.approx(1)


def test_real_fallback_never_gets_pqi_or_joint(data):
    rows = data.annual.query("input_mode == 'pci_fallback'").head(3).copy()
    assert data.delta["input_modes"]["pci_fallback"] == 5456
    assert rows.joint_any_exceed_prob.isna().all()
    cfg = load_config() | {"smaa_samples": 100, "top_k": 1}
    pci, pqi = sample_condition(rows, cfg, data.fit, np.random.default_rng(42))
    assert np.isfinite(pci).all() and np.isnan(pqi).all()
    sample = rows.assign(pavement_type="asphalt", highway_grade="expressway", pqi_t=np.nan,
                         service_age_years=5, traffic_lo=100, traffic_hi=150, max_bel_eff=0.5)
    ranks, _ = run_smaa(sample, cfg, data.fit)
    assert ranks.joint_any_exceed_prob.isna().all() and ranks.expected_mri.notna().all()
    for col in ("pqi_q50", "pqi_forecast", "joint_any_exceed_prob"):
        with pytest.raises(ValueError, match="pci_fallback"):
            validate_annual(rows.assign(**{col: 0.}))


def test_coherent_risk_and_doubly_stochastic_ranks(data):
    cfg = load_config()
    full = data.annual.query("input_mode == 'full_5'")
    np.testing.assert_array_equal(full.joint_any_exceed_prob,
                                  np.maximum(full.joint_any_exceed_prob_raw, full.prob_lt_threshold))
    with pytest.raises(ValueError, match="Incoherent"):
        validate_annual(full.head(1).assign(joint_any_exceed_prob=0.))
    rankings, matrices = run_smaa(data.pool.candidates, cfg, data.fit)
    paired, summary = compare(rankings, cfg)
    assert len(paired) == 1164 and cfg["smaa_samples"] == 10000
    for regime, b in matrices.items():
        for axis in (0, 1):
            np.testing.assert_allclose(b.sum(axis=axis), 1, atol=1e-12, rtol=0)
        r = paired[paired.weight_regime.eq(regime)].set_index(UNIT).loc[b.index]
        np.testing.assert_allclose(b.values @ np.arange(1, len(b)+1), r.expected_rank)
        np.testing.assert_allclose(b.iloc[:, :50].sum(axis=1), r.p_top_k)
        assert summary["regimes"][regime]["top_50_overlap"] == (40 if regime == "W_uniform" else 39)
