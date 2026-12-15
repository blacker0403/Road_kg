import numpy as np
import pandas as pd
import pytest

from pavement_knowledge.prediction_v3_2.metrics import score_tables


def sample():
    return pd.DataFrame(dict(
        as_of_year=2024, horizon=1, regime_tag="exploratory_post_unsealing", model="trial",
        route_id=["G80_GUANGYUN", "G80_GUANGYUN", "B"], spatial_block_id=["k", "k", "k"],
        input_mode=["full_5", "full_5", "pci_fallback"], sparse_route=[False, False, True],
        observed=[90., 84., 99.], pci_standard_t=[85., 90., 100.], tau_crit=90.,
        y_mean=[91., 83., 96.], y_q50=[90., 84., 99.], y_q05=80., y_q10=84., y_q90=99., y_q95=100.,
        y_risk=[0., 1., .2]))


def test_paired_errors_threshold_ties_and_block_resampling():
    tables = score_tables(sample())
    a = tables["ablation"].iloc[0]
    assert (a.n, a.blocks) == (3, 2)
    assert (a.mae, a.bias, a.median_mae) == (5/3, -1, 0)
    assert a.delta_mae == pytest.approx((5-12)/3)
    assert (a.coverage80, a.width80, a.coverage90, a.width90) == (1, 15, 1, 20)
    assert (a.mae_lo, a.mae_hi, a.delta_mae_lo, a.delta_mae_hi) == (1, 3, -4.5, 2)
    assert a.brier == pytest.approx(.04/3) and a.observed_rate == 1/3
    assert a.ece == pytest.approx(.2/3)
    g = tables["groups"].set_index("group")
    assert g.n.to_dict() == dict(all=3, lt90=1, **{"85_90": 1}, perfect=1, pci_fallback=1,
                                 guangyun=2, sparse_route=1)
    assert np.isnan(g.loc["guangyun", "mae_hi"])
    c = tables["calibration"].query("group == 'all'")
    assert c.n.sum() == 3 and c.bin_hi.max() == 1 and c.bin_lo.min() == 0


def test_invalid_probability_is_not_silently_binned():
    with pytest.raises(ValueError, match="probabilities"):
        score_tables(sample().assign(y_risk=1.1))
