import numpy as np
import pandas as pd

from pavement_knowledge.prediction_v3_1 import ROOT, DATA_V2
from pavement_knowledge.prediction_v3_1.panel_adapter import PanelForecastAdapter
from pavement_knowledge.prediction_v3_2.baselines import KEYS, PANEL, QUANTILES, _markov, legacy_predictions


def test_markov_distribution_reproduces_complete_medium_archive():
    adapter = PanelForecastAdapter()
    history = adapter.adapt(PANEL, cutoff=2024)
    query = adapter.adapt(DATA_V2/"operational_features_2025.parquet", origin=2025)
    model = pd.concat(_markov(history, query, 2024, 5), ignore_index=True)
    old = pd.read_parquet(ROOT/"archive/pre_remediation_20261215/data/prediction_v3_1/5yr_ipcw_envelope_v2_1.parquet",
                          filters=[("scenario", "=", "medium")])
    assert old[KEYS+["target_year"]].equals(model[KEYS+["target_year"]])
    np.testing.assert_allclose(model.y_mean, old.pci_stabilized_ipcw, atol=1e-10, rtol=0)
    np.testing.assert_allclose(model.y_risk, old.risk_stabilized_ipcw, atol=1e-10, rtol=0)


def test_forward_pairs_share_keys_without_extrapolating_annual_arm():
    data = legacy_predictions()
    annual = data[data.model.eq("prediction_v3_1")]
    chain = data[data.model.eq("markov_5yr_v2_1")]
    assert annual.horizon.eq(1).all() and set(chain.horizon) == {1, 2, 3, 4}
    assert data.trained_through.eq(data.as_of_year).all() and data.target_year.max() == 2025
    assert not data.duplicated(KEYS+["model", "horizon"]).any()
    assert annual[KEYS].reset_index(drop=True).equals(chain.loc[chain.horizon.eq(1), KEYS].reset_index(drop=True))
    assert data.y_risk.between(0, 1).all()
    assert (np.diff(data[[f"y_q{q:02}" for q in QUANTILES]], axis=1) >= 0).all()
